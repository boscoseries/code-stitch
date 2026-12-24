from pathlib import Path
from types import SimpleNamespace

import pytest

import app.tasks as tasks
from app.agent_fix import FixResult
from app.github_pr import ExistingPullRequest
from app.test_runner import TestResult


def _report_dict(fp="abcdef1234567890"):
    return {
        "fingerprint": fp,
        "service_name": "axon-api",
        "git_commit_sha": "deadbeef",
        "exception_type": "ValueError",
        "exception_message": "boom",
        "traceback_text": "",
    }


@pytest.fixture
def env(monkeypatch, tmp_path):
    import fakeredis

    redis_client = fakeredis.FakeRedis()
    monkeypatch.setattr(tasks, "_get_client", lambda: redis_client)
    monkeypatch.setattr(tasks.settings, "workdir_root", str(tmp_path))
    # Tests of the repair loop switch it on explicitly; the older ones expect a failure to end the run.
    monkeypatch.setattr(tasks.settings, "max_repair_attempts", 0)
    monkeypatch.setattr(tasks.settings, "failed_fix_dir", str(tmp_path / "failed-fixes"))

    failures = []
    monkeypatch.setattr(tasks.notify, "notify_failure", lambda fp, svc, reason, **k: failures.append(reason))
    monkeypatch.setattr(tasks.notify, "notify_pr_opened", lambda *a, **k: None)
    monkeypatch.setattr(tasks.notify, "notify_duplicate", lambda *a, **k: None)

    monkeypatch.setattr(tasks.git_ops, "clone_or_update", lambda url, path, **k: path.mkdir(parents=True, exist_ok=True) or SimpleNamespace())
    monkeypatch.setattr(tasks.git_ops, "checkout_commit", lambda *a, **k: None)
    monkeypatch.setattr(tasks.git_ops, "new_branch", lambda *a: None)
    monkeypatch.setattr(tasks.git_ops, "branches_containing", lambda *a: [])
    monkeypatch.setattr(tasks.blame, "extract_frames", lambda t: [])
    monkeypatch.setattr(tasks.blame, "find_blame_candidates", lambda r, f: [])
    monkeypatch.setattr(tasks.github_pr, "get_installation_token", lambda p: "tok")
    monkeypatch.setattr(tasks.github_pr, "find_pull_request", lambda *a: None)
    return SimpleNamespace(redis=redis_client, failures=failures, tmp=tmp_path)


def test_failed_tests_open_a_draft_pr_and_clean_up(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_OLD], max_repairs=0)

    tasks.process_error_report.run(_report_dict())

    assert [o.draft for o in seen.opened] == [True]
    assert env.failures == []
    assert not (env.tmp / "axon-api" / "abcdef123456").exists()


def test_rejected_fix_notifies(env, monkeypatch):
    monkeypatch.setattr(
        tasks, "run_fix_agent",
        lambda *a: FixResult(patched=False, summary="", rejected_reason="touched config.py"),
    )
    tasks.process_error_report.run(_report_dict())
    assert "touched config.py" in env.failures[0]


@pytest.mark.parametrize("state", ["open", "merged", "closed"])
def test_existing_pr_in_any_state_skips_all_work(env, monkeypatch, state):
    # open = awaiting review, merged = awaiting deploy, closed = a person rejected it: never retry.
    monkeypatch.setattr(
        tasks.github_pr, "find_pull_request", lambda *a: ExistingPullRequest("http://pr/1", state)
    )
    cloned, ran_agent = [], []
    monkeypatch.setattr(tasks.git_ops, "clone_or_update", lambda *a, **k: cloned.append(1))
    monkeypatch.setattr(tasks, "run_fix_agent", lambda *a: ran_agent.append(1))

    tasks.process_error_report.run(_report_dict())

    assert not cloned and not ran_agent  # the check runs before any clone or agent work


@pytest.mark.parametrize("state", ["open", "merged", "closed"])
def test_existing_pr_sends_a_duplicate_notification(env, monkeypatch, state):
    monkeypatch.setattr(
        tasks.github_pr, "find_pull_request", lambda *a: ExistingPullRequest("http://pr/1", state)
    )
    sent = []
    monkeypatch.setattr(tasks.notify, "notify_duplicate", lambda *a, **k: sent.append(a))

    tasks.process_error_report.run(_report_dict())

    assert sent == [("abcdef1234567890", "axon-api", "http://pr/1", state)]


