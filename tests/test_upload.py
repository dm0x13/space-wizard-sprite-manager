"""Data-safety tests for the upload (safe-replace) service.

The base RSI is built with the REAL writer (``sprite_manager.dmi_convert.rsi``) so the
fixture is genuine on-disk output. It has two states:

- ``anim``   : 4-direction, 2-frame state WITH delays  -> 8 cells in one row.
- ``static`` : 1-direction, 1-frame state, no delays    -> 1 cell.

New upload PNGs are built directly with Pillow (an upload input is an arbitrary
external PNG, not writer output).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PIL import Image

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import rsi_reader, upload  # noqa: E402

CELL = 8  # cell size (x == y) for the synthetic sheet


def _cell(color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


def _row_png(path: Path, cols: int, *, height: int = CELL, color=(10, 200, 30, 255)):
    """Write a single-row PNG of ``cols`` cells (width = cols*CELL) to ``path``."""
    img = Image.new("RGBA", (CELL * cols, height), color)
    img.save(path)
    return path


@pytest.fixture
def rsi_dir(tmp_path) -> Path:
    """Write a synthetic 2-state RSI via the real writer and return its dir."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[
            DmiState(name="anim", dirs=4, frames=2, delays=[0.1, 0.2]),
            DmiState(name="static", dirs=1, frames=1, delays=[]),
        ],
    )
    split = {
        "anim": [
            (d, f, _cell((d * 50, f * 100, 60, 255)))
            for d in range(4)
            for f in range(2)
        ],
        "static": [(0, 0, _cell((255, 0, 0, 255)))],
    }
    out = tmp_path / "synthetic.rsi"
    write_rsi(
        out,
        sheet,
        split,
        copyright_text="test copyright",
        license_text="CC-BY-SA-3.0",
    )
    return out


def _state_entry(rsi_dir: Path, name: str) -> dict:
    data = json.loads((rsi_dir / "meta.json").read_text(encoding="utf-8"))
    return next(e for e in data["states"] if e["name"] == name)


# --- Test A: safe replace preserves sibling PNG + meta entry ----------------
def test_safe_replace_preserves_siblings(rsi_dir):
    anim_png = rsi_dir / "anim.png"
    static_png = rsi_dir / "static.png"

    anim_before = anim_png.read_bytes()
    anim_meta_before = _state_entry(rsi_dir, "anim")

    # Same-dim replacement of the sibling 'static' (1 col, height CELL).
    new_png = _row_png(rsi_dir.parent / "new_static.png", cols=1, color=(0, 0, 255, 255))
    upload.apply_upload(rsi_dir, "static", new_png)

    # static.png actually changed to the new content.
    assert static_png.read_bytes() == new_png.read_bytes()

    # anim sibling is byte-identical and its meta entry is unchanged.
    assert anim_png.read_bytes() == anim_before
    assert _state_entry(rsi_dir, "anim") == anim_meta_before

    # No stray temp files left behind.
    assert not (rsi_dir / "static.png.tmp").exists()
    assert not (rsi_dir / "meta.json.tmp").exists()


# --- Test B: reject bad dims, no mutation -----------------------------------
def test_reject_bad_dims_no_mutation(rsi_dir):
    anim_png = rsi_dir / "anim.png"
    anim_before = anim_png.read_bytes()
    meta_before = (rsi_dir / "meta.json").read_bytes()

    # height != size.y (two rows tall) -> invalid single-row layout.
    bad = _row_png(rsi_dir.parent / "bad.png", cols=8, height=CELL * 2)

    check = upload.validate_upload(rsi_dir, "anim", bad)
    assert check.ok is False
    assert "height" in check.reason

    # apply_upload must refuse and leave everything byte-identical.
    with pytest.raises(ValueError):
        upload.apply_upload(rsi_dir, "anim", bad)

    assert anim_png.read_bytes() == anim_before
    assert (rsi_dir / "meta.json").read_bytes() == meta_before


