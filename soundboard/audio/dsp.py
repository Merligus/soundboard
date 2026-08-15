"""Pure-numpy edit operations. No GStreamer, no Qt, no I/O — headless-testable.

These are the primitives behind every editor command. Two rules run through all
of them:

* **Nothing is clamped.** float32 keeps the headroom; clipping happens at export.
  That is what makes `apply_gain` exactly invertible, so undo stores no payload.
* **Every cut is crossfaded.** Concatenating at an arbitrary sample almost always
  produces an audible click, and per the design that is the single most-noticed
  editor artifact.

Envelope shapes are shared by fades and crossfades so a fade-out into a fade-in
sums to unity power.
"""

from __future__ import annotations

from typing import Literal

import numpy as np

from .format import DTYPE, RATE, AudioBuffer

Shape = Literal["log", "linear", "scurve"]

#: Join crossfade length. 5 ms is short enough to be inaudible as a fade and
#: long enough to kill the click. Design §6.4.
JOIN_MS = 5.0


# ---------------------------------------------------------------- envelopes
def envelope(n: int, shape: Shape = "log", rising: bool = True) -> np.ndarray:
    """A (n,) float32 ramp in [0, 1]."""
    if n <= 0:
        return np.zeros(0, DTYPE)
    if n == 1:
        return np.ones(1, DTYPE) if rising else np.zeros(1, DTYPE)
    t = np.linspace(0.0, 1.0, n, dtype=DTYPE)
    if shape == "linear":
        env = t
    elif shape == "scurve":
        env = t * t * (3.0 - 2.0 * t)
    else:  # "log" — sin(t*pi/2), the smoothest of the three and the default
        env = np.sin(t * (np.pi / 2.0)).astype(DTYPE)
    return env if rising else env[::-1].copy()


def _equal_power(n: int) -> tuple[np.ndarray, np.ndarray]:
    """(fade_out, fade_in) whose squares sum to 1 — constant power across a join."""
    t = np.linspace(0.0, 1.0, max(n, 1), dtype=DTYPE)
    return np.cos(t * (np.pi / 2.0)).astype(DTYPE), np.sin(t * (np.pi / 2.0)).astype(DTYPE)


def ms_to_frames(ms: float, rate: int = RATE) -> int:
    return max(0, int(round(ms * rate / 1000.0)))


# ------------------------------------------------------------------- gain
def apply_gain(data: np.ndarray, factor: float,
               start: int = 0, end: int | None = None) -> np.ndarray:
    """Multiply [start:end) by `factor`, in place. Never clamps."""
    end = len(data) if end is None else end
    if end > start:
        data[start:end] *= DTYPE(factor)
    return data


