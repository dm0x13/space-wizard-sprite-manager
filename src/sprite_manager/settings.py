"""Local JSON settings persistence for the Sprite Manager.

Pure logic, no Qt required. Settings live as a single JSON document at
``paths.data_dir()/settings.json`` (per-user, never in the asset tree). Every
function accepts an explicit ``path`` so tests can point at a temp file.

The stored document is a flat ``dict`` with these well-known keys:

- ``favorites``      -> ``list[str]`` of rsi_path (posix-relative to textures).
- ``recent``         -> ``list[str]`` of rsi_path, newest first, capped.
- ``last_folder``    -> ``str`` dir prefix last selected in the tree.
- ``sort_key``       -> ``str`` one of ``name`` / ``date`` / ``size``.
- ``sort_dir``       -> ``str`` ``asc`` / ``desc``.
- ``window_geometry``-> ``str`` base64 of ``QMainWindow.saveGeometry()`` bytes
  (the caller encodes/decodes; this module just round-trips the string).
- ``aseprite_path``  -> ``str`` explicit path to the Aseprite executable.

All reads tolerate a missing / corrupt file by returning defaults; nothing here
raises on bad input so the UI can never be blocked by settings I/O.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from sprite_manager import paths

logger = logging.getLogger(__name__)

#: Default cap for the recently-opened sprite list.
RECENT_CAP = 20

_DEFAULTS: dict = {
    "favorites": [],
    "recent": [],
    "last_folder": "",
    "sort_key": "name",
    "sort_dir": "asc",
    "window_geometry": "",
    "aseprite_path": "",
    "project_root": "",
    "theme": "system",
    "preview_bg": "Checker",
    "sprite_mode": "ss14",
}


def settings_path(path=None) -> Path:
    """Resolve the settings JSON path (default ``data_dir()/settings.json``)."""
    if path is not None:
        return Path(path)
    return paths.data_dir() / "settings.json"


def load_settings(path=None) -> dict:
    """Load the settings document, merged over defaults.

    A missing or unreadable / malformed file yields a fresh copy of the
    defaults (never raises). Unknown keys in the file are preserved.
    """
    p = settings_path(path)
    data = dict(_DEFAULTS)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return data
    try:
        loaded = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("Malformed settings at %s; using defaults.", p)
        return data
    if isinstance(loaded, dict):
        data.update(loaded)
    return data


def save_settings(data: dict, path=None) -> None:
    """Persist ``data`` as pretty JSON (atomic-ish via a temp + replace).

    Best-effort: I/O errors are logged, not raised, so a read-only data dir
    cannot crash the app on close.
    """
    p = settings_path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(p)
    except OSError as exc:  # noqa: BLE001 - settings I/O must never crash the UI
        logger.warning("Could not save settings to %s: %s", p, exc)


# --------------------------------------------------------------------------- #
# Favorites
# --------------------------------------------------------------------------- #
def get_favorites(data: dict) -> list[str]:
    """Return the favorites list (a copy)."""
    fav = data.get("favorites")
    return list(fav) if isinstance(fav, list) else []


def is_favorite(data: dict, rsi_path: str) -> bool:
    """True when ``rsi_path`` is currently favorited."""
    return rsi_path in get_favorites(data)


def toggle_favorite(data: dict, rsi_path: str) -> bool:
    """Toggle ``rsi_path`` in ``data['favorites']`` in place.

    Returns the new favorite state (``True`` == now favorited). Mutates ``data``
    but does NOT persist; the caller decides when to ``save_settings``.
    """
    favorites = get_favorites(data)
    if rsi_path in favorites:
        favorites.remove(rsi_path)
        now_fav = False
    else:
        favorites.append(rsi_path)
        now_fav = True
    data["favorites"] = favorites
    return now_fav


def set_favorite(data: dict, rsi_path: str, favorite: bool) -> None:
    """Force ``rsi_path``'s favorite state (idempotent)."""
    favorites = get_favorites(data)
    if favorite and rsi_path not in favorites:
        favorites.append(rsi_path)
    elif not favorite and rsi_path in favorites:
        favorites.remove(rsi_path)
    data["favorites"] = favorites


