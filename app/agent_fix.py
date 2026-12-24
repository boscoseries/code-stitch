import asyncio
import logging
import re
from pathlib import Path
from typing import Optional

import git
from claude_agent_sdk import ClaudeAgentOptions, query
from pydantic import BaseModel

from app.blame import BlameCandidate
from app.config import settings
from app.projects import is_test_path, touches_disallowed_path
from app.schema import ErrorReport

logger = logging.getLogger(__name__)


class FixResult(BaseModel):
    patched: bool
    summary: str
    changed_paths: list[str] = []
    rejected_reason: Optional[str] = None
    test_paths: list[str] = []  # new regression tests the agent added
    no_test_reason: Optional[str] = None  # why no regression test was added, if none


def _hints_section(hints: str) -> str:
    return f"\nProject notes (how this project's tests work):\n{hints.strip()}\n" if hints.strip() else ""


def _build_prompt(report: ErrorReport, blame_candidates: list[BlameCandidate], hints: str = "") -> str:
    blame_section = "\n".join(
        f'- {c.frame.file}:{c.frame.line} (in {c.frame.func}) — last touched by {c.commit_sha[:10]} '
        f'"{c.summary}" ({c.author})'
        for c in blame_candidates
    ) or "No blame candidates found."

    return f"""A production error was reported. Fix the root cause.

Exception: {report.exception_type}: {report.exception_message}

Traceback:
{report.traceback_text}

Likely regression-introducing commit(s), from git blame on the failing frames:
{blame_section}

Rules:
- Fix only the application code responsible for this bug. Do not touch migrations, CI config, Dockerfiles, dependency files, or settings/config files.
- Keep the change as small and targeted as possible.
- Do not refactor unrelated code.
- Add a regression test for this bug: a NEW test (in a new test file, or a new function in a new file next to the existing tests, following the project's existing test conventions) that fails on the original code and passes with your fix. Do not modify existing tests, conftest.py or shared fixtures, and do not weaken any assertion. The test must run offline with no external services.
- If a meaningful regression test is genuinely impractical (it needs external services, real data, or infrastructure the tests don't have), do not invent a weak one. Instead end your final message with one line: `NO_REGRESSION_TEST: <one-sentence reason>`.
- You cannot run the tests yourself. The pipeline runs them after you finish and, if they fail, shows you the output so you can repair your work. Write the new test carefully so it works first time.
{_hints_section(hints)}"""


def _build_repair_prompt(report: ErrorReport, previous: "FixResult", test_output: str, hints: str = "") -> str:
    return f"""You fixed a production error in this working tree, but the project's test run failed. Repair your work.

Exception: {report.exception_type}: {report.exception_message}

What you did: {previous.summary}
Files you changed: {", ".join(previous.changed_paths) or "none"}
Regression tests you added: {", ".join(previous.test_paths) or "none"}

Test output (tail):
{test_output[-6000:]}

Rules:
- First decide whether the failures come from the NEW tests you added or from your fix. Most often it is the new tests (wrong URL or auth setup, missing mocks, wrong settings), so fix those first.
- Change the application code only if the output shows the fix itself is wrong.
- Never weaken an assertion to make a real bug pass. Do not modify existing tests, conftest.py or shared fixtures, and do not touch migrations, CI config, Dockerfiles, dependency files, or settings/config files.
- Keep the change as small as possible. You cannot run the tests; the pipeline re-runs them after you finish.
{_hints_section(hints)}"""


def _agent_options(repo_path: Path) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        cwd=str(repo_path),
        # Empty means the SDK's own default; set STITCH_MODEL to pin it.
        model=settings.stitch_model or None,
        # Least privilege: file tools plus read-only git. No blanket Bash — the agent can't
        # curl, read env vars, or run arbitrary commands. The pipeline runs the tests itself.
        allowed_tools=[
            "Read", "Write", "Edit", "Glob", "Grep",
            "Bash(git diff:*)", "Bash(git status:*)", "Bash(git log:*)", "Bash(git show:*)",
        ],
        disallowed_tools=[
            "WebFetch", "WebSearch",
            "Bash(curl:*)", "Bash(wget:*)", "Bash(ssh:*)", "Bash(env:*)", "Bash(printenv:*)",
            "Bash(git push:*)", "Bash(git remote:*)", "Bash(git config:*)",
            "Read(**/*.pem)", "Read(**/.env*)",
        ],
        permission_mode="acceptEdits",
        system_prompt="You are fixing a single production bug in an existing codebase. Be surgical.",
    )


