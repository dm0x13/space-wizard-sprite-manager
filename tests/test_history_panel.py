"""pytest-qt offscreen tests for the T12 History panel of ``DetailView``.

A real RSI dir is built (writer-import) INSIDE a fresh temp git repo, its state
PNG committed twice with different bytes, then the panel is exercised:

- ``_fetch_history`` (and the off-thread populate path) lists both commits,
  newest-first; selecting the older commit renders a historical pixmap that
  differs from the current one.
- Toggling Diff exposes a ``DiffResult`` whose changed count matches
  ``diff.diff_pair`` on the two byte versions (> 0).
- An untracked RSI (never committed) yields empty history + "No history yet",
  no exception.

``QT_QPA_PLATFORM=offscreen`` is forced BEFORE importing Qt, and a session-wide
``QApplication`` is ensured. No modal dialogs (offscreen hangs); inline only.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import subprocess
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import detail_view, diff, git_history  # noqa: E402

CELL = 8  # cell size (x == y) for the synthetic sheet

_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _cell(color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


def _git(repo: Path, *args: str) -> None:
    """Run a git command in ``repo`` (raises on failure -- test setup must work)."""
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def _init_repo(repo: Path) -> None:
    """git init + LOCAL user identity (no global config needed)."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "t12@example.com")
    _git(repo, "config", "user.name", "T12 Tester")


def _write_icon_rsi(rsi_dir: Path, color: tuple[int, int, int, int]) -> Path:
    """Write a single 1-dir/1-frame ``icon`` state RSI; return its PNG path."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[DmiState(name="icon", dirs=1, frames=1, delays=[])],
    )
    split = {"icon": [(0, 0, _cell(color))]}
    write_rsi(rsi_dir, sheet, split, copyright_text="test", license_text="CC-BY-SA-3.0")
    return rsi_dir / "icon.png"


@pytest.fixture
def committed_rsi(tmp_path) -> tuple[Path, Path, bytes, bytes]:
    """RSI inside a git repo, state PNG committed twice with different bytes.

    Returns ``(rsi_dir, png_path, first_bytes, second_bytes)``. ``first_bytes``
    is the older (red) version, ``second_bytes`` the current (blue) version on
    disk after the 2nd commit.
    """
    repo = tmp_path / "repo"
    _init_repo(repo)
    rsi_dir = repo / "icon.rsi"

    # Commit 1: red icon.
    png = _write_icon_rsi(rsi_dir, (255, 0, 0, 255))
    first_bytes = png.read_bytes()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add icon (red)")

    # Commit 2: blue icon (different bytes), same path.
    _write_icon_rsi(rsi_dir, (0, 0, 255, 255))
    second_bytes = png.read_bytes()
    assert second_bytes != first_bytes
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "recolor icon (blue)")

    return rsi_dir, png, first_bytes, second_bytes


@pytest.fixture
def untracked_rsi(tmp_path) -> Path:
    """RSI inside a git repo but NEVER committed (untracked)."""
    repo = tmp_path / "repo_untracked"
    _init_repo(repo)
    rsi_dir = repo / "ghost.rsi"
    _write_icon_rsi(rsi_dir, (12, 34, 56, 255))
    return rsi_dir


def _process_events(qapp) -> None:
    """Drain the queued worker ``ready`` signals onto the main thread."""
    from PySide6.QtCore import QThreadPool

    QThreadPool.globalInstance().waitForDone(5000)
    qapp.processEvents()
    qapp.processEvents()


def test_history_lists_two_commits_newest_first(committed_rsi, _qapp):
    """load_rsi + select state -> 2 commits newest-first; older renders differ."""
    rsi_dir, png, first_bytes, second_bytes = committed_rsi
    view = detail_view.DetailView()
    view.load_rsi(rsi_dir)
    assert view.current_state().name == "icon"

    # Synchronous helper lists both commits, newest-first.
    state = view.current_state()
    commits = view._fetch_history(state.png_path)
    assert len(commits) == 2
    assert commits[0].date >= commits[1].date  # newest-first
    assert commits[0].subject == "recolor icon (blue)"
    assert commits[1].subject == "add icon (red)"

    # The off-thread populate path fills the panel too.
    _process_events(_qapp)
    assert view.history_count() == 2
    assert view.has_history()

    # Select the OLDER commit -> historical pixmap differs from current.
    view.select_commit(1)
    _process_events(_qapp)
    assert view.selected_commit().subject == "add icon (red)"
    old_pm = view.historical_pixmap()
    cur_pm = view.displayed_pixmap()
    assert old_pm is not None and cur_pm is not None
    assert old_pm.toImage() != cur_pm.toImage()

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    view.resize(360, 480)
    saved = view.grab().save(str(_EVIDENCE / "task-12-history.png"))
    assert saved


def test_diff_toggle_changed_count_matches_diff_pair(committed_rsi, _qapp):
    """Toggle Diff on the older commit -> diff_changed_count == diff.diff_pair."""
    rsi_dir, png, first_bytes, second_bytes = committed_rsi
    view = detail_view.DetailView()
    view.load_rsi(rsi_dir)
    _process_events(_qapp)

    # Select older commit (red), current on disk is blue.
    view.select_commit(1)
    _process_events(_qapp)

    view._diff_btn.setChecked(True)  # toggle Diff on
    _process_events(_qapp)

    result = view.current_diff_result()
    assert result is not None
    # Whole 8x8 cell recoloured red->blue => every pixel changed.
    expected = diff.diff_pair(first_bytes, second_bytes)
    assert view.diff_changed_count() == expected.changed
    assert view.diff_changed_count() > 0
    assert view.historical_pixmap() is not None  # magenta highlight shown


def test_untracked_sprite_shows_no_history(untracked_rsi, _qapp):
    """Untracked RSI -> empty history, 'No history yet', no exception."""
    view = detail_view.DetailView()
    view.load_rsi(untracked_rsi)

    state = view.current_state()
    assert view._fetch_history(state.png_path) == []

    _process_events(_qapp)
    assert view.history_count() == 0
    assert not view.has_history()
    assert view.history_status_text() == detail_view.NO_HISTORY_TEXT
    assert view.historical_pixmap() is None

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-12-nohistory.txt").write_text(
        "T12 untracked-sprite history test\n"
        f"rsi={untracked_rsi}\n"
        f"history_count={view.history_count()}\n"
        f"has_history={view.has_history()}\n"
        f"status_text={view.history_status_text()!r}\n"
        "no exception raised; panel shows 'No history yet' inline (no modal)\n",
        encoding="utf-8",
    )
