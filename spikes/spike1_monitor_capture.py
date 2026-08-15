#!/usr/bin/env python3
"""M0 spike 1 — record what the speakers are playing.

The riskiest unknown in the whole app. Two things must hold:

  1. `pw-record --target <SINK node.name> -P '{ stream.capture.sink = true }'`
     captures the sink's monitor ports, NOT the microphone.
  2. The same works through `pipewiresrc target-object=<SINK node.name>` with
     stream-properties carrying stream.capture.sink="true" (the STRING "true").

The trap being tested: pactl shows a source called `<sink>.monitor`, but that
name only exists in the PulseAudio compat layer. The PipeWire node.name is the
BARE sink name. Targeting `<sink>.monitor` must fail; targeting `<sink>` must work.

Method: play a 440 Hz tone into the sink, capture concurrently, assert the
capture is non-silent AND spectrally centred on 440 Hz (proving we captured the
tone off the speakers, not room noise off the microphone).

stdlib + numpy only — runs before any pacman install.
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
DUR = 3.0
RATE = 48000


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def default_sink_node_name():
    """Resolve the default sink's PipeWire node.name (never the .monitor alias)."""
    pactl_name = sh(["pactl", "get-default-sink"]).stdout.strip()
    dump = json.loads(sh(["pw-dump"]).stdout)
    for o in dump:
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        props = o.get("info", {}).get("props", {})
        if props.get("media.class") == "Audio/Sink" and props.get("node.name") == pactl_name:
            return props["node.name"], o["id"]
    raise SystemExit(f"could not resolve default sink {pactl_name!r} in pw-dump")


def write_tone(path):
    n = int(RATE * (DUR + 2.0))
    t = np.arange(n, dtype=np.float64) / RATE
    mono = (0.5 * np.sin(2 * np.pi * TONE_HZ * t) * 32767).astype("<i2")
    stereo = np.column_stack([mono, mono]).ravel()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(stereo.tobytes())


