"""T15 packaging invariants (no full PyInstaller build required).

These are fast checks that the packaging artifacts exist and encode the
required contract. The actual frozen-exe build + smoke launch happens in
``build.ps1`` and is verified manually (it is too slow/heavy for the unit
suite). Here we assert:

* ``paths.data_dir()`` resolves under ``%LOCALAPPDATA%`` and is created (runtime
  data must live there, never next to the exe);
* ``sprite-manager.spec`` exists and references the entry point and the
  vendored ``sprite_manager`` package;
* ``build.ps1`` exists and drives pyinstaller against the spec.
"""
from __future__ import annotations

import os
from pathlib import Path

from sprite_manager import paths

_TOOL_ROOT = Path(__file__).resolve().parents[1]  # Tools/SpriteManager
_SPEC = _TOOL_ROOT / "sprite-manager.spec"
_BUILD_PS1 = _TOOL_ROOT / "build.ps1"


def test_data_dir_under_localappdata_and_created() -> None:
    """Runtime data dir resolves under LOCALAPPDATA and is created on demand."""
    d = paths.data_dir()
    assert d.exists() and d.is_dir()
    assert d.name == "SpaceWizardSpriteManager"
    local = os.environ.get("LOCALAPPDATA")
    if local:
        # On Windows it must sit directly under %LOCALAPPDATA%.
        assert d.resolve() == (Path(local) / "SpaceWizardSpriteManager").resolve()


def test_spec_exists_and_references_entry_and_vendored_package() -> None:
    assert _SPEC.is_file(), f"missing spec: {_SPEC}"
    text = _SPEC.read_text(encoding="utf-8")
    # Entry point = app.py (mirrors `python -m sprite_manager`).
    assert "ENTRY_SCRIPT" in text
    assert "app.py" in text
    # The converter is vendored inside the app package, not collected externally.
    assert "sprite_manager.dmi_convert" in text
    # One-folder build: COLLECT step present, output name set.
    assert "COLLECT(" in text
    assert "sprite-manager" in text
    # The in-tree src/ dir is added to the analysis search path.
    assert "src" in text


def test_build_ps1_exists_and_drives_pyinstaller() -> None:
    assert _BUILD_PS1.is_file(), f"missing build script: {_BUILD_PS1}"
    text = _BUILD_PS1.read_text(encoding="utf-8")
    assert "pyinstaller" in text.lower()
    assert "sprite-manager.spec" in text
    assert "pip install pyinstaller" in text
    # Prints the resulting exe path.
    assert "sprite-manager.exe" in text