def test_pr_lookup_is_by_fingerprint_branch(env, monkeypatch):
    seen = []
    monkeypatch.setattr(
        tasks.github_pr, "find_pull_request", lambda project, branch, token: seen.append(branch)
    )
    monkeypatch.setattr(tasks, "run_fix_agent", lambda *a: FixResult(patched=False, summary="x"))

    tasks.process_error_report.run(_report_dict())

    assert seen == ["fix/abcdef123456"]


def test_exception_releases_claim_before_retry(env, monkeypatch):
    def boom(*a):
        raise RuntimeError("network")

    monkeypatch.setattr(tasks, "run_fix_agent", boom)
    with pytest.raises(Exception):
        tasks.process_error_report.run(_report_dict())

    assert env.redis.get("stitch:processing:abcdef1234567890") is None


def _stub_pipeline_through_tests(env, monkeypatch, containing, port_result=True, port_tests_pass=True):
    """Drive the pipeline to the PR step with a fix that passes tests; record what happened."""
    seen = SimpleNamespace(ported=[], opened=[], test_runs=0)
    monkeypatch.setattr(tasks.git_ops, "branches_containing", lambda *a: containing)
    monkeypatch.setattr(tasks.git_ops, "commit_all", lambda *a: True)
    monkeypatch.setattr(tasks.git_ops, "push", lambda *a: None)
    monkeypatch.setattr(tasks.github_pr, "authenticated_push_url", lambda *a: "url")
    monkeypatch.setattr(tasks.git_ops, "port_commit", lambda repo, sha, base, branch: seen.ported.append(base) or port_result)
    monkeypatch.setattr(tasks, "run_fix_agent", lambda *a: FixResult(patched=True, summary="s"))

    def fake_tests(*a, **k):
        seen.test_runs += 1
        return TestResult(passed=port_tests_pass if seen.test_runs > 1 else True, output="out")

    monkeypatch.setattr(tasks, "run_tests", fake_tests)
    monkeypatch.setattr(
        tasks.github_pr, "open_pull_request", lambda *a, **k: seen.opened.append(k.get("base_branch")) or "http://pr"
    )
    monkeypatch.setattr(tasks.git_ops, "new_branch", lambda *a: None)
    return seen


def _repo_with_head(monkeypatch):
    monkeypatch.setattr(
        tasks.git_ops, "clone_or_update",
        lambda url, path, **k: path.mkdir(parents=True, exist_ok=True) or SimpleNamespace(head=SimpleNamespace(commit=SimpleNamespace(hexsha="f" * 40))),
    )


def test_commit_only_on_master_is_accepted_and_ported_to_develop(env, monkeypatch):
    _repo_with_head(monkeypatch)
    seen = _stub_pipeline_through_tests(env, monkeypatch, containing=["master"])

    tasks.process_error_report.run(_report_dict())

    assert seen.ported == ["develop"]  # fix moved onto develop
    assert seen.opened == ["develop"]  # PR targets develop, never master
    assert seen.test_runs == 2  # tested on the reported code, then again once ported


def test_commit_on_develop_is_not_ported(env, monkeypatch):
    _repo_with_head(monkeypatch)
    seen = _stub_pipeline_through_tests(env, monkeypatch, containing=["master", "develop"])

    tasks.process_error_report.run(_report_dict())

    assert seen.ported == [] and seen.opened == ["develop"] and seen.test_runs == 1


def test_fix_that_does_not_apply_onto_develop_opens_no_pr(env, monkeypatch):
    _repo_with_head(monkeypatch)
    seen = _stub_pipeline_through_tests(env, monkeypatch, containing=["master"], port_result=False)

    tasks.process_error_report.run(_report_dict())

    assert seen.opened == []
    assert len(env.failures) == 1 and "does not apply" in env.failures[0]


def test_ported_fix_failing_tests_on_develop_opens_a_draft_pr(env, monkeypatch):
    _repo_with_head(monkeypatch)
    drafts = []
    seen = _stub_pipeline_through_tests(env, monkeypatch, containing=["master"], port_tests_pass=False)
    monkeypatch.setattr(
        tasks.github_pr, "open_pull_request",
        lambda *a, **k: drafts.append(k.get("draft")) or seen.opened.append(k.get("base_branch")) or "http://pr",
    )

    tasks.process_error_report.run(_report_dict())

    assert seen.opened == ["develop"] and drafts == [True]
    assert env.failures == []


# --- repair loop, draft PRs and kept diffs --------------------------------------------------

NEW_TEST = "app/user/tests/test_new.py"
FAIL_NEW = "FAILED user/tests/test_new.py::test_x - AssertionError\n"
FAIL_OLD = "FAILED user/tests/test_old.py::test_y - AssertionError\n"


