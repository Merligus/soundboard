"""The software mixer. Pure numpy, lock-free, no audio hardware required.

One `MixerCore` per output bus (local / mic). `render(n)` is called from that
bus's feeder thread; everything else may be called from any thread — including
directly from a hotkey callback, which is the whole point.

Concurrency model (design §5.2): the only cross-thread channel is a
`collections.deque`. `append`/`popleft` are atomic under the GIL, so there is no
lock anywhere on the audio path and `post()` can never block a keypress.

Invariants worth keeping:

* Every voice gets a 2 ms fade-in and a 5 ms fade-out, unconditionally. "Play
  selection" starts at an arbitrary sample and clicks audibly without it.
* Nothing is stopped abruptly — retrigger, voice stealing and stop-all all go
  through the same release ramp.
* `render()` only ever touches already-resident arrays. Materialising a memmap
  here would put a page fault on the audio path; `fire()` does that on the
  calling thread instead.
"""

from __future__ import annotations

import collections
import enum
import itertools
from dataclasses import dataclass, field

import numpy as np

from .dsp import envelope, limit
from .format import DTYPE, RATE

FADE_IN_MS = 2.0
FADE_OUT_MS = 5.0
MASTER_RAMP_MS = 10.0
MAX_VOICES = 24
EDITOR_KEY = "__editor__"


class Retrigger(enum.Enum):
    RESTART = "restart"     # app default — matches Soundpad's feel
    OVERLAP = "overlap"     # N presses, N voices; right for percussive clips
    TOGGLE = "toggle"       # second press releases; right for long loops


@dataclass
class VoiceSpec:
    """An immutable description of one sound to play.

    `data` must be privately owned: the editor can mutate its own buffer while
    the mixer is still reading from a preview voice.
    """

    data: np.ndarray
    key: str = ""
    gain: float = 1.0
    retrigger: Retrigger = Retrigger.RESTART

    def __post_init__(self) -> None:
        if self.data.ndim != 2:
            raise ValueError("VoiceSpec.data must be (frames, channels)")
        if self.data.dtype != DTYPE:
            self.data = self.data.astype(DTYPE)


@dataclass
class _Voice:
    spec: VoiceSpec
    cursor: int = 0
    fade_in_left: int = 0
    release_left: int = 0          # >0 => releasing
    release_total: int = 0
    order: int = 0


@dataclass
class _Start:
    spec: VoiceSpec


@dataclass
class _StopKey:
    key: str


@dataclass
class _StopAll:
    pass


@dataclass
class _SetMaster:
    value: float


