"""
Pre-build each registered project's virtualenv so the first real error report doesn't
spend minutes downloading dependencies.

Run it inside the worker container (it shares the `stitch-cache` volume):

    docker compose exec celery-worker python -m scripts.prewarm            # all projects
    docker compose exec celery-worker python -m scripts.prewarm axon-api   # one project

Re-run it after a project's dependencies change; installs only fetch what's new.
"""

import argparse
import logging
import shutil
import sys
import tempfile
from pathlib import Path

from app import git_ops, github_pr
from app.projects import PROJECT_REGISTRY
from app.test_runner import prewarm_venv

logger = logging.getLogger("stitch.prewarm")


def prewarm_project(service_name: str) -> bool:
    project = PROJECT_REGISTRY[service_name]
    token = github_pr.get_installation_token(project)
    clone_url = github_pr.authenticated_push_url(project.repo_url, token)

    tmp = Path(tempfile.mkdtemp(prefix=f"stitch-prewarm-{service_name}-"))
    try:
        repo = git_ops.clone_or_update(clone_url, tmp / "repo")
        repo.git.checkout(project.default_branch)
        result = prewarm_venv(tmp / "repo", project.setup_commands, venv_key=service_name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not result.passed:
        logger.error("[%s] prewarm failed:\n%s", service_name, result.output)
    return result.passed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("services", nargs="*", help="service names (default: all registered)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    names = args.services or list(PROJECT_REGISTRY)
    unknown = [n for n in names if n not in PROJECT_REGISTRY]
    if unknown:
        logger.error("unknown service(s): %s (registered: %s)", ", ".join(unknown), ", ".join(PROJECT_REGISTRY))
        return 2

    ok = True
    for name in names:
        logger.info("warming %s ...", name)
        passed = prewarm_project(name)
        logger.info("%s: %s", name, "ok" if passed else "FAILED")
        ok = ok and passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
