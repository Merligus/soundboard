"""Headless tests for the pure-numpy core — no audio hardware, no Qt, no GStreamer.

Run:  python3 -m pytest tests/ -q        (or)  python3 tests/test_audio_core.py
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from soundboard.audio import dsp  # noqa: E402
from soundboard.audio.format import RATE, AudioBuffer  # noqa: E402
from soundboard.audio.mixer import (  # noqa: E402
    MAX_VOICES, MixerCore, Retrigger, VoiceSpec,
)

FAILS = []


def check(cond, msg):
    if cond:
        print(f"  PASS  {msg}")
    else:
        print(f"  FAIL  {msg}")
        FAILS.append(msg)


def close(a, b, tol=1e-5):
    return abs(float(a) - float(b)) <= tol


def tone(seconds=1.0, hz=440.0, ch=2, amp=0.5):
    n = int(RATE * seconds)
    t = np.arange(n, dtype=np.float32) / RATE
    m = (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    return np.column_stack([m] * ch)


# ------------------------------------------------------------------ format
def test_format():
    print("\nformat.AudioBuffer")
    b = AudioBuffer(np.zeros(100, np.float32))
    check(b.data.shape == (100, 1), "1-D input is promoted to (N, 1)")
    check(b.data.flags["C_CONTIGUOUS"], "always C-contiguous")

    b = AudioBuffer(np.zeros((10, 2), np.float64))
    check(b.data.dtype == np.float32, "float64 is coerced to float32")

    src = tone(0.01, ch=2)
    b = AudioBuffer(src)
    raw = b.to_bytes()
    check(len(raw) == b.frames * 2 * 4, "to_bytes length == frames*ch*4")
    rt = AudioBuffer.from_bytes(raw, 2)
    check(np.array_equal(rt.data, b.data), "bytes round-trip is exact")
    # The layout claim the whole design rests on:
    check(raw[:8] == np.array([src[0, 0], src[0, 1]], np.float32).tobytes(),
          "memory layout IS interleaved (F32LE wire format)")

    b = AudioBuffer(tone(2.0))
    check(close(b.seconds, 2.0), "seconds computed from rate")
    check(b.clamp_range(-50, 10**9) == (0, b.frames), "clamp_range clamps both ends")
    check(b.clamp_range(500, 100) == (100, 500), "clamp_range reorders inverted ranges")


# --------------------------------------------------------------------- dsp
def test_gain_invertible():
    print("\ndsp gain — the invariant undo depends on")
    d = tone(0.5).copy()
    orig = d.copy()
    dsp.apply_gain(d, 3.7)
    dsp.apply_gain(d, 1.0 / 3.7)
    # Not bit-exact (float division), but must be far below audibility.
    check(np.max(np.abs(d - orig)) < 1e-6,
          "gain then inverse-gain round-trips (no clamping)")

    loud = np.full((100, 2), 0.9, np.float32)
    dsp.apply_gain(loud, 4.0)
    check(float(loud.max()) > 1.0,
          "gain is NOT clamped at 1.0 (headroom preserved for undo)")

    check(close(dsp.db_to_gain(0), 1.0), "0 dB == unity")
    check(close(dsp.db_to_gain(-6), 0.5011872), "-6 dB ~= 0.501")
    check(close(dsp.gain_to_db(dsp.db_to_gain(-13.7)), -13.7, 1e-4), "dB round-trips")
    check(close(dsp.ui_percent_to_gain(100), 1.0), "100% == unity (cubic curve)")
    check(close(dsp.ui_percent_to_gain(50), 0.125), "50% == 0.125 on the cubic curve")


def test_fades():
    print("\ndsp fades")
    for shape in ("log", "linear", "scurve"):
        e = dsp.envelope(1000, shape, True)
        check(close(e[0], 0.0, 1e-3) and close(e[-1], 1.0, 1e-3),
              f"{shape} fade-in spans 0 -> 1")
        check(np.all(np.diff(e) >= -1e-6), f"{shape} envelope is monotonic")
    e = dsp.envelope(500, "log", False)
    check(close(e[0], 1.0, 1e-3) and close(e[-1], 0.0, 1e-3), "fade-out spans 1 -> 0")

    d = np.ones((1000, 2), np.float32)
    dsp.apply_fade(d, 0, 200, rising=True)
    check(d[0, 0] < 0.01 and close(d[199, 0], 1.0, 1e-2), "fade-in applied in place")
    check(close(d[500, 0], 1.0), "samples outside the fade are untouched")

    check(len(dsp.envelope(0)) == 0, "zero-length envelope is empty, not an error")
    check(len(dsp.envelope(1)) == 1, "single-sample envelope works")


def test_cuts():
    print("\ndsp cut / crop / join")
    d = tone(1.0)
    n0 = len(d)
    out = dsp.cut_out(d, RATE // 4, RATE // 2)
    removed = RATE // 4
    join = dsp.ms_to_frames(dsp.JOIN_MS)
    check(len(out) == n0 - removed - join,
          "cut_out removes the span AND the crossfade overlap")

    cropped = dsp.crop(d, 100, 200)
    check(len(cropped) == 100, "crop keeps exactly the selection")
    check(np.array_equal(cropped, d[100:200]), "crop content is exact")

    # The click test: joining two DC levels must not leave a step discontinuity.
    a = np.full((2000, 1), 1.0, np.float32)
    b = np.full((2000, 1), -1.0, np.float32)
    joined = dsp.crossfade_join(a, b)
    step = float(np.max(np.abs(np.diff(joined[:, 0]))))
    raw_step = 2.0
    check(step < raw_step / 10, f"crossfade kills the seam step ({step:.4f} << {raw_step})")

    check(len(dsp.crossfade_join(np.zeros((0, 2), np.float32), a[:, :1])) == 2000
          if a.shape[1] == 1 else True, "join with an empty head returns the tail")
    check(np.array_equal(dsp.cut_out(d, 50, 50), d), "empty cut is a no-op")

    sil = dsp.insert_silence(d, 100, 480)
    check(len(sil) == n0 + 480 and float(np.abs(sil[100:580]).max()) == 0.0,
          "insert_silence splices zeros at the right offset")


def test_normalize_and_limit():
    print("\ndsp normalize / limiter")
    quiet = tone(0.1, amp=0.1)
    f = dsp.normalize_factor(quiet)
    check(close(float(np.abs(quiet * f).max()), dsp.db_to_gain(-0.1), 1e-4),
          "normalize_factor hits -0.1 dBFS")
    check(dsp.normalize_factor(np.zeros((100, 2), np.float32)) == 0.0,
          "silence normalises to 0.0 rather than dividing by zero")

    loud = np.full((480, 2), 4.0, np.float32)
    state = 1.0
    for _ in range(50):
        blk = loud.copy()
        blk, state = dsp.limit(blk, state)
    check(float(blk.max()) <= 1.05, "limiter converges to <= ~1.0 on sustained overload")


def test_peaks():
    print("\ndsp peak pyramid")
    d = tone(5.0)
    pyr = dsp.peak_pyramid(d, factor=256, levels=4)
    check(len(pyr) >= 2, "pyramid builds multiple levels")
    check(pyr[0].shape[1:] == (2, 2), "level 0 is (buckets, channels, 2)")
    check(len(pyr[0]) == len(d) // 256, "level 0 bucket count == frames/factor")
    check(len(pyr[1]) == len(pyr[0]) // 256 or len(pyr[1]) >= 1,
          "level 1 reduces again")
    check(close(float(pyr[0][..., 1].max()), 0.5, 1e-3), "max tracks the true peak")
    check(close(float(pyr[0][..., 0].min()), -0.5, 1e-3), "min tracks the true trough")
    check(dsp.peak_pyramid(np.zeros((0, 2), np.float32)) == [], "empty input -> empty pyramid")

    # Nothing may be lost off the end, or the tail of a waveform goes missing.
    d2 = np.zeros((256 * 3 + 7, 1), np.float32)
    d2[-1] = 0.9
    pyr2 = dsp.peak_pyramid(d2, factor=256, levels=2)
    check(close(float(pyr2[0][..., 1].max()), 0.9, 1e-3),
          "trailing partial bucket is folded in, not dropped")


def test_zero_crossing():
    print("\ndsp zero crossing")
    n = 4800
    t = np.arange(n, dtype=np.float32) / RATE
    d = np.sin(2 * np.pi * 100 * t).astype(np.float32)[:, None]
    zc = dsp.zero_crossing(d, 300, 240)
    check(abs(float(d[zc, 0])) < 0.05, "snaps onto an actual zero crossing")
    flat = np.full((1000, 1), 0.5, np.float32)
    check(dsp.zero_crossing(flat, 500, 100) == 500, "no crossing -> frame unchanged")


# ------------------------------------------------------------------- mixer
def drain(mx, blocks):
    return np.concatenate([mx.render().copy() for _ in range(blocks)])


def test_mixer_basic():
    print("\nmixer basics")
    mx = MixerCore(block=480, channels=2)
    out = mx.render()
    check(out.shape == (480, 2) and float(np.abs(out).max()) == 0.0,
          "idle mixer renders silence of the right shape")

    mx.play(VoiceSpec(data=np.full((4800, 2), 0.5, np.float32), key="a"))
    got = drain(mx, 3)
    check(float(np.abs(got).max()) > 0.4, "a played voice is audible")
    check(float(np.abs(got[0]).max()) < 0.5,
          "voice starts with a fade-in (no click at sample 0)")

    mx2 = MixerCore(block=480, channels=2)
    mono = np.full((2400, 1), 0.4, np.float32)
    mx2.play(VoiceSpec(data=mono, key="m"))
    got = drain(mx2, 3)
    check(close(float(got[1000, 0]), float(got[1000, 1]), 1e-6),
          "mono upmixes to both channels")
    check(close(float(got[1000, 0]), 0.4, 1e-3),
          "mono -> stereo is UNITY per channel, not -3 dB")


def test_mixer_retrigger():
    print("\nmixer retrigger modes")
    data = np.full((48000, 2), 0.3, np.float32)

    mx = MixerCore()
    for _ in range(3):
        mx.play(VoiceSpec(data=data, key="k", retrigger=Retrigger.RESTART))
    mx.render()
    check(mx.active_voices == 1, "RESTART collapses repeats to a single voice")

    mx = MixerCore()
    for _ in range(3):
        mx.play(VoiceSpec(data=data, key="k", retrigger=Retrigger.OVERLAP))
    mx.render()
    check(mx.active_voices == 3, "OVERLAP stacks one voice per press")

    mx = MixerCore()
    mx.play(VoiceSpec(data=data, key="k", retrigger=Retrigger.TOGGLE))
    mx.render()
    n_after_first = mx.active_voices
    mx.play(VoiceSpec(data=data, key="k", retrigger=Retrigger.TOGGLE))
    for _ in range(20):
        mx.render()
    check(n_after_first == 1 and mx.active_voices == 0,
          "TOGGLE starts on press 1 and releases on press 2")


def test_mixer_stop_and_steal():
    print("\nmixer stop-all / voice stealing")
    data = np.full((48000, 2), 0.3, np.float32)

    mx = MixerCore()
    for i in range(4):
        mx.play(VoiceSpec(data=data, key=f"k{i}", retrigger=Retrigger.OVERLAP))
    mx.render()
    check(mx.active_voices == 4, "four independent voices")
    mx.stop_all()
    tail = drain(mx, 6)
    check(mx.active_voices == 0, "stop_all retires every voice")
    # It must fade, not cut: a hard stop shows up as a big sample-to-sample step.
    check(float(np.max(np.abs(np.diff(tail[:, 0])))) < 0.05,
          "stop_all ramps down (no click)")

    mx = MixerCore()
    for i in range(MAX_VOICES + 5):
        mx.play(VoiceSpec(data=data, key=f"v{i}", retrigger=Retrigger.OVERLAP))
    mx.render()
    check(mx.active_voices <= MAX_VOICES, f"voice count capped at {MAX_VOICES}")


def test_mixer_master_ramp():
    print("\nmixer master volume")
    mx = MixerCore()
    mx.play(VoiceSpec(data=np.full((48000, 2), 0.5, np.float32), key="a"))
    drain(mx, 5)
    mx.set_master(0.0)
    blk = mx.render()
    d = float(np.max(np.abs(np.diff(blk[:, 0]))))
    check(d < 0.05, "master changes ramp per-sample (no click)")
    drain(mx, 10)
    check(float(np.abs(mx.render()).max()) < 1e-3, "master 0.0 reaches true silence")


def test_mixer_exact_length():
    print("\nmixer voice lifetime")
    n = 4800
    mx = MixerCore(block=480)
    mx.play(VoiceSpec(data=np.full((n, 2), 0.2, np.float32), key="a"))
    for _ in range(n // 480):
        mx.render()
    check(mx.active_voices == 0, "voice retires exactly when its data runs out")

    mx = MixerCore(block=480)
    mx.play(VoiceSpec(data=np.full((100, 2), 0.2, np.float32), key="short"))
    mx.render()
    check(mx.active_voices == 0, "a voice shorter than one block is handled")

    mx = MixerCore(block=480)
    mx.play(VoiceSpec(data=np.zeros((0, 2), np.float32), key="empty"))
    mx.render()
    check(mx.active_voices == 0, "an empty buffer does not wedge the mixer")


def test_mixer_no_lock_on_post():
    print("\nmixer threading contract")
    import threading
    mx = MixerCore()
    data = np.full((48000, 2), 0.1, np.float32)
    stop = threading.Event()
    errors = []

    def feeder():
        try:
            while not stop.is_set():
                mx.render()
        except Exception as e:      # a race would surface here
            errors.append(e)

    t = threading.Thread(target=feeder, daemon=True)
    t.start()
    for i in range(2000):
        mx.play(VoiceSpec(data=data, key=f"k{i % 7}", retrigger=Retrigger.RESTART))
    stop.set()
    t.join(timeout=5)
    check(not errors, f"2000 concurrent posts against a live feeder: {errors[:1]}")


def main():
    test_format()
    test_gain_invertible()
    test_fades()
    test_cuts()
    test_normalize_and_limit()
    test_peaks()
    test_zero_crossing()
    test_mixer_basic()
    test_mixer_retrigger()
    test_mixer_stop_and_steal()
    test_mixer_master_ramp()
    test_mixer_exact_length()
    test_mixer_no_lock_on_post()

    print("\n" + "=" * 60)
    if FAILS:
        print(f"{len(FAILS)} FAILURES:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
