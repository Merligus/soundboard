"""Offline speed rendering, cached per (factor, preserve_pitch).

Rendered ahead of time rather than in the live pipeline, so changing speed never
costs anything at trigger time and a hotkey never waits on a resample.

Default is the **tape / chipmunk** effect: speed and pitch move together. That is
what a soundboard's 2x button is expected to do, it is exact, and it has no
artifacts. Pitch preservation is a per-sound opt-in via `pitch` from
gst-plugins-bad (`scaletempo` lives in gst-plugins-good, which is absent here and
is not needed).

The naive path uses a verified trick: lie about the input rate in the caps and
let `audioresample quality=10` do a properly anti-aliased sinc conversion back to
48 kHz. A hand-rolled numpy interpolation aliases badly at 2x and is slower.
"""

from __future__ import annotations

import gi
import numpy as np

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from .format import DTYPE, RATE, AudioBuffer

Gst.init(None)

#: Selectable playback rates, in display order. Index n maps to the speed
#: hotkey `speed-{n+1}` (Ctrl+Alt+1 … Ctrl+Alt+8), so the order is part of the
#: user-visible contract — appending is safe, reordering re-maps their keys.
SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0)

#: Index of 1.0x, used as the default and the "reset" target.
NORMAL_INDEX = SPEEDS.index(1.0)


def speed_label(value: float) -> str:
    """`0.25` -> `0.25x`, `1.0` -> `1x` — trailing zeros are noise in a button."""
    return f"{value:g}×"


def _run_offline(buf: AudioBuffer, factor: float, preserve_pitch: bool,
                 timeout_s: float = 120.0) -> AudioBuffer:
    ch = buf.channels
    src = Gst.ElementFactory.make("appsrc", None)
    sink = Gst.ElementFactory.make("appsink", None)
    conv1 = Gst.ElementFactory.make("audioconvert", None)
    resa = Gst.ElementFactory.make("audioresample", None)
    capsf = Gst.ElementFactory.make("capsfilter", None)
    if not all((src, sink, conv1, resa, capsf)):
        raise RuntimeError("missing GStreamer elements for speed rendering")

    pitch = None
    if preserve_pitch:
        pitch = Gst.ElementFactory.make("pitch", None)
        if pitch is None:
            raise RuntimeError("the 'pitch' element is unavailable "
                               "(install gst-plugins-bad)")
        pitch.set_property("tempo", float(factor))

    # The trick: claim a rate of 48000*factor on input, resample back to 48000.
    in_rate = int(round(RATE * factor)) if not preserve_pitch else RATE
    src.set_property("format", Gst.Format.TIME)
    src.set_property("caps", Gst.Caps.from_string(
        f"audio/x-raw,format=F32LE,rate={in_rate},channels={ch},layout=interleaved"))
    resa.set_property("quality", 10)
    capsf.set_property("caps", Gst.Caps.from_string(
        f"audio/x-raw,format=F32LE,rate={RATE},channels={ch},layout=interleaved"))
    sink.set_property("sync", False)
    sink.set_property("emit-signals", False)
    sink.set_property("max-buffers", 0)

    pipe = Gst.Pipeline.new(None)
    chain = [src, conv1] + ([pitch] if pitch else []) + [resa, capsf, sink]
    for e in chain:
        pipe.add(e)
    for a, b in zip(chain, chain[1:]):
        if not a.link(b):
            raise RuntimeError("failed to link the speed pipeline")

    if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        pipe.set_state(Gst.State.NULL)
        raise RuntimeError("speed pipeline refused to start")

    gbuf = Gst.Buffer.new_wrapped(buf.to_bytes())
    gbuf.pts = 0
    gbuf.duration = int(buf.frames * Gst.SECOND // max(1, in_rate))
    src.emit("push-buffer", gbuf)
    src.emit("end-of-stream")

    out: list[np.ndarray] = []
    import time
    deadline = time.monotonic() + timeout_s
    bus = pipe.get_bus()
    try:
        while time.monotonic() < deadline:
            msg = bus.pop_filtered(Gst.MessageType.ERROR)
            if msg is not None:
                err, _dbg = msg.parse_error()
                raise RuntimeError(str(err))
            sample = sink.emit("try-pull-sample", 200 * Gst.MSECOND)
            if sample is None:
                if sink.get_property("eos"):
                    break
                continue
            b = sample.get_buffer()
            ok, mi = b.map(Gst.MapFlags.READ)
            if ok:
                try:
                    out.append(np.frombuffer(mi.data, DTYPE).reshape(-1, ch).copy())
                finally:
                    b.unmap(mi)
    finally:
        pipe.set_state(Gst.State.NULL)

    if not out:
        raise RuntimeError("speed rendering produced no audio")
    return AudioBuffer(np.concatenate(out))


class SpeedCache:
    """Per-sound cache of rendered speed variants."""

    def __init__(self) -> None:
        self._cache: dict[tuple[int, float, bool], AudioBuffer] = {}

    def get(self, buf: AudioBuffer, factor: float,
            preserve_pitch: bool = False) -> AudioBuffer:
        """Return the variant, rendering it if needed.

        Falls back to the original on any failure — a soundboard must still make
        a sound rather than raise because a resample went wrong.
        """
        if abs(factor - 1.0) < 1e-6 or buf.frames == 0:
            return buf
        key = (id(buf.data), round(float(factor), 4), bool(preserve_pitch))
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        try:
            rendered = _run_offline(buf, factor, preserve_pitch)
        except RuntimeError:
            return buf
        self._cache[key] = rendered
        return rendered

    def peek(self, buf: AudioBuffer, factor: float,
             preserve_pitch: bool = False) -> AudioBuffer | None:
        """The variant if already rendered, else None — never blocks."""
        if abs(factor - 1.0) < 1e-6:
            return buf
        return self._cache.get(
            (id(buf.data), round(float(factor), 4), bool(preserve_pitch)))

    def clear(self) -> None:
        self._cache.clear()
