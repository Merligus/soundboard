#!/usr/bin/env python3
"""M1 verification — do our icons actually become visible?

Measures WCAG contrast of every icon the app needs against the real window
background, comparing plain `QIcon.fromTheme()` against `ui.icons.icon()`.

The claim under test: on this machine (icon theme Papirus-Light, window
background #1e2233, WindowText #66c2f2) the untouched Breeze light icons pin
#232629 and are effectively invisible, and the recolourer fixes them.

Contrast is computed over non-transparent pixels only — averaging in the
transparent background would flatter every result equally and prove nothing.

No window is shown; this renders offscreen against the live palette.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QColor, QIcon, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard.ui import icons as ic  # noqa: E402
from soundboard.ui import metrics as me  # noqa: E402

# Every icon the app references, by area.
NEEDED = [
    # main toolbar
    "folder-new", "document-import", "edit-find", "settings-configure",
    "application-menu",
    # record bar
    "media-record", "audio-input-microphone", "audio-volume-high",
    # transport
    "media-playback-start", "media-playback-stop", "media-playback-pause",
    "audio-headphones",
    # sidebar / list
    "audio-x-generic", "chronometer", "folder-sound", "list-add", "list-remove",
    "edit-rename", "emblem-warning", "document-open-folder",
    # settings pages
    "audio-card", "input-keyboard", "preferences-desktop-theme", "help-about",
    "configure",
    # editor
    "edit-undo", "edit-redo", "document-save", "document-save-as", "edit-cut",
    "edit-delete", "zoom-in", "zoom-out", "view-refresh",
    # dialogs / messages
    "dialog-close", "dialog-cancel", "dialog-error", "dialog-information",
    "dialog-warning",
]

MIN_CONTRAST = 3.0      # WCAG AA for large text / graphical objects


def luminance(c: QColor) -> float:
    def ch(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def mean_colour(icon: QIcon, size: int = 22) -> QColor | None:
    """Average colour of the icon's opaque pixels, alpha-weighted."""
    pm = icon.pixmap(size, size)
    if pm.isNull():
        return None
    img = pm.toImage().convertToFormat(img_fmt())
    tot = r = g = b = 0.0
    for y in range(img.height()):
        for x in range(img.width()):
            px = img.pixelColor(x, y)
            a = px.alphaF()
            if a > 0.05:
                r += px.red() * a
                g += px.green() * a
                b += px.blue() * a
                tot += a
    if tot < 1.0:
        return None
    return QColor(int(r / tot), int(g / tot), int(b / tot))


def img_fmt():
    from PySide6.QtGui import QImage
    return QImage.Format.Format_ARGB32


def main():
    app = QApplication(sys.argv)
    app.setDesktopFileName("soundboard")
    QIcon.setFallbackThemeName("breeze")
    ic.install(app)
    me.install(app)

    pal = app.palette()
    bg = pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Window)
    fg = pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.WindowText)

    print(f"platform        : {app.platformName()}   style: {app.style().objectName()}")
    print(f"icon theme      : {QIcon.themeName()!r}")
    print(f"theme chain     : {' -> '.join(ic.theme_chain())}")
    print(f"window bg       : {bg.name()}     WindowText: {fg.name()}")
    print(f"metrics         : {me.metrics!r}")
    print(f"  gu(1)={me.metrics.gu(1)}  gu(3)={me.metrics.gu(3)}  "
          f"dur(200)={me.metrics.dur(me.DUR_NORMAL)}  "
          f"animations={'on' if me.metrics.animations_enabled else 'OFF'}")
    print(f"\nContrast against the window background (>= {MIN_CONTRAST} is legible)")
    print(f"{'icon':<28}{'plain Qt':>10}{'ours':>10}  {'source':<16} verdict")
    print("-" * 86)

    missing, fixed, already, regressed, bad = [], [], [], [], []
    for name in NEEDED:
        path = ic.find_icon_file(name, 22)
        if path is None:
            missing.append(name)
            print(f"{name:<28}{'-':>10}{'-':>10}  {'NOT FOUND':<16} MISSING")
            continue
        themed = ic.is_themed(path.read_text(errors='replace'))
        src = path.parts[-4] if len(path.parts) >= 4 else "?"
        theme_of = next((t for t in ic.theme_chain() if f"/{t}/" in str(path)), src)

        c_plain = mean_colour(QIcon.fromTheme(name))
        c_ours = mean_colour(ic.icon(name))
        k_plain = contrast(c_plain, bg) if c_plain else 0.0
        k_ours = contrast(c_ours, bg) if c_ours else 0.0

        if not themed:
            verdict, bucket = "colourful (kept)", already
        elif k_ours >= MIN_CONTRAST and k_plain < MIN_CONTRAST:
            verdict, bucket = "FIXED", fixed
        elif k_ours >= MIN_CONTRAST:
            verdict, bucket = "ok", already
        elif k_plain >= MIN_CONTRAST > k_ours:
            verdict, bucket = "REGRESSED", regressed
        else:
            verdict, bucket = "still low", bad
        bucket.append(name)
        print(f"{name:<28}{k_plain:>10.2f}{k_ours:>10.2f}  {theme_of:<16} {verdict}")

    print("-" * 86)
    print(f"  fixed by recolouring : {len(fixed)}")
    print(f"  already fine / colourful: {len(already)}")
    print(f"  still low contrast   : {len(bad)}   {bad}")
    print(f"  regressed            : {len(regressed)}  {regressed}")
    print(f"  missing from all themes: {len(missing)}  {missing}")

    # Cache correctness: the palette must be part of the key.
    print("\nCache behaviour")
    a = ic.icon("folder-new")
    b = ic.icon("folder-new")
    print(f"  repeat lookup cached      : {a is b}")
    n_before = len(ic.icons._cache)
    ic.icons.invalidate()
    print(f"  invalidate() clears cache : {len(ic.icons._cache)} (was {n_before})")

    ok = not bad and not regressed and not missing
    print("\n" + ("M1 PASS — every needed icon is legible" if ok
                  else "M1 INCOMPLETE — see buckets above"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
