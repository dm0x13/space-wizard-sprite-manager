"""Pure-logic image-diff service for the Sprite Manager.

Operates on PNG *byte strings* (as produced by ``git_history.blob_at``), never
on working-tree files. NO Qt imports, no disk writes -- everything is decoded
and computed in memory via Pillow.

A pixel counts as *changed* when ANY of its RGBA channels differs between old
and new. When the two images differ in size, both are padded (top-left aligned,
transparent fill) onto a common ``(max_w, max_h)`` canvas; the padded-in region
of the smaller image then differs from the larger image's real pixels and is
counted as changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageChops

__all__ = ["render_blob", "DiffResult", "diff_pair", "TINT", "BASE_DIM"]

# Colour used to highlight changed pixels in the diff image (opaque magenta).
TINT = (255, 0, 255, 255)
# How much the unchanged base is dimmed (0..1 multiplier on RGB) so the tint
# reads clearly on top.
BASE_DIM = 0.35


def render_blob(png_bytes: bytes) -> Image.Image:
    """Decode a PNG byte string to an RGBA :class:`PIL.Image.Image`.

    The image is fully loaded (``load()``) so the backing ``BytesIO`` can be
    discarded by the caller, and converted to ``RGBA`` for uniform per-channel
    comparison downstream.
    """
    img = Image.open(BytesIO(png_bytes))
    img.load()
    return img.convert("RGBA")


@dataclass
class DiffResult:
    """Outcome of comparing two PNG blobs.

    All three images are RGBA and share the common ``(max_w, max_h)`` canvas.
    ``changed`` is the exact count of differing pixels; ``total`` is the pixel
    count of the common canvas; ``percent`` is ``changed / total * 100``.
    """

    old_img: Image.Image
    new_img: Image.Image
    diff_img: Image.Image
    changed: int
    total: int
    percent: float


def _pad_to(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Return ``img`` placed top-left on a transparent canvas of ``size``.

    Returns the original object unchanged when it already matches ``size`` so
    the common no-resize case stays cheap.
    """
    if img.size == size:
        return img
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas.paste(img, (0, 0))
    return canvas


def _count_changed(diff: Image.Image) -> int:
    """Exact count of pixels in an RGBA difference image that are non-zero.

    A pixel differs when ANY channel is non-zero. Collapse the 4 channels to a
    single "any non-zero" signal by summing the per-channel bands, then count
    the non-zero entries. Summing cannot mask a difference (all bands are >= 0,
    so a non-zero band keeps the sum non-zero).
    """
    # NOTE: getbbox() on RGBA defaults to alpha_only=True in modern Pillow, so
    # a pure-RGB change (alpha diff == 0) would be missed -- pass
    # alpha_only=False so any-channel differences register.
    if diff.getbbox(alpha_only=False) is None:
        return 0
    # Sum the RGBA bands into a single grayscale-ish band where value == 0 iff
    # every channel was 0 for that pixel.
    bands = diff.split()
    merged = bands[0]
    for band in bands[1:]:
        merged = ImageChops.add(merged, band)
    return sum(1 for v in merged.getdata() if v != 0)


def diff_pair(old_bytes: bytes, new_bytes: bytes) -> DiffResult:
    """Compare two PNG blobs and return a :class:`DiffResult`.

    Both blobs are decoded to RGBA, padded to a common ``(max_w, max_h)``
    canvas (top-left aligned, transparent fill) when their dimensions differ,
    then compared per-pixel. The diff image is the dimmed base with changed
    pixels tinted :data:`TINT`.
    """
    old_img = render_blob(old_bytes)
    new_img = render_blob(new_bytes)

    max_w = max(old_img.width, new_img.width)
    max_h = max(old_img.height, new_img.height)
    canvas_size = (max_w, max_h)

    old_c = _pad_to(old_img, canvas_size)
    new_c = _pad_to(new_img, canvas_size)

    diff = ImageChops.difference(old_c, new_c)
    changed = _count_changed(diff)
    total = max_w * max_h
    percent = (changed / total * 100.0) if total else 0.0

    diff_img = _build_diff_image(new_c, diff, canvas_size)

    return DiffResult(
        old_img=old_c,
        new_img=new_c,
        diff_img=diff_img,
        changed=changed,
        total=total,
        percent=percent,
    )


def _build_diff_image(
    base: Image.Image, diff: Image.Image, size: tuple[int, int]
) -> Image.Image:
    """Build the diff visualization: dimmed ``base`` with changed px tinted.

    The changed mask is derived from ``diff`` (any non-zero channel -> changed).
    Unchanged pixels show the base dimmed by :data:`BASE_DIM`; changed pixels
    are painted with :data:`TINT`.
    """
    # Dim the base RGB; keep alpha so transparent regions stay transparent.
    r, g, b, a = base.split()
    dim = int(round(BASE_DIM * 255))
    lut = [(i * dim) // 255 for i in range(256)]
    r, g, b = r.point(lut), g.point(lut), b.point(lut)
    dimmed = Image.merge("RGBA", (r, g, b, a))

    # Changed mask: collapse RGBA diff bands, threshold to 0/255.
    bands = diff.split()
    merged = bands[0]
    for band in bands[1:]:
        merged = ImageChops.add(merged, band)
    mask = merged.point(lambda v: 255 if v != 0 else 0).convert("L")

    tint_layer = Image.new("RGBA", size, TINT)
    out = Image.composite(tint_layer, dimmed, mask)
    return out
