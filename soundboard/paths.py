"""XDG locations and atomic JSON persistence.

Every write goes through `write_json`, which writes a temporary file in the same
directory and then `os.replace`s it into place. `os.replace` is atomic on POSIX,
so a crash or a full disk mid-write leaves the previous file intact rather than a
truncated one — losing a user's whole library to a half-written file is the kind
of failure that is unacceptable and trivially avoidable.

Readers tolerate a missing or corrupt file by returning a default, so a bad file
degrades to "empty library" instead of a crash at startup.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

APP = "soundboard"


def _xdg(env: str, default: Path) -> Path:
    v = os.environ.get(env)
    return (Path(v) if v else default) / APP


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", Path.home() / ".config")


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", Path.home() / ".local/share")


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", Path.home() / ".cache")


def library_dir() -> Path:
    """Where copied-in audio files live."""
    return data_dir() / "library"


def recordings_dir() -> Path:
    return data_dir() / "recordings"


def recovery_dir() -> Path:
    return data_dir() / "recovery"


def desktop_file() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(base) / "applications" / f"{APP}.desktop"


def library_file() -> Path:
    return config_dir() / "library.json"


def settings_file() -> Path:
    return config_dir() / "settings.json"


def state_file() -> Path:
    return config_dir() / "state.json"


def write_json(path: Path, payload: dict) -> None:
    """Atomically replace `path` with `payload`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)      # atomic on POSIX
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path, default: dict | None = None) -> dict:
    """Read JSON, returning `default` for anything unreadable."""
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else (default or {})
    except (OSError, json.JSONDecodeError, ValueError):
        return default or {}


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """A free path like `<stem><suffix>`, `<stem>-2<suffix>`, ..."""
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{n}{suffix}"
        n += 1
    return candidate


def safe_name(name: str) -> str:
    """A filesystem-safe version of a user-supplied name."""
    bad = '/\\:*?"<>|\0'
    out = "".join("-" if c in bad else c for c in name).strip(" .")
    return out[:120] or "unnamed"
