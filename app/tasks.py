import logging
import shutil
from pathlib import Path

import redis
from celery import Task

from app import blame, failed_fix, git_ops, github_pr, notify
from app.agent_fix import run_fix_agent, run_repair_agent
from app.celery_app import celery_app
from app.config import settings
from app.projects import get_project
from app.schema import ErrorReport
from app.test_runner import failed_test_files, run_tests

logger = logging.getLogger(__name__)

_redis_client = None


def _is_new_test(path: str, new_test_paths: list[str]) -> bool:
    # pytest prints paths relative to where it ran (e.g. `app/` for staffingandco-api); the agent's
    # paths are repo-relative, so match on the path tail.
    return any(t == path or t.endswith("/" + path) for t in new_test_paths)


def _only_new_tests_failed(output: str, new_test_paths: list[str]) -> bool:
    """True when every failing test file is one the agent added: the existing suite is fine."""
    failed = failed_test_files(output)
    return bool(failed) and all(_is_new_test(p, new_test_paths) for p in failed)


def _safe_diff(repo) -> str:
    try:
        return git_ops.uncommitted_diff(repo)
    except Exception as e:
        logger.warning(f"[stitch] could not read the working-tree diff: {e}")
        return ""


def _report_failed_fix(repo, report: ErrorReport, reason: str, test_output: str, run_id=None) -> None:
    """Log, store and announce a fix that opened no PR. The checkout is deleted right after."""
    diff = _safe_diff(repo)
    saved = failed_fix.save_failed_fix(report.service_name, report.fingerprint, diff, test_output)
    tail = test_output[-1500:]
    logger.info(f"[stitch] test output tail for {report.fingerprint}:\n{tail}")
    shown = diff[: settings.failure_diff_chars]
    if shown:
        logger.info(f"[stitch] generated fix for {report.fingerprint}:\n{shown}")

    message = f"{reason}\n\n{tail}"
    if shown:
        message += f"\n\nGenerated fix (first {settings.failure_diff_chars} chars):\n{shown}"
    if saved:
        message += f"\n\nFull diff saved on the worker at {saved}"
    notify.notify_failure(report.fingerprint, report.service_name, message, run_id=run_id)


def _get_client():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(settings.redis_url)
    return _redis_client


def _claim(fingerprint: str) -> bool:
    key = f"stitch:processing:{fingerprint}"
    return bool(_get_client().set(key, "1", nx=True, ex=settings.claim_ttl_seconds))


def _release(fingerprint: str) -> None:
    """Drop the claim so a retry (or a later re-report) can process the fingerprint again."""
    try:
        _get_client().delete(f"stitch:processing:{fingerprint}")
    except Exception as e:
        logger.warning(f"[stitch] failed to release claim for {fingerprint}: {e}")


class _EmailOnTerminalFailure(Task):
    """
    Email why no PR was opened whenever the task fails for good, whichever stage it was in.

    Celery calls `on_failure` only once it has given up: the retries are exhausted, or the
    exception was not retried at all (a malformed report, a configuration error). A failure that is
    about to be retried goes to `on_retry` instead, so no email is sent while a retry is pending.
    The paths that end the run without raising (no usable fix, failing tests, ...) report
    themselves, below.
    """

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        report = args[0] if args and isinstance(args[0], dict) else {}
        retries = self.request.retries or 0
        how = f"after {retries} retries" if retries else "and could not be retried"
        reason = f"The pipeline failed {how}: {type(exc).__name__}: {exc}"
        if einfo is not None:
            reason += f"\n\n{str(einfo)[-1500:]}"
        notify.notify_failure(
            report.get("fingerprint", "unknown"),
            report.get("service_name", "unknown"),
            reason,
            run_id=task_id,
        )


