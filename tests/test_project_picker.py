"""Tests for the project-folder picker plumbing + git no-window fix."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from sprite_manager import git_history, paths, settings


def _make_project(tmp_path: Path) -> Path:
    (tmp_path / "Resources" / "Textures").mkdir(parents=True)
    return tmp_path


def test_is_valid_project_root(tmp_path):
    proj = _make_project(tmp_path / "repoA")
    assert paths.is_valid_project_root(proj) is True
    assert paths.is_valid_project_root(tmp_path / "nope") is False
    assert paths.is_valid_project_root(None) is False


def test_textures_root_for(tmp_path):
    proj = _make_project(tmp_path / "repoB")
    assert paths.textures_root_for(proj) == proj / "Resources" / "Textures"
    try:
        paths.textures_root_for(tmp_path / "missing")
    except FileNotFoundError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected FileNotFoundError for invalid project")


def test_project_db_path_is_per_project(tmp_path):
    a = _make_project(tmp_path / "repoC")
    b = _make_project(tmp_path / "repoD")
    db_a = paths.project_db_path(a)
    db_b = paths.project_db_path(b)
    assert db_a != db_b
    assert db_a.name.startswith("index-") and db_a.suffix == ".db"
    # Stable for the same root.
    assert paths.project_db_path(a) == db_a


def test_settings_project_root_roundtrip(tmp_path):
    sp = tmp_path / "settings.json"
    data = settings.load_settings(sp)
    assert settings.get_project_root(data) == ""
    settings.set_project_root(data, "C:/Projects/MyGame")
    settings.save_settings(data, sp)
    reloaded = settings.load_settings(sp)
    assert settings.get_project_root(reloaded) == "C:/Projects/MyGame"


def test_git_no_window_kwargs():
    kw = git_history._no_window_kwargs()
    if sys.platform == "win32":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        assert kw == {"creationflags": flag}
    else:
        assert kw == {}


def test_scan_root_for_repo_and_plain_folder(tmp_path):
    """Open Project must work for a repo checkout AND a plain sprite folder."""
    # Repo checkout: scan the Resources/Textures subtree.
    repo = _make_project(tmp_path / "repo")
    assert paths.scan_root_for(repo) == repo / "Resources" / "Textures"
    # Plain folder (no Resources/Textures): scan the folder itself.
    plain = tmp_path / "loose_sprites"
    (plain / "thing.rsi").mkdir(parents=True)
    assert paths.scan_root_for(plain) == plain

