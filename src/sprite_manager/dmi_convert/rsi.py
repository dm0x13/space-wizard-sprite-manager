"""Write an SS14 .rsi folder (per-state PNG + meta.json) from split DMI cells."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from .dmi import DmiSheet

RSI_VERSION = 1


def write_rsi(
    out_dir: Path,
    sheet: DmiSheet,
    split: dict[str, list[tuple[int, int, Image.Image]]],
    *,
    copyright_text: str,
    license_text: str,
) -> None:
    """Write a .rsi folder. `split` is the output of spritesheet.split_sheet."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    states_meta: list[dict] = []
    used_names: set[str] = set()

    for state in sheet.states:
        cells = split.get(state.name, [])
        # Re-pack this state's cells into a single horizontal row in reading order.
        count = max(1, len(cells))
        state_img = Image.new("RGBA", (sheet.width * count, sheet.height), (0, 0, 0, 0))
        for idx, (_d, _f, img) in enumerate(cells):
            state_img.paste(img, (idx * sheet.width, 0))

        png_name = _safe_state_filename(state.name, used_names)
        used_names.add(png_name)
        state_img.save(out_dir / f"{png_name}.png")

        # Use the sanitized name in meta too, so meta `name` == on-disk PNG filename
        # (SS14 loads <name>.png). BYOND state names with `/` (e.g. "disarm/kill")
        # would otherwise point at a non-existent subfolder.
        entry: dict = {"name": png_name}
        if state.dirs in (4, 8):
            entry["directions"] = state.dirs
        if state.frames > 1 and state.delays:
            # SS14's atlas loader requires the delay count to equal the actual
            # frame count per direction. Some DMIs declare more delay entries than
            # frames present, which makes the loader throw. Clamp to real frames.
            dirs = max(1, state.dirs)
            frames_per_dir = max(1, len(cells) // dirs) if cells else state.frames
            aligned = list(state.delays)[:frames_per_dir]
            entry["delays"] = [list(aligned) for _ in range(state.dirs)]
        states_meta.append(entry)

    meta = {
        "version": RSI_VERSION,
        "license": license_text,
        "copyright": copyright_text,
        "size": {"x": sheet.width, "y": sheet.height},
        "states": states_meta,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def _safe_state_filename(name: str, used: set[str] | None = None) -> str:
    """RSI uses the state name as the PNG filename; empty name -> a stable placeholder.

    BYOND icon_state names may contain path separators (e.g. "disarm/kill") which
    would target non-existent subfolders. Flatten them to a single safe filename.

    Sanitizing (`/`->`_`, empty -> "__empty__") can map distinct BYOND state names
    onto the SAME filename (e.g. "disarm/kill" and "disarm_kill"). SS14 rejects the
    whole RSI on a duplicate stateId. When `used` is supplied, append a numeric
    suffix (`_2`, `_3`, ...) so every emitted state name is unique.
    """
    if name == "":
        base = "__empty__"
    else:
        base = name.replace("/", "_").replace("\\", "_")

    if used is None or base not in used:
        return base

    suffix = 2
    while f"{base}_{suffix}" in used:
        suffix += 1
    return f"{base}_{suffix}"
