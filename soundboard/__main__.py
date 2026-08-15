"""Entry point.  python3 -m soundboard  [--cleanup]

Bootstrap order matters and is not arbitrary:

* `setHighDpiScaleFactorRoundingPolicy` must precede `QApplication`.
* `setDesktopFileName` before any window — it is the Wayland app_id and the
  identity the GlobalShortcuts portal keys hotkeys against.
* `QLocale.setDefault(English)` is **not** optional here: the system locale is
  pt_BR, and without it QFileDialog and QMessageBox buttons come out in
  Portuguese while the rest of the UI is English.
* `app.setStyle()` is never called — plasma-integration already selects Breeze,
  the kdeglobals palette, the icon theme and the font.
"""

from __future__ import annotations

import sys


def _cleanup() -> int:
    """Remove leftover virtual-mic processes from a crashed session."""
    from .routing.supervisor import live_nodes, sweep_orphans
    before = live_nodes()
    killed = sweep_orphans()
    after = live_nodes()
    print(f"terminated {killed} leftover pw-loopback process(es)")
    if before:
        print(f"nodes before: {', '.join(sorted(before))}")
    print(f"nodes now   : {', '.join(sorted(after)) if after else '(none)'}")
    return 0 if not after else 1


USAGE = """Soundboard — play sounds as if they were your microphone.

  python3 -m soundboard              start the app
  python3 -m soundboard --install    add it to the application menu / favorites
  python3 -m soundboard --uninstall  remove the menu entry and icon
  python3 -m soundboard --cleanup    kill leftover virtual-mic processes
  python3 -m soundboard --help       this message
"""


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if "--help" in argv or "-h" in argv:
        print(USAGE)
        return 0
    if "--install" in argv:
        from .install import install
        return install()
    if "--uninstall" in argv:
        from .install import uninstall
        return uninstall()
    if "--cleanup" in argv:
        return _cleanup()

    from PySide6.QtCore import QLocale, Qt
    from PySide6.QtGui import QGuiApplication, QIcon
    from PySide6.QtWidgets import QApplication

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(argv)
    app.setApplicationName("Soundboard")
    app.setApplicationDisplayName("Soundboard")
    app.setOrganizationName("soundboard")
    app.setDesktopFileName("soundboard")
    QLocale.setDefault(QLocale(QLocale.Language.English,
                               QLocale.Country.UnitedStates))
    QIcon.setFallbackThemeName("breeze")

    # Halving the switch interval measurably reduces worst-case feeder jitter,
    # and the mixer's own numpy work releases the GIL anyway.
    sys.setswitchinterval(0.0005)

    from .ui import icons, metrics
    icons.install(app)
    metrics.install(app)

    # On Wayland the task-switcher icon comes from the .desktop file matched by
    # app_id, but setting it explicitly also covers dialogs and non-Wayland
    # sessions. `QIcon.fromTheme` depends on an icon theme being active, which is
    # not the case under some platform plugins, so fall back to our own loader —
    # it appends `hicolor` to the search chain explicitly. Silently skipped when
    # `--install` has not been run.
    app_icon = QIcon.fromTheme("soundboard")
    if app_icon.isNull():
        app_icon = icons.icon("soundboard", 48)
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    from .ui.main_window import MainWindow
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
