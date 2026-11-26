import logging
from pathlib import Path

import git

from app.config import settings

logger = logging.getLogger(__name__)


def clone_or_update(repo_url: str, path: Path) -> git.Repo:
    """
    Full clone + fetch, not shallow — shallow clones aren't guaranteed to
    contain an arbitrary historical commit, and we need to check out
    whatever SHA was actually running when the error fired.
    """
    if (path / ".git").exists():
        repo = git.Repo(path)
        repo.remotes.origin.fetch()
        return repo

    path.parent.mkdir(parents=True, exist_ok=True)
    logger.info(f"[stitch] cloning {repo_url} -> {path}")
    return git.Repo.clone_from(repo_url, path)


def checkout_commit(repo: git.Repo, sha: str) -> None:
    repo.remotes.origin.fetch()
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


def push(repo: git.Repo, branch_name: str, push_url: str) -> None:
    repo.git.push(push_url, f"HEAD:refs/heads/{branch_name}", force=True)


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


def choose_base_branch(default_branch: str, containing: list[str]) -> str:
    """
    The PR should target the branch the reported commit actually lives on. Prefer the project's
    default branch when it contains the commit (the normal production case); otherwise fall
    back to the first branch that does; if none do, use the default.
    """
    # Stitch's own fix branches also contain the commit once pushed — never target those.
    candidates = [b for b in containing if not b.startswith("fix/")]
    if default_branch in candidates or not candidates:
        return default_branch
    return sorted(candidates)[0]
