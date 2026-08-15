"""Loading, saving and importing into the library.

Import defaults to **copying** the file into `~/.local/share/soundboard/library/`,
so the library survives the user reorganising their Downloads folder. Referencing
in place is available for people who keep a curated sound folder and would rather
not duplicate it.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from .. import paths
from ..audio.decode import DecodeError, decode, duration_of
from ..audio.format import AudioBuffer
from .model import SCHEMA_VERSION, Library, Sound


def load() -> Library:
    """Read the library, tolerating a missing or corrupt file."""
    data = paths.read_json(paths.library_file(), {})
    version = data.get("version", SCHEMA_VERSION)
    if version > SCHEMA_VERSION:
        # A newer app wrote this. Load what we understand rather than refusing
        # to start, but do not overwrite until the user changes something.
        pass
    return Library.from_dict(data)


def save(lib: Library) -> None:
    paths.write_json(paths.library_file(), lib.to_dict())


def _target_for(src: Path, group_name: str | None) -> Path:
    sub = paths.library_dir() / paths.safe_name(group_name) if group_name \
        else paths.library_dir()
    return paths.unique_path(sub, paths.safe_name(src.stem), src.suffix.lower())


def import_file(lib: Library, src: Path, group_id: str | None = None,
                copy: bool = True, decode_now: bool = False) -> Sound:
    """Add one file to the library.

    Metadata comes from `ffprobe` rather than a full decode, so importing a
    hundred files does not mean decoding a hundred files. Pass `decode_now` to
    force a decode (used when the caller already needs the audio).
    """
    src = Path(src)
    if not src.is_file():
        raise DecodeError(f"{src} does not exist")

    path = src
    if copy:
        group = lib.group(group_id) if group_id else None
        dest = _target_for(src, group.name if group else None)
        try:
            shutil.copy2(src, dest)
            path = dest
        except OSError as e:
            raise DecodeError(f"could not copy {src.name} into the library: {e}") from e

    sound = Sound(path=path, name=src.stem, group_id=group_id, added_at=time.time())
    if decode_now:
        sound.attach(decode(path))
    else:
        d = duration_of(path)
        if d is not None:
            sound.duration = d
    return lib.add_sound(sound)


def adopt_buffer(lib: Library, buf: AudioBuffer, path: Path, name: str,
                 group_id: str | None = None) -> Sound:
    """Register an already-written file whose audio is in hand (a recording)."""
    existing = lib.by_path(path)
    if existing is not None:
        existing.attach(buf)
        existing.name = name
        return existing
    s = Sound(path=path, name=name, group_id=group_id, added_at=time.time())
    s.attach(buf)
    return lib.add_sound(s)


def ensure_loaded(sound: Sound) -> AudioBuffer:
    """Decode on demand and cache. Raises DecodeError if the file is gone."""
    if sound.buffer is not None:
        return sound.buffer
    buf = decode(sound.path)
    sound.attach(buf)
    return buf


def remove(lib: Library, sound_ids: list[str], delete_files: bool = False
           ) -> tuple[int, list[str]]:
    """Remove sounds from the library, optionally unlinking their files.

    Returns (removed_count, errors). Only files that actually live inside the
    library directory are ever unlinked when `delete_files` is set — a
    referenced-in-place file belongs to the user, and deleting the original of
    something they merely pointed at would be indefensible.
    """
    errors: list[str] = []
    removed = 0
    lib_root = paths.library_dir().resolve()
    for sid in list(sound_ids):
        s = lib.sound(sid)
        if s is None:
            continue
        if delete_files:
            try:
                resolved = s.path.resolve()
                inside = resolved.is_relative_to(lib_root)
            except (OSError, ValueError):
                resolved, inside = s.path, False
            if inside:
                try:
                    resolved.unlink(missing_ok=True)
                except OSError as e:
                    errors.append(f"{s.name}: {e}")
            else:
                errors.append(
                    f"{s.name}: left on disk (outside the library folder)")
        lib.remove_sound(sid)
        removed += 1
    return removed, errors


def prune_missing(lib: Library) -> list[Sound]:
    """Drop entries whose files have disappeared. Returns what was dropped."""
    gone = lib.missing_sounds
    for s in gone:
        lib.remove_sound(s.id)
    return gone
