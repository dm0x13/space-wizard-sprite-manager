"""Tests for the SQLite-backed sprite index (pure logic, no Qt).

Synthetic ``.rsi`` folders are produced via the REAL writer
(``sprite_manager.dmi_convert.rsi``) using the same import trick as
``test_rsi_reader.py`` so the index is validated against genuine on-disk RSI
output. Three RSIs with distinct cell sizes and state counts are created:

    alpha.rsi        cell  8 -> size  64, 1 state
    group/beta.rsi   cell 16 -> size 256, 2 states
    gamma.rsi        cell 32 -> size 1024, 3 states
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import index as index_mod  # noqa: E402
from sprite_manager import paths, rsi_reader  # noqa: E402
from sprite_manager.index import SpriteIndex  # noqa: E402


def _cell(size: int, color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (size, size), color)


def _write_rsi(path: Path, cell: int, state_specs: list[tuple[str, int, int]]) -> None:
    """Write a synthetic ``.rsi`` at ``path``.

    ``state_specs`` is a list of ``(name, dirs, frames)``. One PNG is emitted
    per state by the real writer.
    """
    states: list[DmiState] = []
    split: dict[str, list[tuple[int, int, Image.Image]]] = {}
    for name, dirs, frames in state_specs:
        delays = [round(0.1 * (i + 1), 3) for i in range(frames)] if frames > 1 else []
        states.append(DmiState(name=name, dirs=dirs, frames=frames, delays=delays))
        split[name] = [
            (d, f, _cell(cell, (d * 30 % 256, f * 30 % 256, 40, 255)))
            for d in range(dirs)
            for f in range(frames)
        ]
    sheet = DmiSheet(width=cell, height=cell, states=states)
    write_rsi(
        path,
        sheet,
        split,
        copyright_text="test",
        license_text="CC-BY-SA-3.0",
    )


@pytest.fixture
def tree(tmp_path) -> dict:
    """Build a 3-RSI textures tree; return root + per-name dir paths."""
    root = tmp_path / "Textures"
    (root / "group").mkdir(parents=True)

    alpha = root / "alpha.rsi"
    beta = root / "group" / "beta.rsi"
    gamma = root / "gamma.rsi"

    _write_rsi(alpha, 8, [("a0", 1, 1)])
    _write_rsi(beta, 16, [("b0", 1, 1), ("b1", 4, 2)])
    _write_rsi(gamma, 32, [("g0", 1, 1), ("g1", 4, 2), ("g2", 8, 1)])

    return {"root": root, "alpha": alpha, "beta": beta, "gamma": gamma}


def _open(tmp_path) -> SpriteIndex:
    return SpriteIndex(db_path=tmp_path / "index.db")


# -- Test A: full build ----------------------------------------------------
def test_build_index_three_rows_correct_sizes(tree, tmp_path):
    idx = _open(tmp_path)
    try:
        total = idx.build_index(tree["root"])
        assert total == 3

        rows = {r.name: r for r in idx.query()}
        assert set(rows) == {"alpha", "beta", "gamma"}

        assert (rows["alpha"].size_x, rows["alpha"].size_y) == (8, 8)
        assert (rows["beta"].size_x, rows["beta"].size_y) == (16, 16)
        assert (rows["gamma"].size_x, rows["gamma"].size_y) == (32, 32)

        assert rows["alpha"].state_count == 1
        assert rows["beta"].state_count == 2
        assert rows["gamma"].state_count == 3

        # one PNG per state; dir is parent posix-relative to the root.
        assert rows["alpha"].png_count == 1
        assert rows["beta"].png_count == 2
        assert rows["gamma"].png_count == 3
        assert rows["beta"].dir == "group"
        assert rows["beta"].rsi_path == "group/beta.rsi"
    finally:
        idx.close()


# -- Test B: incremental refresh (spy + delete) ----------------------------
def test_refresh_is_incremental_and_prunes(tree, tmp_path, monkeypatch):
    root = tree["root"]
    idx = _open(tmp_path)
    try:
        idx.build_index(root)

        # Spy on read_meta AFTER the full build so the counter only sees refresh.
        calls = {"n": 0}
        original = rsi_reader.read_meta

        def counting(rsi_dir):
            calls["n"] += 1
            return original(rsi_dir)

        monkeypatch.setattr(rsi_reader, "read_meta", counting)

        # Bump exactly one dir's mtime; refresh must re-read only that dir.
        st = tree["beta"].stat()
        os.utime(tree["beta"], (st.st_atime, st.st_mtime + 1000))

        updated, deleted = idx.refresh(root)
        assert calls["n"] == 1  # only the changed .rsi was re-read
        assert updated == 1
        assert deleted == 0

        # Delete one dir; refresh must drop its row (no extra reads).
        shutil.rmtree(tree["gamma"])
        updated2, deleted2 = idx.refresh(root)
        assert deleted2 == 1
        assert calls["n"] == 1  # unchanged dirs were not re-read

        names = {r.name for r in idx.query()}
        assert names == {"alpha", "beta"}
    finally:
        idx.close()


# -- Test C: query sort + paging -------------------------------------------
def test_query_sort_by_size_and_paging(tree, tmp_path):
    idx = _open(tmp_path)
    try:
        idx.build_index(tree["root"])

        ordered = [r.name for r in idx.query(sort_key="size", sort_dir="asc")]
        assert ordered == ["alpha", "beta", "gamma"]  # 64 < 256 < 1024

        desc = [r.name for r in idx.query(sort_key="size", sort_dir="desc")]
        assert desc == ["gamma", "beta", "alpha"]

        page1 = [r.name for r in idx.query(sort_key="size", limit=2, offset=0)]
        page2 = [r.name for r in idx.query(sort_key="size", limit=2, offset=2)]
        assert page1 == ["alpha", "beta"]
        assert page2 == ["gamma"]
        assert set(page1).isdisjoint(page2)
    finally:
        idx.close()


def test_query_filter_text(tree, tmp_path):
    idx = _open(tmp_path)
    try:
        idx.build_index(tree["root"])
        names = [r.name for r in idx.query(filter_text="amm")]
        assert names == ["gamma"]
    finally:
        idx.close()


# -- Injection safety + default DB path ------------------------------------
def test_query_sort_key_injection_is_rejected(tree, tmp_path):
    idx = _open(tmp_path)
    try:
        idx.build_index(tree["root"])
        # Malicious sort_key falls back to "name asc"; table survives.
        rows = idx.query(sort_key="name; DROP TABLE sprites; --")
        assert [r.name for r in rows] == ["alpha", "beta", "gamma"]
        # Bad sort_dir falls back to ASC.
        rows2 = idx.query(sort_dir="asc); DROP TABLE sprites; --")
        assert len(rows2) == 3
    finally:
        idx.close()


def test_default_db_path_under_data_dir(tmp_path, monkeypatch):
    fake = tmp_path / "data"
    fake.mkdir()
    monkeypatch.setattr(paths, "data_dir", lambda: fake)
    idx = index_mod.SpriteIndex()
    try:
        assert idx.db_path == fake / "index.db"
        assert idx.db_path.exists()
    finally:
        idx.close()


def test_query_matches_state_names(tree, tmp_path):
    """filter_text matches a sprite's .rsi name OR any of its state names.

    Regression: searching "teeth"/"penis" returned nothing because only the
    .rsi name was matched, even though they are STATES inside an .rsi.
    """
    idx = index_mod.SpriteIndex(db_path=tmp_path / "states.db")
    try:
        idx.build_index(tree["root"])
        # 'b1' is a state inside group/beta.rsi (not its .rsi name).
        rows = idx.query(filter_text="b1")
        assert [r.name for r in rows] == ["beta"]
        # 'g2' is a state inside gamma.rsi.
        rows2 = idx.query(filter_text="g2")
        assert [r.name for r in rows2] == ["gamma"]
        # Still matches the .rsi name itself.
        rows3 = idx.query(filter_text="alpha")
        assert [r.name for r in rows3] == ["alpha"]
    finally:
        idx.close()

    """A meta.json with a UTF-8 BOM (or otherwise unreadable) must NOT abort the
    whole scan -- it is skipped and every other sprite still indexes.

    Regression: a BOM made json.loads raise, and the un-isolated build aborted
    on the first such file -> 0 rows indexed (empty grid + tree).
    """
    root = tree["root"]
    # Re-encode alpha's meta.json with a UTF-8 BOM.
    alpha_meta = tree["alpha"] / "meta.json"
    text = alpha_meta.read_text(encoding="utf-8")
    alpha_meta.write_text("\ufeff" + text, encoding="utf-8")
    # Make gamma unreadable (corrupt JSON) to prove per-file isolation.
    (tree["gamma"] / "meta.json").write_text("{ not json", encoding="utf-8")

    idx = index_mod.SpriteIndex(db_path=tmp_path / "bom.db")
    try:
        indexed = idx.build_index(root)
        # alpha (BOM) reads fine via utf-8-sig; beta is clean; gamma is skipped.
        assert indexed == 2
        names = sorted(r.name for r in idx.query())
        assert names == ["alpha", "beta"]
    finally:
        idx.close()
