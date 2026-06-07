"""Tests for the embedded DMI -> RSI converter tab.

The DMI fixture is fabricated by hand: a Pillow PNG grid with a hand-injected
``zTXt`` chunk carrying the ``# BEGIN DMI`` metadata block. The converter under
test reads it via the vendored ``sprite_manager.dmi_convert`` package.
"""
from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path

# Offscreen Qt MUST be set before importing PySide6.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from sprite_manager import converter_tab, rsi_reader  # noqa: E402

_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _build_dmi(path: Path, width: int, height: int, meta_text: str,
               cells_across: int, total_cells: int) -> None:
    """Write a real .dmi (PNG + injected zTXt 'Description' chunk)."""
    rows = (total_cells + cells_across - 1) // cells_across
    img = Image.new("RGBA", (width * cells_across, height * rows), (0, 0, 0, 0))
    for i in range(total_cells):
        c = (i + 1) & 255
        img.paste(Image.new("RGBA", (width, height), (c, c, c, 255)),
                  ((i % cells_across) * width, (i // cells_across) * height))
    tmp_png = path.with_suffix(".tmp.png")
    img.save(tmp_png)
    raw = tmp_png.read_bytes()

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))

    ztxt = chunk(b"zTXt", b"Description\x00\x00" + zlib.compress(meta_text.encode("latin1")))
    ihdr_end = 8 + 4 + 4 + 13 + 4  # sig + IHDR (len+type+13 data+crc)
    out = raw[:ihdr_end] + ztxt + raw[ihdr_end:]
    path.write_bytes(out)
    tmp_png.unlink()


def _good_dmi(path: Path, name: str = "red") -> None:
    meta = ('# BEGIN DMI\nversion = 4.0\n\twidth = 4\n\theight = 4\n'
            f'state = "{name}"\n\tdirs = 1\n\tframes = 1\n# END DMI\n')
    _build_dmi(path, 4, 4, meta, cells_across=1, total_cells=1)


def _make_tab(out_dir: Path, textures_root: Path) -> converter_tab.ConverterTab:
    tab = converter_tab.ConverterTab(textures_root=textures_root)
    tab._out_edit.setText(str(out_dir))
    return tab


def test_convert_single_file_success(tmp_path):
    """Single .dmi -> .rsi: report.converted >= 1 and the .rsi parses."""
    dmi = tmp_path / "thing.dmi"
    _good_dmi(dmi)
    out = tmp_path / "out"
    textures = tmp_path / "Textures"  # unrelated -> guard allows

    tab = _make_tab(out, textures)
    tab.set_source_file(dmi)
    report = tab.run_conversion()

    assert report.converted >= 1
    rsi_dir = tab._find_first_rsi(out)
    assert rsi_dir is not None and rsi_dir.name.endswith(".rsi")
    meta = rsi_reader.read_meta(rsi_dir)
    assert meta.size == (4, 4)

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-13-convert.txt").write_text(
        f"single-file convert\nconverted={report.converted} "
        f"skipped={report.skipped} errored={report.errored}\n"
        f"rsi={rsi_dir.name} size={meta.size} states={[s.name for s in meta.states]}\n",
        encoding="utf-8",
    )


def test_folder_convert_isolates_bad_dmi(tmp_path):
    """Folder with one good + one garbage .dmi: errored>=1, batch still converts good."""
    src = tmp_path / "src"
    src.mkdir()
    _good_dmi(src / "ok.dmi")
    (src / "bad.dmi").write_bytes(b"this is not a png at all \x00\x01\x02")
    out = tmp_path / "out"
    textures = tmp_path / "Textures"

    tab = _make_tab(out, textures)
    tab.set_source_folder(src)
    report = tab.run_conversion()

    assert report.converted >= 1  # good one survived
    assert report.errored >= 1
    assert any("bad.dmi" in e for e in report.errors)
    # good output is intact and parseable
    rsi_dir = tab._find_first_rsi(out)
    assert rsi_dir is not None
    rsi_reader.read_meta(rsi_dir)

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-13-convert.txt").open("a", encoding="utf-8").write(
        f"\nfolder convert (1 good + 1 bad)\nconverted={report.converted} "
        f"errored={report.errored}\nerrors={report.errors}\n"
    )


def test_output_path_guard():
    """is_output_path_safe: inside textures -> False; outside -> True."""
    textures = Path("/repo/Resources/Textures")
    inside = Path("/repo/Resources/Textures/Objects")
    outside = Path("/repo/Tools/SpriteManager/_converted")

    assert converter_tab.is_output_path_safe(inside, textures) is False
    assert converter_tab.is_output_path_safe(textures, textures) is False
    assert converter_tab.is_output_path_safe(outside, textures) is True

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-13-guard.txt").write_text(
        f"pure guard fn\ninside({inside})=False\nequal=False\noutside={True}\n",
        encoding="utf-8",
    )


def test_run_refuses_unsafe_output(tmp_path):
    """run_conversion must refuse (ValueError, no write) when out is in textures."""
    textures = tmp_path / "Resources" / "Textures"
    textures.mkdir(parents=True)
    unsafe_out = textures / "Mobs"  # inside the live tree
    dmi = tmp_path / "thing.dmi"
    _good_dmi(dmi)

    tab = _make_tab(unsafe_out, textures)
    tab.set_source_file(dmi)

    assert tab.is_output_safe() is False
    with pytest.raises(ValueError):
        tab.run_conversion()
    # nothing was written into the textures tree
    assert not any(textures.rglob("meta.json"))

    (_EVIDENCE / "task-13-guard.txt").open("a", encoding="utf-8").write(
        f"\nrun_conversion refused unsafe out={unsafe_out}\n"
        f"no meta.json written under textures: "
        f"{not any(textures.rglob('meta.json'))}\n"
    )
