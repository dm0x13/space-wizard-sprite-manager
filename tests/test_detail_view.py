"""pytest-qt offscreen tests for :class:`sprite_manager.detail_view.DetailView`.

Fixtures are built by importing the REAL writer (``sprite_manager.dmi_convert.rsi``) so
the view is exercised against genuine on-disk RSI output:

- ``anim.rsi``: a 4-direction, 2-frame state ``walk`` (cell 8x8, delays present)
  plus an empty static state.
- ``static.rsi``: a single 1-direction, 1-frame state.

``QT_QPA_PLATFORM=offscreen`` is forced BEFORE importing Qt, and a session-wide
``QApplication`` is ensured, so constructing widgets/pixmaps is safe headless.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import detail_view  # noqa: E402

CELL = 8  # cell size (x == y) for the synthetic sheets


_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _cell(color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


@pytest.fixture
def anim_rsi(tmp_path) -> Path:
    """4-dir / 2-frame ``walk`` state (+ empty static) via the real writer."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[
            DmiState(name="", dirs=1, frames=1, delays=[]),
            DmiState(name="walk", dirs=4, frames=2, delays=[0.1, 0.2]),
        ],
    )
    split = {
        "": [(0, 0, _cell((255, 0, 0, 255)))],
        "walk": [
            (d, f, _cell((d * 50, f * 120, 60, 255)))
            for d in range(4)
            for f in range(2)
        ],
    }
    out = tmp_path / "anim.rsi"
    write_rsi(out, sheet, split, copyright_text="test", license_text="CC-BY-SA-3.0")
    return out


@pytest.fixture
def static_rsi(tmp_path) -> Path:
    """Single 1-direction, 1-frame state via the real writer."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[DmiState(name="icon", dirs=1, frames=1, delays=[])],
    )
    split = {"icon": [(0, 0, _cell((10, 200, 90, 255)))]}
    out = tmp_path / "static.rsi"
    write_rsi(out, sheet, split, copyright_text="test", license_text="CC-BY-SA-3.0")
    return out


def _select_walk(view: detail_view.DetailView) -> None:
    """Select the ``walk`` state (4-dir/2-frame) by its list row."""
    meta = view._meta
    assert meta is not None
    row = next(i for i, s in enumerate(meta.states) if s.name == "walk")
    view._states_list.setCurrentRow(row)


def test_animation_cycles_frames_on_advance(anim_rsi):
    """Direction 1, play, fire advance twice -> frame index 0->1->0 (loop)."""
    view = detail_view.DetailView()
    view.load_rsi(anim_rsi)
    _select_walk(view)

    # Pick direction index 1.
    view._dir_combo.setCurrentIndex(1)
    assert view.current_direction() == 1
    assert view.current_state().name == "walk"

    view.play()
    assert view.is_playing  # 2-frame direction -> timer running

    assert view.current_frame_index == 0
    view._advance_frame()
    assert view.current_frame_index == 1
    view._advance_frame()
    assert view.current_frame_index == 0  # wrapped (loop)

    view.pause()
    assert not view.is_playing

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-10-animate.txt").write_text(
        "DetailView animation test\n"
        f"rsi={anim_rsi}\n"
        f"state={view.current_state().name} direction={view.current_direction()}\n"
        "frame sequence after two _advance_frame() calls: 0 -> 1 -> 0 (loop OK)\n"
        f"timer interval(ms) for dir1 frame0 = {view._interval_ms()}\n"
        "is_playing after pause = False\n",
        encoding="utf-8",
    )


def test_set_zoom_nearest_scales_dimensions(anim_rsi):
    """set_zoom(4) on an 8x8 cell -> displayed pixmap is 32x32 (NEAREST)."""
    view = detail_view.DetailView()
    view.load_rsi(anim_rsi)
    _select_walk(view)

    view.set_zoom(4)
    pm = view.displayed_pixmap()
    assert pm is not None
    assert pm.width() == CELL * 4
    assert pm.height() == CELL * 4

    # 1x sanity: native cell size.
    view.set_zoom(1)
    pm1 = view.displayed_pixmap()
    assert pm1.width() == CELL and pm1.height() == CELL

    # Render at 4x again for the screenshot evidence.
    view.set_zoom(4)
    view.resize(320, 240)
    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    saved = view.grab().save(str(_EVIDENCE / "task-10-zoom.png"))
    assert saved


def test_static_state_does_not_run_timer(static_rsi):
    """A 1-frame static state: no timer, single frame shown, play() is a no-op."""
    view = detail_view.DetailView()
    view.load_rsi(static_rsi)
    # Only one state, auto-selected.
    assert view.current_state().name == "icon"
    assert not view.is_playing

    view.play()  # must stay a no-op for <2-frame states
    assert not view.is_playing

    pm = view.displayed_pixmap()
    assert pm is not None
    assert pm.width() == CELL and pm.height() == CELL  # single frame at 1x

