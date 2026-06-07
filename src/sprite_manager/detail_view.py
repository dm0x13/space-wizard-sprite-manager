"""Sprite detail view: state list, per-direction animation preview, and zoom.

``DetailView`` is a self-contained ``QWidget`` that loads a single ``.rsi``
folder and lets the user inspect it:

- A ``QListWidget`` of state names. Selecting a state drives the preview.
- A direction ``QComboBox`` (1 / 4 / 8 entries) picks which direction *row* of
  the sliced grid is previewed. Default direction index 0.
- A ``QTimer`` steps frames of the selected direction using the per-frame
  ``delays`` from ``meta`` (``delays[dir][frame]`` seconds -> ms). A play/pause
  button toggles it; playback loops. 1-frame (static) states never run a timer.
- A zoom ``QSpinBox`` (1x..16x) scales the full-resolution frame with
  NEAREST-neighbour (``Qt.FastTransformation``) so pixel art stays crisp.
- An info label reports pixel dims, frame count and the per-frame delay values.

The image data is produced by the pure-logic :mod:`sprite_manager.rsi_reader`
(``read_meta`` / ``slice_state``); this view only renders and animates it. The
PIL->QPixmap recipe mirrors :func:`sprite_manager.thumbnails._pil_to_qimage`
(replicated locally to avoid coupling to a private helper).

Public accessors exist for tests: ``current_state()``, ``current_direction()``,
``current_frame_index`` (attribute), ``play()``, ``pause()``,
``_advance_frame()``, ``set_zoom(n)`` and ``displayed_pixmap()``.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from sprite_manager import diff, git_history, upload
from sprite_manager import sprite_reader as rsi_reader

logger = logging.getLogger(__name__)

MIN_ZOOM = 1
MAX_ZOOM = 16
DEFAULT_ZOOM = 1
DEFAULT_DELAY_S = 0.1  # fallback per-frame delay when meta has none
_FALLBACK_INTERVAL_MS = 100

#: Shown in the history panel when the selected state's PNG has no commits
#: (untracked / not in a repo). Inline label only -- never a modal dialog.
NO_HISTORY_TEXT = "No history yet"

#: Preview background swatches: label -> QLabel stylesheet. "Checker" uses an
#: empty stylesheet; the checkerboard is painted via a tiled pixmap instead so
#: transparency stays visible (the default).
_PREVIEW_BACKGROUNDS: dict[str, str] = {
    "Checker": "",
    "Black": "background-color: #000000;",
    "White": "background-color: #ffffff;",
    "Magenta": "background-color: #ff00ff;",
    "Gray": "background-color: #808080;",
}
_DEFAULT_PREVIEW_BG = "Checker"


class _HistorySignals(QObject):
    """Signal holder for :class:`_HistoryWorker` (QRunnable is not a QObject).

    ``ready`` carries the PNG path the history was fetched for (so a stale
    result for a since-changed selection can be ignored) and the commit list.
    """

    ready = Signal(str, object)  # (png_path, list[git_history.Commit])


class _HistoryWorker(QRunnable):
    """Run ``git_history.history`` OFF the UI thread, emit the result.

    The git subprocess must never block the UI; this runnable does the call on
    a thread-pool thread and emits ``signals.ready`` for the main thread to
    consume. ``git_history.history`` never raises, so no error path is needed.
    """

    def __init__(self, png_path: str) -> None:
        super().__init__()
        self._png_path = png_path
        self.signals = _HistorySignals()

    def run(self) -> None:  # pragma: no cover - exercised via thread pool
        commits = git_history.history(self._png_path)
        self.signals.ready.emit(self._png_path, commits)


class _BlobSignals(QObject):
    """Signal holder for :class:`_BlobWorker`."""

    ready = Signal(str, str, object)  # (png_path, sha, bytes)


class _BlobWorker(QRunnable):
    """Fetch a historical PNG blob OFF the UI thread via ``git_history.blob_at``.

    Emits the raw bytes (``b""`` on failure) so rendering / diffing happens on
    the main thread against the freshly-read current bytes.
    """

    def __init__(self, sha: str, png_path: str) -> None:
        super().__init__()
        self._sha = sha
        self._png_path = png_path
        self.signals = _BlobSignals()

    def run(self) -> None:  # pragma: no cover - exercised via thread pool
        data = git_history.blob_at(self._sha, self._png_path)
        self.signals.ready.emit(self._png_path, self._sha, data)


def _pil_to_qpixmap(img: Image.Image) -> QPixmap:
    """Convert a PIL image to a ``QPixmap`` (RGBA, owned pixels).

    Mirrors the thumbnails recipe: normalise to RGBA, hand the raw buffer to
    ``QImage`` with an explicit ``width*4`` stride, ``.copy()`` so the QImage
    owns the pixels (the temporary ``bytes`` is GC'd), then ``fromImage``.
    """
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    width, height = img.size
    raw = img.tobytes("raw", "RGBA")
    qimg = QImage(raw, width, height, width * 4, QImage.Format_RGBA8888).copy()
    return QPixmap.fromImage(qimg)


class DetailView(QWidget):
    """Inspect a single ``.rsi``: states, per-direction animation, zoom.

    Also hosts an "Update sprite" panel: drag-drop or pick a ``.png`` to
    replace the selected state's image. The candidate is validated via
    :mod:`sprite_manager.upload`; a before/after preview + verdict are shown and
    the ``Confirm`` button is only enabled when ``UploadCheck.ok``. On confirm
    the RSI is re-read so the preview reflects the new bytes and
    :data:`sprite_updated` is emitted (the host can refresh thumbnails).
    """

    #: Emitted with the rsi_dir (str) after a successful sprite replacement so
    #: a host (grid/browser) can refresh cached thumbnails.
    sprite_updated = Signal(str)
    #: Emitted when the preview background swatch changes (host persists it).
    preview_bg_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        # ---- model state (set by load_rsi / selection) ------------------- #
        self._rsi_dir = None
        self._meta: rsi_reader.RsiMeta | None = None
        self._state: rsi_reader.State | None = None
        # grid[direction][frame] of PIL images for the selected state.
        self._grid: list[list[Image.Image]] = []
        self.current_frame_index: int = 0
        self._zoom: int = DEFAULT_ZOOM
        self._displayed: QPixmap | None = None
        self._preview_bg: str = _DEFAULT_PREVIEW_BG

        # ---- upload-panel state ------------------------------------------ #
        self._candidate_path = None
        self._last_check: upload.UploadCheck | None = None

        # ---- history-panel state ----------------------------------------- #
        self._pool = QThreadPool.globalInstance()
        # Absolute PNG path the history list currently reflects (guards against
        # stale worker results when the selection changed mid-flight).
        self._history_png: str | None = None
        self._commits: list[git_history.Commit] = []
        # Freshly-read current on-disk bytes for the selected state's PNG, used
        # as the "after" side of a diff against the chosen historical commit.
        self._current_png_bytes: bytes = b""
        # Bytes of the historical commit currently selected (b"" if none).
        self._historical_bytes: bytes = b""
        self._diff_on: bool = False
        self._diff_result: diff.DiffResult | None = None
        self._has_history: bool = False

        # Accept .png files dropped anywhere on this widget.
        self.setAcceptDrops(True)

        # ---- widgets ----------------------------------------------------- #
        self._states_list = QListWidget()
        self._states_list.currentRowChanged.connect(self._on_state_changed)

        self._dir_combo = QComboBox()
        self._dir_combo.currentIndexChanged.connect(self._on_direction_changed)

        self._play_btn = QPushButton("Play")
        self._play_btn.setCheckable(True)
        self._play_btn.toggled.connect(self._on_play_toggled)

        self._zoom_spin = QSpinBox()
        self._zoom_spin.setRange(MIN_ZOOM, MAX_ZOOM)
        self._zoom_spin.setValue(DEFAULT_ZOOM)
        self._zoom_spin.setSuffix("x")
        self._zoom_spin.valueChanged.connect(self._on_zoom_changed)

        # Preview background swatch picker. Stylesheet values keyed by label;
        # "Checker" paints a transparency checkerboard so alpha is visible.
        self._bg_combo = QComboBox()
        for label in _PREVIEW_BACKGROUNDS:
            self._bg_combo.addItem(label)
        self._bg_combo.currentTextChanged.connect(self._on_bg_changed)

        self._image_label = QLabel()
        self._image_label.setAlignment(Qt.AlignCenter)
        self._image_label.setMinimumSize(64, 64)

        self._info_label = QLabel("No sprite loaded.")
        self._info_label.setWordWrap(True)

        # ---- upload panel widgets ---------------------------------------- #
        self._upload_btn = QPushButton("Update sprite...")
        self._upload_btn.clicked.connect(self._on_pick_file)

        self._drop_zone = QLabel("Drop a .png here to replace this state")
        self._drop_zone.setAlignment(Qt.AlignCenter)
        self._drop_zone.setFrameShape(QFrame.StyledPanel)
        self._drop_zone.setMinimumHeight(40)
        self._drop_zone.setStyleSheet(
            "QLabel { border: 1px dashed palette(mid); color: palette(mid); }"
        )

        self._preview_before = QLabel()
        self._preview_before.setAlignment(Qt.AlignCenter)
        self._preview_before.setMinimumSize(48, 48)
        self._preview_after = QLabel()
        self._preview_after.setAlignment(Qt.AlignCenter)
        self._preview_after.setMinimumSize(48, 48)

        self._verdict_label = QLabel("")
        self._verdict_label.setWordWrap(True)

        self._confirm_btn = QPushButton("Confirm")
        self._confirm_btn.setEnabled(False)
        self._confirm_btn.clicked.connect(self.confirm_upload)

        # ---- history panel widgets --------------------------------------- #
        self._commit_list = QListWidget()
        self._commit_list.currentRowChanged.connect(self._on_commit_changed)

        self._diff_btn = QPushButton("Diff")
        self._diff_btn.setCheckable(True)
        self._diff_btn.toggled.connect(self._on_diff_toggled)

        self._history_status = QLabel(NO_HISTORY_TEXT)
        self._history_status.setWordWrap(True)

        # Side-by-side current vs historical (or the diff highlight) preview.
        self._hist_current_label = QLabel()
        self._hist_current_label.setAlignment(Qt.AlignCenter)
        self._hist_current_label.setMinimumSize(48, 48)
        self._hist_old_label = QLabel()
        self._hist_old_label.setAlignment(Qt.AlignCenter)
        self._hist_old_label.setMinimumSize(48, 48)

        self._diff_count_label = QLabel("")
        self._diff_count_label.setWordWrap(True)

        # ---- animation timer -------------------------------------------- #
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance_frame)

        self._build_layout()

    # ------------------------------------------------------------------ #
    # Layout
    # ------------------------------------------------------------------ #
    def _build_layout(self) -> None:
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Direction:"))
        controls.addWidget(self._dir_combo)
        controls.addWidget(self._play_btn)
        controls.addStretch(1)
        controls.addWidget(QLabel("BG:"))
        controls.addWidget(self._bg_combo)
        controls.addWidget(QLabel("Zoom:"))
        controls.addWidget(self._zoom_spin)

        right = QVBoxLayout()
        right.addLayout(controls)
        right.addWidget(self._image_label, stretch=1)
        right.addWidget(self._info_label)
        right.addWidget(self._build_upload_panel())
        right.addWidget(self._build_history_panel())

        root = QHBoxLayout(self)
        root.addWidget(self._states_list, stretch=1)
        right_wrap = QWidget()
        right_wrap.setLayout(right)
        root.addWidget(right_wrap, stretch=3)

    def _build_upload_panel(self) -> QWidget:
        """Build the "Update sprite" panel (drop zone, previews, confirm)."""
        panel = QFrame()
        panel.setFrameShape(QFrame.StyledPanel)
        box = QVBoxLayout(panel)

        header = QHBoxLayout()
        header.addWidget(QLabel("Update sprite"))
        header.addStretch(1)
        header.addWidget(self._upload_btn)
        box.addLayout(header)

        box.addWidget(self._drop_zone)

        previews = QHBoxLayout()
        before_col = QVBoxLayout()
        before_col.addWidget(QLabel("Current"))
        before_col.addWidget(self._preview_before)
        after_col = QVBoxLayout()
        after_col.addWidget(QLabel("Incoming"))
        after_col.addWidget(self._preview_after)
        previews.addLayout(before_col)
        previews.addLayout(after_col)
        previews.addStretch(1)
        box.addLayout(previews)

        box.addWidget(self._verdict_label)

        confirm_row = QHBoxLayout()
        confirm_row.addStretch(1)
        confirm_row.addWidget(self._confirm_btn)
        box.addLayout(confirm_row)

        return panel

    def _build_history_panel(self) -> QWidget:
        """Build the "History" panel (commit list, diff toggle, previews).

        The commit list is populated OFF the UI thread (see ``load_history`` ->
        :class:`_HistoryWorker`); selecting a commit renders that historical
        version next to the current one, and the Diff toggle swaps the
        historical preview for the magenta change-highlight image.
        """
        panel = QFrame()
        panel.setFrameShape(QFrame.StyledPanel)
        box = QVBoxLayout(panel)

        header = QHBoxLayout()
        header.addWidget(QLabel("History"))
        header.addStretch(1)
        header.addWidget(self._diff_btn)
        box.addLayout(header)

        box.addWidget(self._commit_list)
        box.addWidget(self._history_status)

        previews = QHBoxLayout()
        current_col = QVBoxLayout()
        current_col.addWidget(QLabel("Current"))
        current_col.addWidget(self._hist_current_label)
        old_col = QVBoxLayout()
        old_col.addWidget(QLabel("Selected / Diff"))
        old_col.addWidget(self._hist_old_label)
        previews.addLayout(current_col)
        previews.addLayout(old_col)
        previews.addStretch(1)
        box.addLayout(previews)

        box.addWidget(self._diff_count_label)

        return panel

    # ------------------------------------------------------------------ #
    # Drag & drop
    # ------------------------------------------------------------------ #
    def _drop_prompt(self) -> str:
        """Drop-zone prompt text for the current target format."""
        return f"Drop a {self._expected_suffix()} here to replace this sprite"

    def _expected_suffix(self) -> str:
        """Allowed replacement extension for the current target.

        A BYOND ``.dmi`` is replaced whole-file with another ``.dmi``; an SS14
        ``.rsi`` state is replaced with a ``.png``.
        """
        if self._rsi_dir is not None and str(self._rsi_dir).lower().endswith(".dmi"):
            return ".dmi"
        return ".png"

    def _first_candidate_from_mime(self, mime) -> str | None:
        """Return the first dropped local file matching the expected suffix."""
        if not mime.hasUrls():
            return None
        want = self._expected_suffix()
        for url in mime.urls():
            if url.isLocalFile():
                path = url.toLocalFile()
                if path.lower().endswith(want):
                    return path
        return None

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._state is not None and self._first_candidate_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._state is not None and self._first_candidate_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt override
        png = self._first_candidate_from_mime(event.mimeData())
        if png is None:
            event.ignore()
            return
        event.acceptProposedAction()
        self.set_candidate(png)

    # ------------------------------------------------------------------ #
    # Loading
    # ------------------------------------------------------------------ #
    def load_rsi(self, rsi_dir) -> None:
        """Load ``rsi_dir``: populate the state list and select the first state.

        Reads ``meta`` via :func:`rsi_reader.read_meta`. Any prior animation is
        stopped. If the RSI has states, the first is auto-selected (which drives
        the preview); otherwise the view is cleared.
        """
        self.pause()
        self._rsi_dir = rsi_dir
        self._meta = rsi_reader.read_meta(rsi_dir)
        self._drop_zone.setText(self._drop_prompt())

        self._states_list.blockSignals(True)
        self._states_list.clear()
        for state in self._meta.states:
            label = state.name if state.name != "" else "(empty)"
            item = QListWidgetItem(label)
            self._states_list.addItem(item)
        self._states_list.blockSignals(False)

        if self._meta.states:
            self._states_list.setCurrentRow(0)  # fires _on_state_changed
        else:
            self._state = None
            self._grid = []
            self._info_label.setText("No states in RSI.")
            self._image_label.clear()
            self._displayed = None
            self._clear_history()

    # ------------------------------------------------------------------ #
    # State / direction selection
    # ------------------------------------------------------------------ #
    def _on_state_changed(self, row: int) -> None:
        self.pause()
        if self._meta is None or row < 0 or row >= len(self._meta.states):
            return
        self._state = self._meta.states[row]
        self._grid = rsi_reader.slice_state(self._rsi_dir, self._state)
        self.current_frame_index = 0
        self._rebuild_direction_combo()
        self._render_current()
        self._clear_candidate()
        self.load_history(self._state)

    def _rebuild_direction_combo(self) -> None:
        """Repopulate the direction selector for the current state.

        One entry per direction row in the sliced grid. Default selection is
        direction 0. Signals are blocked so this does not re-trigger a render
        loop (the caller renders explicitly afterwards).
        """
        self._dir_combo.blockSignals(True)
        self._dir_combo.clear()
        for d in range(max(1, len(self._grid))):
            self._dir_combo.addItem(f"Dir {d}", d)
        self._dir_combo.setCurrentIndex(0)
        self._dir_combo.blockSignals(False)

    def _on_direction_changed(self, _index: int) -> None:
        self.current_frame_index = 0
        # Restart the timer at the new direction's cadence if playing.
        was_playing = self._timer.isActive()
        self.pause()
        self._render_current()
        if was_playing and self._frame_count() > 1:
            self.play()

    # ------------------------------------------------------------------ #
    # Animation
    # ------------------------------------------------------------------ #
    def _frame_count(self) -> int:
        """Number of frames in the currently selected direction row."""
        d = self.current_direction()
        if 0 <= d < len(self._grid):
            return len(self._grid[d])
        return 0

    def _interval_ms(self) -> int:
        """Timer interval (ms) for the current direction/frame from delays.

        ``meta`` delays are per-direction lists of seconds; the interval for the
        current frame is ``delays[dir][frame] * 1000``. Falls back to ~100ms
        when the state declares no delays or the index is out of range.
        """
        if self._state is None or not self._state.delays:
            return _FALLBACK_INTERVAL_MS
        d = self.current_direction()
        delays = self._state.delays
        if 0 <= d < len(delays):
            row = delays[d]
            if row:
                frame = self.current_frame_index % len(row)
                secs = row[frame] if row[frame] > 0 else DEFAULT_DELAY_S
                return max(1, int(round(secs * 1000)))
        return _FALLBACK_INTERVAL_MS

    def play(self) -> None:
        """Start animating the selected direction. No-op for <2-frame states."""
        if self._frame_count() > 1:
            self._timer.start(self._interval_ms())
            if not self._play_btn.isChecked():
                self._play_btn.blockSignals(True)
                self._play_btn.setChecked(True)
                self._play_btn.blockSignals(False)
            self._play_btn.setText("Pause")

    def pause(self) -> None:
        """Stop the animation timer (frame index is preserved)."""
        if self._timer.isActive():
            self._timer.stop()
        if self._play_btn.isChecked():
            self._play_btn.blockSignals(True)
            self._play_btn.setChecked(False)
            self._play_btn.blockSignals(False)
        self._play_btn.setText("Play")

    def _on_play_toggled(self, checked: bool) -> None:
        if checked:
            self.play()
        else:
            self.pause()

    def _advance_frame(self) -> None:
        """Step to the next frame of the selected direction (loops); re-render.

        Tests call this slot directly to drive the animation without real time.
        Re-arms the timer with the next frame's delay so variable-rate animations
        play correctly.
        """
        count = self._frame_count()
        if count <= 1:
            return
        self.current_frame_index = (self.current_frame_index + 1) % count
        self._render_current()
        if self._timer.isActive():
            self._timer.start(self._interval_ms())

    # ------------------------------------------------------------------ #
    # Rendering / zoom
    # ------------------------------------------------------------------ #
    def _render_current(self) -> None:
        """Render the current direction/frame at the current zoom, NEAREST."""
        d = self.current_direction()
        if not (0 <= d < len(self._grid)) or not self._grid[d]:
            self._image_label.clear()
            self._displayed = None
            return
        frame_idx = self.current_frame_index % len(self._grid[d])
        pil_frame = self._grid[d][frame_idx]
        src = _pil_to_qpixmap(pil_frame)
        w = src.width() * self._zoom
        h = src.height() * self._zoom
        scaled = src.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        self._displayed = scaled
        self._image_label.setPixmap(scaled)
        self._update_info(pil_frame)

    def _update_info(self, pil_frame: Image.Image) -> None:
        cell_w, cell_h = pil_frame.size
        count = self._frame_count()
        d = self.current_direction()
        delays_txt = "static"
        if self._state is not None and self._state.delays and 0 <= d < len(self._state.delays):
            delays_txt = ", ".join(f"{v:g}s" for v in self._state.delays[d])
        name = (self._state.name if self._state and self._state.name != "" else "(empty)")
        self._info_label.setText(
            f"{name} | {cell_w}x{cell_h}px @ {self._zoom}x "
            f"| dir {d} | {count} frame(s) | delays: {delays_txt}"
        )

    def set_zoom(self, n: int) -> None:
        """Set integer zoom (clamped 1..16) and re-render NEAREST-neighbour."""
        n = max(MIN_ZOOM, min(MAX_ZOOM, int(n)))
        self._zoom = n
        if self._zoom_spin.value() != n:
            self._zoom_spin.blockSignals(True)
            self._zoom_spin.setValue(n)
            self._zoom_spin.blockSignals(False)
        self._render_current()

    def _on_zoom_changed(self, value: int) -> None:
        self.set_zoom(value)

    def _on_bg_changed(self, label: str) -> None:
        """Apply a preview background swatch to the image preview area."""
        self.set_preview_background(label)
        self.preview_bg_changed.emit(self._preview_bg)

    def set_preview_background(self, label: str) -> None:
        """Set the preview backdrop by swatch name (e.g. 'Black', 'White').

        Unknown labels fall back to the default (Checker). Syncs the combo so
        programmatic calls and the dropdown stay consistent.
        """
        if label not in _PREVIEW_BACKGROUNDS:
            label = _DEFAULT_PREVIEW_BG
        self._preview_bg = label
        self._image_label.setStyleSheet(_PREVIEW_BACKGROUNDS[label])
        if self._bg_combo.currentText() != label:
            self._bg_combo.blockSignals(True)
            self._bg_combo.setCurrentText(label)
            self._bg_combo.blockSignals(False)

    # ------------------------------------------------------------------ #
    # Upload panel
    # ------------------------------------------------------------------ #
    def _on_pick_file(self) -> None:
        """Open a file dialog to pick a replacement for the current target."""
        if self._state is None:
            self._verdict_label.setText("Select a state before updating it.")
            return
        if self._expected_suffix() == ".dmi":
            title, filt = "Choose replacement .dmi", "BYOND DMI (*.dmi)"
        else:
            title, filt = "Choose replacement PNG", "PNG images (*.png)"
        path, _ = QFileDialog.getOpenFileName(self, title, "", filt)
        if path:
            self.set_candidate(path)

    def set_candidate(self, png_path) -> None:
        """Feed a candidate PNG for the current state and validate it.

        Validates ``png_path`` against the selected state via
        :func:`upload.validate_upload`, shows a before/after preview and the
        verdict, and enables ``Confirm`` only when the check passes. Exposed for
        tests (drag-drop and the file dialog both route here).
        """
        self._on_candidate(png_path)

    def _on_candidate(self, png_path) -> None:
        if self._state is None or self._rsi_dir is None:
            self._verdict_label.setText("Select a state first.")
            self._set_confirm_enabled(False)
            return

        self._candidate_path = png_path
        self._drop_zone.setText(str(png_path))

        check = upload.validate_upload(self._rsi_dir, self._state.name, png_path)
        self._last_check = check

        self._render_before_preview()
        self._render_after_preview(png_path)

        if check.ok:
            verdict = "Dimensions OK."
            if check.frame_count_changed:
                verdict += (
                    f" Warning: frame count changes "
                    f"({check.old_cols} -> {check.new_cols} cols)."
                )
            self._verdict_label.setText(verdict)
        else:
            self._verdict_label.setText(f"Rejected: {check.reason}")

        self._set_confirm_enabled(check.ok)

    def _render_before_preview(self) -> None:
        """Show the current state's first frame in the 'Current' preview."""
        pm: QPixmap | None = None
        if self._grid and self._grid[0]:
            pm = _pil_to_qpixmap(self._grid[0][0])
        if pm is not None:
            self._preview_before.setPixmap(pm)
        else:
            self._preview_before.clear()

    def _render_after_preview(self, png_path) -> None:
        """Show the incoming PNG's first cell in the 'Incoming' preview."""
        try:
            with Image.open(png_path) as img:
                img = img.convert("RGBA")
                cell_w = self._meta.size[0] if self._meta else img.width
                cell_w = cell_w if cell_w > 0 else img.width
                crop = img.crop((0, 0, min(cell_w, img.width), img.height))
                pm = _pil_to_qpixmap(crop)
            self._preview_after.setPixmap(pm)
        except Exception:  # noqa: BLE001 - preview is best-effort
            self._preview_after.clear()

    def _set_confirm_enabled(self, enabled: bool) -> None:
        self._confirm_btn.setEnabled(bool(enabled))

    def confirm_upload(self) -> None:
        """Apply the validated candidate, refresh the view, emit the signal.

        No-op (with a clear message) unless a candidate exists and its last
        check passed. Wraps :func:`upload.apply_upload` so a locked file or any
        other failure is reported and never crashes; on success the RSI is
        re-read so the preview reflects the new bytes and
        :data:`sprite_updated` is emitted with the rsi_dir.
        """
        if (
            self._candidate_path is None
            or self._last_check is None
            or not self._last_check.ok
            or self._state is None
            or self._rsi_dir is None
        ):
            self._verdict_label.setText("Nothing valid to confirm.")
            return

        state_name = self._state.name
        try:
            upload.apply_upload(self._rsi_dir, state_name, self._candidate_path)
        except PermissionError as exc:
            self._verdict_label.setText(
                "Update failed: a file may be locked by another program "
                f"(e.g. Aseprite). The original is intact. {exc}"
            )
            return
        except Exception as exc:  # noqa: BLE001 - report, never crash
            self._verdict_label.setText(
                f"Update failed; the original is intact. {exc}"
            )
            return

        # Success: reload so the preview reflects the new bytes, then re-select
        # the same state and clear the candidate gate.
        rsi_dir = self._rsi_dir
        self._reload_after_apply(rsi_dir, state_name)
        self._clear_candidate()
        self.sprite_updated.emit(str(rsi_dir))

    def _reload_after_apply(self, rsi_dir, state_name: str) -> None:
        """Re-read the RSI and re-select ``state_name`` after a write."""
        self.load_rsi(rsi_dir)
        if self._meta is None:
            return
        for i, st in enumerate(self._meta.states):
            if st.name == state_name:
                self._states_list.setCurrentRow(i)
                break

    def _clear_candidate(self) -> None:
        """Reset the candidate, previews, verdict and disable Confirm."""
        self._candidate_path = None
        self._last_check = None
        self._set_confirm_enabled(False)
        self._verdict_label.setText("")
        self._preview_after.clear()
        self._drop_zone.setText(self._drop_prompt())
        self._render_before_preview()

    # ------------------------------------------------------------------ #
    # History panel
    # ------------------------------------------------------------------ #
    def load_history(self, state) -> None:
        """Populate the commit list for ``state``'s PNG, OFF the UI thread.

        Resets the panel, reads the current on-disk bytes (for later diffing),
        then dispatches a :class:`_HistoryWorker` on the thread pool so the git
        call never blocks the UI. The list is filled when ``ready`` fires.
        Untracked / no-repo files come back as ``[]`` -> "No history yet".
        """
        self._clear_history()
        if state is None or state.png_path is None:
            return

        png_path = str(state.png_path)
        self._history_png = png_path
        # Snapshot current bytes now (cheap, local file) for the diff "after".
        try:
            self._current_png_bytes = Path(png_path).read_bytes()
        except OSError:
            self._current_png_bytes = b""

        worker = _HistoryWorker(png_path)
        worker.signals.ready.connect(self._on_history_ready)
        self._pool.start(worker)

    def _fetch_history(self, png_path) -> list[git_history.Commit]:
        """Synchronous history fetch (for tests / direct callers).

        Thin pass-through to :func:`git_history.history`; the UI path uses the
        off-thread worker instead. Never raises.
        """
        return git_history.history(str(png_path))

    def _on_history_ready(self, png_path: str, commits) -> None:
        """Main-thread slot: fill the commit list from a worker result.

        Ignores stale results whose ``png_path`` no longer matches the current
        selection (the user switched states while git was running).
        """
        if png_path != self._history_png:
            return
        self._populate_commits(commits)

    def _populate_commits(self, commits) -> None:
        """Fill the commit list widget + status from a commit list."""
        self._commits = list(commits)
        self._commit_list.blockSignals(True)
        self._commit_list.clear()
        for commit in self._commits:
            short = commit.sha[:8]
            date = commit.date[:10] if commit.date else ""
            self._commit_list.addItem(
                QListWidgetItem(f"{short}  {date}  {commit.subject}")
            )
        self._commit_list.blockSignals(False)

        self._has_history = bool(self._commits)
        if self._has_history:
            self._history_status.setText(f"{len(self._commits)} commit(s).")
        else:
            self._history_status.setText(NO_HISTORY_TEXT)
            self._hist_old_label.clear()
            self._diff_count_label.setText("")

    def select_commit(self, index: int) -> None:
        """Select commit ``index`` and render it (drives the preview/diff)."""
        if 0 <= index < len(self._commits):
            self._commit_list.setCurrentRow(index)

    def _on_commit_changed(self, row: int) -> None:
        """Fetch the chosen commit's blob OFF the UI thread, then render it."""
        if not (0 <= row < len(self._commits)) or self._history_png is None:
            self._historical_bytes = b""
            self._diff_result = None
            self._hist_old_label.clear()
            self._diff_count_label.setText("")
            return
        sha = self._commits[row].sha
        worker = _BlobWorker(sha, self._history_png)
        worker.signals.ready.connect(self._on_blob_ready)
        self._pool.start(worker)

    def _on_blob_ready(self, png_path: str, sha: str, data) -> None:
        """Main-thread slot: store the historical bytes and render preview/diff.

        Ignores stale results for a since-changed selection.
        """
        if png_path != self._history_png:
            return
        self._historical_bytes = bytes(data) if data else b""
        self._render_history_preview()

    def _render_history_preview(self) -> None:
        """Render current + historical (or diff highlight) previews.

        Always shows the current version on the left. The right side shows the
        historical version, or -- when Diff is toggled on -- the magenta change
        highlight plus a changed-pixel count/percent label.
        """
        # Current (left).
        if self._current_png_bytes:
            try:
                cur_img = diff.render_blob(self._current_png_bytes)
                self._hist_current_label.setPixmap(_pil_to_qpixmap(cur_img))
            except Exception:  # noqa: BLE001 - preview best-effort
                self._hist_current_label.clear()
        else:
            self._hist_current_label.clear()

        if not self._historical_bytes:
            self._hist_old_label.clear()
            self._diff_result = None
            self._diff_count_label.setText("")
            return

        if self._diff_on:
            self._compute_and_show_diff()
        else:
            self._diff_result = None
            self._diff_count_label.setText("")
            try:
                old_img = diff.render_blob(self._historical_bytes)
                self._hist_old_label.setPixmap(_pil_to_qpixmap(old_img))
            except Exception:  # noqa: BLE001 - preview best-effort
                self._hist_old_label.clear()

    def _compute_and_show_diff(self) -> None:
        """Compute ``diff.diff_pair`` (historical=old, current=new) and show it."""
        try:
            result = diff.diff_pair(self._historical_bytes, self._current_png_bytes)
        except Exception:  # noqa: BLE001 - diff best-effort
            self._diff_result = None
            self._diff_count_label.setText("Diff unavailable.")
            self._hist_old_label.clear()
            return
        self._diff_result = result
        self._hist_old_label.setPixmap(_pil_to_qpixmap(result.diff_img))
        self._diff_count_label.setText(
            f"{result.changed} px changed ({result.percent:.1f}%)."
        )

    def _on_diff_toggled(self, checked: bool) -> None:
        self._diff_on = bool(checked)
        self._render_history_preview()

    def _clear_history(self) -> None:
        """Reset the history panel to the empty / "no history yet" state."""
        self._commits = []
        self._history_png = None
        self._current_png_bytes = b""
        self._historical_bytes = b""
        self._diff_result = None
        self._has_history = False
        self._commit_list.blockSignals(True)
        self._commit_list.clear()
        self._commit_list.blockSignals(False)
        self._history_status.setText(NO_HISTORY_TEXT)
        self._hist_current_label.clear()
        self._hist_old_label.clear()
        self._diff_count_label.setText("")

    # ------------------------------------------------------------------ #
    # Public accessors (tests)
    # ------------------------------------------------------------------ #
    def current_state(self) -> rsi_reader.State | None:
        """The currently selected :class:`rsi_reader.State` (or ``None``)."""
        return self._state

    def current_direction(self) -> int:
        """Selected direction index (defaults to 0 when nothing is chosen)."""
        idx = self._dir_combo.currentIndex()
        return idx if idx >= 0 else 0

    def displayed_pixmap(self) -> QPixmap | None:
        """The ``QPixmap`` currently shown (post-zoom), or ``None``."""
        return self._displayed

    @property
    def is_playing(self) -> bool:
        """True while the animation timer is running."""
        return self._timer.isActive()

    def confirm_enabled(self) -> bool:
        """Whether the ``Confirm`` button is currently enabled (gate state)."""
        return self._confirm_btn.isEnabled()

    def last_check(self) -> upload.UploadCheck | None:
        """The most recent :class:`upload.UploadCheck` from a candidate feed."""
        return self._last_check

    # ---- history accessors ------------------------------------------- #
    def history_count(self) -> int:
        """Number of commits currently listed for the selected state's PNG."""
        return len(self._commits)

    def has_history(self) -> bool:
        """True when the selected state's PNG has at least one commit."""
        return self._has_history

    def history_status_text(self) -> str:
        """The history status label text (``NO_HISTORY_TEXT`` when empty)."""
        return self._history_status.text()

    def selected_commit(self) -> git_history.Commit | None:
        """The currently selected :class:`git_history.Commit`, or ``None``."""
        row = self._commit_list.currentRow()
        if 0 <= row < len(self._commits):
            return self._commits[row]
        return None

    def historical_pixmap(self) -> QPixmap | None:
        """The pixmap shown for the selected commit (post-render), or ``None``.

        With Diff off this is the historical version; with Diff on it is the
        magenta change-highlight image.
        """
        pm = self._hist_old_label.pixmap()
        if pm is None or pm.isNull():
            return None
        return pm

    def current_diff_result(self) -> diff.DiffResult | None:
        """The :class:`diff.DiffResult` when Diff is toggled on, else ``None``."""
        return self._diff_result

    def diff_changed_count(self) -> int:
        """Changed-pixel count of the current diff (0 when no diff computed)."""
        return self._diff_result.changed if self._diff_result is not None else 0
