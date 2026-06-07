"""Offscreen pytest-qt tests for the T14 polish + integration layer.

``QT_QPA_PLATFORM=offscreen`` is set BEFORE any Qt import. A tmp textures tree
of synthetic ``.rsi`` folders is built via the REAL writer (mirroring
``test_browse.py``) and indexed with the real :class:`SpriteIndex`.

Covered:

- Favorites persist to settings.json (round-trips through reload).
- Recent list is capped + newest-first.
- Open-in-Aseprite with nothing configured/on PATH surfaces the inline prompt
  and never raises (``shutil.which`` monkeypatched to ``None``).
- MainWindow is constructible offscreen with both tabs (Browse + Converter), and
  driving a grid selection programmatically loads the DetailView.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
from pathlib import Path

import pytest
from PIL import Image

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from sprite_manager import app as app_mod  # noqa: E402
from sprite_manager import settings  # noqa: E402
from sprite_manager.index import SpriteIndex  # noqa: E402

CELL = 8
_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _cell(color) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


def _write_rsi(path: Path, name: str) -> None:
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[DmiState(name="s0", dirs=1, frames=1, delays=[])],
    )
    split = {"s0": [(0, 0, _cell((len(name) * 7 % 256, 80, 160, 255)))]}
    write_rsi(path, sheet, split, copyright_text="t", license_text="CC-BY-SA-3.0")


@pytest.fixture
def indexed(tmp_path):
    """Build a 30-RSI textures tree under mobs/ + objects/ and index it."""
    root = tmp_path / "Textures"
    layout = {"mobs": 18, "objects": 12}
    n = 0
    rsi_paths: list[str] = []
    for rel, k in layout.items():
        d = root / rel
        d.mkdir(parents=True, exist_ok=True)
        for _ in range(k):
            _write_rsi(d / f"sprite{n:03d}.rsi", f"sprite{n:03d}")
            rsi_paths.append(f"{rel}/sprite{n:03d}.rsi")
            n += 1
    idx = SpriteIndex(db_path=tmp_path / "index.db")
    total = idx.build_index(root)
    assert total == 30
    yield {"root": root, "index": idx, "rsi_paths": rsi_paths,
           "settings": tmp_path / "settings.json"}
    idx.close()


def _make_window(indexed):
    return app_mod.MainWindow(
        sprite_index=indexed["index"],
        textures_root=indexed["root"],
        settings_path=indexed["settings"],
    )


# -- Test: tabs exist + grid selection loads the DetailView -------------------
def test_tabs_and_selection_loads_detail(indexed, _qapp):
    win = _make_window(indexed)

    # Two tabs, in order: Browse + Converter.
    labels = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert labels == ["Browse", "Converter"]

    # Nothing selected yet.
    assert win.detail.current_state() is None

    # Drive a grid selection programmatically -> DetailView loads that .rsi.
    activated = win.browse.select_first()
    assert activated is not None
    _qapp.processEvents()
    state = win.detail.current_state()
    assert state is not None  # a state from the loaded RSI is shown


# -- Test: favorite persists to settings.json + survives reload ---------------
def test_favorite_persists(indexed, _qapp):
    win = _make_window(indexed)
    rsi_path = win.browse.select_first()
    assert rsi_path is not None

    assert win._star_btn.isChecked() is False
    win.toggle_favorite_selected()
    assert win._star_btn.isChecked() is True

    # settings.json on disk contains the favorited rsi_path.
    raw = json.loads(indexed["settings"].read_text(encoding="utf-8"))
    assert rsi_path in raw["favorites"]

    # Reload settings from disk -> still favorited.
    reloaded = settings.load_settings(indexed["settings"])
    assert settings.is_favorite(reloaded, rsi_path)

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-14-favorite.txt").write_text(
        "T14 favorite persistence proof\n"
        f"favorited rsi_path: {rsi_path}\n"
        f"settings.json favorites: {raw['favorites']}\n"
        f"reloaded is_favorite: {settings.is_favorite(reloaded, rsi_path)}\n",
        encoding="utf-8",
    )

    # Toggling again removes it (and persists the removal).
    win.toggle_favorite_selected()
    assert win._star_btn.isChecked() is False
    reloaded2 = settings.load_settings(indexed["settings"])
    assert not settings.is_favorite(reloaded2, rsi_path)


# -- Test: recent list updates + capped, newest first -------------------------
def test_recent_capped_newest_first(indexed, _qapp):
    cap = settings.RECENT_CAP
    win = _make_window(indexed)
    paths_to_open = indexed["rsi_paths"][: cap + 5]  # open MORE than the cap
    assert len(paths_to_open) == cap + 5

    for rp in paths_to_open:
        win._on_sprite_activated(rp)

    data = settings.load_settings(indexed["settings"])
    recent = settings.get_recent(data)
    assert len(recent) == cap                     # capped
    assert recent[0] == paths_to_open[-1]         # newest first
    # The oldest opens fell off the end of the capped list.
    assert paths_to_open[0] not in recent


# -- Test: open-in-Aseprite with none configured -> inline prompt, no crash ---
def test_aseprite_missing_shows_prompt(indexed, _qapp, monkeypatch):
    # Nothing configured + nothing on PATH.
    monkeypatch.setattr(app_mod.shutil, "which", lambda *_a, **_k: None)

    win = _make_window(indexed)
    win.browse.select_first()
    _qapp.processEvents()
    assert settings.get_aseprite_path(win._settings) == ""
    assert win.aseprite_prompt_shown is False

    # Must NOT raise, must NOT pop a modal -- surfaces the inline prompt instead.
    win.open_in_aseprite()

    assert win.aseprite_prompt_shown is True
    # isHidden() reflects the widget's own visibility flag independent of the
    # (unshown) top-level window; isVisible() would be False offscreen.
    assert win._aseprite_prompt.isHidden() is False

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-14-aseprite-missing.txt").write_text(
        "T14 open-in-Aseprite (unconfigured) proof\n"
        "shutil.which monkeypatched -> None\n"
        f"configured aseprite_path: {settings.get_aseprite_path(win._settings)!r}\n"
        f"prompt shown (no crash, no modal): {win.aseprite_prompt_shown}\n"
        f"prompt label: {win._aseprite_prompt_label.text()!r}\n",
        encoding="utf-8",
    )

    # Saving a path through the inline prompt persists + hides it.
    win._aseprite_path_edit.setText(r"C:\tools\Aseprite.exe")
    win._save_aseprite_path()
    assert win._aseprite_prompt.isVisible() is False
    saved = settings.load_settings(indexed["settings"])
    assert settings.get_aseprite_path(saved) == r"C:\tools\Aseprite.exe"


# -- Test: settings.py helpers (pure logic, explicit path) --------------------
def test_settings_helpers_roundtrip(tmp_path):
    p = tmp_path / "settings.json"

    # Defaults when the file is absent.
    data = settings.load_settings(p)
    assert data["favorites"] == [] and data["recent"] == []

    # Favorites toggle + persistence.
    assert settings.toggle_favorite(data, "a.rsi") is True
    assert settings.toggle_favorite(data, "a.rsi") is False
    settings.set_favorite(data, "b.rsi", True)
    settings.save_settings(data, p)
    assert settings.is_favorite(settings.load_settings(p), "b.rsi")

    # Recent cap + de-dup + newest-first.
    d2 = settings.load_settings(p)
    for i in range(5):
        settings.push_recent(d2, f"s{i}.rsi", cap=3)
    settings.push_recent(d2, "s2.rsi", cap=3)  # moves to front
    recent = settings.get_recent(d2)
    assert recent[0] == "s2.rsi"
    assert len(recent) == 3

    # Sort + last folder + geometry helpers.
    settings.set_sort(d2, "size", "desc")
    settings.set_last_folder(d2, "mobs")
    settings.set_window_geometry(d2, "Zm9v")
    assert settings.get_sort(d2) == ("size", "desc")
    assert settings.get_last_folder(d2) == "mobs"
    assert settings.get_window_geometry(d2) == "Zm9v"

    # Corrupt file -> defaults, no raise.
    p.write_text("{ not json", encoding="utf-8")
    assert settings.load_settings(p)["favorites"] == []

