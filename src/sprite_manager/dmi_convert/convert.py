"""Batch convert a tree of .dmi files into a mirrored tree of .rsi folders."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .dmi_to_rsi import convert_dmi_to_rsi

DEFAULT_LICENSE = "CC-BY-SA-3.0"
DEFAULT_COPYRIGHT = "Converted from BYOND DMI. Verify original attribution before release."


@dataclass
class ConvertReport:
    converted: int = 0
    skipped: int = 0
    errored: int = 0
    errors: list[str] = field(default_factory=list)


def convert_tree(
    src_dir: Path,
    out_dir: Path,
    *,
    copyright_text: str = DEFAULT_COPYRIGHT,
    license_text: str = DEFAULT_LICENSE,
) -> ConvertReport:
    """Convert every .dmi under src_dir into a mirrored .rsi under out_dir."""
    src_dir = Path(src_dir)
    out_dir = Path(out_dir)
    report = ConvertReport()

    for dmi in sorted(src_dir.rglob("*.dmi")):
        rel = dmi.relative_to(src_dir)
        target = out_dir / rel.with_name(rel.stem + ".rsi")
        try:
            convert_dmi_to_rsi(dmi, target, copyright_text=copyright_text, license_text=license_text)
            report.converted += 1
        except Exception as exc:  # noqa: BLE001 - batch tool must not abort on one bad file
            report.errored += 1
            report.errors.append(f"{dmi}: {exc}")

    return report
