"""Headless tests for ui/metrics.py and ui/icons.py.

Palettes are constructed explicitly rather than read from the desktop, so these
assert logic and stay green regardless of the developer's colour scheme. The
machine-specific contrast measurement lives in spikes/spike_m1_icons.py.

Forces the offscreen platform so it runs without a session.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QColor, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard.ui import icons as ic  # noqa: E402
from soundboard.ui import metrics as me  # noqa: E402

FAILS = []
APP = QApplication.instance() or QApplication(sys.argv)


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def pal_with(window="#1e2233", text="#66c2f2", accent="#4f5258",
             button="#1e2233", btext="#31b5eb", hl="#4f5258", hltext="#ffffff"):
    """A palette shaped like the real user's dark scheme."""
    p = QPalette()
    R, G = QPalette.ColorRole, QPalette.ColorGroup
    for grp in (G.Active, G.Inactive, G.Disabled):
        p.setColor(grp, R.Window, QColor(window))
        p.setColor(grp, R.WindowText, QColor(text))
        p.setColor(grp, R.Button, QColor(button))
        p.setColor(grp, R.ButtonText, QColor(btext))
        p.setColor(grp, R.Highlight, QColor(hl))
        p.setColor(grp, R.HighlightedText, QColor(hltext))
        if hasattr(R, "Accent"):
            p.setColor(grp, R.Accent, QColor(accent))
    return p


BREEZE_TEXT_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" height="16" width="16">'
    '<style type="text/css" id="current-color-scheme">'
    '.ColorScheme-Text { color:#232629; }</style>'
    '<g class="ColorScheme-Text" fill="currentColor"><path d="M1 1h14v14H1z"/></g>'
    '</svg>')

BREEZE_ACCENT_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" height="16" width="16">'
    '<style type="text/css" id="current-color-scheme">'
    '.ColorScheme-Accent { color:#3daee9; }</style>'
    '<rect class="ColorScheme-Accent" fill="currentColor" width="12" height="12"/>'
    '</svg>')

COLOURFUL_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" height="16" width="16">'
    '<path d="M1 1h14v14H1z" fill="#da4453"/></svg>')


def test_metrics():
    print("\nmetrics")
    m = me.install(APP)
    check(m.grid >= 8, f"gridUnit derived from the font ({m.grid})")
    check(m.gu(1) == m.grid, "gu(1) == one grid unit")
    check(m.gu(3) == m.grid * 3, "gu(n) scales linearly")
    check(me.SMALL == 4 and me.MEDIUM == 6 and me.LARGE == 8,
          "Kirigami's 4/6/8 spacing steps")

    m._factor = 1.0
    check(m.dur(200) == 200, "factor 1.0 leaves durations alone")
    m._factor = 0.7071067811865475
    check(m.dur(200) == 141, "the real 0.7071 factor gives dur(200) == 141")
    check(m.animations_enabled, "animations enabled at a non-zero factor")

    # The 'Instant' case that strands widgets mid-transition if unhandled.
    m._factor = 0.0
    check(m.dur(200) == 0, "factor 0 collapses every duration to 0")
    check(not m.animations_enabled,
          "animations_enabled is False so call sites can jump to the final state")
    m._factor = 1.0


def test_recolour_text():
    print("\nicons: recolour ColorScheme-Text")
    p = pal_with()
    G = QPalette.ColorGroup
    out = ic.recolour_svg(BREEZE_TEXT_SVG, p, G.Active)
    check("#232629" not in out, "Breeze's pinned near-black is gone")
    check("#66c2f2" in out.lower(), "replaced with the palette's WindowText")

    sel = ic.recolour_svg(BREEZE_TEXT_SVG, p, G.Active, selected=True)
    check("#ffffff" in sel.lower(), "Selected mode uses HighlightedText")

    check(ic.recolour_svg(COLOURFUL_SVG, p, G.Active) == COLOURFUL_SVG,
          "an SVG with no current-color-scheme block is returned untouched")
    check(not ic.is_themed(COLOURFUL_SVG), "colourful SVG detected as unthemed")
    check(ic.is_themed(BREEZE_TEXT_SVG), "themed SVG detected as themed")


