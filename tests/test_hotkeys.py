"""Headless tests for the hotkey layer.

Trigger parsing, slot identity and manager dispatch are tested directly. The
portal handshake itself needs a live session bus and a human to approve a dialog,
so that is covered by `spikes/spike3_portal_hotkey.py` instead — what is asserted
here is everything around it, including the traps that made the spike fail.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard.hotkeys import triggers as tg  # noqa: E402
from soundboard.hotkeys.base import (  # noqa: E402
    PADS, Backend, Slot, default_specs, fkey_preset,
)
from soundboard.hotkeys.manager import HotkeyManager  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def test_slots():
    print("\nslots")
    check(len(PADS) == 12, "twelve pads")
    check(PADS[0].value == "pad-01", "pad ids are zero-padded and stable")
    check(PADS[11].value == "pad-12", "twelfth pad id")
    check(PADS[5].pad_number == 6, "pad_number parsed")
    check(PADS[0].is_pad and not Slot.STOP_ALL.is_pad, "is_pad distinguishes roles")
    check(Slot.STOP_ALL.pad_number is None, "a non-pad has no pad number")
    # These strings are a persistence key in KDE's config; changing one orphans
    # the user's binding and re-triggers the approval dialog.
    check(Slot.RECORD_MIC.value == "record-mic", "record-mic id is frozen")
    check(Slot.TOGGLE_ARMED.value == "toggle-armed", "toggle-armed id is frozen")


def test_default_specs():
    print("\ndefault specs")
    specs = default_specs()
    check(len(specs) == 25, f"12 pads + 5 actions + 8 speeds ({len(specs)})")
    by = {s.slot: s for s in specs}
    check(by[PADS[0]].preferred_trigger == "F1", "pad 1 defaults to bare F1")
    check(by[PADS[11]].preferred_trigger == "F12", "pad 12 defaults to bare F12")
    # Shift+R / Shift+P are text-producing chords: consumed globally under the
    # portal, they would stop the user typing a capital R or P anywhere.
    # R records the OUTPUT and P the MIC — the letters are deliberately not
    # mnemonic; the user picked the more comfortable key for the commoner action.
    check(by[Slot.RECORD_OUTPUT].preferred_trigger == "CTRL+ALT+r",
          "record-output is Ctrl+Alt+R")
    check(by[Slot.RECORD_MIC].preferred_trigger == "CTRL+ALT+p",
          "record-mic is Ctrl+Alt+P")
    check(by[Slot.STOP_ALL].preferred_trigger == "Caps_Lock",
          "stop-all is bare Caps Lock")
    check(by[Slot.TOGGLE_OVERLAY].preferred_trigger == "CTRL+ALT+o",
          "overlay toggle is Ctrl+Alt+O")
    # Every default must be resolvable by the evdev backend too, or that
    # backend silently binds nothing for it.
    for spec in specs:
        if spec.preferred_trigger:
            check(tg.parse_trigger(spec.preferred_trigger) is not None,
                  f"{spec.slot.value} trigger {spec.preferred_trigger} parses")
    triggers = [s.preferred_trigger for s in specs]
    check(len(triggers) == len(set(triggers)),
          "no two shortcuts share a trigger (one clash disables KDE's whole dialog)")
    check(all(not tg.is_blocked(t) for t in triggers if t),
          "no default is a Ctrl+Alt+F-key VT switch")

    alt = fkey_preset()
    check(alt[0].preferred_trigger == "CTRL+SHIFT+F1",
          "the alternate preset frees the bare F-keys")
    check(len(alt) == 25, "the preset still covers every slot")


def test_speed_slots():
    print("\nspeed slots")
    from soundboard.audio.speed import SPEEDS, NORMAL_INDEX, speed_label
    from soundboard.hotkeys.base import SPEED_SLOTS

    check(SPEEDS == (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0),
          f"eight speeds in order ({SPEEDS})")
    check(SPEEDS[NORMAL_INDEX] == 1.0, "NORMAL_INDEX points at 1x")
    check(len(SPEED_SLOTS) == len(SPEEDS), "one slot per speed")
    check(SPEED_SLOTS[0].value == "speed-1", "slot ids are 1-based and frozen")
    check(SPEED_SLOTS[0].speed_index == 0, "speed_index is 0-based")
    check(SPEED_SLOTS[7].speed_index == 7, "last slot indexes the last speed")
    check(SPEED_SLOTS[0].is_speed and not SPEED_SLOTS[0].is_pad,
          "is_speed distinguishes speed slots from pads")
    check(PADS[0].speed_index is None, "a pad has no speed index")

    check(speed_label(0.25) == "0.25×", "label drops trailing zeros")
    check(speed_label(1.0) == "1×", "1.0 renders as 1x, not 1.0x")

    specs = {s.slot: s for s in default_specs()}
    for i, slot in enumerate(SPEED_SLOTS):
        want = f"CTRL+ALT+{i + 1}"
        check(specs[slot].preferred_trigger == want,
              f"{slot.value} defaults to {want}")
    # Ctrl+Alt+<digit> is safe; Ctrl+Alt+<F-key> would be a VT switch.
    check(all(not tg.is_blocked(specs[s].preferred_trigger) for s in SPEED_SLOTS),
          "no speed shortcut collides with a VT switch")
    check(all(tg.parse_trigger(specs[s].preferred_trigger) is not None
              for s in SPEED_SLOTS),
          "every speed trigger parses to a real evdev keycode")


def test_speed_dispatch():
    print("\nspeed dispatch")
    from soundboard.hotkeys.base import SPEED_SLOTS
    m = HotkeyManager()
    got = []
    m.set_speed_handler(lambda i: got.append(i))

    m._on_activated(SPEED_SLOTS[0])
    check(got == [0], "speed-1 dispatches index 0")
    m._on_activated(SPEED_SLOTS[7])
    check(got[-1] == 7, "speed-8 dispatches index 7 (no closure bug)")
    m._on_activated(SPEED_SLOTS[3])
    check(got[-1] == 3, "middle slot dispatches its own index")

    # Speed slots obey the armed state like everything except the toggle.
    m.set_armed(False)
    n = len(got)
    m._on_activated(SPEED_SLOTS[0])
    check(len(got) == n, "a muted manager does not change speed")


def test_trigger_parsing():
    print("\ntrigger parsing")
    check(tg.parse_trigger("F1") == (set(), 59), "bare F1 -> keycode 59")
    check(tg.parse_trigger("F12")[1] == 88, "F12 -> keycode 88")
    check(tg.parse_trigger("CTRL+ALT+r") == ({"CTRL", "ALT"}, 19),
          "modifiers and letter parsed")
    check(tg.parse_trigger("SHIFT+R") == ({"SHIFT"}, 19),
          "key names are case-insensitive")
    # The spec spells Meta as LOGO; META+/SUPER+ are accepted and normalised.
    check(tg.parse_trigger("META+a")[0] == {"LOGO"}, "META is normalised to LOGO")
    check(tg.parse_trigger("SUPER+a")[0] == {"LOGO"}, "SUPER is normalised to LOGO")
    check(tg.parse_trigger("LOGO+a")[0] == {"LOGO"}, "LOGO parses directly")
    check(tg.parse_trigger("") is None, "empty trigger -> None")
    check(tg.parse_trigger("BOGUS+a") is None, "unknown modifier -> None")
    check(tg.parse_trigger("CTRL+ç") is None,
          "an unmapped key -> None rather than a wrong code")
    # Named keys follow keysym spelling, not the everyday names.
    check(tg.parse_trigger("prior")[1] == 104, "Prior (not Page_Up) maps")
    check(tg.parse_trigger("next")[1] == 109, "Next (not Page_Down) maps")
    check(tg.parse_trigger("space")[1] == 57, "space maps")
    check(tg.parse_trigger("slash")[1] == 53, "slash maps")

    check(tg.format_trigger({"ALT", "CTRL"}, "R") == "CTRL+ALT+r",
          "format emits canonical order and lowercase key")
    check(tg.format_trigger({"SHIFT", "LOGO", "CTRL", "ALT"}, "x")
          == "LOGO+CTRL+ALT+SHIFT+x", "full modifier order")

    check(tg.pretty("CTRL+ALT+r") == "Ctrl+Alt+R", "pretty form for the UI")
    check(tg.pretty("LOGO+a") == "Meta+A", "LOGO displays as Meta")
    check(tg.pretty("") == "—", "an unbound trigger shows a dash")
    check(tg.pretty("Caps_Lock") == "Caps Lock",
          "a lock key reads as words, not Caps_lock")
    check(tg.keycode_for("Caps_Lock") == 58,
          "Caps Lock resolves for the evdev backend too")


def test_blocked_triggers():
    print("\nblocked triggers")
    # isGlobalShortcutAvailable reports these FREE and cannot see them; pressing
    # one drops the user to a text console.
    check(tg.is_blocked("CTRL+ALT+F1"), "Ctrl+Alt+F1 is blocked (VT switch)")
    check(tg.is_blocked("ctrl+alt+f7"), "the check is case-insensitive")
    check(not tg.is_blocked("CTRL+SHIFT+F1"), "Ctrl+Shift+F1 is fine")
    check(not tg.is_blocked("F1"), "bare F1 is fine")
    check(len(tg.BLOCKED_TRIGGERS) == 12, "all twelve VT switches are listed")


def test_modifier_codes():
    print("\nmodifier codes")
    # Both sides must map to ONE name: the user pressed "shift", not "left shift".
    check(tg.MODIFIER_CODES[42] == tg.MODIFIER_CODES[54] == "SHIFT",
          "both shift keys map to SHIFT")
    check(tg.MODIFIER_CODES[29] == tg.MODIFIER_CODES[97] == "CTRL",
          "both ctrl keys map to CTRL")
    check(tg.MODIFIER_CODES[125] == "LOGO", "meta maps to LOGO, not META")
    check(59 not in tg.MODIFIER_CODES, "F1 is not treated as a modifier")


def test_manager_dispatch():
    print("\nmanager dispatch")
    m = HotkeyManager()
    fired = []
    m.set_pad_handler(lambda n: fired.append(n))
    m.set_handler(Slot.STOP_ALL, lambda: fired.append("stop"))

    m._on_activated(PADS[0])
    check(fired == [1], "pad 1 dispatches with its number")
    m._on_activated(PADS[7])
    check(fired[-1] == 8, "pad 8 dispatches its own number (no closure bug)")
    m._on_activated(Slot.STOP_ALL)
    check(fired[-1] == "stop", "a non-pad slot dispatches")

    # An unbound slot must be a silent no-op, not a crash on the D-Bus thread.
    m._on_activated(Slot.RECORD_MIC)
    check(True, "a slot with no handler is ignored safely")

    # A raising handler must not kill the backend thread, or every later hotkey
    # silently stops working.
    def boom():
        raise RuntimeError("handler blew up")
    m.set_handler(Slot.RECORD_OUTPUT, boom)
    m._on_activated(Slot.RECORD_OUTPUT)
    m._on_activated(PADS[2])
    check(fired[-1] == 3, "a raising handler does not stop later dispatch")


def test_manager_arming():
    print("\nmanager arm/disarm")
    m = HotkeyManager()
    fired = []
    m.set_pad_handler(lambda n: fired.append(n))
    check(m.armed, "starts armed")

    m.set_armed(False)
    m._on_activated(PADS[0])
    check(fired == [], "a muted manager fires nothing")

    # The toggle must work even while muted, or there is no way back.
    m._on_activated(Slot.TOGGLE_ARMED)
    check(m.armed, "the toggle re-arms while muted")
    m._on_activated(PADS[0])
    check(fired == [1], "pads fire again once re-armed")
    m._on_activated(Slot.TOGGLE_ARMED)
    check(not m.armed, "the toggle mutes again")


def test_manager_lifecycle():
    print("\nmanager lifecycle")
    m = HotkeyManager()
    check(not m.running, "not running before start")
    check(m.triggers == {}, "no triggers before start")
    check(m.backend is None and m.kind is None, "no backend before start")
    check(not m.consumes_keys, "consumes_keys is False with no backend")
    m.stop()
    check(True, "stop() on an unstarted manager is safe")

    signals = []
    m.state_changed.connect(lambda: signals.append(1))
    m.set_armed(False)
    check(len(signals) == 1, "arming changes emit state_changed for the UI")


def test_desktop_file_body():
    print("\nportal .desktop file")
    from soundboard.hotkeys.portal import DESKTOP_BODY
    body = DESKTOP_BODY.format(exec_line="/usr/bin/python3 -m soundboard")
    # StartupWMClass is what associates the running window with the launcher
    # entry; without it KDE shows a second task-manager entry.
    for needed in ("Type=Application", "Name=Soundboard", "Icon=soundboard",
                   "StartupWMClass=soundboard", "Categories=AudioVideo;Audio;"):
        check(needed in body, f".desktop contains {needed}")
    check("Exec=/usr/bin/python3 -m soundboard" in body, "Exec line is filled in")


def main():
    test_slots()
    test_default_specs()
    test_speed_slots()
    test_speed_dispatch()
    test_trigger_parsing()
    test_blocked_triggers()
    test_modifier_codes()
    test_manager_dispatch()
    test_manager_arming()
    test_manager_lifecycle()
    test_desktop_file_body()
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
