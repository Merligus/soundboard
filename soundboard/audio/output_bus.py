"""One output bus: a MixerCore feeding `appsrc -> pipewiresink`.

Two of these exist (design §5.2), and keeping them independent rather than
`tee`-ing one is deliberate:

* `local` leaves `target-object` unset, so PipeWire follows the default sink by
  itself — unplugging the headset is handled with no code on our side.
* `mic` targets `soundboard_bus`, whose far end is the virtual microphone. Its
  target may not exist yet or may vanish, and an independent pipeline can be
  restarted without disturbing playback the user is listening to.

A `tee` would back-pressure both branches unless made leaky, and leaky means
silently dropping audio.

Everything here was validated by spikes/spike2_output_path.py, including the
three non-obvious parts: `block=true` really does pace the feeder off the graph
clock (measured 9.83 ms mean for a 10 ms block), `pipewiresink` has **no**
`provide-clock` property, and a sink aimed at a nonexistent node accepts buffers
forever in silence — which is why `is_healthy()` exists.
"""

from __future__ import annotations

import os
import threading

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from .format import RATE
from .mixer import MixerCore

Gst.init(None)

#: appsrc queue depth. The design's "Normal" preset; see LATENCY_PRESETS.
DEFAULT_QUEUE_MS = 40

LATENCY_PRESETS = {"low": 20, "normal": 40, "safe": 80}


class OutputBus:
    """A persistent audio output. Start once, then post events to `mixer`."""

    def __init__(self, name: str, target: str | None = None,
                 channels: int = 2, block: int = 480,
                 queue_ms: int = DEFAULT_QUEUE_MS, realtime: bool = True):
        self.name = name
        self.target = target
        self.channels = channels
        self.block = block
        self.queue_ms = queue_ms
        self.realtime = realtime

        self.mixer = MixerCore(block=block, channels=channels)
        self._pipe: Gst.Pipeline | None = None
        self._src: Gst.Element | None = None
        self._sink: Gst.Element | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._error: str | None = None
        self._rt_ok: bool | None = None
        self._pushed = 0

    # -- construction -----------------------------------------------------
    def _build(self) -> None:
        src = Gst.ElementFactory.make("appsrc", f"{self.name}_src")
        sink = Gst.ElementFactory.make("pipewiresink", f"{self.name}_sink")
        if src is None or sink is None:
            raise RuntimeError("appsrc or pipewiresink is unavailable")

        src.set_property("is-live", False)
        src.set_property("format", Gst.Format.TIME)
        src.set_property("do-timestamp", False)
        # block=true is what makes the feeder self-clocking: push-buffer blocks
        # once the queue is full, paced by the sink consuming the graph clock.
        src.set_property("block", True)
        src.set_property("max-time", self.queue_ms * Gst.MSECOND)
        src.set_property("max-buffers", 0)
        src.set_property("max-bytes", self.block * self.channels * 4 * 4)
        src.set_property("caps", Gst.Caps.from_string(
            f"audio/x-raw,format=F32LE,rate={RATE},"
            f"channels={self.channels},layout=interleaved"))

        props = Gst.Structure.new_empty("props")
        props.set_value("media.class", "Stream/Output/Audio")
        props.set_value("node.name", f"soundboard_out_{self.name}")
        props.set_value("media.name", f"Soundboard ({self.name})")
        props.set_value("media.role", "Production")
        sink.set_property("stream-properties", props)

        client = Gst.Structure.new_empty("props")
        client.set_value("application.name", "Soundboard")
        client.set_value("application.id", "soundboard")
        sink.set_property("client-properties", client)

        if self.target:
            sink.set_property("target-object", self.target)
        sink.set_property("sync", True)
        sink.set_property("slave-method", 0)      # none — documented intent
        sink.set_property("max-lateness", -1)
        # NOTE: never set `provide-clock` here. pipewiresink has no such
        # property (verified) and setting it is a hard error; the element
        # already advertises PROVIDE_CLOCK and GstBin picks it up.

        pipe = Gst.Pipeline.new(f"{self.name}_bus")
        pipe.add(src)
        pipe.add(sink)
        if not src.link(sink):
            raise RuntimeError("failed to link appsrc -> pipewiresink")
        self._pipe, self._src, self._sink = pipe, src, sink

    # -- lifecycle --------------------------------------------------------
    def start(self) -> bool:
        if self._thread is not None:
            return True
        self._error = None
        self._stop.clear()
        try:
            self._build()
        except RuntimeError as e:
            self._error = str(e)
            return False
        if self._pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self._pipe.set_state(Gst.State.NULL)
            self._error = "pipeline refused to start"
            self._pipe = None
            return False
        self._thread = threading.Thread(target=self._feed, name=f"feed-{self.name}",
                                        daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._pipe is not None:
            # Freeing the pipeline releases the pw_stream and lets the sink
            # suspend, which is cheaper than feeding a disabled bus silence.
            self._pipe.set_state(Gst.State.NULL)
            self._pipe = self._src = self._sink = None

    def set_target(self, target: str | None) -> bool:
        """Repoint at another node. Requires a restart to renegotiate."""
        if target == self.target:
            return True
        self.target = target
        if self._thread is None:
            return True
        self.stop()
        return self.start()

    # -- state ------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def realtime_granted(self) -> bool | None:
        """True if SCHED_RR was granted, False if refused, None if not tried."""
        return self._rt_ok

    @property
    def pushed_blocks(self) -> int:
        return self._pushed

    def poll_bus(self) -> str | None:
        """Drain GStreamer errors. Call from a QTimer on the GUI thread.

        Deliberately polled rather than run through a GLib main loop, so the
        audio path never depends on a second event loop being alive.
        """
        if self._pipe is None:
            return None
        bus = self._pipe.get_bus()
        while True:
            msg = bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.WARNING)
            if msg is None:
                return self._error
            err, _dbg = msg.parse_error() if msg.type == Gst.MessageType.ERROR \
                else msg.parse_warning()
            if msg.type == Gst.MessageType.ERROR:
                self._error = str(err)
        return self._error

    def queued_time_ms(self) -> float:
        if self._src is None:
            return 0.0
        try:
            return float(self._src.get_property("current-level-time")) / 1e6
        except Exception:
            return 0.0

    # -- the feeder -------------------------------------------------------
    def _feed(self) -> None:
        if self.realtime:
            try:
                # Must be called from INSIDE the thread: on Linux this affects
                # the calling thread. Priority 10 sits far below PipeWire's 88.
                os.sched_setscheduler(0, os.SCHED_RR, os.sched_param(10))
                self._rt_ok = True
            except (OSError, AttributeError, PermissionError):
                self._rt_ok = False

        dur = self.block * Gst.SECOND // RATE
        pts = 0
        while not self._stop.is_set():
            arr = self.mixer.render(self.block)
            gbuf = Gst.Buffer.new_wrapped(arr.tobytes())
            # BOTH pts and duration are required: appsrc accumulates
            # `current-level-time` from buffer durations, so without them
            # max-time never trips and block=true never blocks.
            gbuf.pts = pts
            gbuf.duration = dur
            pts += dur
            src = self._src
            if src is None:
                break
            if src.emit("push-buffer", gbuf) != Gst.FlowReturn.OK:
                break
            self._pushed += 1

    def __repr__(self) -> str:
        return (f"<OutputBus {self.name} target={self.target!r} "
                f"running={self.running} pushed={self._pushed}>")
