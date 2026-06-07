"""Pure-logic reader for SS14 ``.rsi`` sprite folders (meta.json + per-state PNGs).

This is the read-only counterpart to :mod:`sprite_manager.dmi_convert.rsi` (the writer).
It contains NO Qt imports and is safe to use headless.

RSI layout facts (confirmed against the writer and real assets):
- A ``.rsi`` folder holds one ``meta.json`` plus one PNG per state.
- meta.json schema::

      {version:int, license:str, copyright:str,
       size:{x:int, y:int}, states:[ {name, directions?, delays?}, ... ]}

- A state's ``directions`` key is ABSENT when the state has a single
  direction; it is present only for 4- or 8-direction states.
- ``delays`` is a list-per-direction: ``[[d0f0, d0f1, ...], [d1f0, ...], ...]``
  with ``len == directions`` and each inner list ``len == frames_per_dir``.
- Each state PNG is ONE horizontal row of ``size.x`` x ``size.y`` cells laid
  out in reading order (direction-major, then frame). ``cols = width // size.x``.
- An empty state name ``""`` maps to the file ``__empty__.png``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image


def _safe_state_filename(name: str) -> str:
    """Mirror the writer: empty state name -> a stable placeholder filename."""
    return name if name != "" else "__empty__"


@dataclass
class State:
    """A single RSI state and the location of its backing PNG.

    ``cell_offset`` / ``frames_per_dir`` are only used by the DMI reader, where
    every state shares one packed sheet; for RSI they stay 0 (each state has its
    own single-row PNG and frames are inferred from delays/width).
    """

    name: str
    directions: int = 1
    delays: list[list[float]] | None = None
    png_path: Path = field(default=Path())
    cell_offset: int = 0
    frames_per_dir: int = 0


@dataclass
class RsiMeta:
    """Parsed contents of an RSI ``meta.json``."""

    version: int
    license: str
    copyright: str
    size: tuple[int, int]  # (x, y)
    states: list[State]


def read_meta(rsi_dir) -> RsiMeta:
    """Parse ``<rsi_dir>/meta.json`` into an :class:`RsiMeta`.

    Tolerates inconsistent JSON whitespace (``json.loads`` only) and missing
    optional fields: ``directions`` defaults to 1 when absent, ``delays`` to
    ``None``. Each state's ``png_path`` is resolved via the same filename rule
    the writer uses.
    """
    rsi_dir = Path(rsi_dir)
    # utf-8-sig: tolerate a UTF-8 BOM (some meta.json carry one); plain utf-8
    # makes json.loads reject the BOM with "Unexpected UTF-8 BOM".
    raw = (rsi_dir / "meta.json").read_text(encoding="utf-8-sig")
    data = json.loads(raw)

    size_obj = data.get("size", {})
    size = (int(size_obj.get("x", 0)), int(size_obj.get("y", 0)))

    states: list[State] = []
    for entry in data.get("states", []):
        name = entry.get("name", "")
        # The writer (and converter output) stores an empty state name as the
        # filename-safe sentinel "__empty__"; normalize it back to "" so callers
        # see the true state name. The png_path still resolves to __empty__.png
        # via _safe_state_filename.
        if name == "__empty__":
            name = ""
        directions = int(entry.get("directions", 1))

        raw_delays = entry.get("delays")
        delays: list[list[float]] | None
        if raw_delays is None:
            delays = None
        else:
            delays = [[float(v) for v in per_dir] for per_dir in raw_delays]

        png_path = rsi_dir / f"{_safe_state_filename(name)}.png"
        states.append(
            State(name=name, directions=directions, delays=delays, png_path=png_path)
        )

    return RsiMeta(
        version=int(data.get("version", 1)),
        license=str(data.get("license", "")),
        copyright=str(data.get("copyright", "")),
        size=size,
        states=states,
    )


def _frames_per_dir(state: State, cols: int) -> int:
    """Frames per direction for one state given the PNG column count.

    Prefer the declared delay shape (``len(delays[0])``) when present; else
    fall back to ``cols // directions`` with a floor of 1.
    """
    if state.delays:
        return max(1, len(state.delays[0]))
    directions = max(1, state.directions)
    return max(1, cols // directions)


def slice_state(rsi_dir, state: State) -> list[list[Image.Image]]:
    """Crop a state PNG into ``directions x frames`` cropped images.

    Cells are ``size.x`` x ``size.y``, packed in reading order (direction-major,
    then frame) and WRAPPED across the sheet: column = ``index % cols``, row =
    ``index // cols`` where ``cols = sheet.width // size.x``. This handles both
    the single-row sheets emitted by the bundled writer AND the multi-row grid
    layout real SS14 RSI files use for 4/8-direction animations (e.g. a 5-frame
    4-direction state is a 5x4 grid, not a 20-wide strip). Returns a nested list
    whose outer index is the direction and inner index is the frame.
    """
    meta = read_meta(rsi_dir)
    cell_w, cell_h = meta.size
    if cell_w <= 0 or cell_h <= 0:
        raise ValueError(f"RSI {rsi_dir} has non-positive cell size {meta.size}")

    with Image.open(state.png_path) as img:
        sheet = img.convert("RGBA")

    cols = max(1, sheet.width // cell_w)
    directions = max(1, state.directions)
    frames = _frames_per_dir(state, cols)

    grid: list[list[Image.Image]] = []
    cell_index = 0
    for _d in range(directions):
        row: list[Image.Image] = []
        for _f in range(frames):
            col = cell_index % cols
            row_idx = cell_index // cols
            left = col * cell_w
            top = row_idx * cell_h
            box = (left, top, left + cell_w, top + cell_h)
            row.append(sheet.crop(box))
            cell_index += 1
        grid.append(row)

    return grid


def first_frame(rsi_dir, state: State) -> Image.Image:
    """Return direction 0, frame 0 of a state (used for thumbnails)."""
    return slice_state(rsi_dir, state)[0][0]
