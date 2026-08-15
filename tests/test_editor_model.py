"""Headless tests for the editor's document and undo commands.

The point of most of these is *exactness*: an edit followed by undo must give
back what was there before, or the editor silently corrupts recordings. Payload
sizes are asserted too, because the whole undo design rests on commands storing
regions rather than whole buffers.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard.audio import dsp  # noqa: E402
from soundboard.audio.format import RATE, AudioBuffer  # noqa: E402
from soundboard.ui.editor import commands as cmd  # noqa: E402
from soundboard.ui.editor.document import UNDO_LIMIT, EditDocument  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def tone(seconds=2.0, hz=440.0, ch=2, amp=0.5):
    n = int(RATE * seconds)
    t = np.arange(n, dtype=np.float32) / RATE
    m = (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    return np.column_stack([m] * ch)


def doc_with(data=None) -> EditDocument:
    return EditDocument(AudioBuffer(tone() if data is None else data))


def test_document():
    print("\ndocument")
    d = doc_with()
    check(d.frames == RATE * 2, "frames reported")
    check(d.channels == 2 and d.rate == RATE, "channels and rate reported")
    check(not d.dirty, "a fresh document is not dirty")
    check(d.undo.undoLimit() == UNDO_LIMIT,
          f"undo limit set to {UNDO_LIMIT} while the stack was empty")

    d.set_selection(1000, 500)
    check(d.selection == (500, 1000), "selection is ordered")
    d.set_selection(-99, 10 ** 9)
    check(d.selection == (0, d.frames), "selection is clamped to the buffer")
    check(d.has_selection, "has_selection true for a real span")
    d.clear_selection()
    check(not d.has_selection, "cleared selection is empty")
    check(d.selection_or_all() == (0, d.frames),
          "selection_or_all falls back to the whole buffer")

    seen = []
    d.selection_changed.connect(lambda s, e: seen.append((s, e)))
    d.set_selection(10, 20)
    d.set_selection(10, 20)          # identical: must not re-emit
    check(len(seen) == 1, "selection_changed only fires on a real change")


def test_delete_exact():
    print("\ndelete selection — exactness")
    orig = tone()
    d = doc_with(orig.copy())
    s, e = RATE // 2, RATE
    c = cmd.delete_selection(d, s, e)
    check(c is not None, "command built")
    d.undo.push(c)

    n = dsp.ms_to_frames(dsp.JOIN_MS)
    check(d.frames == len(orig) - (e - s) - n,
          "length drops by the selection AND the crossfade overlap")
    # The seam must not click: a raw concatenation of a sine at an arbitrary
    # phase leaves a visible step.
    step = float(np.max(np.abs(np.diff(d.data[:, 0]))))
    check(step < 0.05, f"no step discontinuity at the join ({step:.4f})")

    d.undo.undo()
    check(d.frames == len(orig), "undo restores the original length")
    check(np.allclose(d.data, orig, atol=1e-6),
          "undo restores the original samples, INCLUDING the blended margins")

    d.undo.redo()
    check(d.frames == len(orig) - (e - s) - n, "redo re-applies the cut")

    check(cmd.delete_selection(d, 100, 100) is None, "empty selection -> no command")


def test_delete_payload_bounded():
    print("\ndelete selection — payload size")
    orig = tone(seconds=10.0)          # ~3.8 MB
    d = doc_with(orig.copy())
    c = cmd.delete_selection(d, 0, 4800)     # 0.1 s
    d.undo.push(c)
    n = dsp.ms_to_frames(dsp.JOIN_MS)
    expected = (4800 + 2 * n) * 2 * 4        # region + margins, both sides stored
    check(c.payload_bytes <= expected * 1.2,
          f"payload {c.payload_bytes} B is the region, not the buffer "
          f"({orig.nbytes} B)")
    check(c.payload_bytes < orig.nbytes / 10, "payload is far smaller than a snapshot")


def test_crop():
    print("\ncrop to selection")
    orig = tone()
    d = doc_with(orig.copy())
    s, e = RATE // 4, RATE // 2
    c = cmd.CropCommand(d, s, e)
    d.undo.push(c)
    check(d.frames == e - s, "buffer becomes exactly the selection")
    check(np.array_equal(d.data, orig[s:e]), "content is the selection, unmodified")
    d.undo.undo()
    check(d.frames == len(orig) and np.array_equal(d.data, orig),
          "undo restores the whole buffer exactly")
    # Storing head+tail is strictly cheaper than snapshotting both directions.
    check(c.payload_bytes < orig.nbytes,
          f"payload {c.payload_bytes} < whole buffer {orig.nbytes}")


def test_gain():
    print("\ngain — invertible with no payload")
    orig = tone()
    d = doc_with(orig.copy())
    c = cmd.GainCommand(d, 0, d.frames, 2.5)
    d.undo.push(c)
    check(c.payload_bytes == 0, "stores NOTHING (exactly invertible)")
    check(abs(float(np.abs(d.data).max()) - 1.25) < 1e-5, "gain applied")
    check(float(np.abs(d.data).max()) > 1.0,
          "not clamped at 1.0 — headroom is what makes undo work")
    d.undo.undo()
    check(np.allclose(d.data, orig, atol=1e-6), "undo divides back to the original")

    # Region-limited gain must leave everything else untouched.
    d2 = doc_with(orig.copy())
    d2.undo.push(cmd.GainCommand(d2, 100, 200, 0.5))
    check(np.array_equal(d2.data[:100], orig[:100]), "samples before the region intact")
    check(np.array_equal(d2.data[200:], orig[200:]), "samples after the region intact")

    # A destructive factor must snapshot instead of dividing by ~0.
    d3 = doc_with(orig.copy())
    c3 = cmd.GainCommand(d3, 0, 1000, 0.0)
    d3.undo.push(c3)
    check(c3.payload_bytes > 0, "a zero factor snapshots rather than pretending")
    check(float(np.abs(d3.data[:1000]).max()) == 0.0, "region silenced")
    d3.undo.undo()
    check(np.array_equal(d3.data, orig), "undo of a zero gain is exact")

    check(cmd.GainCommand(d, 0, 10, 2.0).text().startswith("Gain +6.0"),
          "command text shows dB")


def test_normalize():
    print("\nnormalize")
    quiet = tone(amp=0.1)
    d = doc_with(quiet.copy())
    d.undo.push(cmd.NormalizeCommand(d))
    check(abs(float(np.abs(d.data).max()) - dsp.db_to_gain(-0.1)) < 1e-4,
          "peak lands at -0.1 dBFS")
    d.undo.undo()
    check(np.allclose(d.data, quiet, atol=1e-6), "undo restores the quiet original")

    silent = np.zeros((1000, 2), np.float32)
    d2 = doc_with(silent.copy())
    d2.undo.push(cmd.NormalizeCommand(d2))
    check(float(np.abs(d2.data).max()) == 0.0,
          "normalizing silence does not divide by zero or explode")


def test_fade():
    print("\nfades")
    orig = tone()
    d = doc_with(orig.copy())
    c = cmd.FadeCommand(d, 0, 4800, rising=True)
    d.undo.push(c)
    check(abs(float(d.data[0, 0])) < 0.01, "fade-in starts near silence")
    check(c.payload_bytes == 4800 * 2 * 4, "stores exactly the faded region")
    check(np.array_equal(d.data[4800:], orig[4800:]), "audio past the fade untouched")
    d.undo.undo()
    check(np.array_equal(d.data, orig), "undo restores the region bit-exactly")

    d2 = doc_with(orig.copy())
    d2.undo.push(cmd.FadeCommand(d2, d2.frames - 4800, d2.frames, rising=False))
    check(abs(float(d2.data[-1, 0])) < 0.01, "fade-out ends near silence")


def test_insert_and_reverse():
    print("\ninsert silence / reverse")
    orig = tone()
    d = doc_with(orig.copy())
    c = cmd.InsertSilenceCommand(d, 1000, 4800)
    d.undo.push(c)
    check(c.payload_bytes == 0, "insert stores nothing")
    check(d.frames == len(orig) + 4800, "length grows")
    check(float(np.abs(d.data[1000:5800]).max()) == 0.0, "the inserted span is silent")
    d.undo.undo()
    check(np.array_equal(d.data, orig), "undo removes exactly what was inserted")

    d2 = doc_with(orig.copy())
    c2 = cmd.ReverseCommand(d2, 0, d2.frames)
    d2.undo.push(c2)
    check(c2.payload_bytes == 0, "reverse stores nothing")
    check(np.array_equal(d2.data, orig[::-1]), "reversed")
    d2.undo.undo()
    check(np.array_equal(d2.data, orig), "reverse is its own inverse")


def test_undo_stack_behaviour():
    print("\nundo stack")
    d = doc_with()
    check(not d.dirty, "clean at the start")
    d.undo.push(cmd.GainCommand(d, 0, 100, 1.5))
    check(d.dirty, "dirty after an edit")
    d.mark_saved()
    check(not d.dirty, "mark_saved clears dirty")
    d.undo.push(cmd.GainCommand(d, 0, 100, 1.5))
    check(d.dirty, "dirty again after another edit")

    dirty_events = []
    d.dirty_changed.connect(dirty_events.append)
    d.undo.undo()
    check(dirty_events and dirty_events[-1] is False,
          "undoing back to the saved state reports clean")

    # Depth must actually be capped, or long sessions grow without bound.
    d2 = doc_with()
    for i in range(UNDO_LIMIT + 12):
        d2.undo.push(cmd.GainCommand(d2, 0, 10, 1.01))
    check(d2.undo.count() == UNDO_LIMIT,
          f"stack capped at {UNDO_LIMIT} (got {d2.undo.count()})")


def test_chained_edits():
    print("\nchained edits — full undo/redo walk")
    orig = tone(seconds=3.0)
    d = doc_with(orig.copy())
    d.undo.push(cmd.GainCommand(d, 0, d.frames, 1.5))
    d.undo.push(cmd.delete_selection(d, RATE, RATE + 4800))
    d.undo.push(cmd.FadeCommand(d, 0, 2400, rising=True))
    d.undo.push(cmd.CropCommand(d, 1000, d.frames - 1000))
    edited_len = d.frames

    for _ in range(4):
        d.undo.undo()
    check(d.frames == len(orig), "unwinding four edits restores the length")
    check(np.allclose(d.data, orig, atol=1e-5),
          "unwinding four edits restores the audio")

    for _ in range(4):
        d.undo.redo()
    check(d.frames == edited_len, "redoing four edits returns to the edited length")


def test_spill_release():
    print("\nspill payloads")
    small = cmd._Payload(np.zeros((100, 2), np.float32))
    check(small.path is None, "a small payload stays in RAM")
    check(small.get().shape == (100, 2), "small payload reads back")

    frames = cmd.SPILL_BYTES // (2 * 4) + 1000
    big = cmd._Payload(np.ones((frames, 2), np.float32))
    check(big.path is not None and big.path.exists(),
          f"a payload over {cmd.SPILL_BYTES // 2**20} MiB spills to disk")
    check(float(big.get()[0, 0]) == 1.0, "spilled payload reads back correctly")
    p = big.path
    big.release()
    check(not p.exists(), "release() unlinks the spill file")
    check(cmd.sweep_spill(max_age_days=0.0) >= 0, "sweep_spill runs without error")


def main():
    test_document()
    test_delete_exact()
    test_delete_payload_bounded()
    test_crop()
    test_gain()
    test_normalize()
    test_fade()
    test_insert_and_reverse()
    test_undo_stack_behaviour()
    test_chained_edits()
    test_spill_release()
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
