"""Group renaming, and the sortable sound list.

The rename bug this guards against was invisible on an empty group and fatal on
a populated one: the sidebar row's display text carries a "  (n)" sound count,
stripping it fired `itemChanged`, the window treated that as a rename and
rebuilt the tree, and the item then handed to `editItem()` had already been
deleted. PySide swallows the resulting RuntimeError inside a slot, so the
button simply did nothing.

Sorting is checked at the library level (where the keys live) and through the
widget (where the header lives). A hand-arranged "custom" mode was built and
then removed at the user's request — it fought the list's drag-out-to-regroup
gesture and its extended selection — so there are also checks that none of that
machinery came back.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_ROOT = Path(tempfile.mkdtemp(prefix="sb-sort-test-"))
os.environ["XDG_CONFIG_HOME"] = str(_ROOT / "config")
os.environ["XDG_DATA_HOME"] = str(_ROOT / "data")
os.environ["XDG_CACHE_HOME"] = str(_ROOT / "cache")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QAbstractItemView, QApplication  # noqa: E402

from soundboard.library.model import (  # noqa: E402
    ALL_SOUNDS, Library, Sound, SortMode,
)
from soundboard.ui import icons as ic, metrics as me  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)
ic.install(APP)
me.install(APP)

from soundboard.ui.group_sidebar import GroupSidebar  # noqa: E402
from soundboard.ui.sound_list import SoundList  # noqa: E402


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def wire(lib, sidebar):
    """Reproduce MainWindow's wiring: rename, then rebuild both views."""
    seen = []

    def on_renamed(gid, name):
        seen.append((gid, name))
        if lib.rename_group(gid, name):
            sidebar.refresh()          # what _refresh_views() does
    sidebar.group_renamed.connect(on_renamed)
    return seen


# -- rename ---------------------------------------------------------------
def test_rename_populated_group():
    print("\nrename: group containing sounds")
    lib = Library()
    g = lib.add_group("Original")
    for i in range(3):
        lib.add_sound(Sound(path=Path(f"/tmp/s{i}.wav"), name=f"s{i}",
                            group_id=g.id))
    sb = GroupSidebar(lib)
    seen = wire(lib, sb)
    sb.refresh()
    sb._select(g.id)

    item = sb.tree.currentItem()
    check(item.text(0) == "Original  (3)", "row shows the sound count")

    sb._rename_current()               # used to raise RuntimeError in a slot
    check(seen == [], "opening the editor does not emit a rename")
    check(sb.tree.state() == QAbstractItemView.State.EditingState,
          "an editor actually opened")
    check(sb.tree.currentItem() is item, "the edited row survived")
    check(item.text(0) == "Original", "the editor shows the bare name")

    # Commit like the delegate does: set the text, which emits itemChanged.
    item.setText(0, "Renamed")
    check(lib.group(g.id).name == "Renamed", "the library was renamed")
    check([n for _, n in seen] == ["Renamed"], "exactly one rename emitted")
    labels = [sb.tree.topLevelItem(i).text(0)
              for i in range(sb.tree.topLevelItemCount())]
    check("Renamed  (3)" in labels, "the sidebar shows the new name and count")


def test_rename_empty_group_and_noop():
    print("\nrename: empty group, and a no-op edit")
    lib = Library()
    g = lib.add_group("Empty")
    sb = GroupSidebar(lib)
    seen = wire(lib, sb)
    sb.refresh()
    sb._select(g.id)

    sb._rename_current()
    item = sb.tree.currentItem()
    item.setText(0, "Still")
    check(lib.group(g.id).name == "Still", "empty group renames")

    before = len(seen)
    sb.tree.currentItem().setText(0, "Still")
    check(len(seen) == before, "re-setting the same name emits nothing")

    sb.tree.currentItem().setText(0, "   ")
    check(lib.group(g.id).name == "Still", "a blank name is refused")


def test_rename_via_f2_path():
    print("\nrename: the F2 / edit-trigger path")
    lib = Library()
    g = lib.add_group("Beats")
    lib.add_sound(Sound(path=Path("/tmp/a.wav"), name="a", group_id=g.id))
    sb = GroupSidebar(lib)
    wire(lib, sb)
    sb.refresh()
    sb._select(g.id)
    item = sb.tree.currentItem()
    check(item.text(0) == "Beats  (1)", "count is displayed")

    # Whatever opens the editor goes through _SidebarTree.edit().
    sb.tree.edit(sb.tree.indexFromItem(item, 0),
                 QAbstractItemView.EditTrigger.EditKeyPressed, None)
    check(item.text(0) == "Beats", "F2 also edits the bare name")
    item.setText(0, "Beats 2")
    check(lib.group(g.id).name == "Beats 2", "F2 rename reaches the library")


