"""Safe, atomic replacement of a single state PNG inside a ``.rsi`` folder.

This is the ONLY module in SpriteManager that writes into ``Resources/Textures``.
It is PURE LOGIC (no Qt imports) and is built for maximum data-safety:

- Validate the new PNG's dimensions against the existing ``meta.json`` layout
  BEFORE touching anything on disk.
- Write via a temp file then ``os.replace`` (atomic on the same volume) so a
  partially-written PNG can never overwrite a good one.
- Snapshot the original PNG (and meta.json) bytes in memory; on ANY failure
  during the write sequence, restore the originals so the asset is left
  byte-identical to how it started.
- Edit ``meta.json`` surgically: only the target state's ``delays`` may change,
  and only when the frame count changed. All other fields, key order, and
  sibling states are preserved verbatim.

RSI layout facts (mirrored from the RSI writer + reader):
- A state PNG is ONE horizontal row of ``size.x`` x ``size.y`` cells.
  ``cols = width // size.x`` and ``height == size.y``.
- ``frames_per_dir = cols // max(1, directions)``.
- ``delays`` is a list-per-direction with ``len == directions`` and each inner
  list of ``len == frames_per_dir``.
- meta.json is written as ``json.dumps(meta, indent=2) + "\n"`` (UTF-8).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from sprite_manager import rsi_reader
from sprite_manager.dmi_convert.dmi import parse_dmi_file

# Default delay (seconds) used to pad a state's delay list when the frame count
# grows and there is no prior value to reuse.
DEFAULT_DELAY = 0.1


@dataclass
class UploadCheck:
    """Result of :func:`validate_upload`.

    ``ok`` is the gate: ``apply_upload`` refuses to run when it is False.
    ``reason`` is a human-readable explanation (empty string when ``ok``).
    """

    ok: bool
    reason: str
    new_cols: int = 0
    old_cols: int = 0
    frame_count_changed: bool = False
    directions: int = 1
    cell_size: tuple[int, int] = (0, 0)


def _find_state(meta: rsi_reader.RsiMeta, state_name: str) -> rsi_reader.State | None:
    for state in meta.states:
        if state.name == state_name:
            return state
    return None


def validate_upload(rsi_dir, state_name: str, new_png_path) -> UploadCheck:
    """Check whether ``new_png_path`` can safely replace ``state_name``'s PNG.

    Opens the new PNG (Pillow), reads ``meta.json`` via
    :func:`rsi_reader.read_meta`, and locates the target state. The single-row
    layout requires ``height == size.y`` and ``width % size.x == 0``.

    Rejects (``ok=False``) when:
    - the state is not found in meta.json,
    - ``height != size.y`` (not a single row of the declared cell height),
    - ``width`` is not a whole multiple of ``size.x``.

    Allows but flags ``frame_count_changed=True`` when the new column count
    differs from the state's current column count.
    """
    rsi_dir = Path(rsi_dir)
    new_png_path = Path(new_png_path)

    # A BYOND .dmi is a single packed sheet (all states in one file), so it is
    # replaced WHOLE-FILE with another .dmi (not per-state). Lock the format:
    # a .dmi target accepts only a .dmi replacement.
    if rsi_dir.suffix.lower() == ".dmi" or rsi_dir.is_file():
        if new_png_path.suffix.lower() != ".dmi":
            return UploadCheck(
                ok=False,
                reason="A .dmi sprite can only be replaced with another .dmi file.",
            )
        if not new_png_path.exists():
            return UploadCheck(ok=False, reason=f"new .dmi not found: {new_png_path}")
        try:
            parse_dmi_file(new_png_path)
        except Exception as exc:  # noqa: BLE001 - any parse failure is a hard reject
            return UploadCheck(ok=False, reason=f"not a valid .dmi file: {exc}")
        return UploadCheck(ok=True, reason="")

    # meta.json is OPTIONAL. When present, the full single-row cell validation
    # runs. When absent or unreadable, we do NOT reject -- we fall back to a
    # plain like-for-like PNG replace validated against the current target PNG.
    meta = None
    try:
        meta = rsi_reader.read_meta(rsi_dir)
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        meta = None

    state = _find_state(meta, state_name) if meta is not None else None
    if meta is not None and state is None:
        return UploadCheck(
            ok=False, reason=f"state {state_name!r} not found in {rsi_dir}"
        )

    # Resolve the target PNG: from meta when available, else by convention.
    if state is not None:
        target_png = state.png_path
        directions = max(1, state.directions)
    else:
        safe = state_name if state_name != "" else "__empty__"
        target_png = rsi_dir / f"{safe}.png"
        directions = 1

    try:
        with Image.open(new_png_path) as img:
            new_w, new_h = img.size
    except FileNotFoundError:
        return UploadCheck(ok=False, reason=f"new PNG not found: {new_png_path}")
    except Exception as exc:  # noqa: BLE001 - any decode failure is a hard reject
        return UploadCheck(ok=False, reason=f"new PNG cannot be opened: {exc}")

    # --- meta-driven validation (single horizontal row of cells) ------------
    if meta is not None:
        cell_w, cell_h = meta.size
        if cell_w <= 0 or cell_h <= 0:
            return UploadCheck(
                ok=False,
                reason=f"RSI declares non-positive cell size {meta.size}",
                directions=directions,
            )

        if new_h != cell_h:
            return UploadCheck(
                ok=False,
                reason=(
                    f"height {new_h} != cell height {cell_h}; the RSI layout is a "
                    "single horizontal row of cells"
                ),
                directions=directions,
                cell_size=(cell_w, cell_h),
            )

        if new_w % cell_w != 0:
            return UploadCheck(
                ok=False,
                reason=(
                    f"width {new_w} is not a multiple of cell width {cell_w}; the "
                    "row must be a whole number of cells"
                ),
                directions=directions,
                cell_size=(cell_w, cell_h),
            )

        new_cols = new_w // cell_w
        old_cols = 0
        if target_png.exists():
            try:
                with Image.open(target_png) as cur:
                    old_cols = cur.size[0] // cell_w
            except Exception:  # noqa: BLE001 - unreadable current png -> "no cols"
                old_cols = 0

        return UploadCheck(
            ok=True,
            reason="",
            new_cols=new_cols,
            old_cols=old_cols,
            frame_count_changed=(new_cols != old_cols),
            directions=directions,
            cell_size=(cell_w, cell_h),
        )

    # --- no meta.json: plain PNG replace -----------------------------------
    # Accept the new PNG as-is. If a current PNG exists, flag (but never block)
    # a size change so the UI can warn; otherwise it's a free write.
    if target_png.exists():
        try:
            with Image.open(target_png) as cur:
                cur_w, cur_h = cur.size
        except Exception:  # noqa: BLE001 - unreadable current png: treat as no size
            cur_w, cur_h = new_w, new_h
        return UploadCheck(
            ok=True,
            reason="",
            directions=directions,
            cell_size=(new_w, new_h),
            frame_count_changed=((new_w, new_h) != (cur_w, cur_h)),
        )

    return UploadCheck(ok=True, reason="", directions=directions, cell_size=(new_w, new_h))


def _reclamp_delays(
    existing: list[list[float]],
    directions: int,
    frames_per_dir: int,
) -> list[list[float]]:
    """Re-shape a state's delays to ``directions`` x ``frames_per_dir``.

    Mirrors the writer's per-direction rule (``rsi.py``): one aligned inner list
    is built and reused for every direction. Existing delay values are reused
    where they line up; when the frame count grows, the list is padded with the
    last existing value (or :data:`DEFAULT_DELAY` when there is none); when it
    shrinks, the list is truncated.
    """
    # Seed from the first existing direction's values (the writer emits the same
    # inner list for every direction, so direction 0 is representative).
    seed: list[float] = list(existing[0]) if existing and existing[0] else []

    if len(seed) >= frames_per_dir:
        aligned = seed[:frames_per_dir]
    else:
        pad_value = seed[-1] if seed else DEFAULT_DELAY
        aligned = seed + [pad_value] * (frames_per_dir - len(seed))

    return [list(aligned) for _ in range(directions)]


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` via a sibling temp file + ``os.replace``.

    The temp file lives in the same directory (same volume) so ``os.replace``
    is atomic. The temp file is cleaned up if the replace step fails.
    """
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.replace(tmp, target)
    except BaseException:
        # Replace failed: drop the temp file so no debris is left behind.
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def apply_upload(rsi_dir, state_name: str, new_png_path) -> None:
    """Atomically replace ``state_name``'s PNG with ``new_png_path``.

    The sequence is fully-applied-or-fully-rolled-back:

    1. Re-validate; raise ``ValueError`` if invalid.
    2. Snapshot the original ``{state}.png`` bytes (if present) and the original
       ``meta.json`` bytes in memory for recovery.
    3. Copy the new PNG to ``{state}.png.tmp`` then ``os.replace`` it over
       ``{state}.png`` (atomic on the same volume).
    4. If the frame count changed AND the state declares delays, re-clamp ONLY
       this state's ``delays`` to the new frame count and rewrite ``meta.json``
       via temp-then-``os.replace``. Every other meta field, key order, and
       sibling state is preserved verbatim.
    5. On ANY exception during the write sequence, restore the original PNG
       (and meta.json) bytes so the asset is byte-identical to its start state,
       then re-raise a clear error. A locked file (``PermissionError``, e.g.
       Aseprite holding the PNG) surfaces as an actionable error with the
       original left intact.
    """
    rsi_dir = Path(rsi_dir)
    new_png_path = Path(new_png_path)

    check = validate_upload(rsi_dir, state_name, new_png_path)
    if not check.ok:
        raise ValueError(f"upload rejected: {check.reason}")

    # BYOND .dmi: replace the whole file atomically (state_name is irrelevant;
    # the .dmi is one packed sheet). Snapshot for rollback, then temp+replace.
    if rsi_dir.suffix.lower() == ".dmi" or rsi_dir.is_file():
        orig = rsi_dir.read_bytes() if rsi_dir.exists() else None
        try:
            new_bytes = new_png_path.read_bytes()
        except PermissionError as exc:
            raise PermissionError(
                f"cannot read source .dmi (is it open in another program?): "
                f"{new_png_path} ({exc})"
            ) from exc
        try:
            _write_bytes_atomic(rsi_dir, new_bytes)
        except PermissionError as exc:
            if orig is not None:
                try:
                    rsi_dir.write_bytes(orig)
                except OSError:
                    pass
            raise PermissionError(
                f"could not replace {rsi_dir} (a file may be locked by another "
                f"program such as Aseprite); original left intact: {exc}"
            ) from exc
        except BaseException as exc:
            if orig is not None:
                try:
                    rsi_dir.write_bytes(orig)
                except OSError:
                    pass
            raise RuntimeError(
                f"replacing {rsi_dir} failed and was rolled back: {exc}"
            ) from exc
        return

    # meta.json is optional. When present we may surgically update delays; when
    # absent we just replace the PNG by convention.
    meta = None
    try:
        meta = rsi_reader.read_meta(rsi_dir)
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        meta = None

    state = _find_state(meta, state_name) if meta is not None else None

    if state is not None:
        png_target = state.png_path
    else:
        safe = state_name if state_name != "" else "__empty__"
        png_target = rsi_dir / f"{safe}.png"

    meta_path = rsi_dir / "meta.json"
    has_meta = meta is not None and meta_path.exists()

    # --- Snapshot originals for recovery -------------------------------------
    orig_png: bytes | None = png_target.read_bytes() if png_target.exists() else None
    orig_meta: bytes | None = meta_path.read_bytes() if has_meta else None

    # Read the new PNG payload up front so a copy failure happens before we
    # touch the live asset.
    try:
        new_png_bytes = new_png_path.read_bytes()
    except PermissionError as exc:
        raise PermissionError(
            f"cannot read source PNG (is it open in another program?): "
            f"{new_png_path} ({exc})"
        ) from exc

    png_replaced = False
    try:
        # --- Step 3: atomic PNG replace --------------------------------------
        _write_bytes_atomic(png_target, new_png_bytes)
        png_replaced = True

        # --- Step 4: surgical meta delays update (only when meta exists) -----
        if has_meta and state is not None and check.frame_count_changed and state.delays:
            directions = max(1, state.directions)
            frames_per_dir = max(1, check.new_cols // directions)
            new_delays = _reclamp_delays(state.delays, directions, frames_per_dir)

            # Load -> mutate only this state's "delays" -> dump. Python dicts
            # preserve insertion order, so version/license/copyright/size and
            # all other states keep their place and values.
            data = json.loads(orig_meta.decode("utf-8"))
            for entry in data.get("states", []):
                if entry.get("name") == state_name:
                    entry["delays"] = new_delays
                    break
            new_meta_bytes = (json.dumps(data, indent=2) + "\n").encode("utf-8")
            _write_bytes_atomic(meta_path, new_meta_bytes)

    except PermissionError as exc:
        _restore(png_target, orig_png, meta_path, orig_meta, png_replaced)
        raise PermissionError(
            f"could not write {state_name!r} in {rsi_dir} (a file may be locked "
            f"by another program such as Aseprite); original left intact: {exc}"
        ) from exc
    except BaseException as exc:
        _restore(png_target, orig_png, meta_path, orig_meta, png_replaced)
        raise RuntimeError(
            f"upload of {state_name!r} in {rsi_dir} failed and was rolled back: "
            f"{exc}"
        ) from exc


def _restore(
    png_target: Path,
    orig_png: bytes | None,
    meta_path: Path,
    orig_meta: bytes | None,
    png_replaced: bool,
) -> None:
    """Best-effort restoration of originals after a failed write sequence.

    Restores meta.json when it existed (its only legitimate change is the
    surgical delays edit) and the PNG only if we had already replaced it.
    Restoration uses direct writes (not atomic) because the goal is solely to
    return the bytes to their prior state; failures here are swallowed so the
    original exception propagates.
    """
    if orig_meta is not None:
        try:
            meta_path.write_bytes(orig_meta)
        except OSError:
            pass

    if png_replaced:
        try:
            if orig_png is not None:
                png_target.write_bytes(orig_png)
            elif png_target.exists():
                # There was no original PNG (new state); remove what we wrote.
                png_target.unlink()
        except OSError:
            pass

    # Clean up any stray temp files from the atomic writers.
    for stray in (
        png_target.with_name(png_target.name + ".tmp"),
        meta_path.with_name(meta_path.name + ".tmp"),
    ):
        try:
            if stray.exists():
                stray.unlink()
        except OSError:
            pass
