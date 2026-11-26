import asyncio
import logging
from pathlib import Path
from typing import Optional

import git
from claude_agent_sdk import ClaudeAgentOptions, query
from pydantic import BaseModel

from app.blame import BlameCandidate
from app.projects import touches_disallowed_path
from app.schema import ErrorReport

logger = logging.getLogger(__name__)


class FixResult(BaseModel):
    patched: bool
    summary: str
    changed_paths: list[str] = []
    rejected_reason: Optional[str] = None


def _build_prompt(report: ErrorReport, blame_candidates: list[BlameCandidate]) -> str:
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
- Do not add tests unless a test is the most direct way to demonstrate the fix; do not refactor unrelated code.
"""


async def _run_query(prompt: str, repo_path: Path) -> str:
    options = ClaudeAgentOptions(
        cwd=str(repo_path),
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


def _uncommitted_changed_paths(repo: git.Repo) -> list[str]:
    diffed = [p for p in repo.git.diff("--name-only", "HEAD").splitlines() if p]
    return sorted(set(diffed) | set(repo.untracked_files))


def run_fix_agent(
    repo: git.Repo,
    repo_path: Path,
    report: ErrorReport,
    blame_candidates: list[BlameCandidate],
) -> FixResult:
    prompt = _build_prompt(report, blame_candidates)
    summary = asyncio.run(_run_query(prompt, repo_path))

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

    return FixResult(patched=True, summary=summary or "Fix applied.", changed_paths=changed_paths)
