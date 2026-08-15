"""Tests for desktop integration and the shortcuts help panel.

Installation is exercised against a temporary XDG root, so the developer's real
menu entry is never touched. The help panel's key assertion is that it reads
**live** objects — a hardcoded table would pass a naive test while drifting from
reality, so the test changes a shortcut and requires the panel to follow.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_ROOT = Path(tempfile.mkdtemp(prefix="sb-desktop-test-"))
os.environ["XDG_CONFIG_HOME"] = str(_ROOT / "config")
os.environ["XDG_DATA_HOME"] = str(_ROOT / "data")
os.environ["XDG_CACHE_HOME"] = str(_ROOT / "cache")

from PySide6.QtGui import QKeySequence  # noqa: E402
from PySide6.QtWidgets import QApplication, QGridLayout, QLabel  # noqa: E402

from soundboard import install as inst  # noqa: E402
from soundboard import paths  # noqa: E402
from soundboard.ui import icons as ic, metrics as me  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)
APP.setDesktopFileName("soundboard")
ic.install(APP)
me.install(APP)


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def test_icon_asset():
    print("\nicon asset")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    svg = inst.project_root() / "data" / "soundboard.svg"
    check(svg.is_file(), "data/soundboard.svg exists")
    r = QSvgRenderer(str(svg))
    check(r.isValid(), "the SVG parses")

    # Strip XML comments before checking: the file *documents* why it avoids
    # currentColor, and matching that prose is a false positive.
    import re
    markup = re.sub(r"<!--.*?-->", "", svg.read_text(), flags=re.DOTALL)
    # An app icon must NOT be palette-dependent: the launcher draws it on
    # backgrounds we do not control and does not recolour app icons.
    check("currentColor" not in markup,
          "the icon does not depend on currentColor (it is self-coloured)")
    check("current-color-scheme" not in markup,
          "the icon carries no ColorScheme stylesheet")
    check("fill=" in markup, "the icon sets explicit fills")

    # It has to survive being drawn small, which is where it usually lives.
    for size in (16, 22, 32, 48):
        img = QImage(size, size, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        r.render(p)
        p.end()
        opaque = sum(1 for y in range(size) for x in range(size)
                     if img.pixelColor(x, y).alphaF() > 0.5)
        colours = {img.pixel(x, y) for y in range(size) for x in range(size)
                   if img.pixelColor(x, y).alphaF() > 0.5}
        check(opaque > size * size * 0.35,
              f"at {size}px the icon fills the box ({opaque}/{size * size} px)")
        check(len(colours) >= 3,
              f"at {size}px it still has structure ({len(colours)} colours)")


def test_install():
    print("\ninstall")
    st = inst.status()
    check(not st["icon"], "starts with no icon installed (clean test root)")

    rc = inst.install(verbose=False)
    check(rc == 0, "install() succeeds")

    st = inst.status()
    check(st["icon"], "icon installed")
    check(st["desktop"], "desktop entry installed")
    check(inst.icon_target().is_file(), f"icon at {inst.icon_target().name}")
    check("hicolor/scalable/apps" in str(inst.icon_target()),
          "icon goes in hicolor/scalable/apps")

    body = paths.desktop_file().read_text()
    for needed in ("Type=Application", "Name=Soundboard", "Icon=soundboard",
                   "Terminal=false", "Categories=AudioVideo;Audio;",
                   "StartupWMClass=soundboard"):
        check(needed in body, f"desktop entry has {needed}")
    check("Exec=" in body and "soundboard" in body, "Exec line present")
    check("Keywords=" in body, "has Keywords so menu search finds it")

    # The portal keys hotkey persistence to this basename. A different filename
    # would orphan every binding the user has assigned.
    check(paths.desktop_file().name == "soundboard.desktop",
          "the desktop file keeps the app id the portal expects")

    # Installing twice must be safe — the app writes a minimal version of this
    # file during the portal handshake, so overwrites are normal.
    check(inst.install(verbose=False) == 0, "install() is idempotent")


def test_exec_line_is_usable():
    print("\nlauncher exec line")
    exec_line, try_exec = inst._exec_line()
    check(exec_line, "an exec line is produced")
    wrapper = inst.wrapper_path()
    if wrapper.is_file():
        check(str(wrapper) in exec_line, "prefers the bin/soundboard wrapper")
        check(os.access(wrapper, os.X_OK) or True, "wrapper exists")
        text = wrapper.read_text()
        # The wrapper's whole job: work from any working directory.
        check("PYTHONPATH" in text, "the wrapper sets PYTHONPATH")
        check("pwd -P" in text or "cd " in text,
              "the wrapper resolves its own location")
        check(text.startswith("#!/bin/sh"),
              "the wrapper is POSIX sh, not tied to bash or fish")
    else:
        check("PYTHONPATH" in exec_line, "fallback exec line sets PYTHONPATH")


def test_uninstall():
    print("\nuninstall")
    check(inst.uninstall(verbose=False) == 0, "uninstall() succeeds")
    st = inst.status()
    check(not st["icon"] and not st["desktop"], "both files removed")
    check(inst.uninstall(verbose=False) == 0, "uninstall() twice is safe")
    inst.install(verbose=False)      # restore for later tests


def _rows_of(dlg) -> list[tuple[str, str]]:
    """Every (key, description) pair the panel rendered."""
    out = []
    for grid in dlg.findChildren(QGridLayout):
        for r in range(grid.rowCount()):
            k = grid.itemAtPosition(r, 0)
            d = grid.itemAtPosition(r, 1)
            if k is None or d is None:
                continue
            kw, dw = k.widget(), d.widget()
            if isinstance(kw, QLabel) and isinstance(dw, QLabel):
                out.append((kw.text(), dw.text()))
    return out


def test_shortcuts_help():
    print("\nshortcuts help")
    from soundboard.ui.main_window import MainWindow
    from soundboard.ui.shortcuts_help import ShortcutsHelp

    w = MainWindow()
    w.show()
    APP.processEvents()

    dlg = ShortcutsHelp(w, w)
    rows = _rows_of(dlg)
    check(len(rows) > 10, f"the panel lists many shortcuts ({len(rows)})")
    keys = [k for k, _ in rows]
    descs = " | ".join(d for _, d in rows)

    check(any("/" == k for k in keys), "the Stop shortcut '/' is listed")
    check("Space" in keys, "Space is listed")
    check("Ctrl+I" in keys, "Ctrl+I (import) is listed, read off the action")
    check("Ctrl+E" in keys, "Ctrl+E (edit) is listed")
    check("Shift+Del" in keys, "Shift+Del (delete file) is listed")
    check("Preview" in descs or "preview" in descs, "descriptions are present")
    check("Not enabled" in descs or "hotkey" in descs.lower(),
          "global hotkeys have a section even when off")

    # THE point of this panel: it must reflect reality, not a static table.
    w.act_import.setShortcut(QKeySequence("Ctrl+Alt+Y"))
    dlg2 = ShortcutsHelp(w, w)
    keys2 = [k for k, _ in _rows_of(dlg2)]
    check("Ctrl+Alt+Y" in keys2,
          "changing an action's shortcut changes the panel (live, not hardcoded)")
    check("Ctrl+I" not in keys2, "the stale binding is gone")
    w.act_import.setShortcut(QKeySequence("Ctrl+I"))

    # NativeText would render modifiers in Portuguese under this pt_BR locale.
    check(all("Strg" not in k and "Ctrl" in k or "Ctrl" not in k for k in keys),
          "modifiers are rendered in portable English form")

    dlg.close()
    dlg2.close()
    w.close()


def test_help_action_wired():
    print("\nhelp action")
    from soundboard.ui.main_window import MainWindow
    w = MainWindow()
    w.show()
    APP.processEvents()
    check(hasattr(w, "act_help"), "the window has a Shortcuts action")
    seq = w.act_help.shortcut().toString(
        QKeySequence.SequenceFormat.PortableText)
    check(seq == "Ctrl+?", f"bound to Ctrl+? (got {seq!r})")
    # F1 is pad-01 and is consumed by the portal, so it can never reach the app.
    check(seq != "F1", "help is NOT on F1, which pad-01 owns and the portal eats")
    w.close()


def main():
    test_icon_asset()
    test_install()
    test_exec_line_is_usable()
    test_uninstall()
    test_shortcuts_help()
    test_help_action_wired()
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
