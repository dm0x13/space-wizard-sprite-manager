"""Filesystem path resolution for the Sprite Manager.

Pure logic, no Qt. Establishes the repo-root / textures-root / per-user data-dir
conventions used throughout the Sprite Manager.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

# Marker subpath that identifies an SS14 project root.
_REPO_MARKER = Path("Resources") / "Textures"


def find_repo_root(start: Path | None = None) -> Path:
    """Walk upward from ``start`` (or this file / cwd) until a directory
    containing ``Resources/Textures`` is found. Returns that directory.

    Raises FileNotFoundError if no such ancestor exists.
    """
    candidates: list[Path] = []
    if start is not None:
        candidates.append(Path(start).resolve())
    else:
        candidates.append(Path(__file__).resolve())
        candidates.append(Path.cwd().resolve())

    for base in candidates:
        # If base is a file, begin from its parent.
        node = base if base.is_dir() else base.parent
        for current in [node, *node.parents]:
            if (current / _REPO_MARKER).is_dir():
                return current

    raise FileNotFoundError(
        f"Could not locate repo root (no ancestor with {_REPO_MARKER}) "
        f"starting from {candidates}"
    )


def textures_root(start: Path | None = None) -> Path:
    """Return ``<repo>/Resources/Textures``."""
    return find_repo_root(start) / _REPO_MARKER


def is_valid_project_root(root: Path | str | None) -> bool:
    """True when ``root`` is a dir containing ``Resources/Textures``."""
    if not root:
        return False
    try:
        return (Path(root) / _REPO_MARKER).is_dir()
    except OSError:
        return False


def textures_root_for(project_root: Path | str) -> Path:
    """Return ``<project_root>/Resources/Textures`` for a user-chosen project dir.

    Raises FileNotFoundError if the chosen dir is not a valid SS14 project.
    """
    root = Path(project_root)
    if not is_valid_project_root(root):
        raise FileNotFoundError(
            f"{root} is not an SS14 project (missing {_REPO_MARKER})"
        )
    return root / _REPO_MARKER


def scan_root_for(folder: Path | str) -> Path:
    """Resolve the directory to scan for ``.rsi`` sprites.

    If ``folder`` contains a ``Resources/Textures`` subtree (a full SS14 repo
    checkout) that subtree is returned; otherwise the folder itself is scanned
    directly. This lets "Open Project" point at either a repo root OR any plain
    folder of sprites. The index walks recursively for ``*.rsi`` dirs, so any
    directory works as a scan root.
    """
    f = Path(folder)
    sub = f / _REPO_MARKER
    return sub if sub.is_dir() else f


def detect_sprite_mode(scan_root: Path | str, limit: int = 2000) -> str:
    """Guess the sprite format under ``scan_root``: 'ss14' (.rsi) or 'byond' (.dmi).

    Scans up to ``limit`` entries of each kind (cheap early-exit) and returns the
    format with more matches; ties / empty -> 'ss14'. Never raises.
    """
    root = Path(scan_root)
    rsi = dmi = 0
    try:
        for meta in root.rglob("meta.json"):
            if meta.parent.name.endswith(".rsi"):
                rsi += 1
                if rsi >= limit:
                    break
    except OSError:
        pass
    try:
        for _ in root.rglob("*.dmi"):
            dmi += 1
            if dmi >= limit:
                break
    except OSError:
        pass
    return "byond" if dmi > rsi else "ss14"


def data_dir() -> Path:
    """Per-user data directory for index.db, thumbs, settings.

    Resolves the platform-native location, created on demand:
    - Windows: ``%LOCALAPPDATA%/SpaceWizardSpriteManager``
    - macOS:   ``~/Library/Application Support/SpaceWizardSpriteManager``
    - Linux:   ``$XDG_DATA_HOME/SpaceWizardSpriteManager`` (or
      ``~/.local/share/SpaceWizardSpriteManager``)
    Falls back to ``~/.space_wizard_sprite_manager`` if nothing else resolves.
    """
    import sys

    app = "SpaceWizardSpriteManager"
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA")
        base = Path(root) / app if root else Path.home() / ".space_wizard_sprite_manager"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / app
    else:
        root = os.environ.get("XDG_DATA_HOME")
        base = Path(root) / app if root else Path.home() / ".local" / "share" / app
    base.mkdir(parents=True, exist_ok=True)
    return base


def project_db_path(project_root: Path | str) -> Path:
    """Per-project SQLite index path under data_dir().

    Each project gets its own ``index-<hash>.db`` keyed by the resolved project
    root, so switching projects never mixes sprites from different repos.
    """
    resolved = str(Path(project_root).resolve()).lower()
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:12]
    return data_dir() / f"index-{digest}.db"


def icon_path() -> Path | None:
    """Locate the app icon PNG, or None if missing.

    Resolves both the frozen bundle (PyInstaller unpacks data under
    ``sys._MEIPASS``) and the dev tree (``<package>/../../assets``).
    """
    import sys

    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "icon.png")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "icon.png")
    for c in candidates:
        if c.is_file():
            return c
    return None


# Lazy module-level resolver. Resolving textures eagerly would raise at import
# time if the repo marker is absent, so expose it as a callable instead.
def TEXTURES_ROOT() -> Path:  # noqa: N802 (intentional constant-style accessor)
    return textures_root()