# --------------------------------------------------------------------------- #
# Recent (capped, newest-first)
# --------------------------------------------------------------------------- #
def get_recent(data: dict) -> list[str]:
    """Return the recent list (a copy), newest first."""
    rec = data.get("recent")
    return list(rec) if isinstance(rec, list) else []


def push_recent(data: dict, rsi_path: str, *, cap: int = RECENT_CAP) -> list[str]:
    """Record ``rsi_path`` as most-recently-opened (in place).

    Moves an existing entry to the front (de-duplicates) and trims the list to
    ``cap`` items, newest first. Returns the new list. Does not persist.
    """
    recent = get_recent(data)
    if rsi_path in recent:
        recent.remove(rsi_path)
    recent.insert(0, rsi_path)
    if cap >= 0:
        recent = recent[:cap]
    data["recent"] = recent
    return recent


# --------------------------------------------------------------------------- #
# Last folder / sort / geometry / aseprite (simple typed accessors)
# --------------------------------------------------------------------------- #
def get_last_folder(data: dict) -> str:
    val = data.get("last_folder", "")
    return val if isinstance(val, str) else ""


def set_last_folder(data: dict, prefix: str) -> None:
    data["last_folder"] = prefix or ""


def get_sort(data: dict) -> tuple[str, str]:
    """Return ``(sort_key, sort_dir)`` with safe fallbacks."""
    key = data.get("sort_key", "name")
    direction = data.get("sort_dir", "asc")
    if key not in ("name", "date", "size"):
        key = "name"
    if direction not in ("asc", "desc"):
        direction = "asc"
    return key, direction


def set_sort(data: dict, sort_key: str, sort_dir: str) -> None:
    data["sort_key"] = sort_key if sort_key in ("name", "date", "size") else "name"
    data["sort_dir"] = sort_dir if sort_dir in ("asc", "desc") else "asc"


def get_window_geometry(data: dict) -> str:
    val = data.get("window_geometry", "")
    return val if isinstance(val, str) else ""


def set_window_geometry(data: dict, geometry_b64: str) -> None:
    data["window_geometry"] = geometry_b64 or ""


def get_aseprite_path(data: dict) -> str:
    val = data.get("aseprite_path", "")
    return val if isinstance(val, str) else ""


def set_aseprite_path(data: dict, exe_path: str) -> None:
    data["aseprite_path"] = exe_path or ""


def get_project_root(data: dict) -> str:
    """Return the user-chosen project root (repo dir containing Resources/Textures), or ""."""
    val = data.get("project_root", "")
    return val if isinstance(val, str) else ""


def set_project_root(data: dict, root: str) -> None:
    data["project_root"] = root or ""


_THEMES = ("system", "light", "dark")


def get_theme(data: dict) -> str:
    """Return the UI theme: one of 'system' / 'light' / 'dark' (default system)."""
    val = data.get("theme", "system")
    return val if val in _THEMES else "system"


def set_theme(data: dict, theme: str) -> None:
    data["theme"] = theme if theme in _THEMES else "system"


def get_preview_bg(data: dict) -> str:
    """Return the preview background swatch label (default 'Checker')."""
    val = data.get("preview_bg", "Checker")
    return val if isinstance(val, str) and val else "Checker"


def set_preview_bg(data: dict, label: str) -> None:
    data["preview_bg"] = label or "Checker"


_SPRITE_MODES = ("ss14", "byond")


def get_sprite_mode(data: dict) -> str:
    """Return the sprite format mode: 'ss14' (.rsi) or 'byond' (.dmi)."""
    val = data.get("sprite_mode", "ss14")
    return val if val in _SPRITE_MODES else "ss14"


def set_sprite_mode(data: dict, mode: str) -> None:
    data["sprite_mode"] = mode if mode in _SPRITE_MODES else "ss14"
