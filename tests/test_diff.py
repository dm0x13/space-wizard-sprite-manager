"""Tests for the pure-logic image-diff service (sprite_manager.diff).

All PNG inputs are built in-memory (PIL -> BytesIO -> PNG bytes); no disk I/O,
no Qt, no git. Mirrors how T3 git_history.blob_at feeds raw PNG bytes.
"""

from __future__ import annotations

from io import BytesIO

from PIL import Image

from sprite_manager import diff


def _png_bytes(img: Image.Image) -> bytes:
    """Encode a PIL image to PNG byte string (matches git blob byte inputs)."""
    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _solid(w: int, h: int, color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", (w, h), color)


def test_identical_no_change():
    """Test A: identical bytes -> changed == 0, percent == 0.0."""
    data = _png_bytes(_solid(8, 8, (10, 20, 30, 255)))
    res = diff.diff_pair(data, data)

    assert res.changed == 0
    assert res.percent == 0.0
    assert res.total == 64
    assert res.diff_img.size == (8, 8)


def test_single_pixel_changed():
    """Test B: flip exactly ONE pixel -> changed == 1 (exact count)."""
    base = _solid(8, 8, (200, 100, 50, 255))
    old_bytes = _png_bytes(base)

    new = base.copy()
    new.putpixel((3, 4), (0, 0, 0, 255))  # differs in R,G,B channels
    new_bytes = _png_bytes(new)

    res = diff.diff_pair(old_bytes, new_bytes)

    assert res.changed == 1
    assert res.total == 64
    assert res.percent == (1 / 64 * 100.0)
    assert res.diff_img.size == (8, 8)


def test_different_dimensions():
    """Test C: 8x8 vs 16x8 -> DiffResult, no crash, percent>0, diff 16x8."""
    old_bytes = _png_bytes(_solid(8, 8, (255, 255, 255, 255)))
    new_bytes = _png_bytes(_solid(16, 8, (255, 255, 255, 255)))

    res = diff.diff_pair(old_bytes, new_bytes)

    assert isinstance(res, diff.DiffResult)
    assert res.diff_img.size == (16, 8)
    assert res.total == 16 * 8
    # The 8x8 padded-in region (right half) is transparent in old but opaque
    # white in new -> those 64 pixels count as changed.
    assert res.changed == 64
    assert res.percent > 0.0


def test_render_blob_returns_rgba():
    """render_blob decodes to an RGBA image of the right size."""
    data = _png_bytes(_solid(4, 5, (1, 2, 3, 255)))
    img = diff.render_blob(data)

    assert img.mode == "RGBA"
    assert img.size == (4, 5)