async def _run_query(prompt: str, repo_path: Path) -> str:
    options = _agent_options(repo_path)

    final_text_parts = []
    async for message in query(prompt=prompt, options=options):
        for attr in ("result", "text"):
            value = getattr(message, attr, None)
            if isinstance(value, str) and value:
                final_text_parts.append(value)
        for block in getattr(message, "content", None) or []:
            block_text = getattr(block, "text", None)
            if block_text:
                final_text_parts.append(block_text)

    # The SDK emits the final text twice (assistant block + result message); drop exact repeats.
    unique_parts = list(dict.fromkeys(final_text_parts))
    return "\n".join(unique_parts[-3:])


def _strip_marker(summary: str) -> str:
    return re.sub(r"\n?NO_REGRESSION_TEST:.*", "", summary or "").strip()


def _uncommitted_changed_paths(repo: git.Repo) -> list[str]:
    diffed = [p for p in repo.git.diff("--name-only", "HEAD").splitlines() if p]
    return sorted(set(diffed) | set(repo.untracked_files))


def run_fix_agent(
    repo: git.Repo,
    repo_path: Path,
    report: ErrorReport,
    blame_candidates: list[BlameCandidate],
    hints: str = "",
) -> FixResult:
    prompt = _build_prompt(report, blame_candidates, hints)
    summary = asyncio.run(_run_query(prompt, repo_path))
    return _validate_changes(repo, summary)


def run_repair_agent(
    repo: git.Repo,
    repo_path: Path,
    report: ErrorReport,
    previous: FixResult,
    test_output: str,
    hints: str = "",
) -> FixResult:
    """
    Show the agent the failing test output and let it correct its own earlier work.

    The earlier changes are still uncommitted in the working tree, so the same guardrails apply to
    the whole diff (not just this round's edits): no disallowed paths, no edits to existing tests.
    """
    prompt = _build_repair_prompt(report, previous, test_output, hints)
    summary = asyncio.run(_run_query(prompt, repo_path))
    result = _validate_changes(repo, summary)
    if result.patched:
        # The PR describes the fix, not the test repairs the agent just made.
        result = result.model_copy(update={"summary": previous.summary})
    return result


def _validate_changes(repo: git.Repo, summary: str) -> FixResult:
    changed_paths = _uncommitted_changed_paths(repo)
    if not changed_paths:
        return FixResult(patched=False, summary=summary or "Agent made no changes.")

    offending = touches_disallowed_path(changed_paths)
    if offending:
        return FixResult(
            patched=False,
            summary=summary,
            changed_paths=changed_paths,
            rejected_reason=f"Fix touched disallowed path: {offending}",
        )

    # New tests are expected; rewriting an existing test is how a "fix" could cheat the gate.
    tracked_changes = {p for p in repo.git.diff("--name-only", "HEAD").splitlines() if p}
    edited_tests = sorted(p for p in tracked_changes if is_test_path(p))
    if edited_tests:
        return FixResult(
            patched=False,
            summary=summary,
            changed_paths=changed_paths,
            rejected_reason=f"Fix modified an existing test file: {edited_tests[0]}",
        )

    test_paths = [p for p in changed_paths if is_test_path(p)]
    no_test_reason = None
    if not test_paths:
        match = re.search(r"NO_REGRESSION_TEST:\s*(.+)", summary or "")
        no_test_reason = match.group(1).strip() if match else "The agent did not add a regression test."

    return FixResult(
        patched=True,
        summary=_strip_marker(summary) or "Fix applied.",
        changed_paths=changed_paths,
        test_paths=test_paths,
        no_test_reason=no_test_reason,
    )
