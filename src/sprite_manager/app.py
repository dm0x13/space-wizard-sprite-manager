"""Qt entry point for the Space Wizard Sprite Manager.

This module imports Qt and wires the pure-logic services into the UI. It is the
integration hub: a :class:`QTabWidget` hosts two tabs --

- **Browse**: the :class:`sprite_manager.browse.BrowseWidget` (folder tree +
  virtualized thumbnail grid) split with the
  :class:`sprite_manager.detail_view.DetailView` (state list, animation, zoom,
  upload + history panels).
- **Converter**: the :class:`sprite_manager.converter_tab.ConverterTab`.

Selecting a grid sprite loads it into the DetailView; a successful sprite
replacement refreshes the grid thumbnail. Favorites + recently-opened sprites,
window geometry, last folder and sort are persisted between runs via
:mod:`sprite_manager.settings`. Hotkeys cover search focus, play/pause, zoom and
open-in-Aseprite. Aseprite is resolved leniently (settings -> PATH); when it is
not found the user gets an inline prompt -- never a crash and never a modal that
would hang under the offscreen test platform.

``--self-test`` constructs the window headlessly and returns ``0`` without
entering the event loop.
"""
from __future__ import annotations

import argparse
import base64
import logging
import os
import shutil
import sys

from PySide6.QtCore import QByteArray, QProcess, Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sprite_manager import paths, settings, theme
from sprite_manager.browse import BrowseWidget
from sprite_manager.converter_tab import ConverterTab
from sprite_manager.detail_view import DetailView
from sprite_manager.index import SpriteIndex

logger = logging.getLogger(__name__)

WINDOW_TITLE = "Space Wizard Sprite Manager"


