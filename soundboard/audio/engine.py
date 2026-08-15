"""AudioEngine — the only audio symbol the UI imports.

Owns the two output buses, the speed cache and the active recorder, and hides
every GStreamer detail behind plain method calls.

Destinations are a flag set, because "play as my mic" normally means *both*: the
sound goes into the virtual microphone and the user also hears it locally. Those
are separate buses with independent volume, so "what Discord hears" and "what I
hear" are genuinely different settings.
"""

from __future__ import annotations

import enum
from pathlib import Path

from ..routing.plan import BUS_NAME
from .decode import decode
from .format import AudioBuffer
from .mixer import EDITOR_KEY, Retrigger, VoiceSpec
from .output_bus import OutputBus
from .recorder import Recorder
from .speed import SpeedCache


class Dest(enum.Flag):
    LOCAL = enum.auto()      # only I hear it
    MIC = enum.auto()        # goes into the virtual microphone
    BOTH = LOCAL | MIC


class AudioEngine:
    def __init__(self, realtime: bool = True):
        self.local = OutputBus("local", target=None, realtime=realtime)
        self.mic = OutputBus("bus", target=BUS_NAME, realtime=realtime)
        self.speeds = SpeedCache()
        self.recorder: Recorder | None = None
        #: Play locally as well when sending to the mic, so the user hears
        #: what they are broadcasting. Default on.
        self.hear_what_i_send = True

    # -- lifecycle --------------------------------------------------------
    def start(self, mic_bus: bool = True) -> dict[str, str | None]:
        """Bring the buses up. Returns {bus: error or None}."""
        out: dict[str, str | None] = {}
        self.local.start()
        out["local"] = self.local.error
        if mic_bus:
            self.mic.start()
            out["mic"] = self.mic.error
        return out

    def stop(self) -> None:
        if self.recorder is not None and self.recorder.running:
            self.recorder.stop()
        self.local.stop()
        self.mic.stop()

    def poll(self) -> dict[str, str | None]:
        """Drain GStreamer buses. Call from a QTimer on the GUI thread."""
        return {"local": self.local.poll_bus(), "mic": self.mic.poll_bus()}

    # -- playback ---------------------------------------------------------
    def fire(self, buf: AudioBuffer, key: str = "", dest: Dest = Dest.LOCAL,
             gain: float = 1.0, speed: float = 1.0, preserve_pitch: bool = False,
             retrigger: Retrigger = Retrigger.RESTART) -> None:
        """Play a buffer. Safe to call straight from a hotkey callback.

        If a speed variant is not rendered yet, the 1.0x buffer fires
        immediately — a hotkey never waits on a resample.
        """
        play = self.speeds.peek(buf, speed, preserve_pitch) or buf
        targets = []
        if dest & Dest.LOCAL:
            targets.append(self.local)
        if dest & Dest.MIC:
            targets.append(self.mic)
            if self.hear_what_i_send and self.local not in targets:
                targets.append(self.local)
        for bus in targets:
            # Each bus gets its own VoiceSpec: the mixer mutates nothing, but
            # keeping them separate means per-bus gain can diverge later.
            bus.mixer.play(VoiceSpec(data=play.data, key=key, gain=gain,
                                     retrigger=retrigger))

    def fire_path(self, path: Path | str, **kw) -> AudioBuffer:
        buf = decode(path)
        self.fire(buf, **kw)
        return buf

    def preview_selection(self, buf: AudioBuffer, start: int, end: int) -> None:
        """Audition an interval locally, for the editor.

        The slice is copied because the editor may mutate its buffer while the
        mixer is still reading this voice.
        """
        s, e = buf.clamp_range(start, end)
        if e <= s:
            return
        import numpy as np
        self.local.mixer.play(VoiceSpec(
            data=np.ascontiguousarray(buf.data[s:e]), key=EDITOR_KEY,
            retrigger=Retrigger.RESTART))

    def stop_all(self) -> None:
        self.local.mixer.stop_all()
        self.mic.mixer.stop_all()

    def stop_key(self, key: str) -> None:
        self.local.mixer.stop_key(key)
        self.mic.mixer.stop_key(key)

    @property
    def active_voices(self) -> int:
        return self.local.mixer.active_voices + self.mic.mixer.active_voices

    # -- volume -----------------------------------------------------------
    def set_local_volume(self, gain: float) -> None:
        self.local.mixer.set_master(max(0.0, gain))

    def set_mic_volume(self, gain: float) -> None:
        self.mic.mixer.set_master(max(0.0, gain))

    # -- recording --------------------------------------------------------
    def start_recording(self, target: str, recovery: Path | None = None,
                        max_seconds: int = 600) -> str | None:
        """Begin capture. Returns an error string, or None on success."""
        if self.recorder is not None and self.recorder.running:
            return "a recording is already running"
        self.recorder = Recorder(target, max_seconds=max_seconds,
                                 recovery_path=recovery)
        if not self.recorder.start():
            err = self.recorder.error or "failed to start capture"
            self.recorder = None
            return err
        return None

    def stop_recording(self) -> AudioBuffer | None:
        if self.recorder is None:
            return None
        buf = self.recorder.stop()
        self.recorder = None
        return buf

    @property
    def recording(self) -> bool:
        return self.recorder is not None and self.recorder.running
