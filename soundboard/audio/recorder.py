"""Capture from a microphone or from a sink's output.

`pipewiresrc -> audioconvert -> audioresample -> appsink`, validated end to end
by spikes/spike1_monitor_capture.py at unity gain.

The two rules that make "record what my speakers are playing" work at all:

* Target the **bare sink `node.name`** plus `stream.capture.sink="true"` (the
  string, not a bool — GLib renders a real boolean as "TRUE", which SPA's
  strcmp-based parser rejects). Appending `.monitor` does not error; it resolves
  to nothing and silently records the *default* sink instead, so the user gets a
  device they did not choose.
* Pin the **channel count** in the caps. With `channels` left open,
  `pipewiresrc` negotiates mono even from a stereo monitor, and the loss happens
  upstream of `audioconvert` so nothing can recover it. `devices.capture_target`
  resolves the native count.

`drop=false` on the appsink is also deliberate: if Python is starved past the
queue depth, back-pressure reaches PipeWire and produces an audible gap, which
is diagnosable. `drop=true` would lose audio invisibly.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import gi
import numpy as np

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from .devices import CaptureTarget, capture_target
from .format import DTYPE, RATE, AudioBuffer

Gst.init(None)

DEFAULT_MAX_SECONDS = 600      # 10 min ~= 230 MB stereo


@dataclass
class Level:
    peak: float = 0.0
    rms: float = 0.0


class Recorder:
    """One capture session. Not reusable — construct a new one per recording."""

    def __init__(self, target: CaptureTarget | str,
                 max_seconds: int = DEFAULT_MAX_SECONDS,
                 recovery_path: Path | None = None):
        self._resolve_error: str | None = None
        if isinstance(target, str):
            try:
                self.target = capture_target(target)
            except LookupError as e:
                # Keep the object constructible so the UI can read `.error`
                # rather than having to guard every construction site.
                self.target = CaptureTarget(target, 2, capture_sink=False)
                self._resolve_error = str(e)
        else:
            self.target = target
        self.max_seconds = max_seconds
        self.recovery_path = recovery_path

        self._pipe: Gst.Pipeline | None = None
        self._sink: Gst.Element | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._blocks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._channels = self.target.channels
        self._frames = 0
        self._error: str | None = None
        self._started_at: float | None = None
        self.level = Level()
        self._recovery = None

    # -- construction -----------------------------------------------------
    def _build(self) -> None:
        src = Gst.ElementFactory.make("pipewiresrc", "rec_src")
        conv = Gst.ElementFactory.make("audioconvert", "rec_conv")
        resa = Gst.ElementFactory.make("audioresample", "rec_resa")
        capsf = Gst.ElementFactory.make("capsfilter", "rec_caps")
        sink = Gst.ElementFactory.make("appsink", "rec_sink")
        if not all((src, conv, resa, capsf, sink)):
            raise RuntimeError("missing GStreamer elements for capture")

        src.set_property("target-object", self.target.node_name)
        props = Gst.Structure.new_empty("props")
        for k, v in self.target.stream_properties.items():
            props.set_value(k, v)          # every value a str, on purpose
        src.set_property("stream-properties", props)

        resa.set_property("quality", 6)
        # Channel count pinned — see spike 1b.
        capsf.set_property("caps", Gst.Caps.from_string(self.target.caps(RATE)))

        sink.set_property("sync", False)
        sink.set_property("max-buffers", 120)     # ~2.5 s of slack
        sink.set_property("drop", False)          # a gap, never a silent loss
        sink.set_property("emit-signals", False)

        pipe = Gst.Pipeline.new("recorder")
        for e in (src, conv, resa, capsf, sink):
            pipe.add(e)
        if not (src.link(conv) and conv.link(resa)
                and resa.link(capsf) and capsf.link(sink)):
            raise RuntimeError("failed to link the capture pipeline")
        self._pipe, self._sink = pipe, sink

    # -- lifecycle --------------------------------------------------------
    def start(self) -> bool:
        if self._resolve_error is not None:
            self._error = self._resolve_error
            return False
        if self._thread is not None:
            return True
        try:
            self._build()
        except RuntimeError as e:
            self._error = str(e)
            return False
        if self._pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self._pipe.set_state(Gst.State.NULL)
            self._error = "capture pipeline refused to start"
            self._pipe = None
            return False
        self._started_at = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._pull, name="rec-pull", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> AudioBuffer:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        if self._pipe is not None:
            self._pipe.set_state(Gst.State.NULL)
            self._pipe = self._sink = None
        if self._recovery is not None:
            try:
                self._recovery.close()
            except Exception:
                pass
            self._recovery = None
        return self.buffer()

    def cancel(self) -> None:
        self.stop()
        with self._lock:
            self._blocks.clear()
            self._frames = 0

    # -- state ------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def channels(self) -> int:
        return self._channels

    @property
    def frames(self) -> int:
        return self._frames

    @property
    def seconds(self) -> float:
        return self._frames / RATE

    @property
    def megabytes(self) -> float:
        return self._frames * self._channels * 4 / 1e6

    def buffer(self) -> AudioBuffer:
        with self._lock:
            if not self._blocks:
                return AudioBuffer(np.zeros((0, self._channels), DTYPE))
            return AudioBuffer(np.concatenate(self._blocks))

    # -- the puller -------------------------------------------------------
    def _open_recovery(self) -> None:
        """Incrementally write a FLOAT WAV so a crash does not lose the take."""
        if self.recovery_path is None:
            return
        try:
            import soundfile as sf
            self.recovery_path.parent.mkdir(parents=True, exist_ok=True)
            self._recovery = sf.SoundFile(
                str(self.recovery_path), mode="w", samplerate=RATE,
                channels=self._channels, subtype="FLOAT")
        except Exception:
            self._recovery = None

    def _pull(self) -> None:
        max_frames = self.max_seconds * RATE
        first = True
        while not self._stop.is_set():
            sink = self._sink
            if sink is None:
                break
            sample = sink.emit("try-pull-sample", 100 * Gst.MSECOND)
            if sample is None:
                if self._pipe is not None:
                    bus = self._pipe.get_bus()
                    msg = bus.pop_filtered(Gst.MessageType.ERROR)
                    if msg is not None:
                        err, _dbg = msg.parse_error()
                        self._error = str(err)
                        break
                continue

            if first:
                # Read the REAL channel count off the negotiated caps rather
                # than trusting our request — a device may offer fewer.
                st = sample.get_caps().get_structure(0)
                ok, ch = st.get_int("channels")
                if ok and ch > 0:
                    self._channels = ch
                first = False
                self._open_recovery()

            buf = sample.get_buffer()
            ok, mi = buf.map(Gst.MapFlags.READ)
            if not ok:
                continue
            try:
                a = np.frombuffer(mi.data, DTYPE).reshape(-1, self._channels).copy()
            finally:
                buf.unmap(mi)

            with self._lock:
                self._blocks.append(a)
                self._frames += len(a)
            if self._recovery is not None:
                try:
                    self._recovery.write(a)
                except Exception:
                    self._recovery = None

            # `level` lives in gst-plugins-good, which is optional here; numpy
            # costs ~10 us and removes the dependency.
            self.level = Level(float(np.abs(a).max()),
                               float(np.sqrt(np.mean(a.astype(np.float64) ** 2))))

            if self._frames >= max_frames:
                self._error = f"reached the {self.max_seconds}s recording limit"
                break