class MainWindow(QMainWindow):
    """Main window: tabbed Browse + Converter over the texture index.

    The index build runs on a worker thread so the UI never blocks. Selection,
    favorites, recent and persisted settings are wired here; all heavy lifting
    stays in the pure-logic services and the per-feature widgets.
    """

    def __init__(self, parent: QWidget | None = None, *, sprite_index=None,
                 textures_root=None, settings_path=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(WINDOW_TITLE)
        self.setMinimumSize(1000, 700)
        _icon = paths.icon_path()
        if _icon is not None:
            self.setWindowIcon(QIcon(str(_icon)))

        self._index = sprite_index
        self._textures_root = textures_root
        self._settings_path = settings_path
        self._settings = settings.load_settings(settings_path)

        # ---- tabs -------------------------------------------------------- #
        self.tabs = QTabWidget(self)
        self.setCentralWidget(self.tabs)

        # Browse tab content is assembled in _build_toolbar (toolbar + splitter
        # wrapped together) and inserted at index 0 there. Converter is added
        # first here so it lands at index 1 once Browse is inserted ahead of it.
        self.browse = BrowseWidget(self)
        self.detail = DetailView(self)
        self._browse_splitter = QSplitter(Qt.Horizontal)
        self._browse_splitter.addWidget(self.browse)
        self._browse_splitter.addWidget(self.detail)
        self._browse_splitter.setStretchFactor(0, 3)
        self._browse_splitter.setStretchFactor(1, 2)

        # Converter tab.
        self.converter = ConverterTab(self, textures_root=textures_root)
        self.tabs.addTab(self.converter, "Converter")

        self._status = self.statusBar()
        self._status.showMessage("Ready")

        self._build_toolbar()
        self._build_aseprite_prompt()
        self._wire_signals()
        self._install_shortcuts()

        # Favorites filter reads through the live settings dict.
        self.browse.set_favorites_source(
            lambda: settings.get_favorites(self._settings)
        )

        if sprite_index is not None and textures_root is not None:
            self.browse.set_index(sprite_index, textures_root)
            self._apply_persisted_view_state()

        self._restore_geometry()

    # ------------------------------------------------------------------ #
    # Construction helpers
    # ------------------------------------------------------------------ #
    def _build_toolbar(self) -> None:
        """Add a thin action row above the Browse splitter (star + favorites)."""
        self._star_btn = QToolButton(self)
        self._star_btn.setText("\u2606 Favorite")  # hollow star
        self._star_btn.setCheckable(True)
        self._star_btn.setToolTip("Toggle favorite for the selected sprite (Ctrl+D)")
        self._star_btn.clicked.connect(self.toggle_favorite_selected)

        self._fav_filter_btn = QToolButton(self)
        self._fav_filter_btn.setText("Favorites")
        self._fav_filter_btn.setCheckable(True)
        self._fav_filter_btn.setToolTip("Show only favorited sprites")
        self._fav_filter_btn.toggled.connect(self._on_favorites_filter_toggled)

        self._aseprite_btn = QPushButton("Open in Aseprite", self)
        self._aseprite_btn.setToolTip("Open the selected sprite's PNG in Aseprite (Ctrl+E)")
        self._aseprite_btn.clicked.connect(self.open_in_aseprite)

        self._open_project_btn = QPushButton("Open Project...", self)
        self._open_project_btn.setToolTip(
            "Choose an SS14 project folder (must contain Resources/Textures) — Ctrl+O"
        )
        self._open_project_btn.clicked.connect(self.open_project_dialog)

        self._theme_combo = QComboBox(self)
        self._theme_combo.setToolTip("Application theme")
        for _label in ("System", "Light", "Dark"):
            self._theme_combo.addItem(_label)
        cur_theme = settings.get_theme(self._settings)
        self._theme_combo.setCurrentText(cur_theme.capitalize())
        self._theme_combo.currentTextChanged.connect(self._on_theme_changed)

        self._mode_combo = QComboBox(self)
        self._mode_combo.setToolTip("Sprite format: SS14 (.rsi) or BYOND (.dmi)")
        self._mode_combo.addItem("SS14 (.rsi)", "ss14")
        self._mode_combo.addItem("BYOND (.dmi)", "byond")
        self._sync_mode_combo()
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 4, 4, 0)
        bar.addWidget(self._open_project_btn)
        bar.addWidget(QLabel("Mode:", self))
        bar.addWidget(self._mode_combo)
        bar.addWidget(self._star_btn)
        bar.addWidget(self._fav_filter_btn)
        bar.addStretch(1)
        bar.addWidget(QLabel("Theme:", self))
        bar.addWidget(self._theme_combo)
        bar.addWidget(self._aseprite_btn)

        # Wrap the toolbar + splitter and insert as the Browse tab at index 0
        # (Converter was added first, so it shifts to index 1).
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(bar)
        layout.addWidget(self._browse_splitter)
        self._browse_tab = wrapper
        self.tabs.insertTab(0, wrapper, "Browse")
        self.tabs.setCurrentIndex(0)

    def _build_aseprite_prompt(self) -> None:
        """Inline (non-modal) prompt to set the Aseprite path.

        Hidden by default; shown only when an open-in-Aseprite attempt fails to
        resolve the executable. Using an inline widget instead of a modal dialog
        is mandatory: an offscreen ``QMessageBox`` hangs forever.
        """
        self._aseprite_prompt = QWidget(self)
        self._aseprite_prompt.setVisible(False)
        row = QHBoxLayout(self._aseprite_prompt)
        row.setContentsMargins(4, 0, 4, 2)
        self._aseprite_prompt_label = QLabel(
            "Aseprite not found. Enter its full path:", self._aseprite_prompt
        )
        self._aseprite_path_edit = QLineEdit(self._aseprite_prompt)
        self._aseprite_path_edit.setPlaceholderText(r"C:\\Program Files\\Aseprite\\Aseprite.exe")
        self._aseprite_path_edit.setText(settings.get_aseprite_path(self._settings))
        save_btn = QPushButton("Save", self._aseprite_prompt)
        save_btn.clicked.connect(self._save_aseprite_path)
        browse_btn = QPushButton("Browse...", self._aseprite_prompt)
        browse_btn.clicked.connect(self._pick_aseprite_path)
        row.addWidget(self._aseprite_prompt_label)
        row.addWidget(self._aseprite_path_edit, 1)
        row.addWidget(browse_btn)
        row.addWidget(save_btn)
        # Add into the Browse tab's layout below the splitter.
        browse_tab = self.tabs.widget(0)
        browse_tab.layout().addWidget(self._aseprite_prompt)
        #: Test-visible flag: set True whenever the inline prompt is surfaced.
        self.aseprite_prompt_shown = False

    def _wire_signals(self) -> None:
        """Connect the cross-widget signals that make the app cohesive."""
        # Grid selection -> load into the DetailView (+ track recent/star state).
        self.browse.sprite_activated.connect(self._on_sprite_activated)
        # A successful sprite replacement -> refresh that grid thumbnail.
        self.detail.sprite_updated.connect(self._on_sprite_updated)
        # Grid count -> status bar "N sprites".
        self.browse.count_changed.connect(self._on_count_changed)
        # Preview background swatch -> persist.
        self.detail.preview_bg_changed.connect(self._on_preview_bg_changed)
        # Restore the persisted preview background.
        self.detail.set_preview_background(settings.get_preview_bg(self._settings))

    def _on_preview_bg_changed(self, label: str) -> None:
        settings.set_preview_bg(self._settings, label)
        self._save_settings()

    def _install_shortcuts(self) -> None:
        """Register the application hotkeys (see module docstring)."""
        def add(seq: str, slot) -> QShortcut:
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(slot)
            return sc

        self._sc_search = add("Ctrl+F", self.browse.focus_search)
        self._sc_play = add("Space", self._toggle_play)
        self._sc_zoom_in = add("Ctrl++", self._zoom_in)
        self._sc_zoom_in2 = add("Ctrl+=", self._zoom_in)  # common unshifted '+'
        self._sc_zoom_out = add("Ctrl+-", self._zoom_out)
        self._sc_aseprite = add("Ctrl+E", self.open_in_aseprite)
        self._sc_star = add("Ctrl+D", self.toggle_favorite_selected)
        self._sc_open_project = add("Ctrl+O", self.open_project_dialog)

    # ------------------------------------------------------------------ #
    # Selection / DetailView wiring
    # ------------------------------------------------------------------ #
    def _abs_rsi(self, rsi_path: str):
        """Absolute ``.rsi`` dir for a posix-relative rsi_path (or ``None``)."""
        if self._textures_root is None or not rsi_path:
            return None
        return self._textures_root / rsi_path

    def _on_sprite_activated(self, rsi_path: str) -> None:
        """Load the chosen sprite into the DetailView and record it as recent."""
        self._selected_rsi_path = rsi_path
        abs_rsi = self._abs_rsi(rsi_path)
        if abs_rsi is not None:
            try:
                self.detail.load_rsi(abs_rsi)
            except Exception as exc:  # noqa: BLE001 - bad RSI must not crash UI
                logger.warning("Could not load %s: %s", abs_rsi, exc)
                self._status.showMessage(f"Could not load {rsi_path}")
        # Update the star button to reflect this sprite's favorite state.
        self._sync_star_button()
        # Track recently-opened (capped, newest-first) + persist.
        settings.push_recent(self._settings, rsi_path)
        self._save_settings()

    def _on_sprite_updated(self, rsi_dir: str) -> None:
        """A sprite's PNG changed on disk -> refresh its grid thumbnail."""
        if self._textures_root is None:
            return
        try:
            rel = str(self._textures_root.__class__(rsi_dir).resolve()
                      .relative_to(self._textures_root.resolve())).replace("\\", "/")
        except (ValueError, OSError):
            return
        self.browse.refresh_sprite(rel)
        self._status.showMessage(f"Updated {rel}")

    def _on_count_changed(self, count: int) -> None:
        self._status.showMessage(f"{count} sprites")

    # ------------------------------------------------------------------ #
    # Theme
    # ------------------------------------------------------------------ #
    def _on_theme_changed(self, label: str) -> None:
        """Apply + persist the chosen application theme."""
        name = label.strip().lower()
        app = QApplication.instance()
        if app is not None:
            theme.apply_theme(app, name)
        settings.set_theme(self._settings, name)
        self._save_settings()
        self._status.showMessage(f"Theme: {label}")

    # ------------------------------------------------------------------ #
    # Sprite format mode (SS14 .rsi / BYOND .dmi)
    # ------------------------------------------------------------------ #
    def _sync_mode_combo(self) -> None:
        """Set the mode combo to the persisted sprite_mode without re-triggering."""
        mode = settings.get_sprite_mode(self._settings)
        idx = max(0, self._mode_combo.findData(mode))
        self._mode_combo.blockSignals(True)
        self._mode_combo.setCurrentIndex(idx)
        self._mode_combo.blockSignals(False)

    def _on_mode_changed(self, _idx: int) -> None:
        """User switched SS14<->BYOND: persist + re-index the current folder."""
        mode = self._mode_combo.currentData() or "ss14"
        settings.set_sprite_mode(self._settings, mode)
        self._save_settings()
        if self._index is not None and self._textures_root is not None:
            self._status.showMessage(f"Re-indexing as {mode}...")
            start_index_build(self)

    # ------------------------------------------------------------------ #
    # Project folder switching
    # ------------------------------------------------------------------ #
    def open_project_dialog(self) -> None:
        """Prompt for an SS14 project folder and switch to it.

        The chosen dir must contain ``Resources/Textures``. On success the
        choice is persisted and the browse view re-indexes that project; on a
        bad pick the user gets an inline status message (never a crash/modal).
        """
        start_dir = settings.get_project_root(self._settings) or ""
        chosen = QFileDialog.getExistingDirectory(
            self, "Select project / sprite folder", start_dir
        )
        if not chosen:
            return
        self.switch_project(chosen)

    def switch_project(self, project_root: str) -> None:
        """Point the browse view at ``project_root`` and rebuild its index.

        Scans ``<project_root>/Resources/Textures`` when that subtree exists
        (a full SS14 checkout), otherwise scans the chosen folder directly,
        so any folder of ``.rsi`` sprites works.
        """
        new_textures = paths.scan_root_for(project_root)
        if not new_textures.is_dir():
            self._status.showMessage(f"Folder not found: {project_root}")
            return
        try:
            from sprite_manager.index import SpriteIndex
            new_index = SpriteIndex(db_path=paths.project_db_path(project_root))
        except Exception as exc:  # noqa: BLE001 - never crash on DB open
            logger.warning("Could not open index for %s: %s", project_root, exc)
            self._status.showMessage(f"Could not open project index: {exc}")
            return

        self._index = new_index
        self._textures_root = new_textures
        self._selected_rsi_path = ""
        settings.set_project_root(self._settings, str(project_root))
        # Auto-detect the sprite format in the chosen folder (.rsi vs .dmi) and
        # sync the mode toggle so the right reader/scanner is used.
        detected = paths.detect_sprite_mode(new_textures)
        settings.set_sprite_mode(self._settings, detected)
        self._sync_mode_combo()
        # Reset the per-project view bits so stale folder/sort don't leak across.
        settings.set_last_folder(self._settings, "")
        self._save_settings()

        self.converter._textures_root = new_textures
        self.browse.set_index(new_index, new_textures)
        self.setWindowTitle(f"{WINDOW_TITLE} \u2014 {project_root}")
        self._status.showMessage(f"Opened project: {project_root}")
        start_index_build(self)

    # ------------------------------------------------------------------ #
    # Favorites
    # ------------------------------------------------------------------ #
    def toggle_favorite_selected(self) -> None:
        """Toggle favorite for the currently selected sprite and persist."""
        rsi_path = getattr(self, "_selected_rsi_path", "")
        if not rsi_path:
            self._status.showMessage("Select a sprite to favorite.")
            return
        now_fav = settings.toggle_favorite(self._settings, rsi_path)
        self._save_settings()
        self._sync_star_button()
        # If the favorites-only filter is active, refresh so the change shows.
        if self._fav_filter_btn.isChecked():
            self.browse.show_favorites(True)
        self._status.showMessage(
            f"{'Favorited' if now_fav else 'Unfavorited'} {rsi_path}"
        )

    def _sync_star_button(self) -> None:
        rsi_path = getattr(self, "_selected_rsi_path", "")
        fav = bool(rsi_path) and settings.is_favorite(self._settings, rsi_path)
        self._star_btn.blockSignals(True)
        self._star_btn.setChecked(fav)
        self._star_btn.setText("\u2605 Favorite" if fav else "\u2606 Favorite")
        self._star_btn.blockSignals(False)

    def _on_favorites_filter_toggled(self, checked: bool) -> None:
        self.browse.show_favorites(checked)

    # ------------------------------------------------------------------ #
    # Open in Aseprite (lenient resolution, inline prompt on failure)
    # ------------------------------------------------------------------ #
    def _resolve_aseprite(self) -> str | None:
        """Resolve the Aseprite executable: settings path -> PATH lookup.

        Returns the resolved path string, or ``None`` when neither a configured
        path nor a ``PATH`` entry can be found. Never raises.
        """
        configured = settings.get_aseprite_path(self._settings)
        if configured and shutil.which(configured):
            return shutil.which(configured)
        if configured and os.path.isfile(configured):
            return configured
        found = shutil.which("aseprite") or shutil.which("Aseprite")
        return found

    def open_in_aseprite(self) -> None:
        """Open the selected sprite's current PNG in Aseprite.

        Resolution order: configured settings path, then ``PATH``. When Aseprite
        cannot be found, surface the inline (non-modal) "set path" prompt and
        flag it -- NEVER crash and NEVER pop a modal that would hang offscreen.
        """
        exe = self._resolve_aseprite()
        if not exe:
            self._show_aseprite_prompt(
                "Aseprite not found. Enter its full path:"
            )
            return

        state = self.detail.current_state()
        png_path = None
        if state is not None and getattr(state, "png_path", None) is not None:
            png_path = str(state.png_path)
        try:
            args = [png_path] if png_path else []
            ok = QProcess.startDetached(exe, args)
            if not ok:
                self._show_aseprite_prompt(
                    "Could not launch Aseprite. Check the configured path:"
                )
                return
            self._status.showMessage("Opened in Aseprite.")
        except Exception as exc:  # noqa: BLE001 - launching must never crash
            logger.warning("Aseprite launch failed: %s", exc)
            self._show_aseprite_prompt(
                "Could not launch Aseprite. Check the configured path:"
            )

    def _show_aseprite_prompt(self, message: str) -> None:
        self._aseprite_prompt_label.setText(message)
        self._aseprite_path_edit.setText(settings.get_aseprite_path(self._settings))
        self._aseprite_prompt.setVisible(True)
        self.aseprite_prompt_shown = True
        self._status.showMessage(message)

    def _save_aseprite_path(self) -> None:
        path = self._aseprite_path_edit.text().strip()
        settings.set_aseprite_path(self._settings, path)
        self._save_settings()
        self._aseprite_prompt.setVisible(False)
        self._status.showMessage("Aseprite path saved.")

    def _pick_aseprite_path(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Locate Aseprite", "", "")
        if path:
            self._aseprite_path_edit.setText(path)

    # ------------------------------------------------------------------ #
    # Hotkey action helpers
    # ------------------------------------------------------------------ #
    def _toggle_play(self) -> None:
        if self.detail.is_playing:
            self.detail.pause()
        else:
            self.detail.play()

    def _zoom_in(self) -> None:
        self.detail.set_zoom(self.detail._zoom + 1)

    def _zoom_out(self) -> None:
        self.detail.set_zoom(self.detail._zoom - 1)

    # ------------------------------------------------------------------ #
    # Persisted view state + geometry
    # ------------------------------------------------------------------ #
    def _save_settings(self) -> None:
        settings.save_settings(self._settings, self._settings_path)

    def _apply_persisted_view_state(self) -> None:
        """Restore last folder + sort onto the freshly-loaded browse widget."""
        key, direction = settings.get_sort(self._settings)
        try:
            self.browse.set_sort(key, direction)
        except AttributeError:
            pass
        prefix = settings.get_last_folder(self._settings)
        if prefix:
            self.browse.filter_by_dir(prefix)

    def _restore_geometry(self) -> None:
        b64 = settings.get_window_geometry(self._settings)
        if not b64:
            return
        try:
            raw = base64.b64decode(b64.encode("ascii"))
            self.restoreGeometry(QByteArray(raw))
        except Exception as exc:  # noqa: BLE001 - bad geometry is non-fatal
            logger.debug("Could not restore geometry: %s", exc)

    def _persist_on_close(self) -> None:
        """Snapshot geometry + last folder + sort into settings and save."""
        try:
            raw = bytes(self.saveGeometry())
            settings.set_window_geometry(
                self._settings, base64.b64encode(raw).decode("ascii")
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not save geometry: %s", exc)
        # Last folder + sort (best-effort accessors on the browse widget).
        prefix = getattr(self.browse, "_active_prefix", "")
        settings.set_last_folder(self._settings, prefix or "")
        key = getattr(self.browse, "_sort_key", "name")
        direction = getattr(self.browse, "_sort_dir", "asc")
        settings.set_sort(self._settings, key, direction)
        self._save_settings()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._persist_on_close()
        super().closeEvent(event)


def _resolve_index(project_root=None) -> tuple[SpriteIndex | None, object]:
    """Resolve the scan root + a per-project SpriteIndex, or ``(None, None)``.

    Resolution order: an explicit/persisted ``project_root`` (scanning its
    ``Resources/Textures`` subtree when present, else the folder itself), then
    auto-discovery from the cwd/module location. Never raises: if nothing valid
    is found the window opens empty and the user picks a folder.
    """
    root = None
    db_key = None
    if project_root:
        candidate = paths.scan_root_for(project_root)
        if candidate.is_dir():
            root = candidate
            db_key = project_root  # key DB by the user's chosen folder
    if root is None:
        try:
            root = paths.textures_root()
            db_key = root.parent.parent  # <repo>/Resources/Textures -> <repo>
        except FileNotFoundError:
            logger.info("Textures root not found; starting with an empty browse view.")
            return None, None
    try:
        # Per-project DB so switching projects never mixes sprites.
        return SpriteIndex(db_path=paths.project_db_path(db_key)), root
    except Exception as exc:  # noqa: BLE001 -- never block startup on the DB
        logger.warning("Could not open sprite index: %s", exc)
        return None, None


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="sprite-manager")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Construct the window headlessly and exit without entering the event loop.",
    )
    return parser.parse_args(argv)