class MixerCore:
    """Sums voices into a fixed-size block. Not thread-safe by locking — by design."""

    def __init__(self, block: int = 480, channels: int = 2, rate: int = RATE):
        self.block = int(block)
        self.channels = int(channels)
        self.rate = int(rate)

        self._events: collections.deque = collections.deque()
        self._voices: dict[int, _Voice] = {}
        self._ids = itertools.count(1)
        self._order = itertools.count(1)

        self._fade_in_n = max(1, int(FADE_IN_MS * rate / 1000.0))
        self._fade_out_n = max(1, int(FADE_OUT_MS * rate / 1000.0))
        self._master_step = 1.0 / max(1.0, MASTER_RAMP_MS * rate / 1000.0)

        self._scratch = np.zeros((self.block, self.channels), DTYPE)
        self.master = 1.0            # target, written by any thread
        self._master_cur = 1.0       # actual, ramped in render()
        self._lim = 1.0

    # -- producer side (any thread, never blocks) -------------------------
    def post(self, ev) -> None:
        self._events.append(ev)

    def play(self, spec: VoiceSpec) -> None:
        self._events.append(_Start(spec))

    def stop_key(self, key: str) -> None:
        self._events.append(_StopKey(key))

    def stop_all(self) -> None:
        self._events.append(_StopAll())

    def set_master(self, value: float) -> None:
        self.master = float(value)
        self._events.append(_SetMaster(float(value)))

    @property
    def active_voices(self) -> int:
        return len(self._voices)

    # -- consumer side (feeder thread only) -------------------------------
    def _drain(self) -> None:
        pop = self._events.popleft
        while True:
            try:
                ev = pop()
            except IndexError:
                return
            if isinstance(ev, _Start):
                self._start(ev.spec)
            elif isinstance(ev, _StopKey):
                self._release_key(ev.key)
            elif isinstance(ev, _StopAll):
                for v in self._voices.values():
                    self._begin_release(v)
            elif isinstance(ev, _SetMaster):
                self.master = ev.value

    def _start(self, spec: VoiceSpec) -> None:
        if spec.key:
            live = [v for v in self._voices.values()
                    if v.spec.key == spec.key and not v.release_left]
            if spec.retrigger is Retrigger.TOGGLE and live:
                for v in live:
                    self._begin_release(v)
                return
            if spec.retrigger is Retrigger.RESTART:
                for v in live:
                    self._begin_release(v)

        if len(self._voices) >= MAX_VOICES:
            # Prefer a graceful steal: ramp the oldest non-editor voice down.
            live = [v for v in self._voices.values()
                    if v.spec.key != EDITOR_KEY and not v.release_left]
            if live:
                self._begin_release(min(live, key=lambda v: v.order))
            # A releasing voice still occupies a slot for its 5 ms ramp, so a
            # burst of presses drained in one block would otherwise blow past
            # the cap. Evict outright once graceful stealing cannot keep up.
            while len(self._voices) >= MAX_VOICES:
                evictable = [(vid, v) for vid, v in self._voices.items()
                             if v.spec.key != EDITOR_KEY]
                if not evictable:
                    break
                del self._voices[min(evictable, key=lambda kv: kv[1].order)[0]]

        self._voices[next(self._ids)] = _Voice(
            spec=spec, fade_in_left=self._fade_in_n, order=next(self._order))

    def _release_key(self, key: str) -> None:
        for v in self._voices.values():
            if v.spec.key == key:
                self._begin_release(v)

    def _begin_release(self, v: _Voice) -> None:
        if v.release_left:
            return
        remaining = len(v.spec.data) - v.cursor
        n = max(1, min(self._fade_out_n, remaining))
        v.release_left = v.release_total = n

    def render(self, n: int | None = None) -> np.ndarray:
        """Mix one block. Returns a view valid until the next call."""
        n = self.block if n is None else int(n)
        self._drain()

        if n != len(self._scratch):
            self._scratch = np.zeros((n, self.channels), DTYPE)
        out = self._scratch
        out[:] = 0.0

        for vid in list(self._voices):
            v = self._voices[vid]
            data = v.spec.data
            m = min(n, len(data) - v.cursor)
            if m <= 0:
                del self._voices[vid]
                continue

            seg = data[v.cursor:v.cursor + m]
            g = DTYPE(v.spec.gain)

            if seg.shape[1] == 1 and self.channels >= 2:
                # Mono -> stereo at UNITY per channel (not -3 dB): the sound
                # should be as loud as it was authored, on both sides.
                mono = seg[:, 0] * g
                contrib = np.empty((m, self.channels), DTYPE)
                contrib[:] = mono[:, None]
            elif seg.shape[1] == self.channels:
                contrib = seg * g
            else:
                contrib = np.zeros((m, self.channels), DTYPE)
                c = min(seg.shape[1], self.channels)
                contrib[:, :c] = seg[:, :c] * g

            if v.fade_in_left > 0:
                k = min(v.fade_in_left, m)
                done = self._fade_in_n - v.fade_in_left
                env = envelope(self._fade_in_n, "log", True)[done:done + k]
                contrib[:k] *= env[:, None]
                v.fade_in_left -= k

            if v.release_left > 0:
                k = min(v.release_left, m)
                done = v.release_total - v.release_left
                env = envelope(v.release_total, "log", False)[done:done + k]
                contrib[:k] *= env[:, None]
                if k < m:
                    contrib[k:] = 0.0
                v.release_left -= k

            out[:m] += contrib
            v.cursor += m

            # Retire when the release ramp has finished, or the data ran out.
            finished_release = v.release_total > 0 and v.release_left <= 0
            if finished_release or v.cursor >= len(data):
                del self._voices[vid]

        self._apply_master(out)
        out, self._lim = limit(out, self._lim)
        return out

    def _apply_master(self, out: np.ndarray) -> None:
        target, cur = self.master, self._master_cur
        if abs(target - cur) < 1e-6:
            self._master_cur = target
            if target != 1.0:
                out *= DTYPE(target)
            return
        n = len(out)
        step = self._master_step * (1 if target > cur else -1)
        ramp = cur + step * np.arange(1, n + 1, dtype=DTYPE)
        ramp = np.clip(ramp, min(cur, target), max(cur, target))
        out *= ramp[:, None]
        self._master_cur = float(ramp[-1])
