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


def test_auth_env_carries_token_without_touching_the_url():
    import base64

    env = git_ops._auth_env("ghs_secret")
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    header = env["GIT_CONFIG_VALUE_0"]
    assert base64.b64decode(header.removeprefix("AUTHORIZATION: basic ")).decode() == "x-access-token:ghs_secret"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert git_ops._auth_env(None) == {}


def test_token_is_never_written_to_the_checkouts_git_config(tmp_path):
    import git

    src = tmp_path / "src"
    repo = git.Repo.init(src)
    repo.config_writer().set_value("user", "name", "T").release()
    repo.config_writer().set_value("user", "email", "t@example.com").release()
    (src / "a.txt").write_text("x")
    repo.index.add(["a.txt"])
    repo.index.commit("init")

    dest = tmp_path / "dest"
    git_ops.clone_or_update(str(src), dest, token="ghs_secret")

    assert "ghs_secret" not in (dest / ".git" / "config").read_text()
    assert (dest / "a.txt").exists()


def test_production_branches_are_excluded_but_default_never_is():
    # Commit only on master: accept it, but target develop.
    assert git_ops.choose_base_branch("develop", ["master"], exclude=("master", "main")) == "develop"
    # Master plus a feature branch: the feature branch still wins over master.
    assert git_ops.choose_base_branch("develop", ["master", "stitch-test"], exclude=("master",)) == "stitch-test"
    # If develop is itself the project's default and listed as production, it is still used.
    assert git_ops.choose_base_branch("main", ["main"], exclude=("master", "main")) == "main"


def _origin_with_diverged_branches(tmp_path, conflict=False):
    """develop and master share a base; master also has a hotfix develop lacks."""
    src = git.Repo.init(tmp_path / "origin", initial_branch="master")
    for k, v in (("name", "T"), ("email", "t@example.com")):
        src.config_writer().set_value("user", k, v).release()
    f = tmp_path / "origin" / "app.py"
    f.write_text("a = 1\nb = 2\nc = 3\n")
    src.index.add(["app.py"])
    src.index.commit("base")
    src.git.branch("develop")

    (tmp_path / "origin" / "hotfix.txt").write_text("only on master\n")
    src.index.add(["hotfix.txt"])
    src.index.commit("hotfix only on master")
    master_sha = src.head.commit.hexsha

    src.git.checkout("develop")
    if conflict:
        f.write_text("a = 1\nb = CHANGED ON DEVELOP\nc = 3\n")
        src.index.add(["app.py"])
        src.index.commit("develop edits the same line")
    src.git.checkout("master")
    return src, master_sha


def _fix_on_master_code(tmp_path, master_sha):
    dest = tmp_path / "work"
    repo = git.Repo.clone_from(str(tmp_path / "origin"), dest)
    repo.git.checkout(master_sha)
    repo.git.checkout("-B", "fix/abc")
    (dest / "app.py").write_text("a = 1\nb = 20\nc = 3\n")
    git_ops.commit_all(repo, "fix")
    return repo, repo.head.commit.hexsha


def test_port_commit_leaves_only_the_fix_in_the_pr_diff(tmp_path):
    _, master_sha = _origin_with_diverged_branches(tmp_path)
    repo, fix_sha = _fix_on_master_code(tmp_path, master_sha)

    assert git_ops.port_commit(repo, fix_sha, "develop", "fix/abc") is True

    # Against develop the branch changes only app.py: master's hotfix is NOT dragged in.
    assert git_ops.changed_paths_vs(repo, "origin/develop") == ["app.py"]
    assert not (tmp_path / "work" / "hotfix.txt").exists()


def test_port_commit_reports_conflict_and_leaves_repo_clean(tmp_path):
    _, master_sha = _origin_with_diverged_branches(tmp_path, conflict=True)
    repo, fix_sha = _fix_on_master_code(tmp_path, master_sha)

    assert git_ops.port_commit(repo, fix_sha, "develop", "fix/abc") is False

    assert not repo.is_dirty(untracked_files=True)  # cherry-pick was aborted


def test_uncommitted_diff_shows_edits_and_new_files_without_staging_them(tmp_path):
    repo = git.Repo.init(tmp_path / "r")
    repo.config_writer().set_value("user", "name", "T").release()
    repo.config_writer().set_value("user", "email", "t@example.com").release()
    (tmp_path / "r" / "a.py").write_text("x = 1\n")
    repo.index.add(["a.py"])
    repo.index.commit("init")

    (tmp_path / "r" / "a.py").write_text("x = 2\n")
    (tmp_path / "r" / "test_new.py").write_text("def test_a():\n    pass\n")

    diff = git_ops.uncommitted_diff(repo)

    assert "-x = 1" in diff and "+x = 2" in diff
    assert "+++ b/test_new.py" in diff and "+def test_a():" in diff
    # New files must stay untracked: staging them would make them look like edited existing tests.
    assert repo.git.diff("--name-only", "HEAD").splitlines() == ["a.py"]
    assert repo.untracked_files == ["test_new.py"]


def test_uncommitted_diff_is_empty_for_a_clean_tree(tmp_path):
    repo = git.Repo.init(tmp_path / "r")
    repo.config_writer().set_value("user", "name", "T").release()
    repo.config_writer().set_value("user", "email", "t@example.com").release()
    (tmp_path / "r" / "a.py").write_text("x = 1\n")
    repo.index.add(["a.py"])
    repo.index.commit("init")

    assert git_ops.uncommitted_diff(repo) == ""
