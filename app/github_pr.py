from typing import NamedTuple, Optional
from urllib.parse import urlparse

from github import Auth, Github, GithubIntegration

from app.config import settings
from app.projects import ProjectConfig


def _repo_full_name(repo_url: str) -> str:
    # https://github.com/owner/name.git -> owner/name
    path = urlparse(repo_url).path.strip("/")
    return path.removesuffix(".git")


class ConfigurationError(RuntimeError):
    """Stitch is misconfigured for this project. Retrying cannot fix it."""


def get_installation_token(project: ProjectConfig) -> str:
    installation_id = project.github_installation_id()
    if installation_id is None:
        raise ConfigurationError(
            f"No GitHub App installation id configured for {project.service_name} "
            f"(expected env var {project.github_installation_id_env})"
        )

    auth = Auth.AppAuth(settings.github_app_id, settings.github_app_private_key())
    integration = GithubIntegration(auth=auth)
    return integration.get_access_token(installation_id).token


def authenticated_push_url(repo_url: str, token: str) -> str:
    parsed = urlparse(repo_url)
    return parsed._replace(netloc=f"x-access-token:{token}@{parsed.netloc}").geturl()


def open_pull_request(
    project: ProjectConfig,
    branch_name: str,
    title: str,
    body: str,
    token: str,
    base_branch: str | None = None,
    draft: bool = False,
) -> str:
    gh = Github(auth=Auth.Token(token))
    repo = gh.get_repo(_repo_full_name(project.repo_url))
    extra = {"draft": True} if draft else {}  # a normal PR is requested exactly as before
    pr = repo.create_pull(
        title=title, body=body, head=branch_name, base=base_branch or project.default_branch, **extra
    )
    return pr.html_url


class ExistingPullRequest(NamedTuple):
    url: str
    state: str  # "open", "merged" or "closed" (closed without merging)


def find_pull_request(project: ProjectConfig, branch_name: str, token: str) -> Optional[ExistingPullRequest]:
    """
    Return the PR Stitch already opened from branch_name, in ANY state, or None.

    Stitch never reopens a fix for a fingerprint it has already proposed: an open PR is awaiting
    review, a merged one is waiting to be deployed, and one closed without merging means a person
    rejected the fix. Matching is by head branch only (it embeds the fingerprint), so it doesn't
    depend on which base branch the commit resolves to.
    """
    gh = Github(auth=Auth.Token(token))
    repo = gh.get_repo(_repo_full_name(project.repo_url))
    owner = repo.owner.login
    for pr in repo.get_pulls(state="all", head=f"{owner}:{branch_name}"):
        state = "open" if pr.state == "open" else ("merged" if pr.merged else "closed")
        return ExistingPullRequest(url=pr.html_url, state=state)
    return None
