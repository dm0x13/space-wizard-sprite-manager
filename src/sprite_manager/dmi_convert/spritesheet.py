"""Split a DMI spritesheet PNG into per-(state, dir, frame) images."""
from __future__ import annotations

from PIL import Image

from .dmi import DmiSheet


def split_sheet(image: Image.Image, sheet: DmiSheet) -> dict[str, list[tuple[int, int, Image.Image]]]:
    """Crop a spritesheet into images in DMI reading order.

    Cells are laid out left-to-right, top-to-bottom, sized sheet.width x sheet.height,
    consumed in state order, then per dir, then per frame. Returns a dict:
    state name -> list of (dir_index, frame_index, cropped image).
    """
    if sheet.width <= 0 or sheet.height <= 0:
        raise ValueError("DmiSheet has non-positive cell size")

    cols = max(1, image.width // sheet.width)
    result: dict[str, list[tuple[int, int, Image.Image]]] = {}
    cell_index = 0

    for state in sheet.states:
        entries: list[tuple[int, int, Image.Image]] = []
        for d in range(state.dirs):
            for f in range(state.frames):
                col = cell_index % cols
                row = cell_index // cols
                left = col * sheet.width
                top = row * sheet.height
                box = (left, top, left + sheet.width, top + sheet.height)
                entries.append((d, f, image.crop(box)))
                cell_index += 1
        result[state.name] = entries

    return result
