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


def test_failed_tests_notify_and_cleanup(env, monkeypatch):
    monkeypatch.setattr(tasks, "run_fix_agent", lambda *a: FixResult(patched=True, summary="s"))
    monkeypatch.setattr(tasks, "run_tests", lambda *a, **k: TestResult(passed=False, output="FAILED"))

    tasks.process_error_report.run(_report_dict())

    assert len(env.failures) == 1 and "FAILED" in env.failures[0]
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


def test_ported_fix_failing_tests_on_develop_opens_no_pr(env, monkeypatch):
    _repo_with_head(monkeypatch)
    seen = _stub_pipeline_through_tests(env, monkeypatch, containing=["master"], port_tests_pass=False)

    tasks.process_error_report.run(_report_dict())

    assert seen.opened == []
    assert len(env.failures) == 1 and "once ported" in env.failures[0]
