"""Offscreen pytest-qt tests for the T9 search + sort browse controls.

``QT_QPA_PLATFORM=offscreen`` is set BEFORE any Qt import so the views can be
constructed headlessly. A tmp textures tree of ~30 synthetic ``.rsi`` folders is
built via the REAL writer (``sprite_manager.dmi_convert.rsi``) -- the same fixture trick
used by ``test_browse.py`` / ``test_index.py`` -- then indexed with the real
:class:`SpriteIndex`.

Covered:

- search text "wall" reduces the grid to exactly the 5 wall sprites
  (server-side ``name LIKE %wall%`` via one ``index.query`` call).
- sort by Size descending puts the largest-area sprite first.
- compose: a folder-prefix filter AND a search term apply together.
- evidence: task-9-search.txt + task-9-sort.txt.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PIL import Image

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from sprite_manager import browse  # noqa: E402
from sprite_manager.index import SpriteIndex  # noqa: E402

_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    """A single QApplication for the whole module (offscreen)."""
    app = QApplication.instance() or QApplication([])
    yield app


def _write_rsi(path: Path, cell: int) -> None:
    """Write a 1-state synthetic ``.rsi`` at ``path`` with cell size ``cell``."""
    sheet = DmiSheet(
        width=cell,
        height=cell,
        states=[DmiState(name="s0", dirs=1, frames=1, delays=[])],
    )
    split = {"s0": [(0, 0, Image.new("RGBA", (cell, cell), (120, 80, 160, 255)))]}
    write_rsi(path, sheet, split, copyright_text="t", license_text="CC-BY-SA-3.0")


@pytest.fixture
def indexed(tmp_path):
    """Build a ~30-RSI tree (5 with 'wall' in the name) + index it.

    Layout:
        objects/walls -> 5 .rsi named wall00..wall04 (cells 8,16,24,32,40)
        mobs/         -> 25 .rsi named mob00..mob24   (cell 8)
    The wall sprites get increasing cell sizes so size-sort is unambiguous.
    Returns dict with root, index.
    """
    root = tmp_path / "Textures"

    walls = root / "objects" / "walls"
    walls.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        cell = 8 + i * 8  # 8,16,24,32,40 -> areas 64,256,576,1024,1600
        _write_rsi(walls / f"wall{i:02d}.rsi", cell)

    mobs = root / "mobs"
    mobs.mkdir(parents=True, exist_ok=True)
    for i in range(25):
        _write_rsi(mobs / f"mob{i:02d}.rsi", 8)

    idx = SpriteIndex(db_path=tmp_path / "index.db")
    total = idx.build_index(root)
    assert total == 30
    yield {"root": root, "index": idx}
    idx.close()


def _process_events(app, n: int = 5) -> None:
    for _ in range(n):
        app.processEvents()


# -- Test A: search "wall" reduces the grid to the 5 wall sprites -------------
def test_search_filters_grid(indexed, _qapp):
    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])
    assert widget.model.rowCount() == 30  # baseline: everything

    # Type a search term and fire the debounce slot directly (deterministic).
    widget._search.setText("wall")
    widget._on_search_debounced()

    assert widget.model.rowCount() == 5
    names = {widget.model.row_at(r).name for r in range(widget.model.rowCount())}
    assert all("wall" in n for n in names)

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-9-search.txt").write_text(
        "T9 search proof\n"
        "total rows (no filter): 30\n"
        "search 'wall' -> 5 rows\n"
        f"matched names: {sorted(names)}\n",
        encoding="utf-8",
    )


# -- Test B: sort by Size descending puts the largest area first --------------
def test_sort_size_desc_orders_grid(indexed, _qapp):
    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])

    # Select "Size" in the combo (index 2) and toggle descending.
    widget._sort.setCurrentIndex(2)            # "Size"
    widget._sort_dir_btn.setChecked(True)      # desc
    # Restrict to the walls subtree so distinct sizes dominate the ordering.
    widget.filter_by_dir("objects/walls")

    model = widget.model
    assert model.rowCount() == 5
    row0 = model.row_at(0)
    row1 = model.row_at(1)
    area0 = row0.size_x * row0.size_y
    area1 = row1.size_x * row1.size_y
    assert area0 >= area1

    areas = [
        model.row_at(r).size_x * model.row_at(r).size_y
        for r in range(model.rowCount())
    ]
    assert areas == sorted(areas, reverse=True)

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-9-sort.txt").write_text(
        "T9 sort proof (Size, desc)\n"
        f"sort_key={widget._sort_key} sort_dir={widget._sort_dir}\n"
        f"areas (row order): {areas}\n"
        f"row0 area={area0} >= row1 area={area1}\n",
        encoding="utf-8",
    )


# -- Test C: compose folder prefix AND search term ----------------------------
def test_compose_filter_and_search(indexed, _qapp):
    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])

    # Search "wall" (matches the 5 walls) AND restrict to objects/walls subtree.
    widget._search.setText("wall")
    widget._on_search_debounced()
    widget.filter_by_dir("objects/walls")

    # All 5 walls live under objects/walls, so both filters together == 5.
    assert widget.model.rowCount() == 5

    # A non-matching subtree + the same search yields nothing.
    widget.filter_by_dir("mobs")
    assert widget.model.rowCount() == 0


# -- Test D: count_changed signal fires with the visible row count ------------
def test_count_changed_signal(indexed, _qapp):
    widget = browse.BrowseWidget()

    seen: list[int] = []
    widget.count_changed.connect(seen.append)

    widget.set_index(indexed["index"], indexed["root"])
    assert seen and seen[-1] == 30

    widget._search.setText("wall")
    widget._on_search_debounced()
    assert seen[-1] == 5
    assert widget.row_count == 5
