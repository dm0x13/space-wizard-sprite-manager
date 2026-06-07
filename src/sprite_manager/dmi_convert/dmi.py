"""Parse BYOND .dmi sprite metadata (the '# BEGIN DMI' block in a PNG zTXt chunk)."""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class DmiState:
    name: str
    dirs: int = 1
    frames: int = 1
    delays: list[float] = field(default_factory=list)


@dataclass
class DmiSheet:
    width: int
    height: int
    states: list[DmiState] = field(default_factory=list)


def parse_dmi_metadata(text: str) -> DmiSheet:
    """Parse the textual '# BEGIN DMI ... # END DMI' block into a DmiSheet."""
    width = height = 0
    states: list[DmiState] = []
    current: DmiState | None = None

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()

        if key == "state":
            current = DmiState(name=value.strip().strip('"'))
            states.append(current)
        elif key == "width":
            width = int(value)
        elif key == "height":
            height = int(value)
        elif key == "version":
            continue
        elif current is not None:
            if key == "dirs":
                current.dirs = int(value)
            elif key == "frames":
                current.frames = int(value)
            elif key == "delay":
                current.delays = [float(v) for v in value.split(",") if v != ""]

    return DmiSheet(width=width, height=height, states=states)


def _read_dmi_text_from_png(data: bytes) -> str:
    """Extract the DMI metadata string from a PNG's zTXt/tEXt chunk."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a PNG file")
    i = 8
    while i < len(data):
        length = struct.unpack(">I", data[i:i + 4])[0]
        ctype = data[i + 4:i + 8]
        cdata = data[i + 8:i + 8 + length]
        if ctype == b"zTXt":
            keyword, _, rest = cdata.partition(b"\x00")
            # rest[0] is the compression method byte; payload follows.
            payload = rest[1:]
            text = zlib.decompress(payload).decode("latin1")
            if "BEGIN DMI" in text:
                return text
        elif ctype == b"tEXt":
            keyword, _, text_bytes = cdata.partition(b"\x00")
            text = text_bytes.decode("latin1")
            if "BEGIN DMI" in text:
                return text
        elif ctype == b"IDAT":
            break
        i += 12 + length
    raise ValueError("No DMI metadata chunk found in PNG")


def parse_dmi_file(path: Path) -> DmiSheet:
    """Read a .dmi file and parse its embedded metadata."""
    return parse_dmi_metadata(_read_dmi_text_from_png(Path(path).read_bytes()))
