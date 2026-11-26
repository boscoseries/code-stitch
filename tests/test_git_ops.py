import git

import app.git_ops as git_ops


def test_commit_all_works_without_any_git_identity(tmp_path, monkeypatch):
    # Simulate the worker container: no global/system git config, no identity env vars.
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(var, raising=False)

    repo = git.Repo.init(tmp_path / "r")
    (tmp_path / "r" / "a.txt").write_text("hi\n")

    assert git_ops.commit_all(repo, "msg") is True

    commit = repo.head.commit
    assert commit.author.name == git_ops.settings.git_author_name
    assert commit.committer.email == git_ops.settings.git_author_email


def test_commit_all_returns_false_when_nothing_to_commit(tmp_path):
    repo = git.Repo.init(tmp_path / "r")
    (tmp_path / "r" / "a.txt").write_text("hi\n")
    assert git_ops.commit_all(repo, "first") is True
    assert git_ops.commit_all(repo, "second") is False


def test_choose_base_branch_prefers_default_when_it_contains_the_commit():
    assert git_ops.choose_base_branch("develop", ["stitch-test", "develop"]) == "develop"


def test_choose_base_branch_uses_the_branch_that_has_the_commit():
    assert git_ops.choose_base_branch("develop", ["stitch-test"]) == "stitch-test"


def test_choose_base_branch_falls_back_to_default_when_unknown():
    assert git_ops.choose_base_branch("develop", []) == "develop"


def test_branches_containing_lists_remote_branches(tmp_path):
    upstream = git.Repo.init(tmp_path / "up", initial_branch="develop")
    (tmp_path / "up" / "a.txt").write_text("1\n")
    upstream.index.add(["a.txt"])
    base = upstream.index.commit("base", author=git.Actor("t", "t@t"), committer=git.Actor("t", "t@t"))
    upstream.git.checkout("-b", "stitch-test")
    (tmp_path / "up" / "a.txt").write_text("2\n")
    upstream.index.add(["a.txt"])
    tip = upstream.index.commit("tip", author=git.Actor("t", "t@t"), committer=git.Actor("t", "t@t"))

    clone = git.Repo.clone_from(str(tmp_path / "up"), tmp_path / "clone")
    assert sorted(git_ops.branches_containing(clone, base.hexsha)) == ["develop", "stitch-test"]
    assert git_ops.branches_containing(clone, tip.hexsha) == ["stitch-test"]


def test_choose_base_branch_ignores_stitch_fix_branches():
    # Pushed fix/* branches contain the reported commit too; they must never be a PR base.
    assert git_ops.choose_base_branch("develop", ["fix/4cef192bf515", "stitch-test"]) == "stitch-test"
    assert git_ops.choose_base_branch("develop", ["fix/abc"]) == "develop"
