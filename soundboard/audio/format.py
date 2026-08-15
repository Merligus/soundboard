"""The canonical in-memory audio representation.

One shape, everywhere: float32, (frames, channels), C-contiguous, 48 kHz.

Why this exact layout (see docs/DESIGN.md §5.1):

* **float32** is PipeWire's internal format, GStreamer's F32LE, libsndfile's
  `dtype='float32'` and numpy's fast path — zero conversions anywhere.
* **(frames, channels) C-contiguous IS interleaved in memory**, so `.tobytes()`
  is byte-identical to `audio/x-raw,format=F32LE,layout=interleaved`. No
  transpose at the push site. At the same time `a[s:e]` slices time and
  `a[:, 0]` picks a channel, which is what the editor wants.
* **Always 48 kHz** — the graph is rate-locked, so resampling is a no-op in
  every live pipeline and "play this interval" is exact integer arithmetic.
* **Channels are NOT normalised to stereo.** A mono mic recording stays (N, 1):
  honest, half the memory, and the mixer upmixes at unity for free.
* **Never clamped during editing.** float32 has ample headroom; clipping happens
  only at export. This is precisely what makes a gain edit exactly invertible,
  which is what lets undo store nothing for it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

RATE = 48000
DTYPE = np.float32


def coerce(data: np.ndarray) -> np.ndarray:
    """Force any sane array into the canonical layout.

    Accepts (N,) mono and (N, C); returns float32 C-contiguous (N, C).
    """
    a = np.asarray(data)
    if a.ndim == 1:
        a = a[:, None]
    elif a.ndim != 2:
        raise ValueError(f"expected 1-D or 2-D audio, got shape {a.shape}")
    if a.dtype != DTYPE:
        a = a.astype(DTYPE)
    return np.ascontiguousarray(a)


@dataclass
class AudioBuffer:
    """A block of audio. `data` is always (frames, channels) float32."""

    data: np.ndarray
    rate: int = RATE

    def __post_init__(self) -> None:
        self.data = coerce(self.data)
        if self.rate <= 0:
            raise ValueError(f"bad rate {self.rate}")

    # -- geometry ---------------------------------------------------------
    @property
    def frames(self) -> int:
        return int(self.data.shape[0])

    @property
    def channels(self) -> int:
        return int(self.data.shape[1])

    @property
    def seconds(self) -> float:
        return self.frames / self.rate

    @property
    def nbytes(self) -> int:
        return int(self.data.nbytes)

    def __len__(self) -> int:
        return self.frames

    # -- constructors -----------------------------------------------------
    @classmethod
    def silence(cls, frames: int, channels: int = 2, rate: int = RATE) -> "AudioBuffer":
        return cls(np.zeros((max(0, frames), channels), DTYPE), rate)

    @classmethod
    def from_bytes(cls, raw: bytes, channels: int, rate: int = RATE) -> "AudioBuffer":
        """Interpret interleaved F32LE bytes — the appsink/appsrc wire format."""
        if channels < 1:
            raise ValueError("channels must be >= 1")
        a = np.frombuffer(raw, DTYPE)
        usable = (a.size // channels) * channels
        return cls(a[:usable].reshape(-1, channels).copy(), rate)

    def to_bytes(self) -> bytes:
        """Interleaved F32LE — byte-identical to what pipewiresink expects."""
        return self.data.tobytes()

    # -- time <-> frames --------------------------------------------------
    def frame_at(self, seconds: float) -> int:
        return int(round(seconds * self.rate))

    def clamp_range(self, start: int, end: int) -> tuple[int, int]:
        """Clamp and order a frame interval to something safe to slice."""
        start, end = int(start), int(end)
        if end < start:
            start, end = end, start
        return max(0, min(start, self.frames)), max(0, min(end, self.frames))

    # -- misc -------------------------------------------------------------
    def copy(self) -> "AudioBuffer":
        return AudioBuffer(self.data.copy(), self.rate)

    def slice(self, start: int, end: int) -> "AudioBuffer":
        s, e = self.clamp_range(start, end)
        return AudioBuffer(self.data[s:e].copy(), self.rate)

    def peak(self) -> float:
        return float(np.abs(self.data).max()) if self.frames else 0.0

    def rms(self) -> float:
        if not self.frames:
            return 0.0
        return float(np.sqrt(np.mean(self.data.astype(np.float64) ** 2)))

    def __repr__(self) -> str:
        return (f"AudioBuffer({self.frames} frames, {self.channels}ch, "
                f"{self.rate}Hz, {self.seconds:.3f}s)")
