from app.projects import get_project, touches_disallowed_path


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


def test_is_test_path():
    from app.projects import is_test_path

    for p in ("tests/test_a.py", "app/user/tests/test_http.py", "api/test_x.py", "x/foo_test.py", "app/tests.py"):
        assert is_test_path(p), p
    for p in ("api/services/embedder.py", "app/contest.py", "api/latest.py"):
        assert not is_test_path(p), p


def test_staffingandco_agent_hints_cover_the_view_testing_pitfall():
    hints = get_project("staffingandco-api").agent_hints
    assert "APIClient" in hints and "as_view" in hints and "django_db" in hints


def test_projects_without_hints_default_to_empty():
    assert get_project("axon-api").agent_hints == ""
