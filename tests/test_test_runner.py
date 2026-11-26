from pathlib import Path

import app.test_runner as test_runner


class _Done:
    returncode = 0
    stdout = ""
    stderr = ""


def _patch(monkeypatch, tmp_path):
    monkeypatch.setattr(test_runner.settings, "venv_root", str(tmp_path / "venvs"))
    monkeypatch.setattr(test_runner.settings, "poetry_cache_dir", str(tmp_path / "poetry-cache"))
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if cmd[:3] == [test_runner.sys.executable, "-m", "venv"]:
            venv = Path(cmd[3])
            (venv / "bin").mkdir(parents=True)
            (venv / "bin" / "python").write_text("")
        return _Done()

    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)
    return calls


def test_commands_run_in_a_persistent_per_project_venv(monkeypatch, tmp_path):
    calls = _patch(monkeypatch, tmp_path)
    monkeypatch.setenv("VIRTUAL_ENV", "/worker/own/venv")

    result = test_runner.run_tests(
        tmp_path, [["poetry", "install"]], ["poetry", "run", "pytest"], venv_key="axon-api"
    )

    assert result.passed
    venv = tmp_path / "venvs" / "axon-api"
    cmd_calls = [(c, kw) for c, kw in calls if c[0] == "poetry"]
    assert len(cmd_calls) == 2
    for _, kw in cmd_calls:
        env = kw["env"]
        assert env["VIRTUAL_ENV"] == str(venv)  # never the worker's own environment
        assert env["PATH"].startswith(str(venv / "bin"))
        assert env["POETRY_CACHE_DIR"] == str(tmp_path / "poetry-cache")


def test_venv_is_created_once_and_reused(monkeypatch, tmp_path):
    calls = _patch(monkeypatch, tmp_path)

    test_runner.run_tests(tmp_path, [], ["pytest"], venv_key="axon-api")
    test_runner.run_tests(tmp_path, [], ["pytest"], venv_key="axon-api")

    created = [c for c, _ in calls if c[1:3] == ["-m", "venv"]]
    assert len(created) == 1


def test_failed_setup_skips_tests(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path)

    class Failed(_Done):
        returncode = 1

    real = test_runner.subprocess.run

    def run(cmd, **kw):
        return Failed() if cmd[0] == "poetry" else real(cmd, **kw)

    monkeypatch.setattr(test_runner.subprocess, "run", run)
    result = test_runner.run_tests(tmp_path, [["poetry", "install"]], ["pytest"], venv_key="x")
    assert not result.passed


def test_output_is_capped():
    big = "x" * (test_runner.MAX_OUTPUT_CHARS + 500)
    capped = test_runner._cap(big)
    assert capped.startswith("...[truncated]...")
    assert len(capped) < len(big)


def test_prewarm_runs_setup_only_and_reports_failure(monkeypatch, tmp_path):
    calls = _patch(monkeypatch, tmp_path)
    ok = test_runner.prewarm_venv(tmp_path, [["poetry", "install"]], venv_key="svc")
    assert ok.passed
    ran = [c[0] for c in calls if c[0][0] == "poetry"]
    assert ran == [["poetry", "install"]]

    class _Fail(_Done):
        returncode = 1

    monkeypatch.setattr(test_runner.subprocess, "run", lambda cmd, **k: _Fail())
    assert not test_runner.prewarm_venv(tmp_path, [["poetry", "install"]], venv_key="svc").passed