def _patched(**kw):
    return FixResult(patched=True, summary="s", changed_paths=[NEW_TEST], test_paths=[NEW_TEST], **kw)


def _drive(env, monkeypatch, test_outputs, repair=None, diffs=None, max_repairs=2):
    """Run the pipeline up to the PR step with scripted test runs; record what happened."""
    seen = SimpleNamespace(opened=[], repairs=[], notified=[], runs=0, agent_args=None)
    monkeypatch.setattr(tasks.settings, "max_repair_attempts", max_repairs)
    monkeypatch.setattr(tasks.git_ops, "commit_all", lambda *a: True)
    monkeypatch.setattr(tasks.git_ops, "push", lambda *a: None)
    monkeypatch.setattr(tasks.github_pr, "authenticated_push_url", lambda *a: "url")

    def fix(*a):
        seen.agent_args = a
        return _patched()

    monkeypatch.setattr(tasks, "run_fix_agent", fix)

    def fake_repair(repo, workdir, report, previous, output, hints=""):
        seen.repairs.append(output)
        return repair(previous, output) if repair else _patched()

    monkeypatch.setattr(tasks, "run_repair_agent", fake_repair)

    def fake_tests(*a, **k):
        out = test_outputs[min(seen.runs, len(test_outputs) - 1)]
        seen.runs += 1
        return TestResult(passed=out is None, output=out or "")

    monkeypatch.setattr(tasks, "run_tests", fake_tests)

    # The diff changes after every repair unless a test says otherwise.
    counter = iter(range(1000))
    monkeypatch.setattr(tasks.git_ops, "uncommitted_diff", (lambda repo: diffs) if diffs is not None else (lambda repo: f"diff-{next(counter)}"))
    monkeypatch.setattr(
        tasks.github_pr, "open_pull_request",
        lambda *a, **k: seen.opened.append(SimpleNamespace(draft=k.get("draft"), body=k.get("body"))) or "http://pr",
    )
    monkeypatch.setattr(tasks.notify, "notify_pr_opened", lambda *a, **k: seen.notified.append(k.get("draft")))
    return seen


def test_agent_receives_the_project_hints(env, monkeypatch):
    monkeypatch.setattr(tasks.get_project("axon-api"), "agent_hints", "USE APICLIENT")
    seen = _drive(env, monkeypatch, [None])

    tasks.process_error_report.run(_report_dict())

    assert seen.agent_args[4] == "USE APICLIENT"


def test_repair_fixes_a_failing_new_test_and_opens_a_normal_pr(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_NEW, None])

    tasks.process_error_report.run(_report_dict())

    assert seen.repairs == [FAIL_NEW]  # the agent was shown the failing output
    assert seen.runs == 2
    assert [o.draft for o in seen.opened] == [False]
    assert seen.notified == [False]
    assert env.failures == []


def test_repairs_are_bounded(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_OLD], max_repairs=2)

    tasks.process_error_report.run(_report_dict())

    assert len(seen.repairs) == 2 and seen.runs == 3  # first run + one re-run per repair
    assert [o.draft for o in seen.opened] == [True]  # still red afterwards: opened as a draft


def test_only_new_tests_failing_after_repairs_opens_a_draft_pr(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_NEW], max_repairs=1)

    tasks.process_error_report.run(_report_dict())

    assert [o.draft for o in seen.opened] == [True]
    assert "Opened as a draft" in seen.opened[0].body and FAIL_NEW.strip() in seen.opened[0].body
    assert seen.notified == [True]
    assert env.failures == []


def test_a_failing_existing_test_opens_a_draft_with_a_stronger_warning(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_OLD], max_repairs=0)

    tasks.process_error_report.run(_report_dict())

    assert [o.draft for o in seen.opened] == [True]
    body = seen.opened[0].body
    assert "Do not merge" in body and "not added by Stitch" in body and FAIL_OLD.strip() in body
    assert seen.notified == [True] and env.failures == []


def test_mixed_old_and_new_failures_get_the_stronger_warning(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_NEW + FAIL_OLD], max_repairs=0)

    tasks.process_error_report.run(_report_dict())

    assert [o.draft for o in seen.opened] == [True]
    assert "Do not merge" in seen.opened[0].body


def test_repair_that_changes_nothing_stops_the_loop(env, monkeypatch):
    seen = _drive(env, monkeypatch, [FAIL_OLD], diffs="same", max_repairs=3)

    tasks.process_error_report.run(_report_dict())

    assert len(seen.repairs) == 1 and seen.runs == 1  # gave up after the first no-op repair
    assert [o.draft for o in seen.opened] == [True] and env.failures == []


