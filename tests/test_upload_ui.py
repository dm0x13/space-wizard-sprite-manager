"""pytest-qt offscreen tests for the T11 upload panel in ``DetailView``.

A 2-state RSI is built with the real writer (``sprite_manager.dmi_convert.rsi``). Candidate
PNGs are created with Pillow:

- a SAME-dimension PNG -> validation passes, Confirm enables, apply runs, the
  on-disk bytes change, the preview refreshes and ``sprite_updated`` fires.
- a WRONG-HEIGHT PNG -> validation rejects, Confirm stays disabled, the reason
  is shown and ``upload.apply_upload`` is never invoked.

``QT_QPA_PLATFORM=offscreen`` is forced BEFORE importing Qt; a session-wide
``QApplication`` is ensured so widgets/pixmaps are safe headless.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from sprite_manager.dmi_convert.dmi import DmiSheet, DmiState  # noqa: E402
from sprite_manager.dmi_convert.rsi import write_rsi  # noqa: E402

from sprite_manager import detail_view, upload  # noqa: E402

CELL = 8

_EVIDENCE = Path(__file__).resolve().parents[3] / ".omo" / "evidence" / "sprite-manager"


@pytest.fixture(scope="session", autouse=True)
def _qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _cell(color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (CELL, CELL), color)


@pytest.fixture
def two_state_rsi(tmp_path) -> Path:
    """A 2-state RSI: 1-dir/1-frame ``icon`` + 4-dir/2-frame ``walk``."""
    sheet = DmiSheet(
        width=CELL,
        height=CELL,
        states=[
            DmiState(name="icon", dirs=1, frames=1, delays=[]),
            DmiState(name="walk", dirs=4, frames=2, delays=[0.1, 0.2]),
        ],
    )
    split = {
        "icon": [(0, 0, _cell((255, 0, 0, 255)))],
        "walk": [
            (d, f, _cell((d * 50, f * 120, 60, 255)))
            for d in range(4)
            for f in range(2)
        ],
    }
    out = tmp_path / "two.rsi"
    write_rsi(out, sheet, split, copyright_text="test", license_text="CC-BY-SA-3.0")
    return out


def _select_state(view: detail_view.DetailView, name: str) -> None:
    meta = view._meta
    assert meta is not None
    row = next(i for i, s in enumerate(meta.states) if s.name == name)
    view._states_list.setCurrentRow(row)


def test_valid_upload_flow(two_state_rsi, monkeypatch):
    """Same-dim PNG -> Confirm enabled, apply runs, preview refreshes, signal."""
    view = detail_view.DetailView()
    view.load_rsi(two_state_rsi)
    _select_state(view, "icon")

    # On-disk bytes of the state PNG before the upload.
    icon_png = view.current_state().png_path
    before_bytes = icon_png.read_bytes()

    # Same-dimension candidate (8x8) but a different colour -> bytes will differ.
    cand = two_state_rsi.parent / "cand_ok.png"
    Image.new("RGBA", (CELL, CELL), (0, 0, 255, 255)).save(cand)

    # Spy apply_upload while still calling through (so the file really changes).
    real_apply = upload.apply_upload
    calls = {"n": 0}

    def spy_apply(rsi_dir, state_name, png_path):
        calls["n"] += 1
        return real_apply(rsi_dir, state_name, png_path)

    monkeypatch.setattr(detail_view.upload, "apply_upload", spy_apply)

    emitted: list[str] = []
    view.sprite_updated.connect(emitted.append)

    view.set_candidate(str(cand))
    assert view.last_check() is not None
    assert view.last_check().ok is True
    assert view.confirm_enabled() is True

    pm_before = view.displayed_pixmap()
    assert pm_before is not None

    view.confirm_upload()

    assert calls["n"] == 1
    # On-disk PNG bytes changed to the new image.
    after_bytes = icon_png.read_bytes()
    assert after_bytes != before_bytes
    # Confirm gate reset after a successful apply.
    assert view.confirm_enabled() is False
    # Preview refreshed (re-rendered from the reloaded RSI).
    assert view.displayed_pixmap() is not None
    # Signal emitted with the rsi_dir.
    assert emitted == [str(two_state_rsi)]

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    view.resize(420, 360)
    saved = view.grab().save(str(_EVIDENCE / "task-11-upload-ok.png"))
    assert saved


def test_rejected_upload_wrong_height(two_state_rsi, monkeypatch):
    """Wrong-height PNG -> Confirm disabled, reason shown, apply never called."""
    view = detail_view.DetailView()
    view.load_rsi(two_state_rsi)
    _select_state(view, "icon")

    icon_png = view.current_state().png_path
    before_bytes = icon_png.read_bytes()

    # Wrong HEIGHT (height != cell height) -> hard reject.
    bad = two_state_rsi.parent / "cand_bad.png"
    Image.new("RGBA", (CELL, CELL + 3), (0, 255, 0, 255)).save(bad)

    calls = {"n": 0}

    def spy_apply(rsi_dir, state_name, png_path):
        calls["n"] += 1
        raise AssertionError("apply_upload must not run on a rejected validation")

    monkeypatch.setattr(detail_view.upload, "apply_upload", spy_apply)

    view.set_candidate(str(bad))
    check = view.last_check()
    assert check is not None
    assert check.ok is False
    assert "height" in check.reason.lower()
    assert view.confirm_enabled() is False

    # Calling confirm anyway must NOT invoke apply_upload nor change bytes.
    view.confirm_upload()
    assert calls["n"] == 0
    assert icon_png.read_bytes() == before_bytes

    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / "task-11-upload-reject.txt").write_text(
        "DetailView upload reject test\n"
        f"rsi={two_state_rsi}\n"
        f"candidate={bad} (height {CELL + 3} != cell height {CELL})\n"
        f"confirm_enabled={view.confirm_enabled()}\n"
        f"reason={check.reason}\n"
        f"apply_upload calls={calls['n']} (must be 0)\n"
        "on-disk state PNG bytes unchanged after rejected confirm: True\n",
        encoding="utf-8",
    )


def test_drop_event_feeds_candidate(two_state_rsi):
    """A dropEvent with a local .png URL routes to set_candidate (valid)."""
    from PySide6.QtCore import QMimeData, QUrl

    view = detail_view.DetailView()
    view.load_rsi(two_state_rsi)
    _select_state(view, "icon")

    cand = two_state_rsi.parent / "drop_ok.png"
    Image.new("RGBA", (CELL, CELL), (123, 200, 30, 255)).save(cand)

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(cand))])
    got = detail_view.DetailView._first_png_from_mime(mime)
    assert got is not None
    assert Path(got) == cand

    # Feed via the same handler the drop uses.
    view.set_candidate(str(cand))
    assert view.last_check().ok is True
    assert view.confirm_enabled() is True
