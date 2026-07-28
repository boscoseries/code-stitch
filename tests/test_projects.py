from stitch.projects import get_project, touches_disallowed_path


def test_known_service_resolves():
    project = get_project("axon-api")
    assert project is not None
    assert project.repo_url == "https://github.com/boscoseries/axon-api.git"


def test_unknown_service_returns_none():
    assert get_project("some-other-service") is None


def test_clean_diff_allowed():
    assert touches_disallowed_path(["api/services/notifier.py", "api/main.py"]) is None


def test_disallowed_prefix_rejected():
    assert touches_disallowed_path([".github/workflows/deploy.yml"]) == ".github/workflows/deploy.yml"


def test_disallowed_filename_rejected():
    assert touches_disallowed_path(["api/config.py"]) == "api/config.py"


def test_disallowed_root_filename_rejected():
    assert touches_disallowed_path(["pyproject.toml"]) == "pyproject.toml"
