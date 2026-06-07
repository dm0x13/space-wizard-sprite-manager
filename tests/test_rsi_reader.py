"""Round-trip tests for the pure-logic RSI reader.

The fixture is built by importing the REAL writer (``sprite_manager.dmi_convert.rsi``)
so the reader is validated against genuine on-disk output, not a hand-rolled
approximation. The synthetic RSI has two states:

- an empty-named 1-direction static state  -> ``__empty__.png``
- a 4-direction, 2-frame state ``four2``    -> 8 cells in one horizontal row
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import rsi_reader  # noqa: E402

CELL = 8  # cell size (x == y) for the synthetic sheet


def _cell(color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


@pytest.fixture
def rsi_dir(tmp_path) -> Path:
    """Write a synthetic 2-state RSI via the real writer and return its dir."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[
            DmiState(name="", dirs=1, frames=1, delays=[]),
            DmiState(name="four2", dirs=4, frames=2, delays=[0.1, 0.2]),
        ],
    )
    # split: state name -> list of (dir, frame, image) in reading order.
    split = {
        "": [(0, 0, _cell((255, 0, 0, 255)))],
        "four2": [
            (d, f, _cell((d * 60, f * 120, 40, 255)))
            for d in range(4)
            for f in range(2)
        ],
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


def test_read_meta_size_and_state_count(rsi_dir):
    meta = rsi_reader.read_meta(rsi_dir)
    assert meta.size == (CELL, CELL)
    assert len(meta.states) == 2
    assert meta.version == 1
    assert meta.license == "CC-BY-SA-3.0"


def test_slice_state_four_dir_two_frame_shape(rsi_dir):
    meta = rsi_reader.read_meta(rsi_dir)
    four2 = next(s for s in meta.states if s.name == "four2")
    assert four2.directions == 4

    grid = rsi_reader.slice_state(rsi_dir, four2)
    assert len(grid) == 4  # directions
    assert all(len(row) == 2 for row in grid)  # frames per direction
    for row in grid:
        for cell in row:
            assert cell.size == (CELL, CELL)


def test_empty_state_resolves_to_placeholder_png(rsi_dir):
    meta = rsi_reader.read_meta(rsi_dir)
    empty = next(s for s in meta.states if s.name == "")

    assert empty.png_path.name == "__empty__.png"
    assert empty.png_path.exists()
    assert empty.directions == 1

    # Reads without error; 1-dir static -> shape (1, 1).
    grid = rsi_reader.slice_state(rsi_dir, empty)
    assert len(grid) == 1
    assert len(grid[0]) == 1
    assert grid[0][0].size == (CELL, CELL)

    # first_frame is the same direction-0/frame-0 cell.
    assert rsi_reader.first_frame(rsi_dir, empty).size == (CELL, CELL)


def test_slice_state_wrapped_grid_layout(tmp_path):
    """Real SS14 RSI pack cells into a WRAPPED grid, not a single row.

    Regression: slice_state hardcoded top=0 and read cells left-to-right in one
    row, so for a 4-dir/2-frame state laid out as a 2-wide x 4-tall grid, all
    directions but the first ran off the right edge -> empty animation frames.
    Here cols == frames (2), so each direction is its own row; cell index N is
    tinted (N, 0, 0) so we can assert the right cell lands in [dir][frame].
    """
    import json

    cell = 4
    dirs, frames = 4, 2
    cols = frames                      # 2 wide
    rows = dirs                        # 4 tall
    sheet = Image.new("RGBA", (cols * cell, rows * cell), (0, 0, 0, 0))
    for idx in range(dirs * frames):   # reading order: dir-major then frame
        c, r = idx % cols, idx // cols
        sheet.paste(Image.new("RGBA", (cell, cell), (idx, 0, 0, 255)),
                    (c * cell, r * cell))

    rsi = tmp_path / "grid.rsi"
    rsi.mkdir()
    sheet.save(rsi / "anim.png")
    (rsi / "meta.json").write_text(json.dumps({
        "version": 1, "license": "CC-BY-SA-3.0", "copyright": "t",
        "size": {"x": cell, "y": cell},
        "states": [{
            "name": "anim", "directions": dirs,
            "delays": [[0.1, 0.1]] * dirs,
        }],
    }), encoding="utf-8")

    meta = rsi_reader.read_meta(rsi)
    state = meta.states[0]
    grid = rsi_reader.slice_state(rsi, state)

    assert len(grid) == dirs
    assert all(len(row) == frames for row in grid)
    # Every cell must be non-empty (the old single-row reader returned blanks
    # for dirs 1..3) AND carry the index encoded in its red channel.
    expected = 0
    for d in range(dirs):
        for f in range(frames):
            img = grid[d][f]
            assert img.size == (cell, cell)
            assert img.getbbox() is not None, f"empty cell at dir{d} frame{f}"
            assert img.getpixel((0, 0))[0] == expected
            expected += 1