def read_wav(path):
    """-> (float32 (frames, ch), rate). Handles 16- and 32-bit PCM."""
    with wave.open(str(path), "rb") as w:
        ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        a = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        a = np.frombuffer(raw, "<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"unhandled sample width {sw}")
    return a.reshape(-1, ch), sr


def analyse(data, sr, label):
    if data is None or len(data) == 0:
        return {"label": label, "ok": False, "why": "no samples"}
    peak = float(np.abs(data).max())
    rms = float(np.sqrt(np.mean(data.astype(np.float64) ** 2)))
    mono = data.mean(axis=1)
    mid = mono[len(mono) // 3: len(mono) // 3 + sr] if len(mono) > sr else mono
    if len(mid) < 1024:
        dom = 0.0
    else:
        spec = np.abs(np.fft.rfft(mid * np.hanning(len(mid))))
        dom = float(np.fft.rfftfreq(len(mid), 1 / sr)[int(np.argmax(spec))])
    return {"label": label, "sr": sr, "ch": data.shape[1], "frames": len(data),
            "peak": peak, "rms": rms, "dominant_hz": dom,
            "ok": peak > 0.01 and abs(dom - TONE_HZ) < 15}


def analyse_file(path, label):
    if not Path(path).exists() or Path(path).stat().st_size < 100:
        return {"label": label, "ok": False, "why": "no/empty file"}
    try:
        data, sr = read_wav(path)
    except Exception as e:
        return {"label": label, "ok": False, "why": f"unreadable: {e}"}
    return analyse(data, sr, label)


def report(r):
    if "why" in r and not r.get("ok"):
        print(f"  {r['label']:<36} FAIL  — {r['why']}")
        return
    print(f"  {r['label']:<36} {'PASS' if r['ok'] else 'FAIL'}  "
          f"peak={r['peak']:.4f} rms={r['rms']:.4f} dom={r['dominant_hz']:7.1f}Hz "
          f"ch={r['ch']} frames={r['frames']}")


def gst_capture(target, use_capture_sink, seconds):
    """pipewiresrc -> appsink -> numpy, exactly as the app will do it."""
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)

    els = {n: Gst.ElementFactory.make(n, n) for n in
           ("pipewiresrc", "audioconvert", "audioresample", "capsfilter", "appsink")}
    missing = [n for n, e in els.items() if e is None]
    if missing:
        raise SystemExit(f"missing GStreamer elements: {missing}")
    src, conv, resa, capsf, sink = (els["pipewiresrc"], els["audioconvert"],
                                    els["audioresample"], els["capsfilter"], els["appsink"])

    src.set_property("target-object", target)
    # Build props with new_empty + set_value. NEVER new_from_string.
    p = Gst.Structure.new_empty("props")
    p.set_value("media.class", "Stream/Input/Audio")
    p.set_value("node.name", "soundboard_spike_rec")
    if use_capture_sink:
        p.set_value("stream.capture.sink", "true")   # the STRING "true", not a bool
    src.set_property("stream-properties", p)

    # Deliberately does NOT constrain channels — the mono mic and a stereo
    # monitor must both flow through this one pipeline.
    capsf.set_property("caps", Gst.Caps.from_string(
        "audio/x-raw,format=F32LE,rate=48000,layout=interleaved"))
    sink.set_property("sync", False)
    sink.set_property("max-buffers", 120)
    sink.set_property("drop", False)
    sink.set_property("emit-signals", False)

    pipe = Gst.Pipeline.new("cap")
    for e in (src, conv, resa, capsf, sink):
        pipe.add(e)
    src.link(conv), conv.link(resa), resa.link(capsf), capsf.link(sink)

    if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        pipe.set_state(Gst.State.NULL)
        raise SystemExit("pipeline failed to start")

    blocks, ch, bus = [], None, pipe.get_bus()
    deadline = time.monotonic() + seconds
    err_text = None
    while time.monotonic() < deadline:
        msg = bus.pop_filtered(Gst.MessageType.ERROR)
        if msg:
            e, dbg = msg.parse_error()
            err_text = f"{e} :: {dbg}"
            break
        sample = sink.emit("try-pull-sample", 100 * Gst.MSECOND)
        if sample is None:
            continue
        if ch is None:
            ch = sample.get_caps().get_structure(0).get_value("channels")
        buf = sample.get_buffer()
        ok, mi = buf.map(Gst.MapFlags.READ)
        if ok:
            blocks.append(np.frombuffer(mi.data, np.float32).reshape(-1, ch).copy())
            buf.unmap(mi)
    pipe.set_state(Gst.State.NULL)
    if err_text:
        raise RuntimeError(err_text)
    return (np.concatenate(blocks), RATE) if blocks else (None, RATE)


def main():
    sink_name, sink_id = default_sink_node_name()
    print(f"default sink node.name = {sink_name}   (id {sink_id})")
    print(f"pactl also exposes    = {sink_name}.monitor   <- alias that must NOT be targeted\n")

    tmp = Path(tempfile.mkdtemp(prefix="sb-spike1-"))
    tone = tmp / "tone.wav"
    write_tone(tone)

    def with_tone(fn):
        player = subprocess.Popen(["pw-play", "--target", sink_name, str(tone)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(0.7)          # let the tone actually reach the sink
            return fn()
        finally:
            player.terminate()
            try:
                player.wait(timeout=2)
            except subprocess.TimeoutExpired:
                player.kill()

    def run_pw_record(out, extra):
        def go():
            r = subprocess.Popen(["pw-record", "--target", sink_name,
                                  "--format", "s16", "--rate", str(RATE),
                                  "--channels", "2", *extra, str(out)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(DUR)
            r.terminate()
            try:
                r.wait(timeout=2)
            except subprocess.TimeoutExpired:
                r.kill()
        with_tone(go)

    results = []

    # A — pw-record, bare sink name + stream.capture.sink. MUST capture the tone.
    outa = tmp / "a.wav"
    run_pw_record(outa, ["-P", "{ stream.capture.sink = true }"])
    results.append(analyse_file(outa, "A pw-record bare + capture.sink"))

    # B — pw-record, bare sink name, NO property. MUST NOT capture the tone
    #     (falls back to the default source = the microphone).
    outb = tmp / "b.wav"
    run_pw_record(outb, [])
    results.append(analyse_file(outb, "B pw-record bare, NO property"))

    # C — GStreamer pipewiresrc + capture.sink. THE PATH THE APP WILL USE.
    try:
        data, sr = with_tone(lambda: gst_capture(sink_name, True, DUR))
        results.append(analyse(data, sr, "C pipewiresrc + capture.sink"))
    except Exception as e:
        results.append({"label": "C pipewiresrc + capture.sink", "ok": False, "why": str(e)[:120]})

    # D — GStreamer targeting the WRONG '.monitor' name. MUST fail.
    try:
        data, sr = with_tone(lambda: gst_capture(sink_name + ".monitor", True, 2.5))
        results.append(analyse(data, sr, "D pipewiresrc '.monitor' name"))
    except Exception as e:
        results.append({"label": "D pipewiresrc '.monitor' name", "ok": False, "why": str(e)[:120]})

    print("RESULTS  (PASS = captured the 440 Hz tone off the speakers)\n")
    for r in results:
        report(r)

    a, b, c, d = results
    print("\nVERDICT")
    print(f"  pw-record path works ......................... {'YES' if a.get('ok') else 'NO'}")
    print(f"  GStreamer path works (THE ONE THAT MATTERS) .. {'YES' if c.get('ok') else 'NO'}")
    print(f"  property is REQUIRED (B must NOT capture) .... "
          f"{'CONFIRMED' if not b.get('ok') else 'NO — B captured it too'}")
    print(f"  '.monitor' name is wrong (D must NOT capture)  "
          f"{'CONFIRMED' if not d.get('ok') else 'NO — D worked too'}")
    print(f"\nartifacts: {tmp}")
    return 0 if (a.get("ok") and c.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