@celery_app.task(
    name="stitch.process_error_report",
    bind=True,
    base=_EmailOnTerminalFailure,
    max_retries=2,
    default_retry_delay=60,
)
def process_error_report(self, report_dict: dict) -> None:
    # A malformed report raises here, outside the retry handling below: no retry can fix it, and
    # on_failure emails it.
    report = ErrorReport.model_validate(report_dict)
    run_id = self.request.id

    project = get_project(report.service_name)
    if project is None:
        logger.info(f"[stitch] no project registered for service_name={report.service_name!r} — dropping")
        notify.notify_failure(
            report.fingerprint,
            report.service_name,
            f"No project is registered for service_name={report.service_name!r}, so no fix was attempted. "
            "Add it to PROJECT_REGISTRY in app/projects.py.",
            run_id=run_id,
        )
        return

    if not _claim(report.fingerprint):
        logger.info(f"[stitch] {report.fingerprint} already being processed or recently handled — skipping")
        return

    # One checkout per fingerprint so concurrent reports for the same service don't clobber each other.
    workdir = Path(settings.workdir_root) / project.service_name / report.fingerprint[:12]

    try:
        token = github_pr.get_installation_token(project)

        # Before any clone or agent work: has Stitch already proposed a fix for this fingerprint?
        # Whatever its state (open, merged, or closed without merging), never open another.
        existing = github_pr.find_pull_request(project, f"fix/{report.fingerprint[:12]}", token)
        if existing:
            logger.info(
                f"[stitch] {report.fingerprint} already has a {existing.state} PR: {existing.url} — skipping"
            )
            notify.notify_duplicate(report.fingerprint, report.service_name, existing.url, existing.state)
            return

        repo = git_ops.clone_or_update(project.repo_url, workdir, token=token)
        git_ops.checkout_commit(repo, report.git_commit_sha, token=token)

        frames = blame.extract_frames(report.traceback_text)
        candidates = blame.find_blame_candidates(repo, frames)

        branch_name = f"fix/{report.fingerprint[:12]}"

        # Target the branch the reported commit lives on, not blindly the default branch.
        containing = git_ops.branches_containing(repo, report.git_commit_sha)
        base_branch = git_ops.choose_base_branch(
            project.default_branch, containing, exclude=tuple(project.production_branches)
        )
        # e.g. the commit is only on master but PRs go to develop: the fix must be ported onto it.
        needs_port = base_branch not in containing and bool(containing)
        logger.info(
            f"[stitch] {report.fingerprint}: PR base branch = {base_branch}"
            + (f" (commit is on {', '.join(containing)}; fix will be ported)" if needs_port else "")
        )


        git_ops.new_branch(repo, branch_name)

        fix_result = run_fix_agent(repo, workdir, report, candidates, project.agent_hints)
        if not fix_result.patched:
            reason = fix_result.rejected_reason or fix_result.summary
            logger.info(f"[stitch] no usable fix for {report.fingerprint}: {reason}")
            notify.notify_failure(
                report.fingerprint, report.service_name, f"No usable fix: {reason}", run_id=run_id
            )
            return

        test_result = run_tests(workdir, project.setup_commands, project.test_command, venv_key=project.service_name)

        # The agent can't run tests, so a red run is usually its own new test being wrong (bad
        # harness), not a bad fix. Show it the output and let it repair, a bounded number of times.
        attempts = 0
        while not test_result.passed and attempts < settings.max_repair_attempts:
            attempts += 1
            logger.info(
                f"[stitch] {report.fingerprint}: tests failed — repair attempt "
                f"{attempts}/{settings.max_repair_attempts}"
            )
            before = _safe_diff(repo)
            repaired = run_repair_agent(repo, workdir, report, fix_result, test_result.output, project.agent_hints)
            if not repaired.patched:
                reason = repaired.rejected_reason or repaired.summary
                logger.info(f"[stitch] no usable repair for {report.fingerprint}: {reason}")
                _report_failed_fix(repo, report, f"No usable repair: {reason}", test_result.output, run_id)
                return
            fix_result = repaired
            if _safe_diff(repo) == before:
                logger.info(f"[stitch] {report.fingerprint}: the repair changed nothing — stopping")
                break
            test_result = run_tests(
                workdir, project.setup_commands, project.test_command, venv_key=project.service_name
            )

        draft = False
        if not test_result.passed:
            if _only_new_tests_failed(test_result.output, fix_result.test_paths):
                # The existing suite is fine; only the regression test(s) the agent added are red.
                # A draft PR keeps the fix and lets a person finish the test.
                draft = True
                logger.info(
                    f"[stitch] {report.fingerprint}: only the new regression tests fail — will open a draft PR"
                )
            else:
                logger.info(f"[stitch] fix for {report.fingerprint} failed tests — skipping PR")
                _report_failed_fix(
                    repo, report, "Generated fix failed the test suite.", test_result.output, run_id
                )
                return

        commit_message = f"Autofix: {report.exception_type} in {report.service_name}\n\n{fix_result.summary}"
        git_ops.commit_all(repo, commit_message)

        if needs_port:
            fix_sha = repo.head.commit.hexsha
            if not git_ops.port_commit(repo, fix_sha, base_branch, branch_name):
                logger.info(f"[stitch] fix for {report.fingerprint} does not apply onto {base_branch} — skipping PR")
                notify.notify_failure(
                    report.fingerprint,
                    report.service_name,
                    f"The fix was made against code on {', '.join(containing)}, but does not apply cleanly "
                    f"onto {base_branch}. No PR was opened.",
                    run_id=run_id,
                )
                return
            # The suite passed on the reported code; the ported tree is different code, so test it too.
            ported = run_tests(workdir, project.setup_commands, project.test_command, venv_key=project.service_name)
            if not ported.passed:
                if _only_new_tests_failed(ported.output, fix_result.test_paths):
                    draft = True
                    test_result = ported
                else:
                    tail = ported.output[-1500:]
                    logger.info(
                        f"[stitch] ported fix for {report.fingerprint} failed tests on {base_branch} — skipping PR"
                    )
                    notify.notify_failure(
                        report.fingerprint,
                        report.service_name,
                        f"The fix passed on {', '.join(containing)} but fails the test suite once ported onto "
                        f"{base_branch}. No PR was opened.\n\n{tail}",
                        run_id=run_id,
                    )
                    return

        push_url = github_pr.authenticated_push_url(project.repo_url, token)
        git_ops.push(repo, branch_name, push_url)

        blame_section = "\n".join(
            f'- `{c.frame.file}:{c.frame.line}` — {c.commit_sha[:10]} "{c.summary}" ({c.author})'
            for c in candidates
        ) or "No blame candidates identified."

        if fix_result.test_paths:
            test_section = "Added: " + ", ".join(f"`{p}`" for p in fix_result.test_paths)
        else:
            test_section = (
                "⚠️ **No regression test was added** — the suite passing says nothing about this fix. "
                f"Review it by hand.\n\nReason: {fix_result.no_test_reason}"
            )

        body = (
            f"## Root cause\n{report.exception_type}: {report.exception_message}\n\n"
            f"Likely regression-introducing commit(s):\n{blame_section}\n\n"
            f"## Fix\n{fix_result.summary}\n\n"
            + (
                f"> The reported code is on `{', '.join(containing)}`, not `{base_branch}`. The fix was "
                f"cherry-picked onto `{base_branch}` and the tests re-run there.\n\n"
                if needs_port
                else ""
            )
            + f"## Regression test\n{test_section}\n\n"
            + (
                f"## Tests run\n```\n$ {' '.join(project.test_command)}\n```\n"
                "⚠️ **Opened as a draft.** The existing tests pass, but the regression test(s) added with "
                "this fix are failing, even after Stitch let the agent repair them "
                f"{attempts} time(s). Fix or replace the test(s) before merging. Output tail:\n"
                f"```\n{test_result.output[-1500:]}\n```\n\n"
                if draft
                else f"## Tests run\n```\n$ {' '.join(project.test_command)}\n```\nPassed.\n\n"
            )
            + f"---\nOpened automatically by Stitch. Fingerprint: `{report.fingerprint}`."
        )

        pr_url = github_pr.open_pull_request(
            project,
            branch_name,
            title=f"Autofix: {report.exception_type} in {report.service_name}",
            body=body,
            token=token,
            base_branch=base_branch,
            draft=draft,
        )

        notify.notify_pr_opened(report.fingerprint, report.service_name, pr_url, fix_result.summary, draft=draft)

    except Exception as exc:
        logger.warning(f"[stitch] pipeline failed for {report.fingerprint}: {exc}")
        # Release before retrying, otherwise the retry sees our own claim and silently skips.
        _release(report.fingerprint)
        if isinstance(exc, github_pr.ConfigurationError):
            raise  # retrying cannot fix a missing setting; on_failure emails it right away
        # While retries remain this schedules another attempt and sends nothing. Once they are used
        # up, Celery re-raises `exc`, the task fails for good and on_failure sends the email.
        raise self.retry(exc=exc)

    finally:
        shutil.rmtree(workdir, ignore_errors=True)
