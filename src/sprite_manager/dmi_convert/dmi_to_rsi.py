"""Convert a single .dmi file into a .rsi folder."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from .dmi import parse_dmi_file
from .rsi import write_rsi
from .spritesheet import split_sheet


def convert_dmi_to_rsi(
    dmi_path: Path,
    out_rsi_dir: Path,
    *,
    copyright_text: str,
    license_text: str,
) -> None:
    """Parse a .dmi, split its spritesheet, and write a .rsi folder."""
    dmi_path = Path(dmi_path)
    sheet = parse_dmi_file(dmi_path)
    with Image.open(dmi_path) as im:
        image = im.convert("RGBA")
    split = split_sheet(image, sheet)
    write_rsi(out_rsi_dir, sheet, split, copyright_text=copyright_text, license_text=license_text)
