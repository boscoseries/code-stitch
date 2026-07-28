import subprocess
from pathlib import Path

from pydantic import BaseModel


class TestResult(BaseModel):
    passed: bool
    output: str


def run_tests(repo_path: Path, setup_commands: list[list[str]], test_command: list[str]) -> TestResult:
    output_parts = []

    for cmd in setup_commands:
        result = subprocess.run(cmd, cwd=repo_path, capture_output=True, text=True, timeout=600)
        output_parts.append(f"$ {' '.join(cmd)}\n{result.stdout}\n{result.stderr}")
        if result.returncode != 0:
            return TestResult(passed=False, output="\n".join(output_parts))

    result = subprocess.run(test_command, cwd=repo_path, capture_output=True, text=True, timeout=600)
    output_parts.append(f"$ {' '.join(test_command)}\n{result.stdout}\n{result.stderr}")

    return TestResult(passed=result.returncode == 0, output="\n".join(output_parts))
