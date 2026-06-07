"""Embedded DMI -> RSI converter tab.

Wraps the bundled :mod:`sprite_manager.dmi_convert` converter behind a Qt widget.
The single hard rule enforced here is the OUTPUT-PATH GUARD: conversion output
must land in a staging directory and must never be written inside
``Resources/Textures`` (the live asset tree). The guard is a pure function
(:func:`is_output_path_safe`) so it is trivially unit-testable, and
:meth:`ConverterTab.run_conversion` refuses to run when the guard rejects the
chosen output directory.

Per-file conversion errors are surfaced via ``ConvertReport.errors`` and are
never fatal (``convert_tree`` isolates them).
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from sprite_manager import paths, rsi_reader, thumbnails
from sprite_manager.dmi_convert import convert as sw_cli
from sprite_manager.dmi_convert import dmi_to_rsi as sw_dmi

ConvertReport = sw_cli.ConvertReport
DEFAULT_LICENSE = sw_cli.DEFAULT_LICENSE
DEFAULT_COPYRIGHT = sw_cli.DEFAULT_COPYRIGHT

# (Output dir has no hardcoded default; the user picks a staging folder, and
# the OUTPUT-PATH GUARD blocks any path inside Resources/Textures.)


def is_output_path_safe(out_dir, textures_root) -> bool:
    """Return ``True`` only when ``out_dir`` is safe to write converter output.

    Unsafe (returns ``False``) when ``out_dir`` resolves to the live textures
    tree, a subdirectory of it, or an ancestor that contains it. Everything
    else (a staging folder, a temp dir) is safe. Comparison is on *resolved*
    paths so ``..`` / symlinks / case differences cannot sneak past the guard.
    """
    out = Path(out_dir).resolve()
    tex = Path(textures_root).resolve()
    if out == tex:
        return False
    # out_dir is inside the textures tree -> block.
    try:
        out.relative_to(tex)
        return False
    except ValueError:
        pass
    # out_dir is an ancestor that contains the textures tree -> block.
    try:
        tex.relative_to(out)
        return False
    except ValueError:
        pass
    return True


class _ConvertSignals(QObject):
    """Signal holder for the off-thread worker (QRunnable is not a QObject)."""

    finished = Signal(object)  # ConvertReport
    failed = Signal(str)


class _ConvertWorker(QRunnable):
    """Runs the synchronous convert core off the UI thread."""

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self.signals = _ConvertSignals()

    def run(self) -> None:  # pragma: no cover - threaded path
        try:
            report = self._fn(*self._args, **self._kwargs)
            self.signals.finished.emit(report)
        except Exception as exc:  # noqa: BLE001 - never let the pool swallow/crash
            self.signals.failed.emit(str(exc))


class ConverterTab(QWidget):
    """Embedded DMI -> RSI converter UI.

    Pick a single ``.dmi`` file *or* a source folder, choose a staging output
    directory, edit license/copyright, then convert. The output-path guard
    blocks any attempt to write into the live ``Resources/Textures`` tree.
    """

    conversion_finished = Signal(object)  # ConvertReport

    def __init__(self, parent=None, *, textures_root=None, pool=None):
        super().__init__(parent)
        # Resolve the live textures tree once (for the guard). Tolerate absence.
        if textures_root is not None:
            self._textures_root = Path(textures_root)
        else:
            try:
                self._textures_root = paths.textures_root()
            except FileNotFoundError:
                self._textures_root = None
        self._pool = pool or QThreadPool.globalInstance()
        self._dmi_path: Path | None = None
        self._src_dir: Path | None = None
        self._last_report: ConvertReport | None = None
        self._build_ui()

    # -- UI construction ---------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Source: single file XOR folder.
        src_row = QHBoxLayout()
        self._pick_file_btn = QPushButton("Pick .dmi file...")
        self._pick_file_btn.clicked.connect(self._on_pick_file)
        self._pick_folder_btn = QPushButton("Pick source folder...")
        self._pick_folder_btn.clicked.connect(self._on_pick_folder)
        self._src_label = QLabel("(no source selected)")
        src_row.addWidget(self._pick_file_btn)
        src_row.addWidget(self._pick_folder_btn)
        src_row.addWidget(self._src_label, 1)
        root.addLayout(src_row)

        # Output dir (no hardcoded default; user picks a staging folder).
        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("Output dir:"))
        self._out_edit = QLineEdit()
        self._out_edit.setPlaceholderText("Choose a staging folder (not inside Resources/Textures)")
        out_row.addWidget(self._out_edit, 1)
        self._pick_out_btn = QPushButton("Browse...")
        self._pick_out_btn.clicked.connect(self._on_pick_out)
        out_row.addWidget(self._pick_out_btn)
        root.addLayout(out_row)

        # License + copyright.
        lic_row = QHBoxLayout()
        lic_row.addWidget(QLabel("License:"))
        self._license_edit = QLineEdit(DEFAULT_LICENSE)
        lic_row.addWidget(self._license_edit, 1)
        root.addLayout(lic_row)

        cr_row = QHBoxLayout()
        cr_row.addWidget(QLabel("Copyright:"))
        self._copyright_edit = QLineEdit(DEFAULT_COPYRIGHT)
        cr_row.addWidget(self._copyright_edit, 1)
        root.addLayout(cr_row)

        # Convert + report.
        self._convert_btn = QPushButton("Convert")
        self._convert_btn.clicked.connect(self.start_conversion)
        root.addWidget(self._convert_btn)

        self._report_view = QTextEdit()
        self._report_view.setReadOnly(True)
        root.addWidget(self._report_view, 1)

        self._preview_label = QLabel("(no preview)")
        self._preview_label.setAlignment(Qt.AlignCenter)
        root.addWidget(self._preview_label)

    # -- source selection (mutually exclusive) -----------------------------
    def _on_pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Pick .dmi", "", "DMI (*.dmi)")
        if path:
            self.set_source_file(Path(path))

    def _on_pick_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Pick source folder")
        if path:
            self.set_source_folder(Path(path))

    def _on_pick_out(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Pick output dir")
        if path:
            self._out_edit.setText(path)

    def set_source_file(self, dmi_path: Path) -> None:
        self._dmi_path = Path(dmi_path)
        self._src_dir = None
        self._src_label.setText(f"File: {self._dmi_path}")

    def set_source_folder(self, src_dir: Path) -> None:
        self._src_dir = Path(src_dir)
        self._dmi_path = None
        self._src_label.setText(f"Folder: {self._src_dir}")

    # -- accessors for tests/host -----------------------------------------
    @property
    def output_dir(self) -> Path:
        return Path(self._out_edit.text().strip())

    @property
    def license_text(self) -> str:
        return self._license_edit.text()

    @property
    def copyright_text(self) -> str:
        return self._copyright_edit.text()

    @property
    def last_report(self) -> ConvertReport | None:
        return self._last_report

    def is_output_safe(self) -> bool:
        """Guard check against the live textures tree (None root == always safe)."""
        if self._textures_root is None:
            return True
        return is_output_path_safe(self.output_dir, self._textures_root)

    # -- synchronous conversion core (tests invoke this directly) ----------
    def run_conversion(self) -> ConvertReport:
        """Perform the conversion using current field values, synchronously.

        Returns a :class:`ConvertReport`. Raises ``ValueError`` if no source is
        selected or if the output-path guard rejects the destination (the guard
        fires BEFORE any conversion runs, so nothing is written on refusal).
        """
        out_dir = self.output_dir
        if not self._out_edit.text().strip():
            raise ValueError("Choose an output (staging) directory first.")
        if not self.is_output_safe():
            raise ValueError(
                "Refusing to convert: output dir is inside Resources/Textures. "
                "Choose a staging directory instead."
            )

        if self._dmi_path is not None:
            target = out_dir / (self._dmi_path.stem + ".rsi")
            report = ConvertReport()
            try:
                sw_dmi.convert_dmi_to_rsi(
                    self._dmi_path,
                    target,
                    copyright_text=self.copyright_text,
                    license_text=self.license_text,
                )
                report.converted += 1
            except Exception as exc:  # noqa: BLE001 - surface, don't crash
                report.errored += 1
                report.errors.append(f"{self._dmi_path}: {exc}")
        elif self._src_dir is not None:
            report = sw_cli.convert_tree(
                self._src_dir,
                out_dir,
                copyright_text=self.copyright_text,
                license_text=self.license_text,
            )
        else:
            raise ValueError("No source selected (pick a .dmi file or a folder).")

        self._last_report = report
        return report

    # -- async wrapper + UI refresh ---------------------------------------
    def start_conversion(self) -> None:
        """Kick off conversion off the UI thread; refuse early if unsafe."""
        if not self.is_output_safe():
            self._report_view.setPlainText(
                "Refusing to convert: output dir is inside Resources/Textures.\n"
                "Choose a staging directory instead."
            )
            return
        worker = _ConvertWorker(self.run_conversion)
        worker.signals.finished.connect(self._on_convert_finished)
        worker.signals.failed.connect(self._on_convert_failed)
        self._pool.start(worker)

    def _on_convert_finished(self, report: ConvertReport) -> None:
        self._last_report = report
        self._render_report(report)
        self._preview_first_rsi()
        self.conversion_finished.emit(report)

    def _on_convert_failed(self, message: str) -> None:
        self._report_view.setPlainText(f"Conversion failed: {message}")

    def _render_report(self, report: ConvertReport) -> None:
        lines = [
            f"Converted: {report.converted}",
            f"Skipped:   {report.skipped}",
            f"Errored:   {report.errored}",
        ]
        if report.errors:
            lines.append("")
            lines.append("Errors:")
            lines.extend(f"  {e}" for e in report.errors)
        self._report_view.setPlainText("\n".join(lines))

    def _preview_first_rsi(self) -> None:
        """Show a thumbnail of the first produced .rsi, if any."""
        first = self._find_first_rsi(self.output_dir)
        if first is None:
            self._preview_label.setText("(no preview)")
            return
        try:
            rsi_reader.read_meta(first)  # validate it parses
            pixmap = thumbnails.thumb_for(str(first), size=64)
            self._preview_label.setPixmap(pixmap)
        except Exception:  # noqa: BLE001 - preview is best-effort
            self._preview_label.setText(f"(preview failed: {first.name})")

    @staticmethod
    def _find_first_rsi(out_dir: Path) -> Path | None:
        out_dir = Path(out_dir)
        if not out_dir.exists():
            return None
        for meta in sorted(out_dir.rglob("meta.json")):
            parent = meta.parent
            if parent.is_dir() and parent.name.endswith(".rsi"):
                return parent
        return None
