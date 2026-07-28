from pathlib import Path

import git

import stitch.agent_fix as agent_fix
from stitch.schema import ErrorReport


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
