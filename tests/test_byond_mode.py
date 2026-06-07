"""Tests for BYOND .dmi reading + the format dispatcher + mode-aware indexing."""
from __future__ import annotations

from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from sprite_manager import dmi_reader, sprite_reader, paths, settings, upload
from sprite_manager.index import SpriteIndex


def _make_dmi(path: Path, *, cell: int, states: list[tuple[str, int, int]]) -> None:
    """Write a minimal valid .dmi: a packed PNG + a zTXt '# BEGIN DMI' table.

    ``states`` is a list of ``(name, dirs, frames)``. Cells are laid out in one
    global row (cols == total cells) tinted by global index so slicing can be
    checked deterministically. Pillow's PngInfo writes a proper zTXt chunk that
    ``sprite_manager.dmi_convert.dmi`` reads back.
    """
    total = sum(d * f for _n, d, f in states)
    sheet = Image.new("RGBA", (cell * max(1, total), cell), (0, 0, 0, 0))
    for i in range(total):
        sheet.paste(Image.new("RGBA", (cell, cell), (i, 0, 0, 255)), (i * cell, 0))

    lines = ["# BEGIN DMI", "version = 4.0", f"\twidth = {cell}", f"\theight = {cell}"]
    for name, dirs, frames in states:
        lines.append(f'state = "{name}"')
        lines.append(f"\tdirs = {dirs}")
        lines.append(f"\tframes = {frames}")
        if frames > 1:
            lines.append("\tdelay = " + ",".join("1" for _ in range(frames)))
    lines.append("# END DMI")
    meta_text = "\n".join(lines) + "\n"

    info = PngInfo()
    info.add_text("Description", meta_text, zip=True)  # zip=True -> zTXt chunk
    sheet.save(path, "PNG", pnginfo=info)


def test_dmi_reader_reads_states_and_slices(tmp_path):
    dmi = tmp_path / "thing.dmi"
    _make_dmi(dmi, cell=4, states=[("idle", 1, 1), ("walk", 4, 2)])
    meta = dmi_reader.read_meta(dmi)
    assert meta.size == (4, 4)
    names = [s.name for s in meta.states]
    assert names == ["idle", "walk"]
    walk = meta.states[1]
    assert walk.directions == 4 and walk.frames_per_dir == 2
    grid = dmi_reader.slice_state(dmi, walk)
    assert len(grid) == 4 and all(len(r) == 2 for r in grid)
    # Global offset: walk starts at cell 1 (after idle's 1 cell). dir0/frame0 -> idx1.
    assert grid[0][0].getpixel((0, 0))[0] == 1
    assert all(im.getbbox() is not None for row in grid for im in row)


def test_sprite_reader_dispatches_by_extension(tmp_path):
    dmi = tmp_path / "x.dmi"
    _make_dmi(dmi, cell=4, states=[("s", 1, 1)])
    assert sprite_reader.is_dmi(dmi) is True
    assert sprite_reader.is_dmi(tmp_path / "y.rsi") is False
    meta = sprite_reader.read_meta(dmi)  # routes to dmi_reader
    assert meta.states[0].name == "s"


def test_index_byond_mode_scans_dmi(tmp_path):
    (tmp_path / "sub").mkdir()
    _make_dmi(tmp_path / "a.dmi", cell=4, states=[("s0", 1, 1)])
    _make_dmi(tmp_path / "sub" / "b.dmi", cell=8, states=[("s1", 1, 1), ("s2", 4, 1)])
    idx = SpriteIndex(db_path=tmp_path / "byond.db")
    try:
        n = idx.build_index(tmp_path, mode="byond")
        assert n == 2
        names = sorted(r.name for r in idx.query())
        assert names == ["a", "b"]
        # State-name search works across DMI too (s2 is inside b.dmi).
        assert [r.name for r in idx.query(filter_text="s2")] == ["b"]
    finally:
        idx.close()


def test_settings_sprite_mode_roundtrip(tmp_path):
    sp = tmp_path / "s.json"
    data = settings.load_settings(sp)
    assert settings.get_sprite_mode(data) == "ss14"
    settings.set_sprite_mode(data, "byond")
    settings.set_sprite_mode(data, "bogus")  # invalid -> ss14
    assert settings.get_sprite_mode(data) == "ss14"
    settings.set_sprite_mode(data, "byond")
    settings.save_settings(data, sp)
    assert settings.get_sprite_mode(settings.load_settings(sp)) == "byond"


def test_detect_sprite_mode(tmp_path):
    byond = tmp_path / "byond_proj"
    byond.mkdir()
    _make_dmi(byond / "a.dmi", cell=4, states=[("s", 1, 1)])
    assert paths.detect_sprite_mode(byond) == "byond"

    ss14 = tmp_path / "ss14_proj"
    (ss14 / "thing.rsi").mkdir(parents=True)
    (ss14 / "thing.rsi" / "meta.json").write_text("{}", encoding="utf-8")
    assert paths.detect_sprite_mode(ss14) == "ss14"


def test_build_index_full_scan_clears_stale_rows(tmp_path):
    """Switching mode (byond->ss14) on the SAME DB must NOT leave stale sprites.

    Regression: build_index only upserted, so a byond index (787 .dmi) survived
    a later ss14 rebuild that found 0 .rsi -> DMI sprites still shown in RSI mode.
    A full scan now wipes the table first.
    """
    # A folder with .dmi but no .rsi.
    _make_dmi(tmp_path / "a.dmi", cell=4, states=[("s", 1, 1)])
    db = tmp_path / "switch.db"
    idx = SpriteIndex(db_path=db)
    try:
        assert idx.build_index(tmp_path, mode="byond") == 1
        assert len(idx.query()) == 1
        # Re-scan the SAME db in ss14 mode: 0 .rsi -> table must end up empty.
        assert idx.build_index(tmp_path, mode="ss14") == 0
        assert idx.query() == []
    finally:
        idx.close()


def test_upload_to_dmi_replaces_whole_file_and_locks_format(tmp_path):
    """Update on a BYOND .dmi swaps the WHOLE file, and only accepts a .dmi.

    A .dmi is a single packed sheet, so per-state PNG replacement is impossible;
    instead the whole file is replaced with another .dmi. A .png candidate is
    rejected (format-locked). Regression: the old path tried to write
    '<file>.dmi/__empty__.png.tmp' (inside a file) -> [Errno 2] crash.
    """
    import pytest

    dmi = tmp_path / "thing.dmi"
    _make_dmi(dmi, cell=4, states=[("idle", 1, 1)])
    before = dmi.read_bytes()

    # A .png candidate is rejected (wrong format for a .dmi target).
    png = tmp_path / "incoming.png"
    Image.new("RGBA", (4, 4), (1, 2, 3, 255)).save(png)
    bad = upload.validate_upload(dmi, "idle", png)
    assert bad.ok is False
    assert ".dmi" in bad.reason
    with pytest.raises(ValueError):
        upload.apply_upload(dmi, "idle", png)
    assert dmi.read_bytes() == before  # untouched

    # A .dmi candidate is accepted and replaces the whole file.
    replacement = tmp_path / "replacement.dmi"
    _make_dmi(replacement, cell=8, states=[("walk", 4, 2)])
    repl_bytes = replacement.read_bytes()
    good = upload.validate_upload(dmi, "idle", replacement)
    assert good.ok is True
    upload.apply_upload(dmi, "idle", replacement)
    assert dmi.read_bytes() == repl_bytes
    assert not (tmp_path / "thing.dmi.tmp").exists()



