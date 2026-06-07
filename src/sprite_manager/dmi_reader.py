"""Pure-logic reader for BYOND ``.dmi`` sprite files.

Mirrors :mod:`sprite_manager.rsi_reader` (returns the same ``RsiMeta`` / ``State``
objects) so thumbnails, the detail view and the index consume DMI and RSI
uniformly. NO Qt imports.

DMI layout facts:
- A ``.dmi`` is a single PNG whose zTXt/tEXt chunk holds a ``# BEGIN DMI`` table
  (global width/height; per-state dirs/frames/delay).
- ALL states share ONE packed sheet in global reading order: state-major, then
  direction, then frame, laid out left-to-right / top-to-bottom.
- ``cols = sheet.width // cell_w``; a cell's global index maps to
  ``(index % cols, index // cols)``.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from sprite_manager.dmi_convert.dmi import parse_dmi_file
from sprite_manager.rsi_reader import RsiMeta, State


def read_meta(dmi_path) -> RsiMeta:
    """Parse a ``.dmi`` file into an :class:`RsiMeta` (states share one sheet).

    Each returned :class:`State` carries its ``cell_offset`` (global cell index
    where the state begins) and ``frames_per_dir`` so :func:`slice_state` can
    crop from the shared sheet. ``png_path`` is the ``.dmi`` file itself.
    """
    dmi_path = Path(dmi_path)
    sheet = parse_dmi_file(dmi_path)
    size = (int(sheet.width), int(sheet.height))

    states: list[State] = []
    offset = 0
    for ds in sheet.states:
        dirs = max(1, int(ds.dirs))
        frames = max(1, int(ds.frames))
        # DMI delay is a flat per-frame list; replicate per direction so the
        # detail view (which indexes delays[direction]) animates every facing.
        if frames > 1 and ds.delays:
            per = [float(v) for v in ds.delays[:frames]]
            if len(per) < frames:
                per += [per[-1] if per else 0.1] * (frames - len(per))
            delays: list[list[float]] | None = [list(per) for _ in range(dirs)]
        else:
            delays = None
        states.append(State(
            name=ds.name,
            directions=dirs,
            delays=delays,
            png_path=dmi_path,
            cell_offset=offset,
            frames_per_dir=frames,
        ))
        offset += dirs * frames

    return RsiMeta(version=1, license="", copyright="", size=size, states=states)


def slice_state(dmi_path, state: State) -> list[list[Image.Image]]:
    """Crop a DMI state into ``directions x frames`` cropped images.

    Cells are cropped from the SHARED sheet using ``state.cell_offset`` as the
    starting global cell index, wrapping by ``cols = sheet.width // cell_w``.
    """
    meta = read_meta(dmi_path)
    cell_w, cell_h = meta.size
    if cell_w <= 0 or cell_h <= 0:
        raise ValueError(f"DMI {dmi_path} has non-positive cell size {meta.size}")

    with Image.open(state.png_path) as img:
        sheet = img.convert("RGBA")

    cols = max(1, sheet.width // cell_w)
    directions = max(1, state.directions)
    frames = max(1, state.frames_per_dir)

    grid: list[list[Image.Image]] = []
    for d in range(directions):
        row: list[Image.Image] = []
        for f in range(frames):
            idx = state.cell_offset + d * frames + f
            col = idx % cols
            r = idx // cols
            left = col * cell_w
            top = r * cell_h
            row.append(sheet.crop((left, top, left + cell_w, top + cell_h)))
        grid.append(row)

    return grid


def first_frame(dmi_path, state: State) -> Image.Image:
    """Return direction 0, frame 0 of a DMI state (used for thumbnails)."""
    return slice_state(dmi_path, state)[0][0]