# -- sorting (library) ----------------------------------------------------
def make_lib():
    lib = Library()
    specs = [
        # name,      duration, slot,      added_at
        ("zulu",     1.0,      "pad-02",  100.0),
        ("alpha",    30.0,     "pad-10",  300.0),
        ("mike",     -1.0,     None,      200.0),
        ("bravo",    5.5,      "pad-01",  400.0),
    ]
    for name, dur, slot, added in specs:
        lib.add_sound(Sound(path=Path(f"/tmp/{name}.wav"), name=name,
                            duration=dur, slot=slot, added_at=added))
    return lib


def names(lib, **kw):
    """Order for an explicit mode — what a caller asks for directly."""
    return [s.name for s in lib.in_group(ALL_SOUNDS, **kw)]


def shown(lib, group=ALL_SOUNDS):
    """Order the sound list would display — the view's chosen sort."""
    return [s.name for s in lib.in_group(group, lib.sort_mode,
                                         lib.sort_reverse)]


def test_sort_keys():
    print("\nsort: library keys")
    lib = make_lib()
    check(names(lib, mode=SortMode.NAME) == ["alpha", "bravo", "mike", "zulu"],
          "name sort is alphabetical")
    check(names(lib, mode=SortMode.NAME, reverse=True)
          == ["zulu", "mike", "bravo", "alpha"], "name sort reverses")

    # pad-10 must land after pad-02, which a string sort gets wrong.
    check(names(lib, mode=SortMode.HOTKEY) == ["bravo", "zulu", "alpha", "mike"],
          "hotkey sort is F1, F2, F10, then unassigned last")

    # -1 means "unknown", and must not masquerade as the shortest sound.
    check(names(lib, mode=SortMode.DURATION) == ["zulu", "bravo", "alpha", "mike"],
          "duration sorts numerically with unknown last")

    check(names(lib, mode=SortMode.ADDED) == ["bravo", "alpha", "mike", "zulu"],
          "date added is newest first")


def test_sort_persistence():
    print("\nsort: persistence")
    lib = make_lib()
    lib.sort_mode = SortMode.HOTKEY
    check(names(lib) == ["alpha", "bravo", "mike", "zulu"],
          "a caller passing no mode still gets the natural order")

    restored = Library.from_dict(lib.to_dict())
    check(restored.sort_mode == SortMode.HOTKEY, "sort mode persists")
    check(shown(restored) == ["bravo", "zulu", "alpha", "mike"],
          "the restored library displays in the saved order")

    lib.sort_reverse = True
    check(Library.from_dict(lib.to_dict()).sort_reverse is True,
          "sort direction persists")

    bad = lib.to_dict()
    bad["sort"]["mode"] = "written-by-a-newer-app"
    check(Library.from_dict(bad).sort_mode == SortMode.NAME,
          "an unknown sort mode falls back instead of raising")

    # A library written while the removed custom mode existed must still load.
    legacy = make_lib().to_dict()
    legacy["sort"] = {"mode": "custom", "reverse": False}
    for sd in legacy["sounds"]:
        sd["order"] = 3
    lib2 = Library.from_dict(legacy)
    check(lib2.sort_mode == SortMode.NAME,
          "a library saved under the old custom mode falls back to name")
    check(shown(lib2) == ["alpha", "bravo", "mike", "zulu"],
          "and still lists every sound")


