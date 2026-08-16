"""Entry point for the HUD child process: `python3 -m soundboard.overlay`."""

import sys

from .hud import main

if __name__ == "__main__":
    sys.exit(main())
