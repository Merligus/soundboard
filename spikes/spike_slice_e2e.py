#!/usr/bin/env python3
"""End-to-end acceptance test for the vertical slice.

Proves the product's central claim — "play any sound as if it were my
microphone" — by doing exactly what Discord does: reading from
`soundboard_mic` while the app plays a tone into it.

  1. Bring up the virtual mic (two pw-loopback children).
  2. Start the engine's mic bus, targeting `soundboard_bus`.
  3. Fire a 440 Hz tone at Dest.MIC.
  4. Capture from `soundboard_mic` concurrently.
  5. Assert the capture contains 440 Hz at roughly the right level.

Also checks that Dest.LOCAL does NOT leak into the virtual mic, which is what
keeps "preview to myself" private.

Plays nothing to the speakers except in the explicitly-labelled local test.
"""

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from soundboard.audio import devices as dv  # noqa: E402
from soundboard.audio.engine import AudioEngine, Dest  # noqa: E402
from soundboard.audio.format import RATE, AudioBuffer  # noqa: E402
from soundboard.audio.recorder import Recorder  # noqa: E402
from soundboard.routing.plan import MIC_NAME, RoutingSettings  # noqa: E402
from soundboard.routing.supervisor import VirtualMic, live_nodes  # noqa: E402

FAILS = []


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def tone(seconds=4.0, hz=440.0, amp=0.4):
    n = int(RATE * seconds)
    t = np.arange(n, dtype=np.float32) / RATE
    m = (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    return AudioBuffer(np.column_stack([m, m]))


def dominant(x, sr=RATE):
    if len(x) < 2048:
        return 0.0
    seg = x[len(x) // 3: len(x) // 3 + sr] if len(x) > sr else x
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    return float(np.fft.rfftfreq(len(seg), 1 / sr)[int(np.argmax(spec))])


def capture_for(node: str, seconds: float, fire=None):
    rec = Recorder(node, max_seconds=30)
    if not rec.start():
        return None, rec.error
    try:
        time.sleep(0.5)          # let the capture stream settle
        if fire is not None:
            fire()
        time.sleep(seconds)
    finally:
        buf = rec.stop()
    return buf, rec.error


def main():
    vmic = VirtualMic()
    engine = AudioEngine()
    try:
        print("1. Virtual microphone")
        cfg = RoutingSettings(enabled=True, mic_channels=2, mix_mic=False)
        err = vmic.start(cfg)
        check(err is None, f"virtual mic started ({err or 'ok'})")
        if err:
            return 1
        nodes = live_nodes()
        check(MIC_NAME in nodes, f"{MIC_NAME} exists in the PipeWire graph")
        check("soundboard_bus" in nodes, "soundboard_bus exists")
        check(vmic.is_healthy(), "supervisor reports healthy")

        # HARD GATE. Without this the run below is meaningless: pipewiresrc and
        # pipewiresink BOTH silently fall back to the default device when their
        # target is missing, so an absent virtual mic produced a confident
        # "captured 440 Hz from the virtual mic" PASS on the first attempt.
        if MIC_NAME not in nodes or "soundboard_bus" not in nodes:
            print("\n  ABORT: the virtual mic is not in the graph. Everything after")
            print("         this point would measure the default device instead and")
            print("         report a false pass. Fix the routing first.")
            return 1

        found = dv.find(MIC_NAME)
        check(found is not None, "the virtual mic is enumerable as a device")
        if found:
            check(found.is_source, f"it appears as a SOURCE (media.class={found.media_class})")
            check(found.channels == 2, f"it is stereo ({found.channels}ch)")
            print(f"      -> apps will show it as: {found.label!r}")

        print("\n2. Engine buses")
        errs = engine.start(mic_bus=True)
        check(not errs.get("mic"), f"mic bus started ({errs.get('mic') or 'ok'})")
        check(engine.mic.running, "mic feeder thread alive")
        engine.hear_what_i_send = False     # keep the speakers quiet for this test

        print("\n3. THE TEST — play as mic, capture from the virtual mic")
        print("   (this is exactly what Discord would receive)")
        buf = tone()
        got, rerr = capture_for(
            MIC_NAME, 2.0,
            fire=lambda: engine.fire(buf, key="e2e", dest=Dest.MIC))
        check(got is not None and got.frames > 0,
              f"captured audio from the virtual mic ({rerr or 'ok'})")
        if got is not None and got.frames:
            peak, dom = got.peak(), dominant(got.data.mean(axis=1))
            print(f"      frames={got.frames} ch={got.channels} "
                  f"peak={peak:.4f} dominant={dom:.1f}Hz")
            check(peak > 0.05, f"the virtual mic carries signal (peak {peak:.4f})")
            check(abs(dom - 440.0) < 15,
                  f"it is OUR tone, at {dom:.1f}Hz (expected 440)")
            check(got.channels == 2, "captured in stereo")
            if got.channels == 2:
                l = float(np.abs(got.data[:, 0]).max())
                r = float(np.abs(got.data[:, 1]).max())
                check(min(l, r) > 0.05,
                      f"BOTH channels carry audio (L={l:.3f} R={r:.3f})")

        print("\n4. Privacy — a local preview must NOT reach the virtual mic")
        engine.stop_all()
        time.sleep(0.3)
        got2, _ = capture_for(
            MIC_NAME, 1.5,
            fire=lambda: engine.fire(tone(hz=880.0), key="local", dest=Dest.LOCAL))
        if got2 is not None and got2.frames:
            p2 = got2.peak()
            check(p2 < 0.02,
                  f"Dest.LOCAL did not leak into the virtual mic (peak {p2:.4f})")
        engine.stop_all()

        print("\n5. Teardown leaves nothing behind")
        engine.stop()
        vmic.stop()
        time.sleep(0.6)
        left = live_nodes()
        check(not left, f"no nodes remain after stop ({sorted(left) or 'clean'})")
    finally:
        engine.stop()
        vmic.stop()

    print("\n" + "=" * 62)
    if FAILS:
        print(f"{len(FAILS)} FAILURES:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("SLICE E2E PASS — sounds really do reach the virtual microphone")
    return 0


if __name__ == "__main__":
    sys.exit(main())
