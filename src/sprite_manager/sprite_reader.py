"""Format dispatcher: route a sprite path to the right reader (RSI or DMI).

Both :mod:`sprite_manager.rsi_reader` and :mod:`sprite_manager.dmi_reader`
expose the SAME API (``read_meta`` / ``slice_state`` / ``first_frame``) and
return the SAME types (``RsiMeta`` / ``State``). This module picks the backend
by the path shape so thumbnails, the detail view and the index stay
format-agnostic:

- a file ending ``.dmi``            -> DMI reader (one packed PNG + zTXt table)
- anything else (an ``.rsi`` dir)   -> RSI reader (folder + meta.json)
"""
from __future__ import annotations

from pathlib import Path

from sprite_manager import dmi_reader, rsi_reader
from sprite_manager.rsi_reader import RsiMeta, State  # re-export

__all__ = ["read_meta", "slice_state", "first_frame", "is_dmi", "RsiMeta", "State"]


def is_dmi(path) -> bool:
    """True when ``path`` is a BYOND ``.dmi`` file (not an RSI directory)."""
    p = Path(path)
    return p.suffix.lower() == ".dmi" and not p.is_dir()


def read_meta(path) -> RsiMeta:
    return dmi_reader.read_meta(path) if is_dmi(path) else rsi_reader.read_meta(path)


def slice_state(path, state: State):
    return (dmi_reader if is_dmi(path) else rsi_reader).slice_state(path, state)


def first_frame(path, state: State):
    return (dmi_reader if is_dmi(path) else rsi_reader).first_frame(path, state)
