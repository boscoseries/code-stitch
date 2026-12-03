from pathlib import Path

import git

import app.agent_fix as agent_fix
from app.schema import ErrorReport


def _init_repo(tmp_path: Path) -> git.Repo:
    repo = git.Repo.init(tmp_path)
    repo.config_writer().set_value("user", "name", "Test").release()
    repo.config_writer().set_value("user", "email", "test@example.com").release()

    (tmp_path / "config.py").write_text("X = 1\n")
    (tmp_path / "app.py").write_text("def f():\n    pass\n")
    repo.index.add(["config.py", "app.py"])
    repo.index.commit("initial commit")
    return repo


def _report() -> ErrorReport:
    return ErrorReport(
        fingerprint="fp",
        service_name="axon-api",
        git_commit_sha="deadbeef",
        exception_type="ValueError",
        exception_message="boom",
        traceback_text="",
    )


async def _stub_query(prompt, repo_path):
    return "fake agent summary"


def test_rejects_fix_touching_disallowed_path(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)

    # simulate the agent editing a disallowed file
    (tmp_path / "config.py").write_text("X = 2\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is False
    assert result.rejected_reason is not None
    assert "config.py" in result.rejected_reason


def test_no_changes_is_not_patched(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is False
    assert result.rejected_reason is None


def test_allowed_change_is_patched(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)

    (tmp_path / "app.py").write_text("def f():\n    return 1\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is True
    assert result.changed_paths == ["app.py"]
    assert result.summary == "fake agent summary"


def _stub_with_summary(text):
    async def _q(prompt, repo_path):
        return text

    return _q


def test_new_regression_test_is_recorded(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)
    (tmp_path / "app.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_f.py").write_text("def test_f():\n    pass\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is True
    assert result.test_paths == ["tests/test_f.py"]
    assert result.no_test_reason is None


def test_missing_test_is_flagged_with_agents_reason_and_marker_stripped(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(
        agent_fix, "_run_query", _stub_with_summary("Fixed it.\nNO_REGRESSION_TEST: needs a live S3 bucket")
    )
    (tmp_path / "app.py").write_text("def f():\n    return 1\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is True
    assert result.test_paths == []
    assert result.no_test_reason == "needs a live S3 bucket"
    assert "NO_REGRESSION_TEST" not in result.summary


def test_missing_test_without_reason_gets_default(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)
    (tmp_path / "app.py").write_text("def f():\n    return 1\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.no_test_reason == "The agent did not add a regression test."


def test_rejects_editing_an_existing_test(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_old.py").write_text("def test_old():\n    assert False\n")
    repo.index.add(["tests/test_old.py"])
    repo.index.commit("add test")
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)

    (tmp_path / "app.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests" / "test_old.py").write_text("def test_old():\n    assert True\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is False
    assert "existing test" in result.rejected_reason


def test_rejects_conftest_changes(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    monkeypatch.setattr(agent_fix, "_run_query", _stub_query)
    (tmp_path / "conftest.py").write_text("import pytest\n")

    result = agent_fix.run_fix_agent(repo, tmp_path, _report(), [])

    assert result.patched is False
    assert "conftest.py" in result.rejected_reason
