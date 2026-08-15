#!/usr/bin/env python3
"""M0 spike 2 — the playback path: appsrc -> pipewiresink.

Verifies the core of the two-bus mixer before any of it is written:

  1. appsrc(block=true, format=time, pts+duration set) -> pipewiresink plays.
  2. target-object=None follows the DEFAULT sink (the 'local' bus).
  3. target-object=<node.name> targets a SPECIFIC sink (the 'mic' bus).
  4. block=true really does pace the feeder off the graph clock — measured as
     feeder wake jitter, which is the number the mixer design depends on.
  5. pipewiresink has NO 'provide-clock' property (design claim; setting it is
     supposed to be a hard error).
  6. A pipewiresink pointed at a NONEXISTENT node consumes buffers silently and
     sends them nowhere — the failure mode routing/health.py exists to catch.

Audible: plays a short tone. stdlib + numpy only.
"""

import json
import statistics
import subprocess
import sys
import time

import numpy as np

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst

RATE = 48000
CH = 2
BLOCK = 480          # 10 ms, the design's mixer block
Gst.init(None)


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def default_sink():
    return sh(["pactl", "get-default-sink"]).stdout.strip()


def all_sinks():
    out = []
    for o in json.loads(sh(["pw-dump"]).stdout):
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        p = o.get("info", {}).get("props", {})
        if p.get("media.class") == "Audio/Sink":
            out.append(p["node.name"])
    return out


def build(target, node_name, block_ms=40):
    src = Gst.ElementFactory.make("appsrc", None)
    sink = Gst.ElementFactory.make("pipewiresink", None)
    if not src or not sink:
        raise SystemExit("missing appsrc/pipewiresink")

    src.set_property("is-live", False)
    src.set_property("format", Gst.Format.TIME)
    src.set_property("do-timestamp", False)
    src.set_property("block", True)
    src.set_property("max-time", block_ms * Gst.MSECOND)
    src.set_property("max-buffers", 0)
    src.set_property("max-bytes", BLOCK * CH * 4 * 4)
    src.set_property("caps", Gst.Caps.from_string(
        f"audio/x-raw,format=F32LE,rate={RATE},channels={CH},layout=interleaved"))

    p = Gst.Structure.new_empty("props")
    p.set_value("media.class", "Stream/Output/Audio")
    p.set_value("node.name", node_name)
    p.set_value("media.name", "Soundboard spike 2")
    p.set_value("media.role", "Production")
    sink.set_property("stream-properties", p)
    if target is not None:
        sink.set_property("target-object", target)
    sink.set_property("sync", True)
    sink.set_property("slave-method", 0)      # none
    sink.set_property("max-lateness", -1)

    pipe = Gst.Pipeline.new(None)
    pipe.add(src), pipe.add(sink)
    src.link(sink)
    return pipe, src, sink


