from urllib.parse import urlparse

from github import Auth, Github, GithubIntegration

from app.config import settings
from app.projects import ProjectConfig


def _repo_full_name(repo_url: str) -> str:
    # https://github.com/owner/name.git -> owner/name
    path = urlparse(repo_url).path.strip("/")
    return path.removesuffix(".git")


def get_installation_token(project: ProjectConfig) -> str:
    installation_id = project.github_installation_id()
    if installation_id is None:
        raise RuntimeError(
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
    project: ProjectConfig, branch_name: str, title: str, body: str, token: str, base_branch: str | None = None
) -> str:
    gh = Github(auth=Auth.Token(token))
    repo = gh.get_repo(_repo_full_name(project.repo_url))
    pr = repo.create_pull(title=title, body=body, head=branch_name, base=base_branch or project.default_branch)
    return pr.html_url


def find_open_pull_request(
    project: ProjectConfig, branch_name: str, token: str, base_branch: str | None = None
) -> str | None:
    """Return the URL of an open PR from branch_name, if one exists."""
    gh = Github(auth=Auth.Token(token))
    repo = gh.get_repo(_repo_full_name(project.repo_url))
    owner = repo.owner.login
    for pr in repo.get_pulls(state="open", head=f"{owner}:{branch_name}", base=base_branch or project.default_branch):
        return pr.html_url
    return None
