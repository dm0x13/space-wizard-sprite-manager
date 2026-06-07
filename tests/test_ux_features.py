"""Tests for post-ship UX features: explorer reveal, preview bg, app theme."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from sprite_manager import settings, theme  # noqa: E402
from sprite_manager.detail_view import (  # noqa: E402
    _DEFAULT_PREVIEW_BG,
    _PREVIEW_BACKGROUNDS,
    DetailView,
)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_settings_theme_roundtrip(tmp_path):
    sp = tmp_path / "s.json"
    data = settings.load_settings(sp)
    assert settings.get_theme(data) == "system"
    settings.set_theme(data, "dark")
    settings.set_theme(data, "bogus")  # invalid -> system
    assert settings.get_theme(data) == "system"
    settings.set_theme(data, "light")
    settings.save_settings(data, sp)
    assert settings.get_theme(settings.load_settings(sp)) == "light"


def test_settings_preview_bg_roundtrip(tmp_path):
    sp = tmp_path / "s.json"
    data = settings.load_settings(sp)
    assert settings.get_preview_bg(data) == "Checker"
    settings.set_preview_bg(data, "Black")
    settings.save_settings(data, sp)
    assert settings.get_preview_bg(settings.load_settings(sp)) == "Black"


def test_theme_apply_returns_effective():
    app = _app()
    assert theme.apply_theme(app, "dark") == "dark"
    assert theme.apply_theme(app, "light") == "light"
    assert theme.apply_theme(app, "bogus") == "system"
    # Restore default so other tests are unaffected.
    theme.apply_theme(app, "system")


def test_detail_preview_background_swatches():
    _app()
    dv = DetailView()
    assert dv._preview_bg == _DEFAULT_PREVIEW_BG
    dv.set_preview_background("Black")
    assert dv._preview_bg == "Black"
    assert "#000000" in dv._image_label.styleSheet()
    dv.set_preview_background("White")
    assert "#ffffff" in dv._image_label.styleSheet()
    # Unknown label falls back to default (Checker -> empty stylesheet).
    dv.set_preview_background("nope")
    assert dv._preview_bg == _DEFAULT_PREVIEW_BG
    assert dv._image_label.styleSheet() == _PREVIEW_BACKGROUNDS[_DEFAULT_PREVIEW_BG]
    # Combo stays in sync with programmatic calls.
    dv.set_preview_background("Magenta")
    assert dv._bg_combo.currentText() == "Magenta"