def feed(pipe, src, seconds, freq=440.0, measure=False):
    """Push a sine for `seconds`. Returns (jitter_stats, pushed_blocks)."""
    if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        pipe.set_state(Gst.State.NULL)
        raise RuntimeError("failed to reach PLAYING")

    dur = BLOCK * Gst.SECOND // RATE
    pts, phase, gaps, n = 0, 0.0, [], 0
    bus = pipe.get_bus()
    t_end = time.monotonic() + seconds
    prev = time.perf_counter()
    step = 2 * np.pi * freq / RATE

    while time.monotonic() < t_end:
        m = bus.pop_filtered(Gst.MessageType.ERROR)
        if m:
            e, dbg = m.parse_error()
            pipe.set_state(Gst.State.NULL)
            raise RuntimeError(f"{e} :: {dbg}")
        t = phase + step * np.arange(BLOCK, dtype=np.float32)
        phase = float(t[-1] + step)
        mono = (0.25 * np.sin(t)).astype(np.float32)
        arr = np.column_stack([mono, mono])
        gbuf = Gst.Buffer.new_wrapped(arr.tobytes())
        gbuf.pts, gbuf.duration = pts, dur
        pts += dur
        if src.emit("push-buffer", gbuf) != Gst.FlowReturn.OK:
            break
        n += 1
        if measure:
            now = time.perf_counter()
            gaps.append((now - prev) * 1000.0)
            prev = now

    pipe.set_state(Gst.State.NULL)
    if not measure or len(gaps) < 20:
        return None, n
    g = sorted(gaps[5:])            # drop warm-up
    return {
        "n": len(g), "mean": statistics.fmean(g), "p50": g[len(g) // 2],
        "p99": g[int(len(g) * 0.99)], "max": g[-1],
    }, n


def node_exists(name):
    for o in json.loads(sh(["pw-dump"]).stdout):
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        if o.get("info", {}).get("props", {}).get("node.name") == name:
            return True
    return False


def main():
    ds, sinks = default_sink(), all_sinks()
    print(f"default sink : {ds}")
    print(f"all sinks    : {len(sinks)}\n")

    # 5 — provide-clock must NOT exist on pipewiresink (but must on pipewiresrc)
    print("=" * 74)
    print("T5  'provide-clock' property presence")
    print("=" * 74)
    for el in ("pipewiresink", "pipewiresrc"):
        e = Gst.ElementFactory.make(el, None)
        has = e.find_property("provide-clock") is not None
        expect = "must NOT have" if el == "pipewiresink" else "must have"
        ok = (not has) if el == "pipewiresink" else has
        print(f"    {el:<14} has provide-clock = {str(has):<5} ({expect})  "
              f"{'CONFIRMED' if ok else 'DESIGN WRONG'}")

    # 1+2 — local bus: target-object unset => follows the default sink
    print("\n" + "=" * 74)
    print("T1/T2  appsrc -> pipewiresink, target unset (the 'local' bus)")
    print("       Should be AUDIBLE on your default sink.")
    print("=" * 74)
    pipe, src, sink = build(None, "soundboard_spike_local")
    stats, n = feed(pipe, src, 2.0, 440.0, measure=True)
    print(f"    pushed {n} blocks of {BLOCK} frames ({n * BLOCK / RATE:.2f} s of audio)")
    if stats:
        print(f"    feeder wake gap (target {BLOCK / RATE * 1000:.1f} ms): "
              f"mean={stats['mean']:.3f} p50={stats['p50']:.3f} "
              f"p99={stats['p99']:.3f} max={stats['max']:.3f} ms")
        print(f"    -> block=true is pacing off the graph clock: "
              f"{'YES' if abs(stats['mean'] - 10.0) < 4 else 'NO — free-running!'}")

    # 3 — mic bus: explicit target
    print("\n" + "=" * 74)
    print("T3  Explicit target-object (the 'mic' bus pattern)")
    print("=" * 74)
    pipe, src, sink = build(ds, "soundboard_spike_targeted")
    _, n = feed(pipe, src, 1.5, 660.0)
    print(f"    targeted {ds[:52]}…")
    print(f"    pushed {n} blocks — {'OK' if n > 50 else 'TOO FEW (blocked?)'}")

    # 6 — nonexistent target: the silent-failure mode
    print("\n" + "=" * 74)
    print("T6  target-object = a node that does NOT exist")
    print("    Design claims: consumes buffers happily, sends them nowhere,")
    print("    with no error. This is why routing/health.py must exist.")
    print("=" * 74)
    ghost = "soundboard_this_node_does_not_exist"
    print(f"    node exists in graph? {node_exists(ghost)}")
    try:
        pipe, src, sink = build(ghost, "soundboard_spike_ghost")
        _, n = feed(pipe, src, 1.5, 880.0)
        print(f"    pushed {n} blocks with NO error raised — "
              f"{'CONFIRMED (silent black hole)' if n > 50 else f'blocked after {n}'}")
    except RuntimeError as e:
        print(f"    raised an error instead: {str(e)[:90]}")

    print("\nIf you heard two short tones (440 Hz then 660 Hz), T1–T3 pass.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
