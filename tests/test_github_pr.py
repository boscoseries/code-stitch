import pytest

import app.github_pr as github_pr
from app.projects import ProjectConfig


def _project(env_name="TEST_INSTALL_ID"):
    return ProjectConfig(
        service_name="svc",
        repo_url="https://github.com/acme/widget.git",
        default_branch="develop",
        test_command=["pytest"],
        github_installation_id_env=env_name,
    )


def test_repo_full_name_strips_git_suffix():
    assert github_pr._repo_full_name("https://github.com/acme/widget.git") == "acme/widget"
    assert github_pr._repo_full_name("https://github.com/acme/widget") == "acme/widget"


def test_authenticated_push_url_embeds_token():
    url = github_pr.authenticated_push_url("https://github.com/acme/widget.git", "tok123")
    assert url == "https://x-access-token:tok123@github.com/acme/widget.git"


def test_get_installation_token_requires_installation_id(monkeypatch):
    monkeypatch.delenv("TEST_INSTALL_ID", raising=False)
    with pytest.raises(RuntimeError, match="TEST_INSTALL_ID"):
        github_pr.get_installation_token(_project())


def test_get_installation_token_uses_app_auth(monkeypatch):
    monkeypatch.setenv("TEST_INSTALL_ID", "42")
    # Don't depend on the developer's .env: CI has none, so the app id would be empty.
    monkeypatch.setattr(github_pr.settings, "github_app_id", "12345")
    monkeypatch.setattr(github_pr.settings.__class__, "github_app_private_key", lambda self: "PEM", raising=False)
    seen = {}

    class FakeIntegration:
        def __init__(self, auth):
            seen["auth"] = auth

        def get_access_token(self, installation_id):
            seen["installation_id"] = installation_id
            return type("T", (), {"token": "ghs_abc"})()

    monkeypatch.setattr(github_pr, "GithubIntegration", FakeIntegration)
    assert github_pr.get_installation_token(_project()) == "ghs_abc"
    assert seen["installation_id"] == 42


class _FakeRepo:
    def __init__(self, pulls=()):
        self.created = None
        self.pull_query = None
        self._pulls = pulls
        self.owner = type("O", (), {"login": "acme"})()

    def create_pull(self, **kwargs):
        self.created = kwargs
        return type("PR", (), {"html_url": "https://github.com/acme/widget/pull/7"})()

    def get_pulls(self, **kwargs):
        self.pull_query = kwargs
        return iter(self._pulls)


def _patch_github(monkeypatch, repo):
    class FakeGithub:
        def __init__(self, auth):
            pass

        def get_repo(self, name):
            assert name == "acme/widget"
            return repo

    monkeypatch.setattr(github_pr, "Github", FakeGithub)


def test_open_pull_request_defaults_to_project_default_branch(monkeypatch):
    repo = _FakeRepo()
    _patch_github(monkeypatch, repo)
    url = github_pr.open_pull_request(_project(), "fix/abc", "t", "b", "tok")
    assert url.endswith("/pull/7")
    assert repo.created == {"title": "t", "body": "b", "head": "fix/abc", "base": "develop"}


def test_open_pull_request_honours_explicit_base(monkeypatch):
    repo = _FakeRepo()
    _patch_github(monkeypatch, repo)
    github_pr.open_pull_request(_project(), "fix/abc", "t", "b", "tok", base_branch="stitch-test")
    assert repo.created["base"] == "stitch-test"


def _pr(state, merged=False, n=9):
    return type("PR", (), {"html_url": f"https://github.com/acme/widget/pull/{n}", "state": state, "merged": merged})()


def test_find_pull_request_reports_open_merged_and_closed(monkeypatch):
    for pr, expected in ((_pr("open"), "open"), (_pr("closed", merged=True), "merged"), (_pr("closed"), "closed")):
        repo = _FakeRepo(pulls=[pr])
        _patch_github(monkeypatch, repo)
        found = github_pr.find_pull_request(_project(), "fix/abc", "tok")
        assert found.state == expected and found.url.endswith("/pull/9")
        # any state, matched by head branch only (independent of the base branch)
        assert repo.pull_query == {"state": "all", "head": "acme:fix/abc"}


def test_find_pull_request_none_when_branch_never_had_a_pr(monkeypatch):
    _patch_github(monkeypatch, _FakeRepo())
    assert github_pr.find_pull_request(_project(), "fix/abc", "tok") is None


def test_open_pull_request_passes_the_draft_flag(monkeypatch):
    created = {}

    class FakeRepo:
        def create_pull(self, **kwargs):
            created.update(kwargs)
            return type("PR", (), {"html_url": "http://pr/1"})()

    class FakeGithub:
        def __init__(self, auth):
            pass

        def get_repo(self, name):
            return FakeRepo()

    monkeypatch.setattr(github_pr, "Github", FakeGithub)

    url = github_pr.open_pull_request(_project(), "fix/abc", "t", "b", "tok", base_branch="develop", draft=True)
    assert url == "http://pr/1" and created["draft"] is True and created["base"] == "develop"

    created.clear()
    github_pr.open_pull_request(_project(), "fix/abc", "t", "b", "tok")
    assert "draft" not in created


def test_missing_installation_id_is_a_configuration_error(monkeypatch):
    monkeypatch.delenv("TEST_INSTALL_ID", raising=False)
    with pytest.raises(github_pr.ConfigurationError):
        github_pr.get_installation_token(_project())
    assert issubclass(github_pr.ConfigurationError, RuntimeError)
