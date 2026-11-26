import logging
import shutil
from pathlib import Path

import redis

from app import blame, git_ops, github_pr, notify
from app.agent_fix import run_fix_agent
from app.celery_app import celery_app
from app.config import settings
from app.projects import get_project
from app.schema import ErrorReport
from app.test_runner import run_tests

logger = logging.getLogger(__name__)

_redis_client = None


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


@celery_app.task(name="stitch.process_error_report", bind=True, max_retries=2, default_retry_delay=60)
def process_error_report(self, report_dict: dict) -> None:
    report = ErrorReport.model_validate(report_dict)

    project = get_project(report.service_name)
    if project is None:
        logger.info(f"[stitch] no project registered for service_name={report.service_name!r} — dropping")
        return

    if not _claim(report.fingerprint):
        logger.info(f"[stitch] {report.fingerprint} already being processed or recently handled — skipping")
        return

    # One checkout per fingerprint so concurrent reports for the same service don't clobber each other.
    workdir = Path(settings.workdir_root) / project.service_name / report.fingerprint[:12]

    try:
        repo = git_ops.clone_or_update(project.repo_url, workdir)
        git_ops.checkout_commit(repo, report.git_commit_sha)

        frames = blame.extract_frames(report.traceback_text)
        candidates = blame.find_blame_candidates(repo, frames)

        branch_name = f"fix/{report.fingerprint[:12]}"

        # Target the branch the reported commit lives on, not blindly the default branch.
        base_branch = git_ops.choose_base_branch(
            project.default_branch, git_ops.branches_containing(repo, report.git_commit_sha)
        )
        logger.info(f"[stitch] {report.fingerprint}: PR base branch = {base_branch}")

        token = github_pr.get_installation_token(project)
        existing_pr = github_pr.find_open_pull_request(project, branch_name, token, base_branch)
        if existing_pr:
            logger.info(f"[stitch] {report.fingerprint} already has an open PR: {existing_pr} — skipping")
            return

        git_ops.new_branch(repo, branch_name)

        fix_result = run_fix_agent(repo, workdir, report, candidates)
        if not fix_result.patched:
            reason = fix_result.rejected_reason or fix_result.summary
            logger.info(f"[stitch] no usable fix for {report.fingerprint}: {reason}")
            notify.notify_failure(report.fingerprint, report.service_name, f"No usable fix: {reason}")
            return

        test_result = run_tests(workdir, project.setup_commands, project.test_command, venv_key=project.service_name)
        if not test_result.passed:
            logger.info(f"[stitch] fix for {report.fingerprint} failed tests — skipping PR")
            tail = test_result.output[-1500:]
            logger.info(f"[stitch] test output tail for {report.fingerprint}:\n{tail}")
            notify.notify_failure(
                report.fingerprint, report.service_name, f"Generated fix failed the test suite.\n\n{tail}"
            )
            return

        commit_message = f"Autofix: {report.exception_type} in {report.service_name}\n\n{fix_result.summary}"
        git_ops.commit_all(repo, commit_message)

        push_url = github_pr.authenticated_push_url(project.repo_url, token)
        git_ops.push(repo, branch_name, push_url)

        blame_section = "\n".join(
            f'- `{c.frame.file}:{c.frame.line}` — {c.commit_sha[:10]} "{c.summary}" ({c.author})'
            for c in candidates
        ) or "No blame candidates identified."

        body = (
            f"## Root cause\n{report.exception_type}: {report.exception_message}\n\n"
            f"Likely regression-introducing commit(s):\n{blame_section}\n\n"
            f"## Fix\n{fix_result.summary}\n\n"
            f"## Tests run\n```\n$ {' '.join(project.test_command)}\n```\nPassed.\n\n"
            f"---\nOpened automatically by Stitch. Fingerprint: `{report.fingerprint}`."
        )

        pr_url = github_pr.open_pull_request(
            project,
            branch_name,
            title=f"Autofix: {report.exception_type} in {report.service_name}",
            body=body,
            token=token,
            base_branch=base_branch,
        )

        notify.notify_pr_opened(report.fingerprint, report.service_name, pr_url, fix_result.summary)

    except Exception as exc:
        logger.warning(f"[stitch] pipeline failed for {report.fingerprint}: {exc}")
        # Release before retrying, otherwise the retry sees our own claim and silently skips.
        _release(report.fingerprint)
        if self.request.retries >= self.max_retries:
            notify.notify_failure(
                report.fingerprint, report.service_name, f"Pipeline failed after retries: {exc}"
            )
        raise self.retry(exc=exc)

    finally:
        shutil.rmtree(workdir, ignore_errors=True)
