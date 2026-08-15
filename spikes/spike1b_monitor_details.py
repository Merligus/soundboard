#!/usr/bin/env python3
"""M0 spike 1b — settle two surprises from spike 1.

Q1. Spike 1 test D targeted `<sink>.monitor` and it WORKED, contradicting the
    design. Hypothesis: it did not resolve that name at all — it failed to match
    any node and fell back to the DEFAULT sink's monitor, which happened to be
    the very sink we were playing into. If so, `.monitor` breaks the moment you
    target a NON-default sink.

    Discriminating test: play the tone into the NON-default (HDMI) sink and try
    to capture it both ways.
      - bare HDMI name  -> tone  => correct targeting
      - HDMI + .monitor -> SILENCE (fell back to the default USB sink, which is
                           idle) => the name is genuinely wrong, spike 1 D was
                           a false pass.

Q2. Spike 1 C came back with channels=1 from a stereo monitor while pw-record
    gave 2. A channel is being silently dropped. Find the negotiated caps and
    the fix.

stdlib + numpy only.
"""

import json
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

TONE_HZ = 440.0
RATE = 48000


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def sinks():
    """-> list of (node.name, id, description, is_default)."""
    default = sh(["pactl", "get-default-sink"]).stdout.strip()
    out = []
    for o in json.loads(sh(["pw-dump"]).stdout):
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        p = o.get("info", {}).get("props", {})
        if p.get("media.class") == "Audio/Sink":
            out.append((p["node.name"], o["id"],
                        p.get("node.description", ""), p["node.name"] == default))
    return out