def db_to_gain(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def gain_to_db(gain: float) -> float:
    return float(20.0 * np.log10(max(gain, 1e-12)))


def ui_percent_to_gain(percent: float) -> float:
    """Plasma/PulseAudio's cubic curve, so our sliders feel like the system's."""
    return float(max(0.0, percent) / 100.0) ** 3


# ------------------------------------------------------------------- fades
def apply_fade(data: np.ndarray, start: int, end: int,
               rising: bool, shape: Shape = "log") -> np.ndarray:
    """Fade in (rising) or out across [start:end), in place."""
    n = end - start
    if n > 0:
        data[start:end] *= envelope(n, shape, rising)[:, None]
    return data


# ------------------------------------------------------------- cut / crop
def crossfade_join(head: np.ndarray, tail: np.ndarray,
                   frames: int | None = None, rate: int = RATE) -> np.ndarray:
    """Concatenate with a short equal-power crossfade over the seam.

    The overlap is taken from the *end* of `head` and the *start* of `tail`, so
    the result is shorter than a raw concatenation by `frames`.
    """
    if len(head) == 0:
        return tail.copy()
    if len(tail) == 0:
        return head.copy()
    n = ms_to_frames(JOIN_MS, rate) if frames is None else frames
    n = min(n, len(head), len(tail))
    if n <= 0:
        return np.concatenate([head, tail])
    fo, fi = _equal_power(n)
    seam = head[-n:] * fo[:, None] + tail[:n] * fi[:, None]
    return np.concatenate([head[:-n], seam, tail[n:]])


def cut_out(data: np.ndarray, start: int, end: int, rate: int = RATE) -> np.ndarray:
    """Delete [start:end) and join the remainder with a crossfade."""
    if end <= start:
        return data.copy()
    return crossfade_join(data[:start], data[end:], rate=rate)


def crop(data: np.ndarray, start: int, end: int) -> np.ndarray:
    """Keep only [start:end) — 'cut an interval to use as the final sound'."""
    return data[start:end].copy()


def insert_silence(data: np.ndarray, at: int, frames: int) -> np.ndarray:
    pad = np.zeros((max(0, frames), data.shape[1]), DTYPE)
    return np.concatenate([data[:at], pad, data[at:]])


# -------------------------------------------------------------- normalize
def normalize_factor(data: np.ndarray, target_db: float = -0.1) -> float:
    """Scalar that brings the peak to `target_db` dBFS. 0.0 for pure silence."""
    peak = float(np.abs(data).max()) if len(data) else 0.0
    return 0.0 if peak <= 0.0 else db_to_gain(target_db) / peak


def limit(block: np.ndarray, state: float, attack: float = 0.5,
          release: float = 0.005) -> tuple[np.ndarray, float]:
    """One-pole safety limiter over one block. Returns (block, new_state).

    A guard against four overlapping loud clips, not a mastering tool.
    """
    peak = float(np.abs(block).max()) if len(block) else 0.0
    target = 1.0 if peak <= 1.0 else 1.0 / peak
    coeff = attack if target < state else release
    state = state + (target - state) * coeff
    if state < 1.0:
        block *= DTYPE(state)
    return block, state


# ------------------------------------------------------------------ peaks
def peak_pyramid(data: np.ndarray, factor: int = 256,
                 levels: int = 8) -> list[np.ndarray]:
    """Min/max pyramid for fast waveform repaint.

    Level 0 reduces `factor` frames to one (min, max) pair per channel; each
    further level reduces by `factor` again. Returned arrays have shape
    (buckets, channels, 2) with [..., 0] = min and [..., 1] = max.

    Drawing a long recording then costs one strided slice instead of touching
    every sample, which is what keeps the editor at 60 fps.
    """
    out: list[np.ndarray] = []
    n = len(data)
    if n == 0:
        return out

    # --- level 0: the only level that reads raw samples ------------------
    if n < factor:
        # Shorter than one bucket — a single bucket spanning everything.
        lo, hi = data.min(axis=0), data.max(axis=0)
        out.append(np.stack([lo, hi], axis=-1)[None, ...].astype(DTYPE))
        return out

    buckets = n // factor
    usable = buckets * factor
    chunk = data[:usable].reshape(buckets, factor, data.shape[1])
    lo, hi = chunk.min(axis=1), chunk.max(axis=1)
    if usable < n:  # fold the trailing partial bucket in rather than dropping it
        tail = data[usable:]
        lo[-1] = np.minimum(lo[-1], tail.min(axis=0))
        hi[-1] = np.maximum(hi[-1], tail.max(axis=0))
    out.append(np.stack([lo, hi], axis=-1).astype(DTYPE))

    # --- higher levels reduce the level below, never the audio -----------
    for _ in range(1, levels):
        prev = out[-1]
        buckets = len(prev) // factor
        if buckets < 1:
            break                      # cannot reduce any further
        usable = buckets * factor
        chunk = prev[:usable].reshape(buckets, factor, prev.shape[1], 2)
        lo, hi = chunk[..., 0].min(axis=1), chunk[..., 1].max(axis=1)
        if usable < len(prev):
            tail = prev[usable:]
            lo[-1] = np.minimum(lo[-1], tail[..., 0].min(axis=0))
            hi[-1] = np.maximum(hi[-1], tail[..., 1].max(axis=0))
        out.append(np.stack([lo, hi], axis=-1).astype(DTYPE))
    return out


def zero_crossing(data: np.ndarray, frame: int, search: int) -> int:
    """Nearest zero crossing to `frame` within +-search, else `frame` unchanged.

    Snapping a selection edge here stops cuts from clicking before the join
    crossfade even has to work.
    """
    if len(data) == 0:
        return frame
    lo, hi = max(0, frame - search), min(len(data), frame + search)
    if hi - lo < 2:
        return frame
    mono = data[lo:hi].mean(axis=1)
    sign_change = np.nonzero(np.diff(np.signbit(mono)))[0]
    if len(sign_change) == 0:
        return frame
    idx = sign_change + lo
    return int(idx[np.argmin(np.abs(idx - frame))])


# ------------------------------------------------------------------ helper
def buffer_op(buf: AudioBuffer, data: np.ndarray) -> AudioBuffer:
    return AudioBuffer(data, buf.rate)
