"""Pure-logic git history service for the Sprite Manager.

Read-only. Shells out to ``git`` via subprocess. NO Qt imports, no working-tree
mutation, no checkout. Every public function is binary-safe where it matters
(PNG blobs are returned as raw bytes) and never raises on the common "not in a
repo / untracked / uncommitted" cases -- those degrade to empty results.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Commit", "history", "blob_at", "find_repo_root"]


def _no_window_kwargs() -> dict:
    """Kwargs that stop git from flashing a console window on Windows.

    CREATE_NO_WINDOW (0x08000000) suppresses the child console; on non-Windows
    platforms this is a no-op (empty kwargs).
    """
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}

# Field separator used in the git log format. \x1f (US, unit separator) cannot
# appear in author names, ISO dates or commit subjects, so it is a safe split
# delimiter across all locales.
_SEP = "\x1f"
_LOG_FORMAT = f"%H{_SEP}%an{_SEP}%aI{_SEP}%s"


@dataclass
class Commit:
    """A single commit touching the tracked file, newest-first in ``history``."""

    sha: str
    author: str
    date: str  # ISO 8601 (git %aI)
    subject: str


def find_repo_root(file_path: Path | str) -> Path | None:
    """Walk up from ``file_path`` to the directory containing ``.git``.

    Returns the repo root, or ``None`` if no ``.git`` is found before the
    filesystem root. ``file_path`` may be a file or directory; we start from its
    parent when it is a file so a path like ``repo/foo.png`` resolves to
    ``repo``.
    """
    p = Path(file_path).resolve()
    start = p if p.is_dir() else p.parent
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _relpath_posix(repo_root: Path, file_path: Path) -> str:
    """File path relative to repo root, forward-slash style (what git wants)."""
    return Path(file_path).resolve().relative_to(repo_root).as_posix()


def history(file_path: Path | str) -> list[Commit]:
    """Return the commit history (newest-first) for ``file_path``.

    Runs ``git log --follow`` so renames are tracked. Returns ``[]`` for an
    untracked/uncommitted file, when the file is not inside a git repo, or when
    ``git`` is unavailable -- never raises.
    """
    path = Path(file_path)
    repo_root = find_repo_root(path)
    if repo_root is None:
        return []

    try:
        relpath = _relpath_posix(repo_root, path)
    except ValueError:
        # file_path not under repo_root (shouldn't happen, but be safe)
        return []

    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "log",
                "--follow",
                f"--format={_LOG_FORMAT}",
                "--",
                relpath,
            ],
            capture_output=True,
            encoding="utf-8",
            check=True,
            **_no_window_kwargs(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return []

    out = proc.stdout
    if not out or not out.strip():
        return []

    commits: list[Commit] = []
    for line in out.splitlines():
        if not line:
            continue
        parts = line.split(_SEP)
        if len(parts) != 4:
            # malformed line (e.g. subject contained a stray newline already
            # consumed by splitlines); skip rather than crash.
            continue
        sha, author, date, subject = parts
        commits.append(Commit(sha=sha, author=author, date=date, subject=subject))
    return commits


def blob_at(sha: str, file_path: Path | str) -> bytes:
    """Return the RAW BYTES of ``file_path`` as it existed at ``sha``.

    Uses ``git show <sha>:<relpath>`` and captures stdout without decoding, so
    binary content (PNGs) round-trips byte-for-byte. Returns ``b""`` if the
    object cannot be resolved or git is unavailable -- never raises.
    """
    path = Path(file_path)
    repo_root = find_repo_root(path)
    if repo_root is None:
        return b""

    try:
        relpath = _relpath_posix(repo_root, path)
    except ValueError:
        return b""

    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{sha}:{relpath}"],
            capture_output=True,  # no encoding -> stdout stays bytes
            check=True,
            **_no_window_kwargs(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return b""

    return proc.stdout