def start_index_build(window: MainWindow) -> None:
    """Kick off the off-thread index build for ``window`` (if an index exists)."""
    if window._index is None or window._textures_root is None:
        return
    mode = settings.get_sprite_mode(window._settings)
    window._status.showMessage(f"Building sprite index ({mode})...")
    window.browse.build_index_async(
        window._textures_root,
        progress_cb=lambda d, t: window._status.showMessage(f"Indexing sprites... {d}/{t}"),
        done_cb=lambda total: window._status.showMessage(f"Indexed {total} sprites"),
        error_cb=lambda msg: window._status.showMessage(f"Index build failed: {msg}"),
        mode=mode,
    )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    app = QApplication.instance() or QApplication(sys.argv)

    # Apply the persisted theme before any window is shown.
    theme.apply_theme(app, settings.get_theme(settings.load_settings()))

    _icon = paths.icon_path()
    if _icon is not None:
        app.setWindowIcon(QIcon(str(_icon)))

    if args.self_test:
        # Construct without touching the asset tree or spawning workers.
        window = MainWindow()
        assert window.windowTitle() == WINDOW_TITLE
        return 0

    sprite_index, textures_root = _resolve_index(
        settings.get_project_root(settings.load_settings())
    )
    # Auto-detect the sprite format of the resolved folder and persist it before
    # building the window, so a folder restored from a previous run (possibly
    # saved before BYOND mode existed) is scanned with the right reader.
    if textures_root is not None:
        det = settings.load_settings()
        settings.set_sprite_mode(det, paths.detect_sprite_mode(textures_root))
        settings.save_settings(det)
    window = MainWindow(sprite_index=sprite_index, textures_root=textures_root)
    window.show()
    start_index_build(window)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
