import base64
import logging
from pathlib import Path
from typing import Optional

import git

from app.config import settings

logger = logging.getLogger(__name__)


def _auth_env(token: Optional[str]) -> dict:
    """
    Git credentials for private repos, passed through the process environment only.

    The token is deliberately NOT put in the clone URL: that would be written to the checkout's
    .git/config, where the fix agent (which can read files) could see it. Env-based config is
    never persisted into the repo.
    """
    if not token:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _fetch(repo: git.Repo, token: Optional[str]) -> None:
    with repo.git.custom_environment(**_auth_env(token)):
        repo.remotes.origin.fetch()


def clone_or_update(repo_url: str, path: Path, token: Optional[str] = None) -> git.Repo:
    """
    Full clone + fetch, not shallow — shallow clones aren't guaranteed to
    contain an arbitrary historical commit, and we need to check out
    whatever SHA was actually running when the error fired.

    Pass the GitHub App installation token to read private repos.
    """
    if (path / ".git").exists():
        repo = git.Repo(path)
        _fetch(repo, token)
        return repo

    path.parent.mkdir(parents=True, exist_ok=True)
    logger.info(f"[stitch] cloning {repo_url} -> {path}")
    return git.Repo.clone_from(repo_url, path, env=_auth_env(token))


def checkout_commit(repo: git.Repo, sha: str, token: Optional[str] = None) -> None:
    _fetch(repo, token)
    repo.git.checkout(sha)


def new_branch(repo: git.Repo, branch_name: str) -> None:
    repo.git.checkout("-B", branch_name)


def commit_all(repo: git.Repo, message: str) -> bool:
    """Returns False if there was nothing to commit."""
    repo.git.add(A=True)
    if not repo.is_dirty(untracked_files=True) and not repo.index.diff("HEAD"):
        return False
    # --author only sets the author; git also needs a committer identity, and the worker
    # container has no global git config.
    with repo.git.custom_environment(
        GIT_COMMITTER_NAME=settings.git_author_name,
        GIT_COMMITTER_EMAIL=settings.git_author_email,
    ):
        repo.git.commit(
            "-m", message,
            author=f"{settings.git_author_name} <{settings.git_author_email}>",
        )
    return True


def uncommitted_diff(repo: git.Repo) -> str:
    """
    Everything the agent changed relative to HEAD, new files included, as one text diff.

    Untracked files are rendered by hand rather than with `git add -N`: that would put them in
    `git diff HEAD`, and the guardrail that rejects edits to existing tests would then mistake the
    agent's new test files for modified ones.
    """
    parts = [repo.git.diff("HEAD")]
    for rel in sorted(repo.untracked_files):
        try:
            text = (Path(repo.working_dir) / rel).read_text()
        except (OSError, UnicodeDecodeError):
            continue  # unreadable or binary: not worth showing
        body = "\n".join(f"+{line}" for line in text.splitlines())
        parts.append(f"--- /dev/null\n+++ b/{rel}\n{body}")
    return "\n".join(p for p in parts if p)


def push(repo: git.Repo, branch_name: str, push_url: str) -> None:
    repo.git.push(push_url, f"HEAD:refs/heads/{branch_name}", force=True)


def port_commit(repo: git.Repo, commit_sha: str, base_branch: str, branch_name: str) -> bool:
    """
    Re-create `branch_name` from origin/<base_branch> with the fix commit cherry-picked onto it.

    Needed when the error was reported from code that isn't in the target branch (e.g. a hotfix
    only on master, PR going to develop). A branch forked from the reported commit would drag
    every commit the base lacks into the PR. Returns False, leaving the repo clean, if the fix
    doesn't apply onto the base branch.
    """
    repo.git.checkout("-B", branch_name, f"origin/{base_branch}")
    with repo.git.custom_environment(
        GIT_COMMITTER_NAME=settings.git_author_name,
        GIT_COMMITTER_EMAIL=settings.git_author_email,
    ):
        try:
            repo.git.cherry_pick(commit_sha)
        except git.GitCommandError:
            try:
                repo.git.cherry_pick("--abort")
            except git.GitCommandError:
                pass
            return False
    return True


def changed_paths_vs(repo: git.Repo, base_ref: str) -> list[str]:
    diff = repo.git.diff("--name-only", base_ref)
    return [p for p in diff.splitlines() if p]


def branches_containing(repo: git.Repo, sha: str) -> list[str]:
    """Remote branch names (without the `origin/` prefix) whose history contains `sha`."""
    out = repo.git.branch("-r", "--contains", sha)
    names = []
    for line in out.splitlines():
        line = line.strip()
        if not line or "->" in line:  # skip `origin/HEAD -> origin/main`
            continue
        names.append(line.removeprefix("origin/"))
    return names


def choose_base_branch(default_branch: str, containing: list[str], exclude: tuple = ()) -> str:
    """
    The PR should target the branch the reported commit actually lives on. Prefer the project's
    default branch when it contains the commit; otherwise fall back to the first branch that
    does; if none do, use the default.

    `exclude` lists production branches (e.g. master): the commit may be running from one, which
    we accept, but a fix is never proposed straight onto it. The default branch is never excluded.
    """
    skip = set(exclude) - {default_branch}
    # Stitch's own fix branches also contain the commit once pushed — never target those.
    candidates = [b for b in containing if not b.startswith("fix/") and b not in skip]
    if default_branch in candidates or not candidates:
        return default_branch
    return sorted(candidates)[0]
