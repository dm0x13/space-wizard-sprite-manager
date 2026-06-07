"""Offscreen tests for the lazy thumbnail service.

``QT_QPA_PLATFORM=offscreen`` is set BEFORE any Qt import, and a ``QApplication``
singleton is ensured, so ``QPixmap`` construction works headlessly. The source
RSI is built with the real writer (same pattern as ``test_rsi_reader``).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PIL import Image  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import thumbnails  # noqa: E402

CELL = 8


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    """Ensure a single ``QApplication`` exists for the whole test session."""
    app = QApplication.instance() or QApplication([])
    yield app


def _cell(color):
    return Image.new("RGBA", (CELL, CELL), color)


@pytest.fixture
def rsi_dir(tmp_path) -> Path:
    """A synthetic single-state RSI written by the real writer."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[DmiState(name="icon", dirs=1, frames=1, delays=[])],
    )
    split = {"icon": [(0, 0, _cell((12, 200, 90, 255)))]}
    out = tmp_path / "synthetic.rsi"
    write_rsi(
        out,
        sheet,
        split,
        copyright_text="test copyright",
        license_text="CC-BY-SA-3.0",
    )
    return out


def test_thumb_for_returns_64px_pixmap(rsi_dir, tmp_path):
    cache = tmp_path / "thumbs"
    pm = thumbnails.thumb_for(rsi_dir, cache_dir=cache)
    assert pm.width() == 64
    assert pm.height() == 64
    assert not pm.isNull()


def test_second_call_is_cache_hit_no_rerender(rsi_dir, tmp_path, monkeypatch):
    cache = tmp_path / "thumbs"
    calls = {"n": 0}
    real_render = thumbnails._render_thumb

    def counting_render(path, size=thumbnails.DEFAULT_SIZE):
        calls["n"] += 1
        return real_render(path, size)

    monkeypatch.setattr(thumbnails, "_render_thumb", counting_render)

    first = thumbnails.thumb_for(rsi_dir, cache_dir=cache)
    second = thumbnails.thumb_for(rsi_dir, cache_dir=cache)

    assert calls["n"] == 1  # 2nd call served from disk cache
    assert first.width() == 64 and first.height() == 64
    assert second.width() == 64 and second.height() == 64


def test_corrupt_source_returns_placeholder(tmp_path):
    """A 10-random-byte PNG inside a minimal .rsi -> placeholder, no raise."""
    rsi = tmp_path / "broken.rsi"
    rsi.mkdir()
    meta = {
        "version": 1,
        "license": "CC-BY-SA-3.0",
        "copyright": "test",
        "size": {"x": CELL, "y": CELL},
        "states": [{"name": "icon"}],
    }
    (rsi / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (rsi / "icon.png").write_bytes(os.urandom(10))

    cache = tmp_path / "thumbs"
    pm = thumbnails.thumb_for(rsi, cache_dir=cache)
    assert pm.width() == 64
    assert pm.height() == 64
    assert not pm.isNull()
