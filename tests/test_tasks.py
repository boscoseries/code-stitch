from pathlib import Path
from types import SimpleNamespace

import pytest

import app.tasks as tasks
from app.agent_fix import FixResult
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

    monkeypatch.setattr(tasks.git_ops, "clone_or_update", lambda url, path: path.mkdir(parents=True, exist_ok=True) or SimpleNamespace())
    monkeypatch.setattr(tasks.git_ops, "checkout_commit", lambda *a: None)
    monkeypatch.setattr(tasks.git_ops, "new_branch", lambda *a: None)
    monkeypatch.setattr(tasks.git_ops, "branches_containing", lambda *a: [])
    monkeypatch.setattr(tasks.blame, "extract_frames", lambda t: [])
    monkeypatch.setattr(tasks.blame, "find_blame_candidates", lambda r, f: [])
    monkeypatch.setattr(tasks.github_pr, "get_installation_token", lambda p: "tok")
    monkeypatch.setattr(tasks.github_pr, "find_open_pull_request", lambda *a: None)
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


def test_existing_pr_skips_work(env, monkeypatch):
    monkeypatch.setattr(tasks.github_pr, "find_open_pull_request", lambda *a: "http://pr/1")
    called = []
    monkeypatch.setattr(tasks, "run_fix_agent", lambda *a: called.append(1))
    tasks.process_error_report.run(_report_dict())
    assert not called


def test_exception_releases_claim_before_retry(env, monkeypatch):
    def boom(*a):
        raise RuntimeError("network")

    monkeypatch.setattr(tasks, "run_fix_agent", boom)
    with pytest.raises(Exception):
        tasks.process_error_report.run(_report_dict())

    assert env.redis.get("stitch:processing:abcdef1234567890") is None
