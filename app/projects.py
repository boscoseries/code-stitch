import os
from typing import Optional

from pydantic import BaseModel


class ProjectConfig(BaseModel):
    service_name: str
    repo_url: str
    default_branch: str = "main"
    setup_commands: list[list[str]] = []
    test_command: list[str]
    github_installation_id_env: str

    def github_installation_id(self) -> Optional[int]:
        raw = os.environ.get(self.github_installation_id_env, "")
        return int(raw) if raw else None


PROJECT_REGISTRY: dict[str, ProjectConfig] = {
    "axon-api": ProjectConfig(
        service_name="axon-api",
        repo_url="https://github.com/boscoseries/axon-api.git",
        default_branch="develop",
        setup_commands=[["poetry", "install", "--no-interaction", "--no-ansi"]],
        test_command=["poetry", "run", "pytest"],
        github_installation_id_env="AXON_API_GITHUB_INSTALLATION_ID",
    ),
}


DISALLOWED_PATH_PREFIXES = (
    ".github/",
    "migrations/",
    "alembic/",
)

DISALLOWED_PATH_NAMES = (
    "config.py",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.prod.yml",
    "pyproject.toml",
    "poetry.lock",
)


def get_project(service_name: str) -> Optional[ProjectConfig]:
    return PROJECT_REGISTRY.get(service_name)


def touches_disallowed_path(changed_paths: list[str]) -> Optional[str]:
    """Returns the first offending path, or None if the diff is clean."""
    for path in changed_paths:
        if path.startswith(DISALLOWED_PATH_PREFIXES):
            return path
        if path in DISALLOWED_PATH_NAMES or path.rsplit("/", 1)[-1] in DISALLOWED_PATH_NAMES:
            return path
    return None
