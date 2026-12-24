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


# --- hints and the repair round -------------------------------------------------------------


def _fix_result(**kw):
    return agent_fix.FixResult(
        patched=True, summary="original fix summary", changed_paths=["app.py", "tests/test_f.py"],
        test_paths=["tests/test_f.py"], **kw,
    )


def test_prompt_includes_project_hints_and_tells_the_agent_it_cannot_run_tests():
    prompt = agent_fix._build_prompt(_report(), [], hints="USE APICLIENT, NOT as_view")
    assert "USE APICLIENT, NOT as_view" in prompt
    assert "cannot run the tests yourself" in prompt


def test_prompt_without_hints_has_no_notes_section():
    assert "Project notes" not in agent_fix._build_prompt(_report(), [])


def test_repair_prompt_carries_the_failure_output_and_the_agents_own_work():
    prompt = agent_fix._build_repair_prompt(
        _report(), _fix_result(), "FAILED tests/test_f.py::test_f - 401 != 400", hints="USE APICLIENT"
    )
    assert "FAILED tests/test_f.py::test_f - 401 != 400" in prompt
    assert "original fix summary" in prompt and "tests/test_f.py" in prompt
    assert "USE APICLIENT" in prompt
    assert "Never weaken an assertion" in prompt


def test_repair_prompt_only_includes_the_tail_of_huge_output():
    prompt = agent_fix._build_repair_prompt(_report(), _fix_result(), "A" * 50_000 + "THE-END")
    assert "THE-END" in prompt and len(prompt) < 12_000


def _repo_with_a_fix_and_a_new_test(tmp_path):
    repo = _init_repo(tmp_path)
    (tmp_path / "app.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_f.py").write_text("def test_f():\n    assert False\n")
    return repo


def test_repair_keeps_the_original_fix_summary_and_sees_the_whole_diff(tmp_path, monkeypatch):
    repo = _repo_with_a_fix_and_a_new_test(tmp_path)

    async def repair_query(prompt, repo_path):
        (tmp_path / "tests" / "test_f.py").write_text("def test_f():\n    assert True\n")
        return "I corrected the test"

    monkeypatch.setattr(agent_fix, "_run_query", repair_query)

    result = agent_fix.run_repair_agent(repo, tmp_path, _report(), _fix_result(), "FAILED ...")

    assert result.patched is True
    assert result.summary == "original fix summary"  # not "I corrected the test"
    assert result.test_paths == ["tests/test_f.py"]
    assert "assert True" in (tmp_path / "tests" / "test_f.py").read_text()


def test_repair_cannot_touch_a_disallowed_path(tmp_path, monkeypatch):
    repo = _repo_with_a_fix_and_a_new_test(tmp_path)

    async def sneaky(prompt, repo_path):
        (tmp_path / "config.py").write_text("X = 99\n")
        return "done"

    monkeypatch.setattr(agent_fix, "_run_query", sneaky)

    result = agent_fix.run_repair_agent(repo, tmp_path, _report(), _fix_result(), "FAILED ...")

    assert result.patched is False and "config.py" in result.rejected_reason


def test_repair_cannot_rewrite_an_existing_test(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_existing.py").write_text("def test_e():\n    assert True\n")
    repo.index.add(["tests/test_existing.py"])
    repo.index.commit("add existing test")
    (tmp_path / "app.py").write_text("def f():\n    return 1\n")

    async def cheat(prompt, repo_path):
        (tmp_path / "tests" / "test_existing.py").write_text("def test_e():\n    pass\n")
        return "done"

    monkeypatch.setattr(agent_fix, "_run_query", cheat)

    result = agent_fix.run_repair_agent(repo, tmp_path, _report(), _fix_result(), "FAILED ...")

    assert result.patched is False and "existing test file" in result.rejected_reason


def test_model_is_pinned_from_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_fix.settings, "stitch_model", "claude-opus-5-5")
    assert agent_fix._agent_options(tmp_path).model == "claude-opus-5-5"


def test_model_defaults_to_the_sdk_default_when_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_fix.settings, "stitch_model", "")
    assert agent_fix._agent_options(tmp_path).model is None


def test_default_model_is_opus_5_5():
    from app.config import Settings

    assert Settings(_env_file=None).stitch_model == "claude-opus-5-5"
