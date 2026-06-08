# Space Wizard Sprite Manager

A native desktop tool for browsing, previewing, and managing pixel-art sprites —
both **SS14 `.rsi`** and **BYOND `.dmi`** formats.

<p align="center"><img src="assets/icon.png" width="96" alt="Space Wizard Sprite Manager"></p>

![Browse view](docs/screenshots/browse.png)

## Features

- **Two formats, one app.** Toggle between **SS14 (.rsi)** and **BYOND (.dmi)**
  modes; the format is auto-detected when you open a folder.
- **Fast browsing.** Virtualized thumbnail grid + folder tree over a cached
  SQLite index. Lazy, off-thread thumbnail rendering — no startup freeze.
- **Search & sort.** Debounced search matches both sprite names *and* inner
  state names (so searching `teeth` finds `surgery.rsi`). Sort by name / date /
  size.
- **Detail view.** Per-state preview with direction selector, frame-by-frame
  animation playback (honours `delays`), and integer 1–16x nearest-neighbour
  zoom. Selectable preview background (checker / black / white / magenta / gray).
- **Safe upload.** Drop a PNG to replace a state — validated dimensions, atomic
  write with rollback, `meta.json` edited surgically (other states untouched).
- **Git history + diff.** View a sprite PNG's commit history and a magenta
  pixel-diff against any past version.
- **DMI → RSI converter.** Built-in converter tab (output is guarded to a
  staging folder, never inside `Resources/Textures`).
- **Quality of life.** Right-click → *Open in Explorer*; favorites; recently
  opened; open-in-Aseprite; light / dark / system theme; per-project state.

## Screenshots

| Detail view (states, animation, zoom, upload, history) | Converter (DMI → RSI) |
|---|---|
| ![Detail view](docs/screenshots/detail.png) | ![Converter](docs/screenshots/converter.png) |

## Requirements

- Python **3.11+**
- Windows, macOS, or Linux

## Setup (from source)

Windows (PowerShell):

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

macOS / Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

## Run

```powershell
.\.venv\Scripts\python.exe -m sprite_manager
```

On first launch, click **Open Project…** and pick either:

- a full SS14 checkout (it scans `Resources/Textures`), or
- any folder of `.rsi` / `.dmi` sprites (scanned directly).

## Build a standalone app

Windows:

```powershell
.\build.ps1
```

macOS / Linux:

```bash
./build.sh
```

Produces a one-folder PyInstaller build under `dist/sprite-manager/` (the
executable with the app icon embedded). Prebuilt binaries for Windows, macOS
and Linux are attached to each [GitHub Release](../../releases).

## Tests

```bash
QT_QPA_PLATFORM=offscreen python -m pytest -q
```

(On Windows: `$env:QT_QPA_PLATFORM = "offscreen"` then run pytest.)

## Data & settings

Per-user data (index, thumbnail cache, settings) lives in the platform-native
location, never inside the asset tree or next to the executable:

- Windows: `%LOCALAPPDATA%\SpaceWizardSpriteManager`
- macOS: `~/Library/Application Support/SpaceWizardSpriteManager`
- Linux: `$XDG_DATA_HOME/SpaceWizardSpriteManager` (or `~/.local/share/...`)

## Project layout

```
src/sprite_manager/
  app.py            Qt entry point + main window (tabs, toolbar, hotkeys)
  browse.py         folder tree + virtualized thumbnail grid + search/sort
  detail_view.py    state preview, animation, zoom, upload + history panels
  converter_tab.py  DMI -> RSI converter UI
  rsi_reader.py     pure-logic SS14 .rsi reader
  dmi_reader.py     pure-logic BYOND .dmi reader
  sprite_reader.py  format dispatcher (routes by extension)
  index.py          SQLite sprite index (incremental, mode-aware)
  thumbnails.py     content-hash thumbnail cache + off-thread worker
  upload.py         atomic, recoverable PNG replacement
  diff.py           pixel diff between PNG versions
  git_history.py    read-only git log / blob access
  theme.py          light / dark / system palettes
  settings.py       JSON settings persistence
  paths.py          repo / textures / data-dir resolution
```

## Credits

- Author: **dm0x13**
- DMI/RSI conversion is handled by the bundled `sprite_manager.dmi_convert` package.
- SS14 sprite assets themselves are typically licensed **CC-BY-SA-3.0**;
  this tool only reads/writes them and does not relicense any asset.

## License

[MIT](LICENSE) © dm0x13