def test_rejected_repair_is_reported_and_stops(env, monkeypatch):
    seen = _drive(
        env, monkeypatch, [FAIL_NEW],
        repair=lambda prev, out: FixResult(patched=False, summary="", rejected_reason="touched config.py"),
    )

    tasks.process_error_report.run(_report_dict())

    assert seen.opened == [] and seen.runs == 1
    assert "No usable repair: touched config.py" in env.failures[0]


def test_ported_fix_failing_only_new_tests_is_drafted(env, monkeypatch):
    _repo_with_head(monkeypatch)
    seen = _drive(env, monkeypatch, [None, FAIL_NEW])
    monkeypatch.setattr(tasks.git_ops, "branches_containing", lambda *a: ["master"])
    monkeypatch.setattr(tasks.git_ops, "port_commit", lambda *a: True)

    tasks.process_error_report.run(_report_dict())

    assert [o.draft for o in seen.opened] == [True]


# --- failure emails: terminal failures only, whichever stage -----------------------------------


def _capture_failures(monkeypatch):
    sent = []
    monkeypatch.setattr(
        tasks.notify, "notify_failure", lambda fp, svc, reason, **k: sent.append((fp, svc, reason, k.get("run_id")))
    )
    return sent


def test_unregistered_service_is_emailed_not_silently_dropped(env, monkeypatch):
    sent = _capture_failures(monkeypatch)
    report = {**_report_dict(), "service_name": "mystery-api"}

    tasks.process_error_report.run(report)

    assert len(sent) == 1
    assert sent[0][1] == "mystery-api" and "No project is registered" in sent[0][2]


def test_explicit_failure_paths_carry_the_run_id(env, monkeypatch):
    sent = _capture_failures(monkeypatch)
    monkeypatch.setattr(tasks, "run_fix_agent", lambda *a: FixResult(patched=False, summary="", rejected_reason="nope"))

    tasks.process_error_report.push_request(id="run-1")
    try:
        tasks.process_error_report.run(_report_dict())
    finally:
        tasks.process_error_report.pop_request()

    assert [s[3] for s in sent] == ["run-1"] and "nope" in sent[0][2]


def test_no_email_while_a_retry_is_still_possible(env, monkeypatch):
    sent = _capture_failures(monkeypatch)

    def boom(*a):
        raise RuntimeError("github hiccup")

    monkeypatch.setattr(tasks, "run_fix_agent", boom)

    with pytest.raises(Exception):
        tasks.process_error_report.run(_report_dict())  # retries remain: this one will be retried

    assert sent == []


def test_email_is_sent_once_celery_gives_up_after_retries(env, monkeypatch):
    sent = _capture_failures(monkeypatch)
    tasks.process_error_report.push_request(retries=2)
    try:
        tasks.process_error_report.on_failure(
            RuntimeError("github down"), "run-9", (_report_dict(),), {}, "Traceback (most recent call last): ..."
        )
    finally:
        tasks.process_error_report.pop_request()

    fp, svc, reason, run_id = sent[0]
    assert (fp, svc, run_id) == ("abcdef1234567890", "axon-api", "run-9")
    assert "after 2 retries" in reason and "RuntimeError: github down" in reason and "Traceback" in reason


def test_failure_that_was_never_retried_says_so(env, monkeypatch):
    sent = _capture_failures(monkeypatch)

    tasks.process_error_report.on_failure(ValueError("bad"), "run-3", (_report_dict(),), {}, None)

    assert "could not be retried" in sent[0][2]


def test_malformed_report_is_emailed_even_without_a_fingerprint(env, monkeypatch):
    sent = _capture_failures(monkeypatch)

    with pytest.raises(Exception):
        tasks.process_error_report.run({"fingerprint": "fp-only"})  # fails validation before anything else

    tasks.process_error_report.on_failure(ValueError("invalid report"), "run-4", ({"fingerprint": "fp-only"},), {}, None)

    assert sent[0][0] == "fp-only" and sent[0][1] == "unknown"


def test_missing_configuration_is_not_retried(env, monkeypatch):
    def not_configured(project):
        raise tasks.github_pr.ConfigurationError("No GitHub App installation id configured")

    monkeypatch.setattr(tasks.github_pr, "get_installation_token", not_configured)

    def retried(*a, **k):
        raise AssertionError("a configuration error must not be retried")

    monkeypatch.setattr(tasks.process_error_report, "retry", retried)

    with pytest.raises(tasks.github_pr.ConfigurationError):
        tasks.process_error_report.run(_report_dict())

    assert env.redis.get("stitch:processing:abcdef1234567890") is None  # claim released
