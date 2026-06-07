"""Lazy thumbnail service for ``.rsi`` sprites with a content-hash disk cache.

Design:

- ``_render_thumb`` is the *pure render* step: it reads the first state's first
  frame via :mod:`sprite_manager.rsi_reader`, converts the PIL image to a
  ``QPixmap`` and scales it NEAREST-neighbour to ``size x size``. It NEVER
  raises -- on any failure it returns a "broken" placeholder pixmap.
- ``thumb_for`` is the *service layer* wrapping the render: it keys the cache on
  the SHA-256 of the SOURCE state PNG bytes, so a cache entry auto-invalidates
  the moment the underlying art changes (the hash changes with the content).
  On a hit it loads the cached PNG instead of re-rendering. Tests can spy on
  ``_render_thumb`` to prove the second call for unchanged bytes is a hit.
- ``ThumbWorker`` runs ``thumb_for`` off the UI thread on a ``QThreadPool`` and
  reports the result through a ``QObject`` signal holder (``ThumbSignals``),
  because a ``QRunnable`` is not itself a ``QObject``.

The cache lives under ``paths.data_dir()/thumbs`` by default; tests pass an
explicit ``cache_dir`` so they never touch the per-user data directory.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, Qt, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap

from sprite_manager import paths, sprite_reader as rsi_reader

logger = logging.getLogger(__name__)

DEFAULT_SIZE = 64
_PLACEHOLDER_BG = QColor(58, 58, 66)
_PLACEHOLDER_FG = QColor(210, 92, 92)


# --------------------------------------------------------------------------- #
# Low-level conversion helpers
# --------------------------------------------------------------------------- #
def _pil_to_qimage(img: Image.Image) -> QImage:
    """Convert a PIL image to a ``QImage`` (``Format_RGBA8888``).

    The PIL frame is normalised to RGBA, then handed to ``QImage`` as a raw
    buffer with an explicit ``bytes_per_line`` stride (``width * 4``). A
    ``.copy()`` forces the ``QImage`` to own its pixels so it stays valid after
    the temporary Python ``bytes`` object is garbage-collected.
    """
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    width, height = img.size
    raw = img.tobytes("raw", "RGBA")
    bytes_per_line = width * 4
    qimg = QImage(raw, width, height, bytes_per_line, QImage.Format_RGBA8888)
    return qimg.copy()


def _placeholder(size: int) -> QPixmap:
    """A flat-tinted ``size x size`` pixmap with a red X -- the broken state."""
    pm = QPixmap(size, size)
    pm.fill(_PLACEHOLDER_BG)
    painter = QPainter(pm)
    try:
        pen = QPen(_PLACEHOLDER_FG)
        pen.setWidth(max(1, size // 16))
        painter.setPen(pen)
        painter.drawLine(0, 0, size, size)
        painter.drawLine(0, size, size, 0)
    finally:
        painter.end()
    return pm


# --------------------------------------------------------------------------- #
# Render (pure) + cache (service layer)
# --------------------------------------------------------------------------- #
def _render_thumb(rsi_path, size: int = DEFAULT_SIZE) -> QPixmap:
    """Render the first state's first frame to a ``size x size`` ``QPixmap``.

    Pixel art is scaled with NEAREST-neighbour (``Qt.FastTransformation``) so it
    stays crisp. Never raises: any error yields the placeholder pixmap.
    """
    try:
        meta = rsi_reader.read_meta(rsi_path)
        if not meta.states:
            logger.warning("No states in RSI %s; using placeholder", rsi_path)
            return _placeholder(size)
        frame = rsi_reader.first_frame(rsi_path, meta.states[0])
        pm = QPixmap.fromImage(_pil_to_qimage(frame))
        if pm.isNull():
            return _placeholder(size)
        return pm.scaled(
            size, size, Qt.IgnoreAspectRatio, Qt.FastTransformation
        )
    except Exception as exc:  # noqa: BLE001 -- graceful fallback by contract
        logger.warning("Thumbnail render failed for %s: %s", rsi_path, exc)
        return _placeholder(size)


def _source_state_bytes(rsi_path) -> bytes | None:
    """Raw bytes of the FIRST state's PNG -- the cache-key material.

    Returns ``None`` when the meta/PNG cannot be read so the caller can fall
    back to a placeholder without caching anything.
    """
    try:
        meta = rsi_reader.read_meta(rsi_path)
        if not meta.states:
            return None
        return Path(meta.states[0].png_path).read_bytes()
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        logger.warning("Cannot read source PNG for %s: %s", rsi_path, exc)
        return None


def _cache_dir_default() -> Path:
    return paths.data_dir() / "thumbs"


def thumb_for(rsi_path, size: int = DEFAULT_SIZE, *, cache_dir=None) -> QPixmap:
    """Return a cached/rendered thumbnail ``QPixmap`` for ``rsi_path``.

    Cache key = SHA-256 of the first state's source PNG bytes; cache file =
    ``<cache_dir>/<hash>.png``. On a hit the cached PNG is loaded; on a miss
    ``_render_thumb`` runs and the result is persisted. Corrupt sources yield a
    placeholder and are not cached. Never raises.
    """
    cache_root = Path(cache_dir) if cache_dir is not None else _cache_dir_default()

    src = _source_state_bytes(rsi_path)
    if src is None:
        # Cannot even identify the content -> placeholder, skip caching.
        return _placeholder(size)

    file_hash = hashlib.sha256(src).hexdigest()
    cache_file = cache_root / f"{file_hash}.png"

    if cache_file.is_file():
        cached = QPixmap(str(cache_file))
        if not cached.isNull():
            logger.debug("Thumb cache hit %s (%s)", file_hash[:12], cache_file.name)
            return cached
        logger.warning("Corrupt thumb cache %s; re-rendering", cache_file)

    logger.debug("Thumb cache miss %s; rendering", file_hash[:12])
    pixmap = _render_thumb(rsi_path, size)

    try:
        cache_root.mkdir(parents=True, exist_ok=True)
        pixmap.save(str(cache_file), "PNG")
    except OSError as exc:
        logger.warning("Could not persist thumb cache %s: %s", cache_file, exc)

    return pixmap


# --------------------------------------------------------------------------- #
# Off-thread worker
# --------------------------------------------------------------------------- #
class ThumbSignals(QObject):
    """Signal holder for :class:`ThumbWorker` (a ``QRunnable`` is no ``QObject``)."""

    ready = Signal(str, QPixmap)


class ThumbWorker(QRunnable):
    """Render a thumbnail off the UI thread; emit ``(rsi_path, QPixmap)``.

    Submit instances to a ``QThreadPool``. Connect to ``worker.signals.ready``
    (or pass ``on_ready``) to receive the finished pixmap on the main thread.
    """

    def __init__(self, rsi_path, size: int = DEFAULT_SIZE, *, cache_dir=None, on_ready=None):
        super().__init__()
        self.rsi_path = str(rsi_path)
        self.size = size
        self.cache_dir = cache_dir
        self.signals = ThumbSignals()
        if on_ready is not None:
            self.signals.ready.connect(on_ready)

    @Slot()
    def run(self) -> None:  # noqa: D401 -- QRunnable entry point
        pixmap = thumb_for(self.rsi_path, self.size, cache_dir=self.cache_dir)
        self.signals.ready.emit(self.rsi_path, pixmap)
