"""SQLite-backed sprite index over the RSI texture tree.

Pure logic, NO Qt imports. The index stores one row per ``.rsi`` folder and is
built/refreshed off the UI thread (hence ``check_same_thread=False`` plus an
internal :class:`threading.Lock` guarding every DB access).

Schema (table ``sprites``)::

    rsi_path    TEXT PRIMARY KEY  -- .rsi dir, posix-relative to textures_root
    name        TEXT              -- rsi dir stem (no .rsi suffix)
    dir         TEXT              -- parent dir, posix-relative to textures_root
    size_x      INT               -- cell width  from meta.json size.x
    size_y      INT               -- cell height from meta.json size.y
    state_count INT               -- len(meta.states)
    mtime       REAL              -- .rsi dir mtime at index time
    png_count   INT               -- number of *.png files in the .rsi dir

The DB lives under ``paths.data_dir() / "index.db"`` by default; an explicit
``db_path`` may be passed (tests use a tmp path). The DB is NEVER written into
the asset tree.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from sprite_manager import paths, sprite_reader as rsi_reader

logger = logging.getLogger(__name__)

# Whitelist of user-facing sort keys -> safe SQL column expressions. User input
# is matched against these keys; the resulting expression is never built from
# raw user text, so ORDER BY cannot be injected.
_SORT_COLUMNS: dict[str, str] = {
    "name": "name",
    "date": "mtime",
    "size": "(size_x * size_y)",
}

_COLUMNS = (
    "rsi_path",
    "name",
    "dir",
    "size_x",
    "size_y",
    "state_count",
    "mtime",
    "png_count",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sprites (
    rsi_path    TEXT PRIMARY KEY,
    name        TEXT,
    dir         TEXT,
    size_x      INTEGER,
    size_y      INTEGER,
    state_count INTEGER,
    mtime       REAL,
    png_count   INTEGER,
    states      TEXT
)
"""


@dataclass
class Row:
    """One indexed ``.rsi`` folder."""

    rsi_path: str
    name: str
    dir: str
    size_x: int
    size_y: int
    state_count: int
    mtime: float
    png_count: int


def _iter_rsi_dirs(textures_root: Path, mode: str = "ss14"):
    """Yield every sprite under ``textures_root`` for the given ``mode``.

    - ``ss14`` (default): each ``.rsi`` directory (name ends ``.rsi`` + meta.json).
    - ``byond``: each ``.dmi`` file (BYOND packed sprite).
    """
    textures_root = Path(textures_root)
    if mode == "byond":
        for dmi in textures_root.rglob("*.dmi"):
            if dmi.is_file():
                yield dmi
        return
    for meta in textures_root.rglob("meta.json"):
        rsi_dir = meta.parent
        if rsi_dir.is_dir() and rsi_dir.name.endswith(".rsi"):
            yield rsi_dir


def _scan_one(textures_root: Path, sprite_path: Path) -> tuple:
    """Read one sprite (``.rsi`` dir OR ``.dmi`` file) into a value tuple.

    Works for both formats: ``png_count`` is the PNG count for an RSI dir, or 1
    for a DMI file; ``name`` is the dir/file stem; ``rel``/``dir`` are posix
    paths relative to the scan root.
    """
    meta = rsi_reader.read_meta(sprite_path)
    rel = sprite_path.relative_to(textures_root).as_posix()
    parent_rel = sprite_path.parent.relative_to(textures_root).as_posix()
    if sprite_path.is_dir():
        png_count = sum(1 for _ in sprite_path.glob("*.png"))
    else:
        png_count = 1
    mtime = sprite_path.stat().st_mtime
    # Newline-joined state names, used only for the search filter (not surfaced
    # on Row). Lets a query for a state name like "teeth" match a sprite.rsi.
    states_blob = "\n".join(s.name for s in meta.states if s.name)
    return (
        rel,
        sprite_path.stem,
        parent_rel,
        int(meta.size[0]),
        int(meta.size[1]),
        len(meta.states),
        float(mtime),
        int(png_count),
        states_blob,
    )


_INSERT_COLUMNS = (*_COLUMNS, "states")

_UPSERT = (
    "INSERT INTO sprites (rsi_path, name, dir, size_x, size_y, "
    "state_count, mtime, png_count, states) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(rsi_path) DO UPDATE SET "
    "name=excluded.name, dir=excluded.dir, size_x=excluded.size_x, "
    "size_y=excluded.size_y, state_count=excluded.state_count, "
    "mtime=excluded.mtime, png_count=excluded.png_count, states=excluded.states"
)