# -- sorting (widget) -----------------------------------------------------
def test_widget_sorting():
    print("\nsort: the widget")
    lib = make_lib()
    lst = SoundList(lib)
    lst.show_group(ALL_SOUNDS)

    def rows():
        return [lst.topLevelItem(i).text(0)
                for i in range(lst.topLevelItemCount())]

    check(rows() == ["alpha", "bravo", "mike", "zulu"], "default is by name")

    changes = []
    lst.sort_changed.connect(lambda: changes.append(lib.sort_mode))

    lst._on_header_clicked(2)                       # the Hotkey column
    check(lib.sort_mode == SortMode.HOTKEY, "clicking a header sets the mode")
    check(rows() == ["bravo", "zulu", "alpha", "mike"], "rows re-sorted")
    check(lst.header().sortIndicatorSection() == 2, "indicator follows")

    lst._on_header_clicked(2)                       # same column again
    check(lib.sort_reverse is True, "re-clicking flips direction")
    check(rows() == ["mike", "alpha", "zulu", "bravo"], "reversed rows")
    check(len(changes) == 2, "each change is announced once")

    lst._on_header_clicked(1)                       # Duration
    check((lib.sort_mode, lib.sort_reverse) == (SortMode.DURATION, False),
          "a new column starts ascending again")

    lst.set_sort(SortMode.ADDED)
    check(lst.header().isSortIndicatorShown() is False,
          "no indicator for a mode with no column")


def test_no_hand_ordering():
    print("\nsort: hand-ordering is gone")
    check(not hasattr(SortMode, "CUSTOM"), "there is no custom sort mode")
    for gone in ("move_selection", "drop_reorder", "reordered",
                 "_visible_ids", "_apply_order"):
        check(not hasattr(SoundList, gone), f"SoundList.{gone} is gone")
    for gone in ("reorder_sounds", "seed_custom_order"):
        check(not hasattr(Library, gone), f"Library.{gone} is gone")
    check(not hasattr(Sound(path=Path("/tmp/x.wav"), name="x"), "order"),
          "Sound no longer carries a manual order")

    # Ctrl+Up/Down must fall through to Qt rather than rearranging anything.
    lib = make_lib()
    lst = SoundList(lib)
    lst.show_group(ALL_SOUNDS)
    before = [lst.topLevelItem(i).text(0)
              for i in range(lst.topLevelItemCount())]
    lst.selectAll()
    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up,
                   Qt.KeyboardModifier.ControlModifier)
    lst.keyPressEvent(ev)
    after = [lst.topLevelItem(i).text(0)
             for i in range(lst.topLevelItemCount())]
    check(after == before, "Ctrl+Up no longer moves rows")


def test_menus_build():
    print("\nsort: menus")
    lib = make_lib()
    lst = SoundList(lib)
    lst.show_group(ALL_SOUNDS)
    lst.topLevelItem(0).setSelected(True)

    menu = lst._sort_menu()
    labels = [a.text() for a in menu.actions() if a.text()]
    check(labels == ["Hotkey", "Name", "Duration", "Date added",
                     "Reverse order"], "every sort mode is offered, and only those")
    checked = [a.text() for a in menu.actions() if a.isChecked()]
    check(checked == ["Name"], "the active mode is ticked")

    from PySide6.QtCore import QPoint
    ctx = lst.build_context_menu(QPoint(5, 5))
    check(any(a.text() == "Sort by" for a in ctx.actions()),
          "the row menu carries a Sort by submenu")
    check(not any(a.text() == "Reorder" for a in ctx.actions()),
          "there is no Reorder submenu")

    lst.set_sort(SortMode.DURATION, True)
    rev_menu = lst._sort_menu()             # must outlive the lookup below
    rev = [a for a in rev_menu.actions() if a.text() == "Reverse order"][0]
    check(rev.isEnabled() and rev.isChecked(),
          "Reverse order is available and reflects the direction")


def test_drag_gestures_intact():
    print("\nsort: the existing drag gestures still work")
    lib = make_lib()
    lst = SoundList(lib)
    lst.show_group(ALL_SOUNDS)
    check(lst.dragDropMode() == QAbstractItemView.DragDropMode.DragDrop,
          "file drops stay enabled")
    check(lst.dragEnabled() is True, "drag out to the sidebar still works")
    for mode in (SortMode.HOTKEY, SortMode.DURATION, SortMode.ADDED):
        lst.set_sort(mode)
        check(lst.dragDropMode() == QAbstractItemView.DragDropMode.DragDrop,
              f"and under {mode.label}")


def run():
    test_rename_populated_group()
    test_rename_empty_group_and_noop()
    test_rename_via_f2_path()
    test_sort_keys()
    test_sort_persistence()
    test_widget_sorting()
    test_no_hand_ordering()
    test_menus_build()
    test_drag_gestures_intact()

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
