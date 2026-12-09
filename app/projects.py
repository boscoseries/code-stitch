import os
from typing import Optional

from pydantic import BaseModel


class ProjectConfig(BaseModel):
    service_name: str
    repo_url: str
    default_branch: str = "main"
    # Errors may come from code running off these branches. Stitch accepts the report, but opens
    # the PR against the default branch instead (the fix is ported onto it).
    production_branches: list[str] = ["master", "main"]
    setup_commands: list[list[str]] = []
    test_command: list[str]
    github_installation_id_env: str
    # Project-specific notes for the fix agent (it can't run the tests itself): how this project's
    # tests are written and run, and the mistakes it tends to make.
    agent_hints: str = ""

    def github_installation_id(self) -> Optional[int]:
        raw = os.environ.get(self.github_installation_id_env, "")
        return int(raw) if raw else None


STAFFINGANDCO_AGENT_HINTS = """\
The suite runs with `-m "not django_db"`, so new tests must work with no database, Redis or network.
- Do not mark new tests `django_db`: they would be deselected and never run. Mock outbound calls (for example `mock.patch("user.views.requests.post")`) and anything that would query the database.
- Test a view through the HTTP stack with `rest_framework.test.APIClient`, posting to the URL the router gives it (see `core/urls.py` and the app's `urls.py`). The arguments of `@action(...)` such as `permission_classes` are applied only when the request is routed. Calling `SomeViewSet.as_view({"post": "action_name"})` directly skips them, so the class-level default (`IsAuthenticated`) applies and an anonymous request gets a 401 before your view code runs.
- The existing tests under `app/*/tests/` show the project's style: plain pytest functions and `unittest.mock`.
"""


PROJECT_REGISTRY: dict[str, ProjectConfig] = {
    "axon-api": ProjectConfig(
        service_name="axon-api",
        repo_url="https://github.com/boscoseries/axon-api.git",
        default_branch="develop",
        setup_commands=[["poetry", "install", "--no-interaction", "--no-ansi"]],
        test_command=["poetry", "run", "pytest"],
        github_installation_id_env="AXON_API_GITHUB_INSTALLATION_ID",
    ),
    # Django app: pip requirements; pytest runs from app/ (pytest.ini and conftest.py live there).
    # The repo's own test setup needs three workarounds, found by running it for real:
    #   -p no:pythonpath          pytest-pythonpath 0.7.3 crashes on pytest 9 ("unknown type pathlist")
    #   --ignore=exit/tests.py    fails to import (model app_label error) whatever the fix is
    #   -m "not django_db"        DB-backed tests need a live Postgres that isn't provisioned here
    # So tests that touch the database are skipped. A Postgres service for the worker would lift that.
    "staffingandco-api": ProjectConfig(
        service_name="staffingandco-api",
        repo_url="https://github.com/zonetechpark/staffingandco-api.git",
        default_branch="develop",
        setup_commands=[["pip", "install", "--no-input", "-r", "app/requirements/dev.txt"]],
        test_command=[
            "sh",
            "-c",
            'cd app && python -m pytest -p no:pythonpath --ignore=exit/tests.py -m "not django_db"',
        ],
        github_installation_id_env="STAFFINGANDCO_GITHUB_INSTALLATION_ID",
        agent_hints=STAFFINGANDCO_AGENT_HINTS,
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
    "conftest.py",  # shared test fixtures: a fix must not rewire how tests run
)


def is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    parts = path.split("/")[:-1]
    return (
        any(p in ("tests", "test") for p in parts)
        or name.startswith("test_")
        or name.endswith(("_test.py", "_tests.py"))
        or name in ("tests.py", "test.py")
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
