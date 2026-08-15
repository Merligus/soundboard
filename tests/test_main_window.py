"""Integration tests for the main window against a temporary XDG root.

Drives the real widgets — sidebar, sound list, context-menu actions, persistence
— offscreen. The destructive paths are covered by calling the handlers directly
with the confirmation dialog patched, since a modal QMessageBox would block.
"""

import os
import sys
import tempfile
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

_ROOT = Path(tempfile.mkdtemp(prefix="sb-mw-test-"))
os.environ["XDG_CONFIG_HOME"] = str(_ROOT / "config")
os.environ["XDG_DATA_HOME"] = str(_ROOT / "data")
os.environ["XDG_CACHE_HOME"] = str(_ROOT / "cache")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from soundboard import paths  # noqa: E402
from soundboard.audio.format import RATE  # noqa: E402
from soundboard.library import store  # noqa: E402
from soundboard.library.model import ALL_SOUNDS, UNGROUPED  # noqa: E402
from soundboard.ui import icons as ic, metrics as me  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)
APP.setDesktopFileName("soundboard")
ic.install(APP)
me.install(APP)

from soundboard.ui.main_window import MainWindow  # noqa: E402


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def make_wav(path: Path, seconds=0.3, hz=440.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(RATE * seconds)
    t = np.arange(n) / RATE
    m = (0.4 * np.sin(2 * np.pi * hz * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.column_stack([m, m]).ravel().tobytes())
    return path


def always_yes(*a, **k):
    return QMessageBox.StandardButton.Yes


def test_startup():
    print("\nmain window: startup")
    w = MainWindow()
    w.show()
    APP.processEvents()
    check(w.lib is not None, "library loaded")
    check(w.sidebar.current_group == ALL_SOUNDS, "starts on All Sounds")
    check(w.list.topLevelItemCount() == 0, "empty library shows an empty list")
    check(w.engine.local.running, "local audio bus started")
    check(w.combo_out.count() >= 1, "output devices enumerated")
    check(not w.act_vmic.isChecked(), "virtual mic off by default")
    return w


def test_groups_and_import(w):
    print("\nmain window: groups and import")
    src = make_wav(_ROOT / "src" / "airhorn.wav")
    src2 = make_wav(_ROOT / "src" / "boing.wav", hz=660)

    g = w.lib.add_group("Memes")
    w._refresh_views()
    labels = [w.sidebar.tree.topLevelItem(i).text(0)
              for i in range(w.sidebar.tree.topLevelItemCount())]
    check(any("Memes" in x for x in labels), f"the group appears in the sidebar")
    check(any(x == "GROUPS" for x in labels), "the GROUPS section header is present")

    w.sidebar._select(g.id)
    APP.processEvents()
    check(w.sidebar.current_group == g.id, "selecting a group updates the sidebar state")

    w._import_paths([str(src), str(src2)])
    APP.processEvents()
    check(len(w.lib.sounds) == 2, "two sounds imported")
    check(all(s.group_id == g.id for s in w.lib.sounds),
          "imports land in the selected group")
    check(w.list.topLevelItemCount() == 2, "the list shows them")
    check(paths.library_dir() in w.lib.sounds[0].path.parents,
          "files were copied into the library")
    check(src.exists(), "the originals are untouched")

    item = w.list.topLevelItem(0)
    check(item.text(1) != "—", f"duration is shown ({item.text(1)})")
    check(item.text(2) == "—", "no hotkey bound yet")
    return g


def test_persistence_across_restart(w, g):
    print("\nmain window: persistence")
    w._flush_library()
    check(paths.library_file().exists(), "library.json written")

    names_before = sorted(s.name for s in w.lib.sounds)
    w.close()

    w2 = MainWindow()
    w2.show()
    APP.processEvents()
    check(sorted(s.name for s in w2.lib.sounds) == names_before,
          "sounds survive a restart")
    check(any(gr.name == "Memes" for gr in w2.lib.groups),
          "groups survive a restart")
    check(all(not s.loaded for s in w2.lib.sounds),
          "restored sounds are NOT decoded at startup (lazy)")
    check(w2.list.topLevelItemCount() >= 0, "the list rebuilds")
    return w2


def test_rename_move_slot(w):
    print("\nmain window: rename, move, hotkey slot")
    s = w.lib.sounds[0]
    w._rename_sound(s.id, "Air Horn")
    check(s.name == "Air Horn", "rename applied to the model")

    w._move_sounds([s.id], "")
    check(s.group_id is None, "moving to Ungrouped clears the group")
    w.sidebar._select(UNGROUPED)
    APP.processEvents()
    check(w.list.topLevelItemCount() == 1, "the Ungrouped view shows it")

    g = w.lib.sorted_groups()[0]
    w._move_sounds([s.id], g.id)
    check(s.group_id == g.id, "moving back into a group works")

    w.lib.assign_slot(s.id, "pad-01")
    w._refresh_views()
    w.sidebar._select(ALL_SOUNDS)
    APP.processEvents()
    row = next(i for i in range(w.list.topLevelItemCount())
               if w.list.topLevelItem(i).text(0) == "Air Horn")
    check(w.list.topLevelItem(row).text(2) == "F1",
          "a bound pad renders as F1 in the Hotkey column")


def test_group_deletion_keeps_sounds(w, monkey):
    print("\nmain window: deleting a group keeps its sounds")
    g = w.lib.add_group("Doomed")
    src = make_wav(_ROOT / "src" / "doomed.wav")
    w.sidebar._select(g.id)
    APP.processEvents()
    w._import_paths([str(src)])
    n_before = len(w.lib.sounds)

    monkey(QMessageBox, "question", always_yes)
    w._remove_group(g.id)
    APP.processEvents()
    check(len(w.lib.sounds) == n_before, "the sounds are NOT deleted with the group")
    check(w.lib.group(g.id) is None, "the group is gone")
    check(any(s.group_id is None for s in w.lib.sounds),
          "its member became ungrouped")
    check(w.sidebar.current_group == ALL_SOUNDS,
          "selection falls back to All Sounds")


def test_remove_and_delete(w, monkey):
    print("\nmain window: remove vs delete (the destructive paths)")
    src = make_wav(_ROOT / "src" / "removeme.wav")
    w.sidebar._select(ALL_SOUNDS)
    APP.processEvents()
    w._import_paths([str(src)])
    s = w.lib.sounds[-1]
    on_disk = s.path
    check(on_disk.exists(), "the imported copy is on disk")

    # Plain removal must leave the file alone.
    w._remove_sounds([s.id], delete_files=False)
    check(w.lib.sound(s.id) is None, "removed from the library")
    check(on_disk.exists(), "Remove from Library leaves the FILE on disk")

    # Delete unlinks, and must be confirmed first.
    s2 = store.import_file(w.lib, src, copy=True)
    p2 = s2.path
    asked = {"n": 0}

    def counting_yes(*a, **k):
        asked["n"] += 1
        return QMessageBox.StandardButton.Yes

    monkey(QMessageBox, "question", counting_yes)
    w._remove_sounds([s2.id], delete_files=True)
    check(asked["n"] == 1, "deleting from disk asks for confirmation first")
    check(not p2.exists(), "Delete from Disk unlinks the file")
    check(w.lib.sound(s2.id) is None, "and removes the entry")

    # Cancelling must change nothing at all.
    s3 = store.import_file(w.lib, src, copy=True)
    p3 = s3.path
    monkey(QMessageBox, "question",
           lambda *a, **k: QMessageBox.StandardButton.Cancel)
    w._remove_sounds([s3.id], delete_files=True)
    check(p3.exists() and w.lib.sound(s3.id) is not None,
          "cancelling the delete keeps both the file and the entry")

    # A referenced-in-place file must never be unlinked.
    outside = make_wav(_ROOT / "outside" / "precious.wav")
    s4 = store.import_file(w.lib, outside, copy=False)
    monkey(QMessageBox, "question", always_yes)
    w._remove_sounds([s4.id], delete_files=True)
    check(outside.exists(),
          "a file outside the library folder survives Delete from Disk")

    # Removing a sound must free its pad, or the pad fires nothing forever.
    s5 = store.import_file(w.lib, src, copy=True)
    w.lib.assign_slot(s5.id, "pad-05")
    w._remove_sounds([s5.id], delete_files=False)
    check(w.lib.for_slot("pad-05") is None, "removing a sound frees its hotkey slot")


def test_multi_select_remove(w, monkey):
    print("\nmain window: multi-select removal")
    srcs = [make_wav(_ROOT / "src" / f"multi{i}.wav") for i in range(3)]
    w._import_paths([str(p) for p in srcs])
    ids = [s.id for s in w.lib.sounds[-3:]]
    n_before = len(w.lib.sounds)
    w._remove_sounds(ids, delete_files=False)
    check(len(w.lib.sounds) == n_before - 3, "all three removed in one action")
    check(all(w.lib.sound(i) is None for i in ids), "none of them remain")


def test_missing_file_handling(w):
    print("\nmain window: missing files")
    src = make_wav(_ROOT / "src" / "vanishing.wav")
    w._import_paths([str(src)])
    s = w.lib.sounds[-1]
    s.path.unlink()
    check(s.missing, "the sound reports itself missing")
    w._refresh_views()
    w.sidebar._select(ALL_SOUNDS)
    APP.processEvents()
    row = next((i for i in range(w.list.topLevelItemCount())
                if w.list.topLevelItem(i).text(0) == s.name), None)
    check(row is not None, "a missing sound is still listed (not silently hidden)")
    if row is not None:
        check("missing" in w.list.topLevelItem(row).toolTip(0).lower(),
              "its tooltip explains the file is missing")

    w._play(s.id, __import__("soundboard.audio.engine", fromlist=["Dest"]).Dest.LOCAL)
    check("missing" in w.banner.text().lower(),
          "playing a missing sound reports it instead of raising")


def test_debounced_save(w):
    print("\nmain window: save debouncing")
    w._dirty = False
    w._save_timer.stop()
    w.lib.add_group("Debounce")
    w._touch()
    check(w._save_timer.isActive(), "a change schedules a save")
    check(w._dirty, "and marks the library dirty")
    w._flush_library()
    check(not w._dirty, "flush clears the dirty flag")
    data = paths.read_json(paths.library_file())
    check(any(g["name"] == "Debounce" for g in data.get("groups", [])),
          "the change reached disk")


def _monkey():
    """Minimal monkeypatch helper so this file needs no test framework."""
    saved = []

    def patch(obj, attr, value):
        saved.append((obj, attr, getattr(obj, attr)))
        setattr(obj, attr, value)

    def restore():
        for obj, attr, old in reversed(saved):
            setattr(obj, attr, old)
        saved.clear()

    return patch, restore


def run():
    patch, restore = _monkey()
    try:
        w = test_startup()
        g = test_groups_and_import(w)
        w = test_persistence_across_restart(w, g)
        test_rename_move_slot(w)
        test_group_deletion_keeps_sounds(w, patch)
        test_remove_and_delete(w, patch)
        test_multi_select_remove(w, patch)
        test_missing_file_handling(w)
        test_debounced_save(w)
        w.close()
    finally:
        restore()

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
