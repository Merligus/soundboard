"""Headless tests for the waveform view and the editor window.

Runs offscreen, so it exercises real Qt widgets (layout, painting, mouse events)
without a display. Painting is verified by rendering into a pixmap and checking
pixels actually changed — a paintEvent that silently draws nothing is a very easy
bug to ship otherwise.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QPixmap, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard.audio.format import RATE, AudioBuffer  # noqa: E402
from soundboard.ui import icons as ic, metrics as me  # noqa: E402
from soundboard.ui.editor.document import EditDocument  # noqa: E402
from soundboard.ui.editor.peaks import PeakCache  # noqa: E402
from soundboard.ui.editor.waveform_view import WaveformView  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)
APP.setDesktopFileName("soundboard")
ic.install(APP)
me.install(APP)


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def tone(seconds=5.0, hz=440.0, ch=2, amp=0.5):
    n = int(RATE * seconds)
    t = np.arange(n, dtype=np.float32) / RATE
    m = (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    return np.column_stack([m] * ch)


def make_view(data=None, w=800, h=300):
    doc = EditDocument(AudioBuffer(tone() if data is None else data))
    v = WaveformView(doc)
    v.resize(w, h)
    v.show()
    APP.processEvents()
    return doc, v


def click(view, x, y=100, button=Qt.MouseButton.LeftButton):
    for typ, fn in ((QEvent.Type.MouseButtonPress, view.mousePressEvent),
                    (QEvent.Type.MouseButtonRelease, view.mouseReleaseEvent)):
        fn(QMouseEvent(typ, QPointF(x, y), QPointF(x, y), button, button,
                       Qt.KeyboardModifier.NoModifier))


def drag(view, x0, x1, y=100):
    b = Qt.MouseButton.LeftButton
    view.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(x0, y), QPointF(x0, y), b, b,
        Qt.KeyboardModifier.NoModifier))
    steps = max(2, abs(int(x1 - x0)) // 10)
    for i in range(1, steps + 1):
        x = x0 + (x1 - x0) * i / steps
        view.mouseMoveEvent(QMouseEvent(
            QEvent.Type.MouseMove, QPointF(x, y), QPointF(x, y),
            Qt.MouseButton.NoButton, b, Qt.KeyboardModifier.NoModifier))
    view.mouseReleaseEvent(QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(x1, y), QPointF(x1, y), b, b,
        Qt.KeyboardModifier.NoModifier))


def test_peak_cache():
    print("\npeaks: PeakCache")
    n = RATE * 20
    d = np.zeros((n, 2), np.float32)
    d[500_000] = 0.9
    d[900_000] = -0.7
    pc = PeakCache(d)
    fpp = n / 1200

    mins, maxs = pc.columns(0, 1200, fpp)
    check(mins.shape == (1200, 2), "columns returns one entry per pixel column")
    check(abs(float(maxs.max()) - 0.9) < 1e-3, "the positive spike survives zoom-out")
    check(abs(float(mins.min()) + 0.7) < 1e-3, "the negative spike survives zoom-out")
    check(int(np.argmax(maxs[:, 0])) == int(500_000 / fpp),
          "the spike lands in the correct column")

    mins2, maxs2 = pc.columns(499_990, 40, 1.0)
    check(abs(float(maxs2.max()) - 0.9) < 1e-6,
          "fpp<factor reads raw samples exactly")
    check(int(np.argmax(maxs2[:, 0])) == 10, "raw path puts the spike at the right x")

    _, maxs3 = pc.columns(499_995, 40, 0.25)
    check(abs(float(maxs3.max()) - 0.9) < 1e-6, "sub-sample zoom still shows the peak")

    check(pc.columns(0, 0, 100.0) is None, "zero columns -> None")
    check(pc.columns(n + 5, 10, 100.0) is None, "scrolled past the end -> None")
    check(PeakCache(np.zeros((0, 2), np.float32)).columns(0, 10, 8.0) is None,
          "empty buffer -> None")

    check(abs(pc.peak_between(0, n) - 0.9) < 1e-3, "peak_between over everything")
    check(abs(pc.peak_between(899_000, 901_000) - 0.7) < 1e-3,
          "peak_between finds a negative peak")
    check(pc.peak_between(100, 200) == 0.0, "peak_between over silence is 0")

    short = PeakCache(np.full((50, 1), 0.4, np.float32))
    mn, mx = short.columns(0, 10, 5.0)
    check(abs(float(mx.max()) - 0.4) < 1e-6,
          "a buffer shorter than one bucket still renders")


def test_geometry_and_zoom():
    print("\nview: geometry and zoom")
    doc, v = make_view()
    check(v.fpp > 0, "fit() picked a positive frames-per-pixel")
    check(abs(v.content_width() - v.viewport().width()) <= 2,
          "after fit(), content width matches the viewport")

    f_mid = v.frame_for_x(v.viewport().width() // 2)
    check(0 < f_mid < doc.frames, "frame_for_x maps into the buffer")
    check(abs(v.x_for_frame(f_mid) - v.viewport().width() // 2) < 2,
          "x_for_frame inverts frame_for_x")

    before = v.fpp
    v.zoom_in()
    check(v.fpp < before, "zoom_in reduces frames per pixel")
    v.zoom_out()
    check(abs(v.fpp - before) < 1e-6, "zoom_out returns to the previous zoom")

    # Zooming must keep the frame under the anchor fixed.
    v.zoom_in()
    anchor = 200
    keep = v.frame_for_x(anchor)
    v.zoom_in(anchor)
    check(abs(v.frame_for_x(anchor) - keep) < v.fpp * 4,
          "zoom keeps the frame under the anchor in place")

    for _ in range(40):
        v.zoom_in()
    check(v.fpp >= 1.0 / 16.0 - 1e-9, "zoom-in is clamped (no infinite zoom)")
    for _ in range(60):
        v.zoom_out()
    check(v.fpp <= v._max_fpp() + 1e-6, "zoom-out is clamped at fit")

    v.zoom_in()
    v.zoom_in()
    check(v.content_width() > v.viewport().width(), "zoomed in, content is scrollable")
    check(v.horizontalScrollBar().maximum() > 0, "scrollbar range follows the zoom")

    doc.set_selection(RATE, RATE * 2)
    v.zoom_to_selection()
    check(abs(v.frame_for_x(0) - RATE) < v.fpp * 4,
          "zoom_to_selection scrolls to the selection start")


def test_selection_interaction():
    print("\nview: mouse selection")
    doc, v = make_view()
    drag(v, 100, 300)
    s, e = doc.selection
    check(e > s, f"a drag created a selection ({s}..{e})")
    check(abs(s - v.frame_for_x(100)) < v.fpp * 8, "selection starts near the press")
    check(abs(e - v.frame_for_x(300)) < v.fpp * 8, "selection ends near the release")

    committed = []
    v.selection_committed.connect(lambda a, b: committed.append((a, b)))
    drag(v, 400, 500)
    check(len(committed) == 1, "selection_committed fires once per drag")

    # A backwards drag must still yield an ordered selection.
    drag(v, 500, 200)
    s2, e2 = doc.selection
    check(e2 > s2, "a right-to-left drag still produces an ordered selection")

    # A click is a caret, not a zero-width selection.
    doc.set_selection(100, 200)
    moved = []
    v.playhead_moved.connect(moved.append)
    click(v, 250)
    check(not doc.has_selection, "a plain click clears the selection")
    check(len(moved) == 1 and v.playhead is not None,
          "a plain click places the playhead")

    # Grabbing an edge adjusts it instead of starting a new selection.
    drag(v, 200, 400)
    s3, e3 = doc.selection
    edge_x = int(v.x_for_frame(e3))
    drag(v, edge_x, edge_x + 120)
    s4, e4 = doc.selection
    check(abs(s4 - s3) < v.fpp * 8, "dragging the right edge keeps the left edge")
    check(e4 > e3, "dragging the right edge extends the selection")

    v.mouseDoubleClickEvent(QMouseEvent(
        QEvent.Type.MouseButtonDblClick, QPointF(10, 10), QPointF(10, 10),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    check(doc.selection == (0, doc.frames), "double-click selects everything")


def test_snap():
    print("\nview: zero-crossing snap")
    doc, v = make_view()
    v._snap = True
    drag(v, 120, 480)
    s, e = doc.selection
    # A 440 Hz sine crosses zero every ~54 frames, so a snapped edge should sit
    # on a near-zero sample.
    check(abs(float(doc.data[min(s, doc.frames - 1), 0])) < 0.08,
          f"selection start snapped onto a zero crossing (|{doc.data[s,0]:.4f}|)")
    v._snap = False
    drag(v, 130, 470)
    check(True, "snap can be disabled without error")


def test_playhead_repaint_is_narrow():
    print("\nview: playhead repaint region")
    doc, v = make_view()
    v.set_playhead(0)
    APP.processEvents()

    # Track what the widget asks Qt to repaint. A full-viewport request here
    # would defeat the pixmap cache the design relies on.
    regions = []
    orig = v.viewport().update

    def spy(*args):
        if args and hasattr(args[0], "width"):
            regions.append((args[0].width(), args[0].height()))
        else:
            regions.append(("full", None))
        return orig(*args)

    v.viewport().update = spy
    v.set_playhead(RATE // 2)
    v.viewport().update = orig

    check(regions, "moving the playhead triggered a repaint")
    check(all(r[0] != "full" for r in regions),
          "playhead moves never request a full-viewport repaint")
    check(all(r[0] <= 40 for r in regions if r[0] != "full"),
          f"repaint strips stay narrow ({[r[0] for r in regions]})")
    check(len(regions) == 2, "exactly two strips (old and new position)")


def test_painting_actually_draws():
    print("\nview: painting")
    doc, v = make_view(w=600, h=240)

    def render() -> QPixmap:
        pm = QPixmap(v.viewport().size())
        pm.fill()
        v.viewport().render(pm)
        return pm

    img = render().toImage()
    colours = {img.pixel(x, y) for x in range(0, 600, 7) for y in range(0, 240, 7)}
    check(len(colours) > 2, f"the waveform renders more than a flat fill "
                            f"({len(colours)} distinct colours)")

    doc.set_selection(RATE, RATE * 2)
    APP.processEvents()
    img2 = render().toImage()
    diff = sum(1 for x in range(0, 600, 3) for y in range(20, 240, 3)
               if img.pixel(x, y) != img2.pixel(x, y))
    check(diff > 50, f"drawing a selection changes the picture ({diff} pixels)")

    v.set_playhead(RATE)
    APP.processEvents()
    img3 = render().toImage()
    d2 = sum(1 for x in range(0, 600) for y in (30, 120, 200)
             if img2.pixel(x, y) != img3.pixel(x, y))
    check(d2 > 0, f"the playhead is visible ({d2} pixels)")

    # Mono must render too — the mic on this machine is 1-channel.
    _, vm = make_view(np.full((RATE, 1), 0.3, np.float32), w=400, h=200)
    pm = QPixmap(vm.viewport().size())
    pm.fill()
    vm.viewport().render(pm)
    im = pm.toImage()
    check(len({im.pixel(x, y) for x in range(0, 400, 5) for y in range(0, 200, 5)}) > 2,
          "a mono buffer renders")

    # An empty buffer must not crash the paint path.
    _, ve = make_view(np.zeros((0, 2), np.float32), w=300, h=150)
    pm2 = QPixmap(ve.viewport().size())
    pm2.fill()
    ve.viewport().render(pm2)
    check(True, "an empty buffer paints without raising")


def test_cache_invalidation():
    print("\nview: pixmap cache")
    doc, v = make_view()
    pm = QPixmap(v.viewport().size())
    v.viewport().render(pm)
    check(v._cache is not None, "a cache pixmap exists after painting")
    key = v._cache_key

    doc.set_selection(100, 200)
    v.viewport().render(pm)
    check(v._cache_key == key, "changing the selection does NOT rebuild the cache")

    v.set_playhead(500)
    v.viewport().render(pm)
    check(v._cache_key == key, "moving the playhead does NOT rebuild the cache")

    v.zoom_in()
    v.viewport().render(pm)
    check(v._cache_key != key, "zooming DOES rebuild the cache")

    key2 = v._cache_key
    doc.replace_all(tone(seconds=3.0))
    v.viewport().render(pm)
    check(v._cache_key != key2, "editing the document rebuilds the cache")


def test_editor_window():
    print("\neditor window")
    from soundboard.audio.engine import AudioEngine
    from soundboard.ui.editor.editor_window import EditorWindow

    engine = AudioEngine(realtime=False)      # no buses started: no audio needed
    buf = AudioBuffer(tone(seconds=4.0))
    w = EditorWindow(buf, engine, "test-take")
    w.resize(900, 480)
    w.show()
    APP.processEvents()

    check(w.doc.frames == buf.frames, "editor opened on the buffer")
    check(not w.act_cut.isEnabled(), "Delete is disabled with no selection")
    check(not w.act_crop.isEnabled(), "Crop is disabled with no selection")
    check(not w.act_undo.isEnabled(), "Undo starts disabled")

    w.doc.set_selection(RATE, RATE * 2)
    APP.processEvents()
    check(w.act_cut.isEnabled() and w.act_crop.isEnabled(),
          "a selection enables Delete and Crop")
    check(w.btn_play_sel.isEnabled(), "a selection enables Play Selection")

    before = w.doc.frames
    w._delete_selection()
    check(w.doc.frames < before, "Delete Selection shortens the buffer")
    check(w.act_undo.isEnabled(), "Undo becomes available")
    check(w.doc.dirty, "the document is dirty after an edit")
    check("Delete" in w.act_undo.text(), f"Undo names the edit ({w.act_undo.text()!r})")

    w.doc.undo.undo()
    check(w.doc.frames == before, "Undo restores the length")

    w.doc.set_selection(0, RATE)
    w._apply_gain(0.5)
    check(abs(w.doc.peak_of(0, RATE) - 0.25) < 1e-3, "gain applied to the selection")
    w._fade(True)
    check(abs(float(w.doc.data[0, 0])) < 0.01, "fade in applied")
    w._normalize()
    check(abs(w.doc.peak() - 0.98851) < 0.01, "normalize brings the peak up")

    w.doc.clear_selection()
    w._fade(False)
    n = w.fade_len.currentData()
    check(abs(float(w.doc.data[-1, 0])) < 0.01,
          f"with no selection, fade out uses the {n} ms length from the combo")

    w._crop()
    check(not w.doc.has_selection, "crop with no selection is a no-op")

    # Saving must write the file and announce it.
    import tempfile
    out = Path(tempfile.mkdtemp()) / "take.wav"
    got = []
    w.saved.connect(lambda p, b, n: got.append((p, b, n)))
    w.fmt.setCurrentIndex(0)
    w._write(out)
    check(out.exists() and out.stat().st_size > 1000, f"saved a real file ({out.name})")
    check(len(got) == 1 and got[0][0] == out, "saved signal carries the path")
    check(not w.doc.dirty, "saving clears the dirty flag")

    import soundfile as sf
    data, sr = sf.read(str(out), dtype="float32", always_2d=True)
    check(sr == RATE, "saved at 48 kHz")
    check(data.shape[0] == w.doc.frames, "saved every frame")
    check(float(np.abs(data).max()) <= 1.0, "export clipped into range")

    w.close()
    check(True, "editor closes without raising")


def main():
    test_peak_cache()
    test_geometry_and_zoom()
    test_selection_interaction()
    test_snap()
    test_playhead_repaint_is_narrow()
    test_painting_actually_draws()
    test_cache_invalidation()
    test_editor_window()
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
