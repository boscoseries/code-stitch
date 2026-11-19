import subprocess
from pathlib import Path

from pydantic import BaseModel


MAX_OUTPUT_CHARS = 20_000


class TestResult(BaseModel):
    passed: bool
    output: str


def _cap(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT_CHARS else "...[truncated]...\n" + text[-MAX_OUTPUT_CHARS:]


def run_tests(repo_path: Path, setup_commands: list[list[str]], test_command: list[str]) -> TestResult:
    output_parts = []

    for cmd in setup_commands:
        result = subprocess.run(cmd, cwd=repo_path, capture_output=True, text=True, timeout=600)
        output_parts.append(f"$ {' '.join(cmd)}\n{result.stdout}\n{result.stderr}")
        if result.returncode != 0:
            return TestResult(passed=False, output=_cap("\n".join(output_parts)))

    result = subprocess.run(test_command, cwd=repo_path, capture_output=True, text=True, timeout=600)
    output_parts.append(f"$ {' '.join(test_command)}\n{result.stdout}\n{result.stderr}")

    return TestResult(passed=result.returncode == 0, output=_cap("\n".join(output_parts)))
