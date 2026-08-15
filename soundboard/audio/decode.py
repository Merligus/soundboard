"""Import any audio file into the canonical buffer, plus export.

Two paths, because neither alone is sufficient here:

* **libsndfile** (`python-soundfile`) for the formats it handles natively at
  48 kHz — WAV/FLAC/OGG/Opus/MP3/AIFF/CAF. ~2 ms for a short clip, no process.
* **ffmpeg** for everything else and for any rate change, resampling with soxr.

Deliberately **not** GStreamer's `decodebin`: `gst-plugins-good` is absent on
this machine, so there is no WAV demuxer at all (`wavparse` is missing, and
gst-libav's `avmux_wav` can only *mux*). Routing imports through `decodebin`
would fail on the first file dragged in. GStreamer is used only at the PipeWire
boundary, where it is the only option.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from .format import DTYPE, RATE, AudioBuffer

#: Containers libsndfile reads directly. Anything else goes through ffmpeg.
_SNDFILE_EXT = {".wav", ".wave", ".flac", ".ogg", ".oga", ".opus", ".aiff",
                ".aif", ".aifc", ".au", ".caf", ".w64", ".rf64", ".mp3"}

#: Export subtypes by (format, quality label).
EXPORT_FORMATS = {
    "wav16": ("WAV", "PCM_16"),
    "wav24": ("WAV", "PCM_24"),
    "wav32f": ("WAV", "FLOAT"),
    "flac16": ("FLAC", "PCM_16"),
    "flac24": ("FLAC", "PCM_24"),
    "ogg": ("OGG", "VORBIS"),
    "mp3": ("MP3", "MPEG_LAYER_III"),
}


class DecodeError(RuntimeError):
    pass


def probe(path: Path | str) -> dict:
    """ffprobe metadata. Returns {} when ffprobe is unavailable or unhappy."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_streams", "-show_format", str(path)],
            capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            return {}
        return json.loads(r.stdout or "{}")
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
        return {}


def _audio_stream(info: dict) -> dict | None:
    for s in info.get("streams", []):
        if s.get("codec_type") == "audio":
            return s
    return None


def duration_of(path: Path | str) -> float | None:
    info = probe(path)
    s = _audio_stream(info) or {}
    for src in (s.get("duration"), info.get("format", {}).get("duration")):
        try:
            return float(src)
        except (TypeError, ValueError):
            continue
    return None


def _decode_sndfile(path: Path) -> AudioBuffer | None:
    try:
        import soundfile as sf
    except ImportError:
        return None
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:
        return None
    if sr != RATE:
        return None                      # let ffmpeg resample with soxr
    return AudioBuffer(np.ascontiguousarray(data))


def _decode_ffmpeg(path: Path, channels: int | None = None) -> AudioBuffer:
    """Universal decoder. Emits raw f32le on stdout, so no container to parse."""
    info = probe(path)
    st = _audio_stream(info)
    if st is None:
        raise DecodeError(f"no audio stream in {path.name}")
    if channels is None:
        try:
            channels = min(2, max(1, int(st.get("channels", 2))))
        except (TypeError, ValueError):
            channels = 2

    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0",
           "-af", f"aresample=resampler=soxr:precision=28:out_sample_rate={RATE}",
           "-ac", str(channels), "-f", "f32le", "-acodec", "pcm_f32le", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except (subprocess.SubprocessError, OSError) as e:
        raise DecodeError(f"ffmpeg failed on {path.name}: {e}") from e
    if r.returncode != 0:
        msg = (r.stderr or b"").decode(errors="replace").strip().splitlines()
        raise DecodeError(f"ffmpeg failed on {path.name}: {msg[-1] if msg else '?'}")
    if not r.stdout:
        raise DecodeError(f"{path.name} decoded to nothing")
    return AudioBuffer.from_bytes(r.stdout, channels)


def decode(path: Path | str, prefer_ffmpeg: bool = False) -> AudioBuffer:
    """Load any supported file as 48 kHz float32.

    Channels are preserved up to stereo — a mono file stays mono so the mixer
    can upmix it at unity rather than us doubling the memory on import.
    """
    p = Path(path)
    if not p.is_file():
        raise DecodeError(f"{p} does not exist")
    if not prefer_ffmpeg and p.suffix.lower() in _SNDFILE_EXT:
        buf = _decode_sndfile(p)
        if buf is not None:
            if buf.channels > 2:
                return AudioBuffer(buf.data[:, :2].copy())
            return buf
    return _decode_ffmpeg(p)


def export(buf: AudioBuffer, path: Path | str, fmt: str = "wav16",
           normalize: bool = False) -> Path:
    """Write a buffer out, clipping (or normalising) only at this boundary.

    Editing never clamps, so this is the one place peaks above 1.0 are resolved.
    """
    import soundfile as sf

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = buf.data
    peak = float(np.abs(data).max()) if buf.frames else 0.0
    if normalize and peak > 0:
        data = data * (10 ** (-0.1 / 20) / peak)
    else:
        data = np.clip(data, -1.0, 1.0)

    if fmt in ("m4a", "aac"):
        return _export_ffmpeg(AudioBuffer(data.astype(DTYPE)), p)
    container, subtype = EXPORT_FORMATS.get(fmt, EXPORT_FORMATS["wav16"])
    sf.write(str(p), data, RATE, format=container, subtype=subtype)
    return p


def _export_ffmpeg(buf: AudioBuffer, path: Path) -> Path:
    """AAC/M4A is the one format libsndfile cannot write here."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE),
           "-ac", str(buf.channels), "-i", "-", "-c:a", "aac", "-b:a", "192k",
           str(path)]
    try:
        r = subprocess.run(cmd, input=buf.to_bytes(), capture_output=True, timeout=300)
    except (subprocess.SubprocessError, OSError) as e:
        raise DecodeError(f"ffmpeg export failed: {e}") from e
    if r.returncode != 0:
        raise DecodeError((r.stderr or b"").decode(errors="replace")[:200])
    return path


def available_export_formats() -> list[str]:
    """Which export formats this machine can actually produce."""
    out = []
    try:
        import soundfile as sf
        have = set(sf.available_formats())
        for key, (container, _sub) in EXPORT_FORMATS.items():
            if container in have:
                out.append(key)
    except ImportError:
        pass
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=10)
        out.append("m4a")
    except (subprocess.SubprocessError, OSError):
        pass
    return out
