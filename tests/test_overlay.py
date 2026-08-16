"""The on-screen overlay: what it shows, what it persists, and the pipe.

The HUD itself needs a Wayland compositor, so it is not exercised here — the
parts that can go wrong silently are the formatting rules, the settings round
trip and the parent-side process protocol, and all three are testable with no
display at all. `spikes/overlay_layer.py` covers the compositor side.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_ROOT = Path(tempfile.mkdtemp(prefix="sb-overlay-test-"))
os.environ["XDG_CONFIG_HOME"] = str(_ROOT / "config")
os.environ["XDG_DATA_HOME"] = str(_ROOT / "data")
os.environ["XDG_CACHE_HOME"] = str(_ROOT / "cache")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from soundboard import settings as st  # noqa: E402
from soundboard.library.model import ALL_SOUNDS, Library, Sound  # noqa: E402
from soundboard.overlay import model as om  # noqa: E402
from soundboard.overlay.controller import OverlayController  # noqa: E402

FAILS = []


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def make_lib():
    lib = Library()
    g = lib.add_group("Memes")
    other = lib.add_group("Other")
    spec = [
        # name,          slot,      group
        ("aplausos",     "pad-03",  g.id),
        ("boom",         "pad-01",  g.id),
        ("Cazalbé",      "pad-12",  g.id),
        ("no-hotkey",    None,      g.id),
        ("elsewhere",    "pad-05",  other.id),
    ]
    for name, slot, gid in spec:
        lib.add_sound(Sound(path=Path(f"/tmp/{name}.wav"), name=name,
                            slot=slot, group_id=gid))
    return lib, g, other


# -- formatting -----------------------------------------------------------
def test_lines():
    print("\noverlay: line formatting")
    lib, g, other = make_lib()
    lines = om.lines_for(lib, g.id)

    check(len(lines) == 3, "only the hotkey-bound sounds of the group appear")
    check(all("no-hotkey" not in ln for ln in lines),
          "an unbound sound is omitted")
    check(all("elsew" not in ln for ln in lines),
          "another group's sound is omitted")

    check(lines[0].startswith("F1 "), "sorted by pad number, F1 first")
    check(lines[-1].startswith("F12"), "F12 last — not string-sorted after F1")

    widths = {len(ln) for ln in lines}
    check(len(widths) == 1,
          f"every row is exactly the same width (got {sorted(widths)})")

    check(lines[0] == "F1  - boom ",
          f"short name padded to 5 chars: {lines[0]!r}")
    check(lines[1] == "F3  - aplau",
          f"long name clipped to 5 chars: {lines[1]!r}")
    check(lines[2] == "F12 - Cazal",
          f"F12 aligns with F1: {lines[2]!r}")


def test_clip():
    print("\noverlay: name clipping")
    check(om.clip("a") == "a    ", "a 1-char name is padded to 5")
    check(om.clip("abcdefgh") == "abcde", "a long name is cut to 5")
    check(om.clip("") == "     ", "an empty name still occupies the column")
    check(len(om.clip("Cazalbé")) == om.NAME_CHARS,
          "accented characters count as one column")


def test_virtual_groups():
    print("\noverlay: virtual groups")
    lib, g, other = make_lib()
    everything = om.lines_for(lib, ALL_SOUNDS)
    check(len(everything) == 4, "All Sounds covers every bound sound")
    pads = [e.pad for e in om.entries_for(lib, ALL_SOUNDS)]
    check(pads == sorted(pads), "still ordered by pad number")


def test_empty():
    print("\noverlay: nothing bound")
    lib = Library()
    g = lib.add_group("Empty")
    lib.add_sound(Sound(path=Path("/tmp/x.wav"), name="x", group_id=g.id))
    check(om.lines_for(lib, g.id) == [],
          "a group with no hotkeys produces no lines")


# -- settings -------------------------------------------------------------
def test_settings_roundtrip():
    print("\noverlay: settings")
    s = st.Settings()
    check(s.overlay.corner == "top-right", "default corner")
    check(s.overlay.visible is False, "hidden by default")

    s.overlay.corner = "bottom-left"
    s.overlay.opacity = 0.5
    s.overlay.visible = True
    st.save(s)
    back = st.load()
    check(back.overlay.corner == "bottom-left", "corner persists")
    check(abs(back.overlay.opacity - 0.5) < 1e-9, "opacity persists")
    check(back.overlay.visible is True, "visibility persists")

    check(all(c in st.CORNER_LABELS for c in st.CORNERS),
          "every corner has a label for the menu")


def test_settings_tolerates_junk():
    print("\noverlay: settings tolerate a bad file")
    bad = st.Settings.from_dict({"overlay": {"corner": "middle",
                                             "opacity": "nonsense"}})
    check(bad.overlay.corner == "top-right", "an unknown corner falls back")
    check(abs(bad.overlay.opacity - 0.85) < 1e-9,
          "an unparseable opacity falls back")

    # A 0 opacity would render an invisible HUD with no way to find it again.
    check(st.Settings.from_dict({"overlay": {"opacity": 0}}).overlay.opacity
          == st.MIN_OPACITY, "opacity is clamped, not accepted as 0")
    check(st.Settings.from_dict({"overlay": {"opacity": 5}}).overlay.opacity
          == 1.0, "opacity above 1 is clamped")

    check(st.Settings.from_dict([]).overlay.corner == "top-right",
          "a non-dict settings file does not crash the app")

    kept = st.Settings.from_dict({"future": {"thing": 1}}).to_dict()
    check(kept.get("future") == {"thing": 1},
          "unknown top-level keys survive the round trip")


# -- the pipe -------------------------------------------------------------
class FakeProc:
    """Stands in for Popen so the protocol can be checked with no compositor."""

    def __init__(self, broken=False):
        self.lines = []
        self.broken = broken
        self.stdin = self
        self.stderr = None
        self.closed = False

    def write(self, s):
        if self.broken:
            raise BrokenPipeError("child is gone")
        self.lines.append(s)

    def flush(self):
        pass

    def poll(self):
        return None

    def close(self):
        self.closed = True

    def wait(self, timeout=None):
        return 0


def test_protocol():
    print("\noverlay: the parent-side protocol")
    ctl = OverlayController()
    check(ctl.running is False, "nothing is running before start")

    # Hiding must never need a process.
    check(ctl.push([], "top-right", 0.8, False) is True,
          "pushing a hidden state succeeds without starting anything")
    check(ctl.running is False, "and starts no process")

    fake = FakeProc()
    ctl._proc = fake
    ok = ctl.push(["F1  - boom "], "bottom-left", 0.5, True)
    check(ok, "a visible push is sent")
    check(len(fake.lines) == 1, "exactly one line written")
    msg = json.loads(fake.lines[0])
    check(msg["type"] == "state", "carries a type")
    check(msg["lines"] == ["F1  - boom "], "carries the rendered lines")
    check(msg["corner"] == "bottom-left" and msg["opacity"] == 0.5,
          "carries corner and opacity")
    check(fake.lines[0].endswith("\n"), "newline-delimited")

    broken = FakeProc(broken=True)
    ctl._proc = broken
    check(ctl.push(["x"], "top-right", 1.0, True) is False,
          "a dead child is reported, not raised")
    check(ctl.error, f"and explains itself: {ctl.error!r}")
    check(ctl._proc is None, "the dead process is dropped")


def test_stop_is_safe():
    print("\noverlay: stop is always safe")
    ctl = OverlayController()
    ctl.stop()
    check(True, "stopping when never started does not raise")
    fake = FakeProc()
    ctl._proc = fake
    ctl.stop()
    check(ctl._proc is None, "stop clears the handle")
    check(fake.closed, "stdin is closed so the child exits on EOF")


# -- the widgets ----------------------------------------------------------
def test_hud_is_click_through():
    print("\noverlay: the HUD ignores clicks")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from soundboard.ui import icons as ic, metrics as me
    ic.install(app)
    me.install(app)
    from soundboard.overlay.hud import Hud

    hud = Hud()
    flags = hud.windowFlags()
    # This is the one that reaches the compositor. WA_TransparentForMouseEvents
    # is intra-app only, so on its own clicks would land on the HUD and die.
    check(bool(flags & Qt.WindowType.WindowTransparentForInput),
          "WindowTransparentForInput is set (empty Wayland input region)")
    check(bool(flags & Qt.WindowType.FramelessWindowHint), "frameless")
    check(hud.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents),
          "and transparent to mouse events inside the app too")

    hud.set_state(["F1  - boom ", "F12 - Cazal"], 0.9)
    check(hud.width() > 0 and hud.height() > 0, "sizes itself to the text")
    wide = hud.width()
    hud.set_state(["F1  - boom "], 0.9)
    check(hud.width() == wide,
          "width does not change with row count — rows are equal width")


def test_opacity_slider():
    print("\noverlay: the opacity slider")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from soundboard.ui import icons as ic, metrics as me
    ic.install(app)
    me.install(app)
    from soundboard.ui.main_window import OpacitySlider

    previews, commits = [], []
    s = OpacitySlider(0.85, previews.append, commits.append)
    check(s._slider.value() == 85, "starts at the stored value")
    check(s._slider.minimum() == int(st.MIN_OPACITY * 100),
          "cannot be dragged to fully invisible")
    check(s._slider.maximum() == 100, "reaches fully opaque")

    s._slider.setValue(40)
    check(previews and abs(previews[-1] - 0.40) < 1e-9,
          "dragging previews the new opacity")
    check(commits and abs(commits[-1] - 0.40) < 1e-9,
          "a keyboard/wheel change commits immediately")

    s.set_value(0.6)
    check(s._slider.value() == 60, "can be set programmatically")
    check(len(previews) == 1, "and setting it does not re-fire the callback")


def run():
    test_lines()
    test_clip()
    test_virtual_groups()
    test_empty()
    test_settings_roundtrip()
    test_settings_tolerates_junk()
    test_protocol()
    test_stop_is_safe()
    test_hud_is_click_through()
    test_opacity_slider()

    print("\n" + "=" * 60)
    if FAILS:
        print(f"{len(FAILS)} FAILURES:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(run())