def test_contrast_guard():
    print("\nicons: contrast guard (the dialog-information bug)")
    check(ic.contrast_ratio(QColor("#000000"), QColor("#ffffff")) > 20,
          "black/white contrast is ~21:1")
    check(abs(ic.contrast_ratio(QColor("#888888"), QColor("#888888")) - 1.0) < 1e-6,
          "identical colours are 1:1")

    # This user's scheme: Accent is a dark grey on a dark window, so honouring
    # Breeze's ColorScheme-Accent faithfully would produce an illegible smudge.
    p = pal_with(window="#1e2233", accent="#4f5258", text="#66c2f2")
    G = QPalette.ColorGroup
    out = ic.recolour_svg(BREEZE_ACCENT_SVG, p, G.Active)
    check("#4f5258" not in out.lower(),
          "a low-contrast Accent is NOT used (would be 2.4:1)")
    check("#66c2f2" in out.lower(), "guard falls back to WindowText instead")

    # With a normal bright accent the semantic colour must be preserved.
    p2 = pal_with(window="#1e2233", accent="#3daee9", text="#66c2f2")
    out2 = ic.recolour_svg(BREEZE_ACCENT_SVG, p2, G.Active)
    check("#3daee9" in out2.lower(),
          "a legible Accent IS honoured (guard does not over-reach)")

    # Semantic warning orange is legible on dark, so it must survive.
    warn = BREEZE_TEXT_SVG.replace("ColorScheme-Text", "ColorScheme-NeutralText") \
                          .replace("#232629", "#f67400")
    out3 = ic.recolour_svg(warn, pal_with(), G.Active)
    check("#f67400" in out3.lower(), "NeutralText orange is preserved on a dark window")


def test_theme_chain_and_lookup():
    print("\nicons: theme chain and file lookup")
    chain = ic.theme_chain("breeze")
    check(chain[0] == "breeze", "chain starts at the requested theme")
    check("hicolor" in chain, "hicolor is always appended")
    check(len(chain) == len(set(chain)), "chain has no duplicates")

    f = ic.find_icon_file("folder-new", 22)
    check(f is not None and f.exists(), f"resolves a real file ({f})")
    check(f.suffix == ".svg", "prefers SVG over PNG")
    check(ic.find_icon_file("definitely-not-an-icon-xyz") is None,
          "unknown name -> None rather than a bogus path")

    # Size-aware lookup matters: Breeze ships different implementations per
    # size, and some names exist at only one size.
    small, big = ic.find_icon_file("folder-new", 16), ic.find_icon_file("folder-new", 64)
    check(small is not None and big is not None, "resolves at 16 and 64")

    cached = ic.find_icon_file("folder-new", 22)
    check(cached == f, "repeat lookup is stable")


def test_icon_cache():
    print("\nicons: caching")
    ic.install(APP)
    ic.icons.invalidate()
    a = ic.icon("folder-new", 22)
    n1 = len(ic.icons._cache)
    b = ic.icon("folder-new", 22)
    check(a is b and len(ic.icons._cache) == n1, "identical request is served from cache")
    check(not a.isNull(), "produced a non-null QIcon")

    ic.icon("folder-new", 16)
    check(len(ic.icons._cache) == n1 + 1, "size is part of the cache key")

    keys = list(ic.icons._cache)
    check(all(len(k) == 3 for k in keys), "cache key is (name, size, palette)")
    check(any(isinstance(k[2], int) for k in keys),
          "palette cacheKey is in the key (or dark/light serves stale icons)")

    ic.icons.invalidate()
    check(len(ic.icons._cache) == 0, "invalidate() empties the cache")


def test_tracked_refresh():
    print("\nicons: tracked widgets survive a theme change")
    from PySide6.QtWidgets import QToolButton
    ic.icons.invalidate()
    btn = QToolButton()
    ic.icons.themed(btn, "folder-new")
    check(not btn.icon().isNull(), "themed() applies the icon immediately")
    n = len(ic.icons._tracked)
    check(n >= 1, "widget registered for refresh")
    ic.icons.invalidate()          # simulates ApplicationPaletteChange
    check(not btn.icon().isNull(), "icon re-applied after invalidate")

    # A deleted C++ object must be dropped, not raise on every theme change.
    btn2 = QToolButton()
    ic.icons.themed(btn2, "list-add")
    before = len(ic.icons._tracked)
    btn2.deleteLater()
    del btn2
    ic.icons.invalidate()
    check(len(ic.icons._tracked) <= before, "dead widgets are pruned without raising")


def main():
    test_metrics()
    test_recolour_text()
    test_contrast_guard()
    test_theme_chain_and_lookup()
    test_icon_cache()
    test_tracked_refresh()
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