# --- Test C: frame-count change updates only that state's delays ------------
def test_frame_count_change_updates_only_target_delays(rsi_dir):
    static_meta_before = _state_entry(rsi_dir, "static")

    # anim is 4-dir, currently 8 cols (2 frames/dir). Grow to 12 cols (3/dir).
    bigger = _row_png(rsi_dir.parent / "bigger.png", cols=12)

    check = upload.validate_upload(rsi_dir, "anim", bigger)
    assert check.ok is True
    assert check.old_cols == 8
    assert check.new_cols == 12
    assert check.frame_count_changed is True

    upload.apply_upload(rsi_dir, "anim", bigger)

    # meta is still valid JSON with version/license/copyright/size preserved.
    data = json.loads((rsi_dir / "meta.json").read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["license"] == "CC-BY-SA-3.0"
    assert data["copyright"] == "test copyright"
    assert data["size"] == {"x": CELL, "y": CELL}

    # anim delays re-clamped to 3 frames/dir across 4 directions, last value
    # reused as the pad. Original was [[0.1, 0.2]] x 4.
    anim_entry = _state_entry(rsi_dir, "anim")
    assert anim_entry["delays"] == [[0.1, 0.2, 0.2] for _ in range(4)]
    assert anim_entry["directions"] == 4

    # static sibling entry is completely untouched (still no delays key).
    assert _state_entry(rsi_dir, "static") == static_meta_before
    assert "delays" not in _state_entry(rsi_dir, "static")

    # anim.png really grew to 12 cols.
    with Image.open(rsi_dir / "anim.png") as img:
        assert img.size == (CELL * 12, CELL)


# --- Test D: locked-file recovery (os.replace raises PermissionError) -------
def test_locked_file_recovery_keeps_original(rsi_dir, monkeypatch):
    anim_png = rsi_dir / "anim.png"
    anim_before = anim_png.read_bytes()
    meta_before = (rsi_dir / "meta.json").read_bytes()

    # Same-dim (8 col) replacement -> only the PNG replace step runs.
    new_png = _row_png(rsi_dir.parent / "new_anim.png", cols=8, color=(7, 7, 7, 255))

    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("file is locked (simulated Aseprite hold)")
        return real_replace(src, dst, *a, **kw)

    monkeypatch.setattr(upload.os, "replace", flaky_replace)

    with pytest.raises(PermissionError):
        upload.apply_upload(rsi_dir, "anim", new_png)

    # Original PNG + meta are byte-identical; no temp debris remains.
    assert anim_png.read_bytes() == anim_before
    assert (rsi_dir / "meta.json").read_bytes() == meta_before
    assert not (rsi_dir / "anim.png.tmp").exists()
    assert not (rsi_dir / "meta.json.tmp").exists()


# --- Test E: no meta.json -> plain PNG replace is allowed -------------------
def test_upload_without_meta_json_is_allowed(tmp_path):
    """A folder with a loose PNG and NO meta.json must still accept an upload.

    Regression: validate_upload used to hard-reject when meta.json was missing,
    which blocked replacing loose sprites. With no meta the check falls back to
    a plain like-for-like PNG replace.
    """
    folder = tmp_path / "loose"
    folder.mkdir()
    target = folder / "thing.png"
    Image.new("RGBA", (CELL, CELL), (10, 20, 30, 255)).save(target)
    assert not (folder / "meta.json").exists()

    incoming = _row_png(tmp_path / "incoming.png", cols=1, color=(99, 0, 0, 255))

    check = upload.validate_upload(folder, "thing", incoming)
    assert check.ok is True
    assert check.reason == ""

    upload.apply_upload(folder, "thing", incoming)

    # The PNG was replaced and no meta.json was fabricated.
    assert target.read_bytes() == Path(incoming).read_bytes()
    assert not (folder / "meta.json").exists()


