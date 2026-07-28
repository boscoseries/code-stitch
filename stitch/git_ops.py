import logging
from pathlib import Path

import git

from stitch.config import settings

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
