import logging
import re
from pathlib import Path
from typing import Optional

import git
from pydantic import BaseModel

logger = logging.getLogger(__name__)

_FRAME_RE = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>.+)')


class Frame(BaseModel):
    file: str
    line: int
    func: str


class BlameCandidate(BaseModel):
    frame: Frame
    commit_sha: str
    author: str
    summary: str


def extract_frames(traceback_text: str) -> list[Frame]:
    """
    Traceback frames appear outer-to-inner; callers generally want the
    innermost (last) frames first since those are closest to the actual bug.
    """
    frames = [
        Frame(file=m.group("file"), line=int(m.group("line")), func=m.group("func"))
        for m in _FRAME_RE.finditer(traceback_text)
    ]
    return list(reversed(frames))


def _best_tracked_match(frame_file: str, tracked_files: list[str]) -> Optional[str]:
    """
    Traceback paths come from wherever the producer's process ran (e.g. a
    Docker WORKDIR that doesn't mirror the repo's own directory layout), so
    we can't just join them onto the repo root. Instead, match on the
    longest common path-component suffix against files actually tracked in
    the repo — works regardless of how the two layouts differ.
    """
    frame_parts = Path(frame_file).parts
    best, best_score = None, 0
    for tracked in tracked_files:
        tracked_parts = Path(tracked).parts
        score = 0
        for a, b in zip(reversed(frame_parts), reversed(tracked_parts)):
            if a != b:
                break
            score += 1
        if score > best_score:
            best, best_score = tracked, score
    return best if best_score >= 1 else None


def find_blame_candidates(repo: git.Repo, frames: list[Frame], limit: int = 3) -> list[BlameCandidate]:
    tracked_files = repo.git.ls_files().splitlines()
    candidates: list[BlameCandidate] = []

    for frame in frames:
        if len(candidates) >= limit:
            break

        matched = _best_tracked_match(frame.file, tracked_files)
        if matched is None:
            continue

        try:
            porcelain = repo.git.blame("-L", f"{frame.line},{frame.line}", "--porcelain", "--", matched)
            sha = porcelain.split()[0]
            commit = repo.commit(sha)
        except Exception as e:
            logger.warning(f"[stitch] blame failed for {matched}:{frame.line}: {e}")
            continue

        candidates.append(BlameCandidate(
            frame=frame,
            commit_sha=commit.hexsha,
            author=str(commit.author),
            summary=commit.summary,
        ))

    return candidates
