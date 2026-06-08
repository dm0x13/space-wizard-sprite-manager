"""Render README screenshots of the running UI (offscreen, deterministic).

Builds a small temp project from a handful of real .rsi sprites, indexes it,
drives the actual widgets, waits for off-thread thumbnails, and grabs PNGs into
docs/screenshots/. Run with the project venv:

    QT_QPA_PLATFORM=offscreen python assets/make_screenshots.py [SOURCE_TEXTURES]
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sprite_manager import theme  # noqa: E402
from sprite_manager.app import MainWindow  # noqa: E402
from sprite_manager.index import SpriteIndex  # noqa: E402

OUT_DIR = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
# Optional source of real .rsi sprites (only used to populate the demo project).
DEFAULT_SOURCE = Path(r"D:\Work\soulweb\Resources\Textures")
MAX_RSI = 80


def _pump(ms: int = 1500) -> None:
    """Process events long enough for off-thread thumbnails to render."""
    app = QApplication.instance()
    deadline = ms
    step = 50
    while deadline > 0:
        QThreadPool.globalInstance().waitForDone(step)
        app.processEvents()
        deadline -= step


def _build_demo_project(source: Path, dest: Path) -> int:
    """Copy up to MAX_RSI real .rsi dirs from source into dest. Returns count."""
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    if not source.is_dir():
        return 0
    for meta in source.rglob("meta.json"):
        rsi = meta.parent
        if not rsi.name.endswith(".rsi"):
            continue
        try:
            shutil.copytree(rsi, dest / rsi.name, dirs_exist_ok=True)
            n += 1
        except OSError:
            continue
        if n >= MAX_RSI:
            break
    return n


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SOURCE
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="swsm_shots_"))
    textures = tmp / "Textures"

    count = _build_demo_project(source, textures)
    if count == 0:
        print(f"No .rsi sprites found under {source}; cannot render screenshots.")
        return 1
    print(f"Demo project: {count} sprites at {textures}")

    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app, "dark")

    index = SpriteIndex(db_path=tmp / "index.db")
    index.build_index(textures, mode="ss14")

    win = MainWindow(sprite_index=index, textures_root=textures)
    win.resize(1180, 760)
    win.browse.set_index(index, textures)
    win.browse.reload()
    win.show()
    _pump(2500)

    # Shot 1: Browse tab (grid + folder tree + toolbar).
    win.grab().save(str(OUT_DIR / "browse.png"))
    print("wrote browse.png")

    # Shot 2: Detail view with an animated sprite selected, if we can find one.
    rows = index.query(sort_key="size", sort_dir="desc")
    picked = textures / rows[0].rsi_path if rows else None
    if picked is not None:
        win.detail.load_rsi(picked)
        _pump(800)
        win.detail.set_zoom(6)
        _pump(400)
        win.detail.grab().save(str(OUT_DIR / "detail.png"))
        print("wrote detail.png")

    # Shot 3: Converter tab.
    try:
        win.tabs.setCurrentWidget(win.converter)
        _pump(300)
        win.grab().save(str(OUT_DIR / "converter.png"))
        print("wrote converter.png")
    except Exception as exc:  # noqa: BLE001
        print(f"skipped converter.png: {exc}")

    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
