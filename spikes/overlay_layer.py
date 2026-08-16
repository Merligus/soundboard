#!/usr/bin/env python3
"""Spike: drive the real overlay process against the running compositor.

The headless tests cover formatting, settings and the pipe protocol. They
cannot cover the part that actually matters — whether KWin accepts the surface
into the *overlay* layer — because that needs a live Wayland session.

Run it from a Wayland session:

    python3 spikes/overlay_layer.py [seconds]

Watch the chosen corner. To prove the layer is doing its job rather than plain
stacking, put a game or any window into **real fullscreen** while it runs: a
normal always-on-top window disappears behind a fullscreen window on KWin
(fullscreen sits above the "keep above" layer), an overlay-layer surface does
not.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from soundboard.overlay.controller import OverlayController

CORNERS = ("top-left", "top-right", "bottom-right", "bottom-left")

LINES = ["F1  - boom ", "F3  - aplau", "F7  - risad", "F12 - Cazal"]


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
    ctl = OverlayController()

    print(f"showing {len(LINES)} rows for {seconds:g}s in each corner")
    for corner in CORNERS:
        ok = ctl.push(LINES, corner, 0.85, True)
        print(f"  {corner:<13} push={'ok' if ok else 'FAILED'} "
              f"running={ctl.running}"
              + (f"  error={ctl.error}" if ctl.error else ""))
        if not ok:
            ctl.stop()
            return 1
        time.sleep(seconds)

    print("\nopacity sweep in the last corner")
    for op in (1.0, 0.7, 0.4):
        ctl.push(LINES, CORNERS[-1], op, True)
        print(f"  opacity {op}")
        time.sleep(seconds / 2)

    print("\nhiding (the process should exit)")
    ctl.push([], CORNERS[-1], 0.85, False)
    time.sleep(0.5)
    print(f"  running={ctl.running}  (expected False)")

    ctl.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
