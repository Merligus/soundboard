"""Min/max peak reduction for waveform drawing. Pure numpy, headless-testable.

A waveform is drawn one vertical line per pixel column, so what the view needs is
the min and max sample inside each column — never the samples themselves. At a
zoomed-out view one column can span tens of thousands of frames, and touching
them all on every repaint is what makes naive waveform widgets stutter.

So a coarse min/max level is built once per edit (`factor` frames per bucket),
and columns are aggregated from *that* instead of from the audio. A 10-minute
stereo recording reduces from 28.8 M frames to ~112 K buckets, and a full-width
repaint then reads ~112 K values rather than 28.8 M.

`np.minimum.reduceat` does the aggregation in one call, which matters for a
second reason beyond speed: an unbounded pure-Python loop on the GUI thread
would stall the audio feeder (measured: two non-yielding loops produced a
1368 ms stall), so the per-column work must stay inside numpy.
"""

from __future__ import annotations

import numpy as np

from ...audio.dsp import peak_pyramid
from ...audio.format import DTYPE

#: Frames per level-0 bucket. Also the zoom threshold below which raw samples
#: are read directly, since at that point a column spans few enough frames.
FACTOR = 256


class PeakCache:
    """Column min/max for a buffer, at any zoom."""

    def __init__(self, data: np.ndarray | None = None, factor: int = FACTOR):
        self.factor = int(factor)
        self._data: np.ndarray = np.zeros((0, 1), DTYPE)
        self._l0: np.ndarray | None = None
        if data is not None:
            self.rebuild(data)

    # -- build ------------------------------------------------------------
    def rebuild(self, data: np.ndarray) -> None:
        """Recompute the coarse level. Call once per edit, not per repaint."""
        self._data = data
        if len(data) == 0:
            self._l0 = None
            return
        pyr = peak_pyramid(data, factor=self.factor, levels=1)
        self._l0 = pyr[0] if pyr else None

    @property
    def frames(self) -> int:
        return len(self._data)

    @property
    def channels(self) -> int:
        return self._data.shape[1] if self._data.ndim == 2 else 1

    # -- query ------------------------------------------------------------
    def columns(self, start: int, n_cols: int, fpp: float
                ) -> tuple[np.ndarray, np.ndarray] | None:
        """Min/max per pixel column.

        `start` is the first visible frame, `fpp` frames per pixel. Returns
        (mins, maxs) each shaped (n_cols, channels), or None when there is
        nothing visible.
        """
        if self._l0 is None or n_cols <= 0 or fpp <= 0:
            return None
        total = self.frames
        if start >= total:
            return None

        ch = self.channels
        # Column c covers frames [start + c*fpp, start + (c+1)*fpp).
        edges = start + np.arange(n_cols + 1, dtype=np.float64) * fpp
        edges = np.clip(edges, 0, total)

        if fpp < self.factor:
            return self._from_raw(edges, n_cols, ch)
        return self._from_level0(edges, n_cols, ch, total)

    def _from_raw(self, edges: np.ndarray, n_cols: int, ch: int):
        """Zoomed in far enough that reading samples is cheap and exact."""
        idx = np.floor(edges).astype(np.int64)
        lo, hi = idx[:-1], idx[1:]
        # A column narrower than one frame still has to show that frame.
        hi = np.maximum(hi, lo + 1)
        hi = np.minimum(hi, len(self._data))
        valid = lo < hi
        mins = np.zeros((n_cols, ch), DTYPE)
        maxs = np.zeros((n_cols, ch), DTYPE)
        if not valid.any():
            return mins, maxs
        starts = lo[valid]
        mn = np.minimum.reduceat(self._data, starts, axis=0)
        mx = np.maximum.reduceat(self._data, starts, axis=0)
        # reduceat segments run to the next start, so the final segment can
        # overshoot this column's end; clip it back with a direct read.
        ends = hi[valid]
        last = len(starts) - 1
        if ends[last] < len(self._data):
            seg = self._data[starts[last]:ends[last]]
            if len(seg):
                mn[last] = seg.min(axis=0)
                mx[last] = seg.max(axis=0)
        mins[valid], maxs[valid] = mn, mx
        return mins, maxs

    def _from_level0(self, edges: np.ndarray, n_cols: int, ch: int, total: int):
        """Aggregate the coarse level — the normal path."""
        b = edges / self.factor
        lo = np.floor(b[:-1]).astype(np.int64)
        hi = np.ceil(b[1:]).astype(np.int64)
        nb = len(self._l0)
        lo = np.clip(lo, 0, max(0, nb - 1))
        hi = np.clip(np.maximum(hi, lo + 1), 0, nb)
        valid = lo < hi
        mins = np.zeros((n_cols, ch), DTYPE)
        maxs = np.zeros((n_cols, ch), DTYPE)
        if not valid.any():
            return mins, maxs
        starts = lo[valid]
        mn = np.minimum.reduceat(self._l0[..., 0], starts, axis=0)
        mx = np.maximum.reduceat(self._l0[..., 1], starts, axis=0)
        ends = hi[valid]
        last = len(starts) - 1
        if ends[last] < nb:
            seg = self._l0[starts[last]:ends[last]]
            if len(seg):
                mn[last] = seg[..., 0].min(axis=0)
                mx[last] = seg[..., 1].max(axis=0)
        mins[valid], maxs[valid] = mn, mx
        return mins, maxs

    def peak_between(self, start: int, end: int) -> float:
        """Exact peak over a frame range — used for the gain readout.

        Reads the coarse level, so it stays instant on a long recording.
        """
        if self._l0 is None:
            return 0.0
        a = max(0, start) // self.factor
        b = min(self.frames, end) // self.factor + 1
        seg = self._l0[a:b]
        if len(seg) == 0:
            s, e = max(0, start), min(self.frames, end)
            return float(np.abs(self._data[s:e]).max()) if e > s else 0.0
        return float(max(abs(float(seg[..., 0].min())), abs(float(seg[..., 1].max()))))
