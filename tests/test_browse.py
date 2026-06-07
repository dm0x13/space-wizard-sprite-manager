"""Offscreen pytest-qt tests for the T8 browse UI.

``QT_QPA_PLATFORM=offscreen`` is set BEFORE any Qt import so the views can be
constructed headlessly. A tmp textures tree of ~50 synthetic ``.rsi`` folders is
built via the REAL writer (``sprite_manager.dmi_convert.rsi``) -- the same fixture trick
used by ``test_rsi_reader.py`` / ``test_index.py`` -- then indexed with the real
:class:`SpriteIndex`.

Covered:

- model row count == 50 after load.
- folder filter restricts the grid to a subtree's rows.
- lazy thumbs: dispatched via ThumbWorker/QThreadPool, NOT rendered inline in
  ``data()``, and bounded right after construction.
- evidence: grid screenshot + a filter proof text file.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PIL import Image

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from PySide6.QtCore import QModelIndex, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sprite_manager import browse  # noqa: E402
from sprite_manager.index import SpriteIndex  # noqa: E402

CELL = 8
_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    """A single QApplication for the whole module (offscreen)."""
    app = QApplication.instance() or QApplication([])
    yield app


def _cell(color) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


def _write_rsi(path: Path, name: str) -> None:
    """Write a 1-state synthetic ``.rsi`` at ``path`` via the real writer."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[DmiState(name="s0", dirs=1, frames=1, delays=[])],
    )
    split = {"s0": [(0, 0, _cell((len(name) * 7 % 256, 80, 160, 255)))]}
    write_rsi(path, sheet, split, copyright_text="t", license_text="CC-BY-SA-3.0")


@pytest.fixture
def indexed(tmp_path):
    """Build a 50-RSI textures tree across a few subfolders + index it.

    Layout (counts chosen so a subtree filter is unambiguous):
        mobs/         -> 20 .rsi   (mobs/a00.rsi ... a19.rsi)
        objects/tools -> 15 .rsi
        effects/      -> 15 .rsi
    Returns dict with root, index, and expected per-prefix counts.
    """
    root = tmp_path / "Textures"
    layout = {"mobs": 20, "objects/tools": 15, "effects": 15}
    counts: dict[str, int] = {}
    n = 0
    for rel, k in layout.items():
        d = root / rel
        d.mkdir(parents=True, exist_ok=True)
        for i in range(k):
            _write_rsi(d / f"sprite{n:03d}.rsi", f"sprite{n:03d}")
            n += 1
        counts[rel] = k

    idx = SpriteIndex(db_path=tmp_path / "index.db")
    total = idx.build_index(root)
    assert total == 50
    yield {"root": root, "index": idx, "counts": counts}
    idx.close()


def _process_events(app, n: int = 5) -> None:
    for _ in range(n):
        app.processEvents()


# -- Test A: 50 rows after load ------------------------------------------------
def test_model_loads_all_rows(indexed, _qapp):
    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])
    assert widget.model.rowCount() == 50


# -- Test B: folder filter restricts the grid to a subtree --------------------
def test_folder_filter_restricts_grid(indexed, _qapp):
    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])

    # objects/tools holds 15; filtering to it must show exactly those.
    widget.filter_by_dir("objects/tools")
    assert widget.model.rowCount() == indexed["counts"]["objects/tools"]

    # objects (parent) subtree == objects/tools subtree here (only child).
    widget.filter_by_dir("objects")
    assert widget.model.rowCount() == 15

    # mobs holds 20.
    widget.filter_by_dir("mobs")
    assert widget.model.rowCount() == indexed["counts"]["mobs"]

    # Empty prefix restores everything.
    widget.filter_by_dir("")
    assert widget.model.rowCount() == 50

    every = {(r.dir or "") for r in indexed["index"].query()}
    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-8-filter.txt").write_text(
        "T8 folder-filter proof\n"
        f"total rows: 50\n"
        f"distinct dirs: {sorted(every)}\n"
        f"filter 'objects/tools' -> 15 rows\n"
        f"filter 'objects'       -> 15 rows\n"
        f"filter 'mobs'          -> 20 rows\n"
        f"filter ''              -> 50 rows\n",
        encoding="utf-8",
    )


# -- Test C: lazy thumbnails are bounded + dispatched off-thread --------------
def test_thumbnails_are_lazy_and_bounded(indexed, _qapp, monkeypatch):
    # Spy: count ThumbWorker constructions and prove _render_thumb is NOT
    # called inline during data() (rendering happens on the pool, not in data).
    from sprite_manager import thumbnails

    dispatched = {"workers": 0}
    real_worker = thumbnails.ThumbWorker

    class CountingWorker(real_worker):
        def __init__(self, *a, **k):
            dispatched["workers"] += 1
            super().__init__(*a, **k)

    monkeypatch.setattr(browse.thumbnails, "ThumbWorker", CountingWorker)

    inline_render = {"n": 0}
    real_render = thumbnails._render_thumb

    def spy_render(*a, **k):
        inline_render["n"] += 1
        return real_render(*a, **k)

    monkeypatch.setattr(thumbnails, "_render_thumb", spy_render)

    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])

    # Ask the model for decorations on a bounded window of rows (simulating the
    # visible viewport) -- NOT all 50.
    model = widget.model
    visible = 8
    for r in range(visible):
        model.data(model.index(r, 0), int(Qt.DecorationRole))

    # data() must NOT have rendered synchronously: no _render_thumb inline.
    assert inline_render["n"] == 0, "data() rendered a thumbnail synchronously"

    # Exactly one worker dispatched per requested row, and far fewer than 50.
    assert dispatched["workers"] == visible
    assert dispatched["workers"] < 50
    assert model.requested_paths  # dispatch went through ThumbWorker/QThreadPool

    # Re-requesting the same rows does NOT re-dispatch (request guard).
    for r in range(visible):
        model.data(model.index(r, 0), int(Qt.DecorationRole))
    assert dispatched["workers"] == visible

    # Let pool workers finish so cache fills (no assertion on count -- just
    # proves the round-trip does not crash and dataChanged can fire).
    _process_events(_qapp, 10)
    browse.QThreadPool.globalInstance().waitForDone(5000)
    _process_events(_qapp, 10)


# -- Test D: screenshot evidence ----------------------------------------------
def test_grid_screenshot_evidence(indexed, _qapp):
    widget = browse.BrowseWidget()
    widget.set_index(indexed["index"], indexed["root"])
    widget.resize(900, 600)
    widget.show()
    _process_events(_qapp, 8)

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    out = _EVIDENCE / "task-8-grid.png"
    assert widget.grab().save(str(out))
    assert out.is_file() and out.stat().st_size > 0