class SpriteIndex:
    """Guarded SQLite index over a textures tree.

    A single connection (``check_same_thread=False``) is shared and every access
    is serialized by an internal lock so the index can be built on a worker
    thread while the UI queries it.
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else paths.data_dir() / "index.db"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        with self._lock:
            self._conn.execute(_SCHEMA)
            # Migration: older DBs lack the `states` column. Add it on the fly so
            # state-name search works without a forced full rebuild.
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(sprites)")}
            if "states" not in cols:
                self._conn.execute("ALTER TABLE sprites ADD COLUMN states TEXT")
            self._conn.commit()

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "SpriteIndex":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- build / refresh ---------------------------------------------------
    def build_index(self, textures_root, progress_cb=None, mode: str = "ss14") -> int:
        """Full scan: upsert a row for every sprite under the root.

        ``mode`` selects the sprite format: ``ss14`` (``.rsi`` dirs) or ``byond``
        (``.dmi`` files). Calls ``progress_cb(done, total)`` after each item if
        provided. Returns the number of sprites indexed.
        """
        textures_root = Path(textures_root)
        rsi_dirs = list(_iter_rsi_dirs(textures_root, mode))
        total = len(rsi_dirs)
        indexed = 0
        with self._lock:
            # Full scan == clean rebuild: wipe existing rows first so a changed
            # source (e.g. switching SS14<->BYOND mode, which scans a different
            # file type) cannot leave stale sprites from the previous scan.
            self._conn.execute("DELETE FROM sprites")
            for done, rsi_dir in enumerate(rsi_dirs, start=1):
                try:
                    row = _scan_one(textures_root, rsi_dir)
                except Exception as exc:  # noqa: BLE001 - one bad .rsi must not abort the whole scan
                    logger.warning("Skipping unreadable RSI %s: %s", rsi_dir, exc)
                else:
                    self._conn.execute(_UPSERT, row)
                    indexed += 1
                if progress_cb is not None:
                    progress_cb(done, total)
            self._conn.commit()
        return indexed

    def refresh(self, textures_root, mode: str = "ss14") -> tuple[int, int]:
        """Incremental update: re-read only changed items, drop vanished ones.

        ``mode`` selects the sprite format (``ss14`` / ``byond``). An item is
        re-read only when new or its mtime changed. Rows whose source no longer
        exists are deleted. Returns ``(updated, deleted)`` counts.
        """
        textures_root = Path(textures_root)
        current = {
            rsi_dir.relative_to(textures_root).as_posix(): rsi_dir
            for rsi_dir in _iter_rsi_dirs(textures_root, mode)
        }

        with self._lock:
            stored = {
                rel: mtime
                for rel, mtime in self._conn.execute(
                    "SELECT rsi_path, mtime FROM sprites"
                ).fetchall()
            }

            updated = 0
            for rel, rsi_dir in current.items():
                cur_mtime = rsi_dir.stat().st_mtime
                if rel not in stored or stored[rel] != cur_mtime:
                    self._conn.execute(_UPSERT, _scan_one(textures_root, rsi_dir))
                    updated += 1

            gone = [rel for rel in stored if rel not in current]
            for rel in gone:
                self._conn.execute("DELETE FROM sprites WHERE rsi_path = ?", (rel,))

            self._conn.commit()
        return updated, len(gone)

    # -- query -------------------------------------------------------------
    def query(
        self,
        filter_text: str | None = None,
        sort_key: str = "name",
        sort_dir: str = "asc",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Row]:
        """Return matching rows, sorted and paged.

        ``sort_key`` is whitelisted ({"name", "date", "size"}), defaulting to
        ``name``. ``sort_dir`` defaults to ``asc`` for any non-``desc`` value.
        ``filter_text`` matches the sprite's ``.rsi`` name OR any of its state
        names (so a search for an inner state name finds its sprite).
        """
        col = _SORT_COLUMNS.get(sort_key, "name")
        direction = "DESC" if str(sort_dir).lower() == "desc" else "ASC"

        sql = f"SELECT {', '.join(_COLUMNS)} FROM sprites"
        params: list = []
        if filter_text:
            sql += " WHERE (name LIKE ? OR states LIKE ?)"
            like = f"%{filter_text}%"
            params.extend([like, like])
        # rsi_path tie-break => deterministic, disjoint pages.
        sql += f" ORDER BY {col} {direction}, rsi_path ASC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        elif offset:
            # OFFSET without LIMIT needs an explicit unbounded LIMIT in sqlite.
            sql += " LIMIT -1 OFFSET ?"
            params.append(int(offset))

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [Row(*r) for r in rows]