def write_tone(path, seconds):
    n = int(RATE * seconds)
    t = np.arange(n, dtype=np.float64) / RATE
    # Distinct L/R so channel handling is observable: 440 Hz left, 660 Hz right.
    left = (0.5 * np.sin(2 * np.pi * TONE_HZ * t) * 32767).astype("<i2")
    right = (0.5 * np.sin(2 * np.pi * 660.0 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(np.column_stack([left, right]).ravel().tobytes())


def dominant(x, sr):
    if len(x) < 1024:
        return 0.0
    seg = x[len(x) // 3: len(x) // 3 + sr] if len(x) > sr else x
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    return float(np.fft.rfftfreq(len(seg), 1 / sr)[int(np.argmax(spec))])


def gst_capture(target, seconds, channels=None, capture_sink=True):
    """-> (data (frames,ch), negotiated_caps_string). channels=None leaves caps open."""
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)

    src = Gst.ElementFactory.make("pipewiresrc", None)
    conv = Gst.ElementFactory.make("audioconvert", None)
    resa = Gst.ElementFactory.make("audioresample", None)
    capsf = Gst.ElementFactory.make("capsfilter", None)
    sink = Gst.ElementFactory.make("appsink", None)

    src.set_property("target-object", target)
    p = Gst.Structure.new_empty("props")
    p.set_value("media.class", "Stream/Input/Audio")
    p.set_value("node.name", "soundboard_spike1b")
    if capture_sink:
        p.set_value("stream.capture.sink", "true")
    src.set_property("stream-properties", p)

    caps = "audio/x-raw,format=F32LE,rate=48000,layout=interleaved"
    if channels is not None:
        caps += f",channels={channels}"
    capsf.set_property("caps", Gst.Caps.from_string(caps))
    sink.set_property("sync", False)
    sink.set_property("max-buffers", 120)
    sink.set_property("drop", False)
    sink.set_property("emit-signals", False)

    pipe = Gst.Pipeline.new(None)
    for e in (src, conv, resa, capsf, sink):
        pipe.add(e)
    src.link(conv), conv.link(resa), resa.link(capsf), capsf.link(sink)
    if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        pipe.set_state(Gst.State.NULL)
        raise RuntimeError("failed to start")

    blocks, ch, negotiated, bus = [], None, None, pipe.get_bus()
    deadline = time.monotonic() + seconds
    err = None
    while time.monotonic() < deadline:
        m = bus.pop_filtered(Gst.MessageType.ERROR)
        if m:
            e, dbg = m.parse_error()
            err = f"{e}"
            break
        s = sink.emit("try-pull-sample", 100 * Gst.MSECOND)
        if s is None:
            continue
        if ch is None:
            st = s.get_caps().get_structure(0)
            ch = st.get_value("channels")
            negotiated = s.get_caps().to_string()
            # What pipewiresrc itself produced, upstream of audioconvert:
            srcpad_caps = src.get_static_pad("src").get_current_caps()
            negotiated = (f"appsink: {negotiated}\n"
                          f"          pipewiresrc src pad: "
                          f"{srcpad_caps.to_string() if srcpad_caps else '?'}")
        b = s.get_buffer()
        ok, mi = b.map(Gst.MapFlags.READ)
        if ok:
            blocks.append(np.frombuffer(mi.data, np.float32).reshape(-1, ch).copy())
            b.unmap(mi)
    pipe.set_state(Gst.State.NULL)
    if err:
        raise RuntimeError(err)
    return (np.concatenate(blocks) if blocks else None), negotiated


def describe(data, label):
    if data is None or len(data) == 0:
        print(f"    {label:<30} NO SAMPLES")
        return None
    peak = float(np.abs(data).max())
    per_ch = [f"ch{i}:{dominant(data[:, i], RATE):6.1f}Hz/{float(np.abs(data[:, i]).max()):.3f}"
              for i in range(data.shape[1])]
    print(f"    {label:<30} ch={data.shape[1]} peak={peak:.4f}  " + "  ".join(per_ch))
    return {"peak": peak, "ch": data.shape[1],
            "doms": [dominant(data[:, i], RATE) for i in range(data.shape[1])]}


def main():
    all_sinks = sinks()
    print("Sinks:")
    for name, sid, desc, is_def in all_sinks:
        print(f"  [{'DEFAULT' if is_def else '       '}] id={sid:<4} {name}")
    default = next(s for s in all_sinks if s[3])
    others = [s for s in all_sinks if not s[3]]
    if not others:
        print("\nNo non-default sink available — cannot run Q1.")
        return 1
    other = others[0]
    print(f"\nDefault    : {default[0]}")
    print(f"Non-default: {other[0]}\n")

    tmp = Path(tempfile.mkdtemp(prefix="sb-spike1b-"))
    tone = tmp / "tone.wav"
    write_tone(tone, 8.0)   # L=440Hz  R=660Hz

    def play_to(sink_name):
        return subprocess.Popen(["pw-play", "--target", sink_name, str(tone)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def with_tone_on(sink_name, fn):
        pl = play_to(sink_name)
        try:
            time.sleep(0.7)
            return fn()
        finally:
            pl.terminate()
            try:
                pl.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pl.kill()

    # ---- Q1: is '.monitor' real targeting, or an accidental fallback? -------
    print("=" * 78)
    print("Q1  Play the tone into the NON-DEFAULT sink, capture it two ways.")
    print("    If '.monitor' is a real name, both capture the tone.")
    print("    If it silently falls back to the DEFAULT sink, it captures SILENCE.")
    print("=" * 78)
    print(f"\n  Tone playing into NON-DEFAULT sink ({other[0]}):")
    for label, target in (("bare name", other[0]), ("name + '.monitor'", other[0] + ".monitor")):
        try:
            data, _ = with_tone_on(other[0], lambda: gst_capture(target, 3.0, channels=2))
            describe(data, label)
        except Exception as e:
            print(f"    {label:<30} ERROR {str(e)[:60]}")

    # Control: tone on the DEFAULT sink, capture the NON-default's '.monitor'.
    # If that returns the tone, the fallback hypothesis is proven outright.
    print(f"\n  CONTROL — tone playing into DEFAULT sink, but capturing")
    print(f"            '{other[0]}.monitor':")
    try:
        data, _ = with_tone_on(default[0],
                               lambda: gst_capture(other[0] + ".monitor", 3.0, channels=2))
        r = describe(data, "non-default '.monitor'")
        if r and r["peak"] > 0.01:
            print("      ^ IT CAPTURED THE DEFAULT SINK. '.monitor' resolves to nothing")
            print("        and falls back to the default. Spike 1 D was a FALSE PASS.")
    except Exception as e:
        print(f"    ERROR {str(e)[:60]}")

    # ---- Q2: the missing channel -------------------------------------------
    print("\n" + "=" * 78)
    print("Q2  Why did an open capsfilter yield 1 channel from a stereo monitor?")
    print("    Tone is L=440Hz R=660Hz, so a correct stereo capture shows both.")
    print("=" * 78 + "\n")
    for label, chans in (("caps open (spike 1 style)", None),
                         ("caps channels=2 (fix?)", 2)):
        try:
            data, neg = with_tone_on(default[0],
                                     lambda: gst_capture(default[0], 3.0, channels=chans))
            describe(data, label)
            if neg:
                for line in neg.split("\n"):
                    print(f"        {line.strip()[:150]}")
        except Exception as e:
            print(f"    {label:<30} ERROR {str(e)[:80]}")

    print(f"\nartifacts: {tmp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
