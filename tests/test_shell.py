import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sprite_manager.app import WINDOW_TITLE, MainWindow, main  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def _ensure_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_main_window_title() -> None:
    _ensure_app()
    window = MainWindow()
    assert window.windowTitle() == WINDOW_TITLE


def test_self_test_returns_zero() -> None:
    assert main(["--self-test"]) == 0
