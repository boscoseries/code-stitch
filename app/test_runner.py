import fcntl
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from app.config import settings

MAX_OUTPUT_CHARS = 20_000
SETUP_TIMEOUT_SECONDS = 1800  # first install of a project's dependencies can be slow
TEST_TIMEOUT_SECONDS = 600


class TestResult(BaseModel):
    passed: bool
    output: str


# pytest's closing summary: `FAILED path/to/test_x.py::test_name - ...` or `ERROR path/to/test_x.py - ...`
# (a collection error). Requiring `.py` skips log lines such as `ERROR    django.request:...`.
_FAILED_LINE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+?\.py)(?=::|\s|$)", re.MULTILINE)


def failed_test_files(output: str) -> set[str]:
    """Test files named on pytest's FAILED/ERROR summary lines, as pytest printed them."""
    return set(_FAILED_LINE.findall(output))


def _cap(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT_CHARS else "...[truncated]...\n" + text[-MAX_OUTPUT_CHARS:]


@contextmanager
def _project_venv(venv_key: str):
    """
    A persistent virtualenv per project, kept outside Stitch's own Python environment.

    The worker image sets `poetry config virtualenvs.create false`, so a target repo's
    `poetry install` would otherwise write into the worker's own site-packages and clobber
    Stitch's dependencies. A throwaway venv per run avoids that but re-downloads every
    dependency each time, which times out on slow links. A persistent per-project venv gives
    both: isolation, and installs that only fetch what changed. A file lock keeps concurrent
    runs for the same project from corrupting it.
    """
    root = Path(settings.venv_root)
    venv_dir = root / venv_key
    root.mkdir(parents=True, exist_ok=True)

    with open(root / f"{venv_key}.lock", "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            if not (venv_dir / "bin" / "python").exists():
                subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True, capture_output=True)
            yield venv_dir
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _env(venv_dir: Path) -> dict:
    env = {**os.environ}
    env["VIRTUAL_ENV"] = str(venv_dir)
    env["PATH"] = f"{venv_dir / 'bin'}{os.pathsep}{env.get('PATH', '')}"
    env.pop("PYTHONHOME", None)
    # Wheels downloaded for a project survive across runs (and across container restarts
    # when this is on a volume).
    env["POETRY_CACHE_DIR"] = settings.poetry_cache_dir
    # Keep test artefacts out of the checkout. A project's `--cov` writes `.coverage` into the cwd,
    # which would otherwise look like an agent change and be committed into the PR.
    env["COVERAGE_FILE"] = str(venv_dir / ".coverage")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def prewarm_venv(repo_path: Path, setup_commands: list[list[str]], venv_key: str) -> TestResult:
    """Run only the setup commands, to populate a project's venv ahead of time."""
    with _project_venv(venv_key) as venv_dir:
        env = _env(venv_dir)
        output_parts = []
        for cmd in setup_commands:
            result = subprocess.run(
                cmd, cwd=repo_path, env=env, capture_output=True, text=True, timeout=SETUP_TIMEOUT_SECONDS
            )
            output_parts.append(f"$ {' '.join(cmd)}\n{result.stdout}\n{result.stderr}")
            if result.returncode != 0:
                return TestResult(passed=False, output=_cap("\n".join(output_parts)))
        return TestResult(passed=True, output=_cap("\n".join(output_parts)))


def run_tests(
    repo_path: Path,
    setup_commands: list[list[str]],
    test_command: list[str],
    venv_key: Optional[str] = None,
) -> TestResult:
    venv_key = venv_key or repo_path.name
    with _project_venv(venv_key) as venv_dir:
        env = _env(venv_dir)
        output_parts = []

        for cmd in setup_commands:
            result = subprocess.run(
                cmd, cwd=repo_path, env=env, capture_output=True, text=True, timeout=SETUP_TIMEOUT_SECONDS
            )
            output_parts.append(f"$ {' '.join(cmd)}\n{result.stdout}\n{result.stderr}")
            if result.returncode != 0:
                return TestResult(passed=False, output=_cap("\n".join(output_parts)))

        result = subprocess.run(
            test_command, cwd=repo_path, env=env, capture_output=True, text=True, timeout=TEST_TIMEOUT_SECONDS
        )
        output_parts.append(f"$ {' '.join(test_command)}\n{result.stdout}\n{result.stderr}")

        return TestResult(passed=result.returncode == 0, output=_cap("\n".join(output_parts)))
