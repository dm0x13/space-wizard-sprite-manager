"""Application theme palettes for the Sprite Manager.

Pure-ish Qt helper: maps a theme name ('system' / 'light' / 'dark') to a
``QPalette`` and applies it to the running ``QApplication``. 'system' restores
the style's default palette so the app follows the OS look.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

THEMES = ("system", "light", "dark")

#: Remembers the style the app started with, so 'system' can restore it. The
#: native Windows style ignores QPalette for many widgets (that is why a custom
#: dark palette left half the UI white); Fusion honours the palette fully, so
#: light/dark force Fusion and system restores the original native style.
_ORIGINAL_STYLE: str | None = None


def _dark_palette() -> QPalette:
    p = QPalette()
    base = QColor(45, 45, 48)
    alt = QColor(60, 60, 64)
    text = QColor(220, 220, 220)
    disabled = QColor(127, 127, 127)
    hl = QColor(38, 110, 183)
    p.setColor(QPalette.Window, base)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, QColor(30, 30, 32))
    p.setColor(QPalette.AlternateBase, alt)
    p.setColor(QPalette.ToolTipBase, base)
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, alt)
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.BrightText, Qt.red)
    p.setColor(QPalette.Highlight, hl)
    p.setColor(QPalette.HighlightedText, Qt.white)
    p.setColor(QPalette.Link, QColor(86, 156, 214))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, disabled)
    return p


def _light_palette() -> QPalette:
    p = QPalette()
    win = QColor(245, 245, 245)
    text = QColor(20, 20, 20)
    hl = QColor(51, 153, 255)
    p.setColor(QPalette.Window, win)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, Qt.white)
    p.setColor(QPalette.AlternateBase, QColor(233, 233, 233))
    p.setColor(QPalette.ToolTipBase, Qt.white)
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, win)
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.BrightText, Qt.red)
    p.setColor(QPalette.Highlight, hl)
    p.setColor(QPalette.HighlightedText, Qt.white)
    return p


def palette_for(name: str) -> QPalette | None:
    """Return a QPalette for the theme, or None for 'system' (style default)."""
    if name == "dark":
        return _dark_palette()
    if name == "light":
        return _light_palette()
    return None


def apply_theme(app: QApplication, name: str) -> str:
    """Apply the named theme to ``app``. Returns the effective theme name.

    'system' restores the original native style + standard palette. 'light' and
    'dark' switch to the Fusion style (which fully honours QPalette, unlike the
    native Windows style) and apply the matching palette. Never raises.
    """
    global _ORIGINAL_STYLE
    if _ORIGINAL_STYLE is None:
        style = app.style()
        _ORIGINAL_STYLE = style.objectName() if style is not None else ""

    if name not in THEMES:
        name = "system"

    pal = palette_for(name)
    if pal is None:
        # system: restore the original native style + its standard palette.
        if _ORIGINAL_STYLE:
            app.setStyle(_ORIGINAL_STYLE)
        style = app.style()
        if style is not None:
            app.setPalette(style.standardPalette())
    else:
        # light/dark: Fusion respects the custom palette across all widgets.
        if "Fusion" in QStyleFactory.keys():
            app.setStyle("Fusion")
        app.setPalette(pal)
    return name
