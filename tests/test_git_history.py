"""Tests for the pure-logic git history service.

Runs entirely inside an isolated temporary git repo (tmp_path) -- never touches
any real repo. Setup pattern is reusable by the diff tests.
"""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

from PIL import Image

from sprite_manager.git_history import Commit, blob_at, find_repo_root, history


def _png_bytes(color: tuple[int, int, int, int]) -> bytes:
    """A real 2x2 RGBA PNG filled with ``color`` (binary content for blob tests)."""
    img = Image.new("RGBA", (2, 2), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    # local identity so commits succeed without global config
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")


def test_history_two_commits_newest_first(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    png = repo / "sprite.png"
    first_bytes = _png_bytes((255, 0, 0, 255))
    png.write_bytes(first_bytes)
    _git(repo, "add", "sprite.png")
    _git(repo, "commit", "-m", "add red sprite")

    second_bytes = _png_bytes((0, 0, 255, 255))
    png.write_bytes(second_bytes)
    _git(repo, "add", "sprite.png")
    _git(repo, "commit", "-m", "recolor sprite blue")

    hist = history(png)

    assert len(hist) == 2
    assert all(isinstance(c, Commit) for c in hist)
    # newest-first ordering (git log default)
    assert hist[0].subject == "recolor sprite blue"
    assert hist[1].subject == "add red sprite"
    assert hist[0].date >= hist[1].date  # ISO dates compare lexicographically
    assert hist[0].author == "Test User"
    assert all(len(c.sha) == 40 for c in hist)

    # blob_at on the OLDER commit returns the original (red) bytes, distinct
    # from the current (blue) working-tree bytes.
    old_blob = blob_at(hist[1].sha, png)
    assert old_blob == first_bytes
    assert old_blob != second_bytes
    assert png.read_bytes() == second_bytes


def test_history_untracked_file_returns_empty(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    # commit something unrelated so the repo has HEAD
    (repo / "readme.txt").write_text("hello", encoding="utf-8")
    _git(repo, "add", "readme.txt")
    _git(repo, "commit", "-m", "initial")

    untracked = repo / "untracked.png"
    untracked.write_bytes(_png_bytes((0, 255, 0, 255)))

    assert history(untracked) == []


def test_history_no_repo_returns_empty(tmp_path: Path) -> None:
    # tmp_path has no .git anywhere up the tree we control; create a file in a
    # bare dir and assert graceful empty result.
    lonely = tmp_path / "no_repo" / "orphan.png"
    lonely.parent.mkdir(parents=True, exist_ok=True)
    lonely.write_bytes(_png_bytes((1, 2, 3, 255)))

    # find_repo_root may still find a .git far up the real tree; only assert the
    # empty contract when there is genuinely no repo.
    if find_repo_root(lonely) is None:
        assert history(lonely) == []
    else:
        # If an enclosing repo exists, the orphan is at least untracked there.
        assert history(lonely) == []


def test_blob_at_bad_sha_returns_empty(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    png = repo / "sprite.png"
    png.write_bytes(_png_bytes((9, 9, 9, 255)))
    _git(repo, "add", "sprite.png")
    _git(repo, "commit", "-m", "add")

    assert blob_at("0" * 40, png) == b""


def test_non_ascii_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    sub = repo / "папка"
    sub.mkdir()
    png = sub / "спрайт.png"
    png.write_bytes(_png_bytes((10, 20, 30, 255)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add non-ascii path")

    hist = history(png)
    assert len(hist) == 1
    assert hist[0].subject == "add non-ascii path"
    assert blob_at(hist[0].sha, png) == png.read_bytes()
