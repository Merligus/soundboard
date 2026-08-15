"""Undo commands. Every one stores the minimum needed to invert itself.

Full-buffer snapshots are not viable: 48 kHz float32 stereo is 23 MB/min, so a
5-minute recording at 30 undo levels would be ~3.5 GB. And the depth cannot be
lowered later to reclaim memory — `setUndoLimit()` on a non-empty stack is
silently ignored (verified on Qt 6.11). So each command bounds its own payload:

| command | stores |
|---|---|
| `DeleteSelection` | the removed region plus the crossfade margins |
| `Crop` | the head and tail that were discarded |
| `Gain` / `Normalize` | **nothing** — exactly invertible, because editing never clamps |
| `Fade` | the faded region (an envelope through zero destroys information) |
| `InsertSilence` | nothing |

Payloads at or above `SPILL_BYTES` are written to a memmap under
`~/.cache/soundboard/undo/` instead of being held in RAM. `QUndoCommand`
ownership passes to C++, so `__del__` is not a reliable cleanup hook — the
editor unlinks spill files in `closeEvent`, and `sweep_spill()` clears anything
a crash left behind.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

import numpy as np
from PySide6.QtGui import QUndoCommand

from ...audio import dsp
from ...audio.format import DTYPE
from .document import EditDocument

SPILL_DIR = Path.home() / ".cache/soundboard/undo"
SPILL_BYTES = 64 * 1024 * 1024
#: Below this factor a gain is treated as destructive and snapshotted, because
#: dividing back by it would amplify float error into noise.
MIN_INVERTIBLE_GAIN = 1e-6


def sweep_spill(max_age_days: float = 1.0) -> int:
    """Delete stale undo spill files. Returns how many were removed."""
    if not SPILL_DIR.is_dir():
        return 0
    import time
    cutoff = time.time() - max_age_days * 86400
    n = 0
    for f in SPILL_DIR.glob("*.npy"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


class _Payload:
    """An audio region held in RAM, or spilled to disk when large."""

    def __init__(self, data: np.ndarray):
        self.path: Path | None = None
        self._array: np.ndarray | None = None
        if data.nbytes >= SPILL_BYTES:
            try:
                SPILL_DIR.mkdir(parents=True, exist_ok=True)
                self.path = SPILL_DIR / f"{uuid.uuid4().hex}.npy"
                mm = np.lib.format.open_memmap(
                    self.path, mode="w+", dtype=DTYPE, shape=data.shape)
                mm[:] = data
                mm.flush()
                del mm
            except OSError:
                self.path = None
                self._array = data.copy()
        else:
            self._array = data.copy()

    def get(self) -> np.ndarray:
        if self._array is not None:
            return self._array
        if self.path is not None and self.path.exists():
            return np.asarray(np.load(self.path, mmap_mode="r"))
        # Spill lost (cache cleared mid-session): a silent region of the right
        # shape keeps undo structurally valid instead of raising.
        return np.zeros((0, 2), DTYPE)

    def release(self) -> None:
        self._array = None
        if self.path is not None:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.path = None

    @property
    def nbytes(self) -> int:
        if self._array is not None:
            return int(self._array.nbytes)
        try:
            return self.path.stat().st_size if self.path else 0
        except OSError:
            return 0


class _DocCommand(QUndoCommand):
    """Base: holds the document and tracks spill payloads for cleanup."""

    def __init__(self, doc: EditDocument, text: str):
        super().__init__(text)
        self.doc = doc
        self._payloads: list[_Payload] = []

    def _keep(self, data: np.ndarray) -> _Payload:
        p = _Payload(data)
        self._payloads.append(p)
        return p

    def release(self) -> None:
        for p in self._payloads:
            p.release()
        self._payloads.clear()

    @property
    def payload_bytes(self) -> int:
        return sum(p.nbytes for p in self._payloads)


class SpliceCommand(_DocCommand):
    """Replace `[at:at+len(old))` with `new`, invertibly.

    The general length-changing edit. Both sides are stored, so it is exact even
    when the replacement blends samples the way a crossfaded join does.
    """

    def __init__(self, doc: EditDocument, at: int, old: np.ndarray,
                 new: np.ndarray, text: str):
        super().__init__(doc, text)
        self.at = int(at)
        self._old = self._keep(old)
        self._new = self._keep(new)
        self._old_len = len(old)
        self._new_len = len(new)

    def redo(self) -> None:
        d = self.doc.data
        self.doc.replace_all(np.concatenate(
            [d[:self.at], self._new.get(), d[self.at + self._old_len:]]))

    def undo(self) -> None:
        d = self.doc.data
        self.doc.replace_all(np.concatenate(
            [d[:self.at], self._old.get(), d[self.at + self._new_len:]]))


def delete_selection(doc: EditDocument, start: int, end: int) -> SpliceCommand | None:
    """Cut an interval OUT and join the remainder with a crossfade.

    The join blends `JOIN_MS` on each side, so the samples adjacent to the cut
    are modified too. Undo therefore has to restore the removed region *plus*
    those margins — which is why this is built as a splice rather than a
    "re-insert what was removed".
    """
    s, e = doc.buffer.clamp_range(start, end)
    if e <= s:
        return None
    data = doc.data
    n = min(dsp.ms_to_frames(dsp.JOIN_MS, doc.rate), s, max(0, len(data) - e))
    a, b = s - n, e + n
    old = data[a:b].copy()
    if n > 0:
        fo, fi = dsp._equal_power(n)
        new = data[a:s] * fo[:, None] + data[e:e + n] * fi[:, None]
    else:
        new = np.zeros((0, data.shape[1]), DTYPE)
    return SpliceCommand(doc, a, old, np.ascontiguousarray(new), "Delete selection")


class CropCommand(_DocCommand):
    """Keep only the selection — 'cut an interval to use as the final sound'.

    Stores the discarded head and tail, which is strictly less than storing the
    whole buffer both ways.
    """

    def __init__(self, doc: EditDocument, start: int, end: int):
        super().__init__(doc, "Crop to selection")
        self.start, self.end = doc.buffer.clamp_range(start, end)
        self._head = self._keep(doc.data[:self.start])
        self._tail = self._keep(doc.data[self.end:])

    def redo(self) -> None:
        self.doc.replace_all(self.doc.data[self.start:self.end].copy())

    def undo(self) -> None:
        self.doc.replace_all(np.concatenate(
            [self._head.get(), self.doc.data, self._tail.get()]))


class GainCommand(_DocCommand):
    """Multiply a region by a factor.

    Stores **nothing** in the normal case: because editing never clamps, the
    inverse is a division. Not bit-exact (float32 multiply-then-divide leaves
    ~1e-7 relative error, far below audibility) but exact in level. A factor at
    or below `MIN_INVERTIBLE_GAIN` is destructive, so that case snapshots.
    """

    def __init__(self, doc: EditDocument, start: int, end: int, factor: float,
                 text: str | None = None):
        super().__init__(doc, text or f"Gain {dsp.gain_to_db(factor):+.1f} dB")
        self.start, self.end = doc.buffer.clamp_range(start, end)
        self.factor = float(factor)
        self._snapshot = (self._keep(doc.data[self.start:self.end])
                          if abs(self.factor) < MIN_INVERTIBLE_GAIN else None)

    def redo(self) -> None:
        dsp.apply_gain(self.doc.data, self.factor, self.start, self.end)
        self.doc.touch_region(self.start, self.end)

    def undo(self) -> None:
        if self._snapshot is not None:
            self.doc.data[self.start:self.end] = self._snapshot.get()
        else:
            dsp.apply_gain(self.doc.data, 1.0 / self.factor, self.start, self.end)
        self.doc.touch_region(self.start, self.end)


class NormalizeCommand(GainCommand):
    """Scale the whole buffer so its peak sits just below full scale."""

    def __init__(self, doc: EditDocument, target_db: float = -0.1):
        factor = dsp.normalize_factor(doc.data, target_db)
        super().__init__(doc, 0, doc.frames, factor or 1.0,
                         text=f"Normalize to {target_db:g} dBFS")


class FadeCommand(_DocCommand):
    """Fade a region in or out. Stores the region, since an envelope through
    zero cannot be inverted."""

    def __init__(self, doc: EditDocument, start: int, end: int, rising: bool,
                 shape: Literal["log", "linear", "scurve"] = "log"):
        super().__init__(doc, f"Fade {'in' if rising else 'out'}")
        self.start, self.end = doc.buffer.clamp_range(start, end)
        self.rising = rising
        self.shape = shape
        self._snapshot = self._keep(doc.data[self.start:self.end])

    def redo(self) -> None:
        dsp.apply_fade(self.doc.data, self.start, self.end, self.rising, self.shape)
        self.doc.touch_region(self.start, self.end)

    def undo(self) -> None:
        self.doc.data[self.start:self.end] = self._snapshot.get()
        self.doc.touch_region(self.start, self.end)


class InsertSilenceCommand(_DocCommand):
    """Splice zeros in. Invertible by deleting the same span, so stores nothing."""

    def __init__(self, doc: EditDocument, at: int, frames: int):
        super().__init__(doc, "Insert silence")
        self.at = max(0, min(int(at), doc.frames))
        self.frames = max(0, int(frames))

    def redo(self) -> None:
        self.doc.replace_all(dsp.insert_silence(self.doc.data, self.at, self.frames))

    def undo(self) -> None:
        d = self.doc.data
        self.doc.replace_all(np.concatenate([d[:self.at], d[self.at + self.frames:]]))


class ReverseCommand(_DocCommand):
    """Reverse a region. Its own inverse, so stores nothing."""

    def __init__(self, doc: EditDocument, start: int, end: int):
        super().__init__(doc, "Reverse")
        self.start, self.end = doc.buffer.clamp_range(start, end)

    def _flip(self) -> None:
        self.doc.data[self.start:self.end] = self.doc.data[self.start:self.end][::-1]
        self.doc.touch_region(self.start, self.end)

    redo = _flip
    undo = _flip
