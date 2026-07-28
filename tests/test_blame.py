from pathlib import Path

import git

from stitch.blame import Frame, find_blame_candidates


def _make_repo(tmp_path: Path):
    repo = git.Repo.init(tmp_path)
    repo.config_writer().set_value("user", "name", "Test").release()
    repo.config_writer().set_value("user", "email", "test@example.com").release()

    target = tmp_path / "buggy.py"
    target.write_text("def a():\n    pass\n")
    repo.index.add(["buggy.py"])
    repo.index.commit("initial commit")

    target.write_text("def a():\n    return 1 / 0\n")
    repo.index.add(["buggy.py"])
    bug_commit = repo.index.commit("introduce the bug")

    target.write_text("def a():\n    return 1 / 0\n\ndef b():\n    pass\n")
    repo.index.add(["buggy.py"])
    repo.index.commit("unrelated follow-up commit")

    return repo, bug_commit


def test_blame_identifies_bug_introducing_commit(tmp_path):
    repo, bug_commit = _make_repo(tmp_path)

    frames = [Frame(file=str(tmp_path / "buggy.py"), line=2, func="a")]
    candidates = find_blame_candidates(repo, frames)

    assert len(candidates) == 1
    assert candidates[0].commit_sha == bug_commit.hexsha
    assert candidates[0].summary == "introduce the bug"


def test_blame_matches_by_path_suffix_despite_different_root(tmp_path):
    """
    Traceback paths come from wherever the producer ran (e.g. a Docker
    WORKDIR that doesn't mirror the repo layout) — matching should work off
    the path suffix, not require an exact root.
    """
    repo, bug_commit = _make_repo(tmp_path)

    frames = [Frame(file="/app/buggy.py", line=2, func="a")]
    candidates = find_blame_candidates(repo, frames)

    assert len(candidates) == 1
    assert candidates[0].commit_sha == bug_commit.hexsha


def test_no_match_for_unrelated_file(tmp_path):
    repo, _ = _make_repo(tmp_path)

    frames = [Frame(file="/somewhere/completely_unrelated_name.py", line=1, func="x")]
    candidates = find_blame_candidates(repo, frames)

    assert candidates == []
