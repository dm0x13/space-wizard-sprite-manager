"""Browse UI: folder tree + virtualized thumbnail grid for the Sprite Manager.

This module owns the central browse experience. It imports Qt (like
:mod:`sprite_manager.app`) but delegates ALL heavy work to the pure-logic
services:

- :class:`sprite_manager.index.SpriteIndex` supplies the rows (one per ``.rsi``).
- :class:`sprite_manager.thumbnails.ThumbWorker` renders thumbnails OFF the UI
  thread on a :class:`QThreadPool`; the model never renders synchronously in
  ``data()``.

Public surface:

- ``SpriteListModel(QAbstractListModel)`` -- DisplayRole = sprite name,
  DecorationRole = a lazily-dispatched thumbnail (placeholder until ready).
- ``BrowseWidget(QWidget)`` -- a ``QSplitter`` with a left folder ``QTreeView``
  and a right ``QListView`` in IconMode. Key methods:
    * ``set_index(index, textures_root)``  -- attach data source + abs root.
    * ``reload()``                         -- (re)build the grid model.
    * ``filter_by_dir(prefix)``            -- restrict grid to a dir subtree.
    * ``build_index_async(textures_root, progress_cb=None, done_cb=None)``
                                           -- off-thread index build/refresh.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    QPoint,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QProcess,
    Signal,
    Slot,
)
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QListView,
    QMenu,
    QSplitter,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from sprite_manager import thumbnails

logger = logging.getLogger(__name__)

THUMB_SIZE = thumbnails.DEFAULT_SIZE
_GRID_PADDING = 24  # extra room around the icon for the label

# Custom role exposing the underlying index Row to consumers.
RowRole = int(Qt.UserRole) + 1

# Search debounce (ms): a single-shot QTimer coalesces keystrokes into one query.
SEARCH_DEBOUNCE_MS = 200

# Sort combo entries -> index.query() sort_key. Order matches the combo items.
_SORT_ITEMS = (("Name", "name"), ("Date modified", "date"), ("Size", "size"))


# --------------------------------------------------------------------------- #
# List model -- lazy, virtualized thumbnails
# --------------------------------------------------------------------------- #
class SpriteListModel(QAbstractListModel):
    """A list model over ``index.Row`` results with lazy thumbnails.

    ``data()`` is cheap and NON-blocking:

    - ``DisplayRole``  -> the sprite name.
    - ``DecorationRole`` -> a cached ``QPixmap`` if rendered; otherwise a
      placeholder is returned immediately and a :class:`ThumbWorker` is
      dispatched to the thread pool. When the worker's ``ready`` signal fires,
      the pixmap is cached and ``dataChanged`` is emitted for that one row so
      the view repaints just that cell.

    Pixmaps are cached per ``rsi_path`` in-memory. A worker is dispatched at
    most once per row (``_requested`` guards re-dispatch), so scrolling back and
    forth does not flood the pool.
    """

    def __init__(self, textures_root, rows=None, *, thumb_size=THUMB_SIZE,
                 pool=None, cache_dir=None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._textures_root = Path(textures_root) if textures_root is not None else None
        self._rows: list = list(rows) if rows else []
        self._thumb_size = thumb_size
        self._pool = pool or QThreadPool.globalInstance()
        self._cache_dir = cache_dir
        self._pixmaps: dict[str, object] = {}
        self._requested: set[str] = set()
        self._placeholder = thumbnails._placeholder(thumb_size)

    # -- data plumbing -----------------------------------------------------
    def set_rows(self, rows) -> None:
        """Replace the row set (full model reset). Clears the request guard."""
        self.beginResetModel()
        self._rows = list(rows) if rows else []
        # Keep already-rendered pixmaps (content-addressed by rsi_path); just
        # reset the per-session request guard so re-shown rows can re-dispatch.
        self._requested.clear()
        self.endResetModel()

    def row_at(self, row: int):
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex, role: int = int(Qt.DisplayRole)):  # noqa: N802
        if not index.isValid():
            return None
        row = self.row_at(index.row())
        if row is None:
            return None

        if role == int(Qt.DisplayRole):
            return row.name
        if role == RowRole:
            return row
        if role == int(Qt.ToolTipRole):
            return row.rsi_path
        if role == int(Qt.DecorationRole):
            return self._decoration(index, row)
        return None

    # -- lazy thumbnail dispatch ------------------------------------------
    def _decoration(self, index: QModelIndex, row):
        cached = self._pixmaps.get(row.rsi_path)
        if cached is not None:
            return cached
        # Dispatch a render exactly once per row; return placeholder meanwhile.
        if row.rsi_path not in self._requested:
            self._requested.add(row.rsi_path)
            self._dispatch_thumb(row)
        return self._placeholder

    def _dispatch_thumb(self, row) -> None:
        if self._textures_root is None:
            return
        abs_rsi = (self._textures_root / row.rsi_path).as_posix()
        worker = thumbnails.ThumbWorker(
            abs_rsi,
            size=self._thumb_size,
            cache_dir=self._cache_dir,
            on_ready=self._on_thumb_ready,
        )
        # Remember which model row this abs path maps to for the update.
        self._pool.start(worker)

    @Slot(str, object)
    def _on_thumb_ready(self, abs_rsi: str, pixmap) -> None:
        """Cache the finished pixmap and repaint just its row."""
        if self._textures_root is None:
            return
        root_posix = self._textures_root.as_posix().rstrip("/") + "/"
        rel = abs_rsi
        if abs_rsi.startswith(root_posix):
            rel = abs_rsi[len(root_posix):]
        self._pixmaps[rel] = pixmap
        # Locate the row (linear scan is fine; result sets are page-sized).
        for r, row in enumerate(self._rows):
            if row.rsi_path == rel:
                idx = self.index(r, 0)
                self.dataChanged.emit(idx, idx, [int(Qt.DecorationRole)])
                break

    def invalidate(self, rsi_path: str) -> None:
        """Drop the cached thumbnail for ``rsi_path`` and repaint its row.

        Used after a sprite's PNG is replaced so the grid re-renders
        the new bytes: the in-memory pixmap and the per-session request guard
        are cleared, then ``dataChanged`` triggers a fresh lazy dispatch.
        """
        self._pixmaps.pop(rsi_path, None)
        self._requested.discard(rsi_path)
        for r, row in enumerate(self._rows):
            if row.rsi_path == rsi_path:
                idx = self.index(r, 0)
                self.dataChanged.emit(idx, idx, [int(Qt.DecorationRole)])
                break

    # -- introspection helpers (used by tests) -----------------------------
    @property
    def requested_paths(self) -> set[str]:
        return set(self._requested)


# --------------------------------------------------------------------------- #
# Folder tree
# --------------------------------------------------------------------------- #
# DirRole stores the posix-relative dir prefix on each tree node so selection
# can re-query the grid with a subtree filter.
DirRole = int(Qt.UserRole) + 1
_ROOT_LABEL = "Textures"


def build_folder_model(rows) -> QStandardItemModel:
    """Build a tree model from the distinct ``dir`` values across ``rows``.

    Each node carries its full posix-relative dir prefix in :data:`DirRole`.
    The synthetic root node has an empty prefix (== "everything").
    """
    model = QStandardItemModel()
    root_item = QStandardItem(_ROOT_LABEL)
    root_item.setEditable(False)
    root_item.setData("", DirRole)
    model.appendRow(root_item)

    # Map of posix prefix -> QStandardItem, so each segment is created once.
    nodes: dict[str, QStandardItem] = {"": root_item}
    dirs = sorted({(r.dir or "") for r in rows})
    for d in dirs:
        if not d:
            continue
        parts = d.split("/")
        prefix = ""
        parent = root_item
        for part in parts:
            prefix = f"{prefix}/{part}" if prefix else part
            node = nodes.get(prefix)
            if node is None:
                node = QStandardItem(part)
                node.setEditable(False)
                node.setData(prefix, DirRole)
                parent.appendRow(node)
                nodes[prefix] = node
            parent = node
    return model


# --------------------------------------------------------------------------- #
# Off-thread index build/refresh worker
# --------------------------------------------------------------------------- #
class IndexBuildSignals(QObject):
    """Signal holder for :class:`IndexBuildWorker` (a QRunnable is no QObject)."""

    progress = Signal(int, int)        # (done, total)
    finished = Signal(int)             # total rows after build/refresh
    failed = Signal(str)               # error text


class IndexBuildWorker(QRunnable):
    """Run :meth:`SpriteIndex.build_index` off the UI thread.

    Progress is forwarded through ``signals.progress(done, total)``; ``finished``
    fires with the row total on success, ``failed`` with the error string on
    any exception. The UI thread connects to these and never blocks.
    """

    def __init__(self, sprite_index, textures_root, mode: str = "ss14") -> None:
        super().__init__()
        self._index = sprite_index
        self._textures_root = Path(textures_root)
        self._mode = mode
        self.signals = IndexBuildSignals()

    @Slot()
    def run(self) -> None:  # noqa: D401 -- QRunnable entry point
        try:
            total = self._index.build_index(
                self._textures_root, progress_cb=self.signals.progress.emit,
                mode=self._mode,
            )
            self.signals.finished.emit(int(total))
        except Exception as exc:  # noqa: BLE001 -- report, never crash the pool
            logger.exception("Index build failed for %s", self._textures_root)
            self.signals.failed.emit(str(exc))


# --------------------------------------------------------------------------- #
# Browse widget -- splitter (folder tree | thumbnail grid)
# --------------------------------------------------------------------------- #
class BrowseWidget(QWidget):
    """Folder tree on the left, virtualized thumbnail grid on the right.

    Wiring contract (for ``app.py``):

    - ``set_index(sprite_index, textures_root)`` attaches the data source and
      the ABSOLUTE textures root (needed to reconstruct ``.rsi`` paths for the
      thumbnail workers).
    - ``reload()`` re-queries the index and rebuilds both the grid model and the
      folder tree.
    - ``filter_by_dir(prefix)`` restricts the grid to a dir subtree (client-side
      ``row.dir`` prefix match over a fresh query).
    - ``build_index_async(textures_root, progress_cb, done_cb)`` runs the index
      build off-thread; progress/done callbacks fire on the UI thread.
    """

    # Emitted after every grid reload with the current visible row count, so the
    # app status bar can show "N sprites".
    count_changed = Signal(int)

    # Emitted when a grid sprite is activated/selected (click or keyboard), with
    # the rsi_path (posix-relative). The host loads it into the DetailView.
    sprite_activated = Signal(str)

    def __init__(self, parent: QWidget | None = None, *, pool=None, cache_dir=None) -> None:
        super().__init__(parent)
        self._index = None
        self._textures_root = None
        self._pool = pool or QThreadPool.globalInstance()
        self._cache_dir = cache_dir
        self._active_prefix = ""
        # Favorites-only filter: when on, restrict to favorited rsi_paths
        # read through a host-supplied getter.
        self._favorites_only = False
        self._build_done_cb = None
        self._favorites_getter = None
        # Search + sort state (server-side filter/sort composed into one query).
        self._filter_text = ""
        self._sort_key = "name"
        self._sort_dir = "asc"

        self._splitter = QSplitter(Qt.Horizontal, self)

        self._tree = QTreeView(self._splitter)
        self._tree.setHeaderHidden(True)
        self._tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._folder_model = QStandardItemModel(self._tree)
        self._tree.setModel(self._folder_model)

        self._list = QListView(self._splitter)
        self._list.setViewMode(QListView.IconMode)
        self._list.setUniformItemSizes(True)
        self._list.setLayoutMode(QListView.Batched)
        self._list.setResizeMode(QListView.Adjust)
        self._list.setMovement(QListView.Static)
        self._list.setSpacing(8)
        self._list.setIconSize(QSize(THUMB_SIZE, THUMB_SIZE))
        self._list.setGridSize(QSize(THUMB_SIZE + _GRID_PADDING, THUMB_SIZE + _GRID_PADDING))
        self._list_model = SpriteListModel(
            None, [], pool=self._pool, cache_dir=self._cache_dir, parent=self
        )
        self._list.setModel(self._list_model)
        # Selection/activation -> emit sprite_activated(rsi_path) for the host.
        self._list.clicked.connect(self._on_grid_index)
        self._list.activated.connect(self._on_grid_index)
        # Right-click context menu (Open in Explorer).
        self._list.setContextMenuPolicy(Qt.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._on_grid_context_menu)

        self._splitter.addWidget(self._tree)
        self._splitter.addWidget(self._list)
        self._splitter.setStretchFactor(0, 1)
        self._splitter.setStretchFactor(1, 4)

        # -- toolbar: search box + sort combo + asc/desc toggle --------------
        self._search = QLineEdit(self)
        self._search.setPlaceholderText("Search sprites...")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._on_search_text_changed)

        # Debounce: coalesce rapid keystrokes into a single re-query.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._on_search_debounced)

        self._sort = QComboBox(self)
        for label, _key in _SORT_ITEMS:
            self._sort.addItem(label)
        self._sort.currentIndexChanged.connect(self._on_sort_changed)

        self._sort_dir_btn = QToolButton(self)
        self._sort_dir_btn.setCheckable(True)
        self._sort_dir_btn.setText("Asc")  # unchecked == ascending
        self._sort_dir_btn.setToolTip("Toggle ascending/descending sort")
        self._sort_dir_btn.toggled.connect(self._on_sort_dir_toggled)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(4, 4, 4, 0)
        toolbar.addWidget(self._search, 1)
        toolbar.addWidget(self._sort)
        toolbar.addWidget(self._sort_dir_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(toolbar)
        layout.addWidget(self._splitter)

    # -- public API --------------------------------------------------------
    def set_index(self, sprite_index, textures_root) -> None:
        """Attach the index + absolute textures root and load the model."""
        self._index = sprite_index
        self._textures_root = Path(textures_root) if textures_root is not None else None
        self._list_model = SpriteListModel(
            self._textures_root, [], pool=self._pool,
            cache_dir=self._cache_dir, parent=self,
        )
        self._list.setModel(self._list_model)
        self._list.clicked.connect(self._on_grid_index)
        self._list.activated.connect(self._on_grid_index)
        self.reload()

    @property
    def textures_root(self):
        """Absolute textures root (or ``None`` before ``set_index``)."""
        return self._textures_root

    @Slot(QModelIndex)
    def _on_grid_index(self, index: QModelIndex) -> None:
        """Translate a grid click/activation into ``sprite_activated``."""
        if not index.isValid():
            return
        row = self._list_model.row_at(index.row())
        if row is not None:
            self.sprite_activated.emit(row.rsi_path)

    @Slot(QPoint)
    def _on_grid_context_menu(self, pos: QPoint) -> None:
        """Right-click on a grid cell -> 'Open in Explorer' for that .rsi dir."""
        index = self._list.indexAt(pos)
        if not index.isValid():
            return
        row = self._list_model.row_at(index.row())
        if row is None or self._textures_root is None:
            return
        rsi_abs = (self._textures_root / row.rsi_path)
        menu = QMenu(self._list)
        act_open = menu.addAction("Open in Explorer")
        chosen = menu.exec(self._list.viewport().mapToGlobal(pos))
        if chosen is act_open:
            self.open_in_explorer(rsi_abs)

    def open_in_explorer(self, target) -> bool:
        """Reveal ``target`` in the OS file manager (selecting it when possible).

        On Windows uses ``explorer /select,<path>`` so the .rsi folder is shown
        highlighted inside its parent. Falls back to opening the containing dir
        on other platforms. Returns True if a launcher was started. Never raises.
        """
        p = Path(target)
        try:
            if sys.platform == "win32":
                # /select, reveals the item highlighted in its parent folder.
                return QProcess.startDetached("explorer", ["/select,", str(p)])
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            folder = p if p.is_dir() else p.parent
            return QProcess.startDetached(opener, [str(folder)])
        except Exception as exc:  # noqa: BLE001 - revealing must never crash the UI
            logger.warning("Could not open %s in file manager: %s", p, exc)
            return False

    def select_first(self) -> str | None:
        """Select + activate the first grid row (if any). Returns its rsi_path.

        Drives the same path a user click would, so the host loads it into the
        DetailView. Used by tests and by "restore last selection" on startup.
        """
        if self._list_model.rowCount() == 0:
            return None
        idx = self._list_model.index(0, 0)
        self._list.setCurrentIndex(idx)
        row = self._list_model.row_at(0)
        if row is not None:
            self.sprite_activated.emit(row.rsi_path)
            return row.rsi_path
        return None

    def refresh_sprite(self, rsi_path: str) -> None:
        """Invalidate one grid thumbnail so it re-renders (after an upload)."""
        self._list_model.invalidate(rsi_path)

    def focus_search(self) -> None:
        """Give keyboard focus to the search box (Ctrl+F hotkey target)."""
        self._search.setFocus()
        self._search.selectAll()

    def set_favorites_source(self, favorites_getter) -> None:
        """Register a callable returning the current favorites list.

        When favorites mode is on (:meth:`show_favorites`), the grid is filtered
        to rows whose ``rsi_path`` is in this set. The host owns persistence;
        the widget just reads through this getter at query time.
        """
        self._favorites_getter = favorites_getter

    def show_favorites(self, on: bool) -> None:
        """Toggle the favorites-only filter over the current query result."""
        self._favorites_only = bool(on)
        if self._index is not None:
            self._apply_filter(self._query_rows())

    def set_sort(self, sort_key: str, sort_dir: str) -> None:
        """Set sort key/dir programmatically (syncs the toolbar controls).

        Used by the host to restore the persisted sort. Re-queries when an
        index is attached. Combo/toggle signals are blocked so this does not
        re-trigger duplicate queries.
        """
        keys = [k for _label, k in _SORT_ITEMS]
        if sort_key in keys:
            self._sort_key = sort_key
            self._sort.blockSignals(True)
            self._sort.setCurrentIndex(keys.index(sort_key))
            self._sort.blockSignals(False)
        self._sort_dir = "desc" if sort_dir == "desc" else "asc"
        self._sort_dir_btn.blockSignals(True)
        self._sort_dir_btn.setChecked(self._sort_dir == "desc")
        self._sort_dir_btn.setText("Desc" if self._sort_dir == "desc" else "Asc")
        self._sort_dir_btn.blockSignals(False)
        if self._index is not None:
            self._apply_filter(self._query_rows())

    @property
    def model(self) -> SpriteListModel:
        return self._list_model

    @property
    def folder_model(self) -> QStandardItemModel:
        return self._folder_model

    def reload(self) -> None:
        """Re-query the index, rebuild the folder tree and the grid model."""
        if self._index is None:
            self._list_model.set_rows([])
            self._emit_count()
            self._folder_model = QStandardItemModel(self._tree)
            self._tree.setModel(self._folder_model)
            return
        # Folder tree spans the WHOLE index (unfiltered), so dirs never vanish
        # while a search term is active.
        all_rows = self._index.query()
        self._folder_model = build_folder_model(all_rows)
        self._tree.setModel(self._folder_model)
        self._tree.expandToDepth(0)
        sel = self._tree.selectionModel()
        if sel is not None:
            sel.currentChanged.connect(self._on_tree_selection)
        self._active_prefix = ""
        self._apply_filter(self._query_rows())

    def filter_by_dir(self, prefix: str) -> None:
        """Restrict the grid to rows whose ``dir`` is under ``prefix``.

        An empty prefix shows everything. The dir-subtree match is client-side
        (the index's server-side filter is name-only); it runs over the rows
        already reduced by the server-side search + sort query.
        """
        if self._index is None:
            return
        self._active_prefix = prefix or ""
        self._apply_filter(self._query_rows())

    def _query_rows(self):
        """One composed server-side query: search filter + sort key/dir."""
        if self._index is None:
            return []
        return self._index.query(
            filter_text=self._filter_text or None,
            sort_key=self._sort_key,
            sort_dir=self._sort_dir,
        )

    def _apply_filter(self, rows) -> None:
        prefix = self._active_prefix
        if not prefix:
            filtered = rows
        else:
            filtered = [
                r for r in rows
                if (r.dir or "") == prefix or (r.dir or "").startswith(prefix + "/")
            ]
        if self._favorites_only and self._favorites_getter is not None:
            favset = set(self._favorites_getter() or ())
            filtered = [r for r in filtered if r.rsi_path in favset]
        self._list_model.set_rows(filtered)
        self._list.scrollToTop()
        self._emit_count()

    def _emit_count(self) -> None:
        """Emit the current visible row count for the status bar."""
        self.count_changed.emit(self._list_model.rowCount())

    @property
    def row_count(self) -> int:
        """Current number of rows shown in the grid (after filter+sort)."""
        return self._list_model.rowCount()

    # -- search + sort slots ----------------------------------------------
    @Slot(str)
    def _on_search_text_changed(self, _text: str) -> None:
        # Restart the single-shot debounce; the actual re-query fires on timeout.
        self._search_timer.start()

    @Slot()
    def _on_search_debounced(self) -> None:
        self._filter_text = self._search.text().strip()
        if self._index is not None:
            self._apply_filter(self._query_rows())

    @Slot(int)
    def _on_sort_changed(self, idx: int) -> None:
        if 0 <= idx < len(_SORT_ITEMS):
            self._sort_key = _SORT_ITEMS[idx][1]
        if self._index is not None:
            self._apply_filter(self._query_rows())

    @Slot(bool)
    def _on_sort_dir_toggled(self, checked: bool) -> None:
        self._sort_dir = "desc" if checked else "asc"
        self._sort_dir_btn.setText("Desc" if checked else "Asc")
        if self._index is not None:
            self._apply_filter(self._query_rows())

    @Slot(QModelIndex, QModelIndex)
    def _on_tree_selection(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if not current.isValid():
            return
        prefix = current.data(DirRole)
        self.filter_by_dir(prefix or "")

    def build_index_async(self, textures_root, progress_cb=None, done_cb=None,
                          error_cb=None, mode: str = "ss14") -> IndexBuildWorker | None:
        """Build/refresh the index off the UI thread, then reload the grid.

        ``mode`` selects the sprite format (``ss14`` / ``byond``).
        ``progress_cb(done, total)`` and ``error_cb(msg)`` are optional. On
        success the grid is reloaded on the UI thread and ``done_cb(total)`` is
        called. Returns the dispatched worker (or ``None`` if no index attached).
        """
        if self._index is None:
            return None
        worker = IndexBuildWorker(self._index, textures_root, mode)
        if progress_cb is not None:
            worker.signals.progress.connect(progress_cb)
        if error_cb is not None:
            worker.signals.failed.connect(error_cb)

        # finished -> reload() touches widgets (tree.setModel) and MUST run on
        # the GUI thread. Routing through a real @Slot on this QObject makes Qt
        # auto-queue the call from the worker thread to the main thread. A plain
        # closure here would use a DirectConnection and run reload() on the
        # worker thread, where direct widget calls (the tree setModel) silently
        # fail -- which left the folder tree stuck showing only the root.
        self._build_done_cb = done_cb
        worker.signals.finished.connect(self._on_index_built)
        self._pool.start(worker)
        return worker

    @Slot(int)
    def _on_index_built(self, total: int) -> None:
        """Main-thread handler: rebuild grid + folder tree, then notify host."""
        self.reload()
        if self._build_done_cb is not None:
            self._build_done_cb(int(total))
