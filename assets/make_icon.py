"""Generate the Space Wizard Sprite Manager app icon (pixel-art wizard, blue hat).

Draws a 32x32 pixel-art wizard on a transparent canvas, then exports a
multi-resolution Windows .ico (16/24/32/48/64/128/256) plus a 256px PNG.
Deterministic — no external services. Run with the project venv:

    python assets/make_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

# Palette
TRANSPARENT = (0, 0, 0, 0)
HAT = (40, 70, 170, 255)        # deep blue hat
HAT_HI = (70, 110, 220, 255)    # hat highlight band
STAR = (255, 220, 90, 255)      # golden star on hat
SKIN = (235, 200, 165, 255)     # face
SKIN_SH = (205, 165, 130, 255)  # face shadow
BEARD = (225, 230, 240, 255)    # white beard
BEARD_SH = (185, 195, 210, 255)
ROBE = (55, 90, 200, 255)       # blue robe
ROBE_SH = (40, 65, 150, 255)
EYE = (30, 40, 70, 255)

# 32x32 grid. Each string char maps to a color below. ' ' = transparent.
LEGEND = {
    " ": TRANSPARENT,
    "H": HAT,
    "h": HAT_HI,
    "*": STAR,
    "S": SKIN,
    "s": SKIN_SH,
    "B": BEARD,
    "b": BEARD_SH,
    "R": ROBE,
    "r": ROBE_SH,
    "E": EYE,
}

# fmt: off
PIXELS = [
    "                                ",
    "                                ",
    "              HH                ",
    "             HHHH               ",
    "             HH*H               ",
    "            HHH*HH              ",
    "            HH***H              ",
    "           HHH*HHH              ",
    "          HHHH*HHHH             ",
    "          HhhhhhhhH             ",
    "         HHHHHHHHHHH            ",
    "          SSSSSSSS              ",
    "         SSSSSSSSSS             ",
    "         SSsSSSSsSS             ",
    "         SEsSSSSsES             ",
    "         SSSSSSSSSS             ",
    "         SSSSSSSSSS             ",
    "         BSBBBBBBSB             ",
    "         BBBBBBBBBB             ",
    "        BBBBBBBBBBBB            ",
    "        BBBbBBBBbBBB            ",
    "       RBBBBBBBBBBBR            ",
    "      RRRBBBBBBBBRRRR           ",
    "      RRRRBBBBBBRRRRR           ",
    "     RRRRRRBBBBRRRRRR           ",
    "     RRrRRRRBBRRRRrRR           ",
    "     RRrRRRRRRRRRRrRR           ",
    "     RRRRRRRRRRRRRRRR           ",
    "     RRRRRRRRRRRRRRRR           ",
    "     rrRRRRRRRRRRRRrr           ",
    "      rr            rr          ",
    "                                ",
]
# fmt: on


def build_base() -> Image.Image:
    w = len(PIXELS[0])
    h = len(PIXELS)
    img = Image.new("RGBA", (w, h), TRANSPARENT)
    px = img.load()
    for y, row in enumerate(PIXELS):
        for x, ch in enumerate(row):
            px[x, y] = LEGEND.get(ch, TRANSPARENT)
    return img


def main() -> None:
    out_dir = Path(__file__).resolve().parent
    base = build_base()  # 32x32

    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [
        base.resize((s, s), Image.NEAREST)  # NEAREST keeps pixels crisp
        for s in sizes
    ]

    ico_path = out_dir / "icon.ico"
    # Pillow writes a multi-image .ico from the largest frame + sizes list.
    frames[-1].save(ico_path, format="ICO",
                    sizes=[(s, s) for s in sizes])

    png_path = out_dir / "icon.png"
    frames[-1].save(png_path, format="PNG")

    print(f"wrote {ico_path} ({', '.join(f'{s}x{s}' for s in sizes)})")
    print(f"wrote {png_path} (256x256)")

    # macOS .icns (best-effort; Pillow's ICNS writer needs square power-of-two
    # frames). Skipped silently if unsupported in this Pillow build.
    icns_path = out_dir / "icon.icns"
    try:
        icns_src = base.resize((256, 256), Image.NEAREST)
        icns_src.save(icns_path, format="ICNS")
        print(f"wrote {icns_path}")
    except Exception as exc:  # noqa: BLE001 - icns is optional
        print(f"skipped {icns_path}: {exc}")


if __name__ == "__main__":
    main()
