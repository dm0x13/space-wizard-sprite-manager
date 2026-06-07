# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Space Wizard Sprite Manager (one-FOLDER build).

One-folder (not one-file) is the target: faster startup and far easier to
debug a frozen Qt app. The entry point mirrors ``python -m sprite_manager``
(``sprite_manager.app:main``), which accepts ``--self-test``.

Bundling notes
--------------
* PySide6 + Pillow ship their own PyInstaller hooks, so the framework, plugins
  and the Qt platform plugins (incl. the headless ``offscreen`` plugin used by
  ``--self-test``) are collected automatically.
* The DMI->RSI converter is vendored inside the ``sprite_manager`` package
  (``sprite_manager.dmi_convert``), so there are NO external project deps to
  collect — the whole app is self-contained.
* Large asset trees are NOT bundled. Runtime data dirs (index.db, thumbs,
  settings.json) resolve to a per-user location via ``paths.data_dir()``; the
  textures root is discovered at runtime (or the app opens empty when launched
  outside a project). Nothing is hardcoded.
"""
import os
import sys

# SPECPATH is injected by PyInstaller and points at this spec file's directory.
# __file__ is unreliable inside a spec.
SPEC_DIR = os.path.abspath(SPECPATH)              # project root  # noqa: F821
SRC_DIR = os.path.join(SPEC_DIR, "src")           # src/

# Entry point: app.py (== app:main). We deliberately do NOT use
# src/sprite_manager/__main__.py as the frozen entry: PyInstaller runs the
# entry script as the top-level ``__main__`` module with no package parent, so
# __main__.py's relative ``from .app import main`` raises ImportError. app.py
# uses absolute imports (``from sprite_manager import ...``) which resolve fine
# once the bundled ``sprite_manager`` package is on the path, and it carries the
# same ``if __name__ == "__main__": raise SystemExit(main())`` guard that
# accepts ``--self-test``.
ENTRY_SCRIPT = os.path.join(SRC_DIR, "sprite_manager", "app.py")

# The DMI->RSI converter is vendored inside the sprite_manager package, so no
# external project package needs collecting.
hiddenimports = []
datas = []
# Bundle the app icon so the running window can load it at runtime.
_icon = os.path.join(SPECPATH, "assets", "icon.png")
if os.path.isfile(_icon):
    datas.append((_icon, "assets"))

# Platform-native icon for the executable / app bundle.
if sys.platform == "win32":
    _exe_icon = os.path.join(SPECPATH, "assets", "icon.ico")
elif sys.platform == "darwin":
    _exe_icon = os.path.join(SPECPATH, "assets", "icon.icns")
else:
    _exe_icon = os.path.join(SPECPATH, "assets", "icon.png")
if not os.path.isfile(_exe_icon):
    _exe_icon = None

block_cipher = None


a = Analysis(
    [ENTRY_SCRIPT],
    pathex=[SRC_DIR],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sprite-manager",
    icon=_exe_icon,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="sprite-manager",
)
