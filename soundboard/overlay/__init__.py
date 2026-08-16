"""On-screen overlay listing the current group's hotkey-bound sounds.

Three pieces, deliberately separated:

* `model` — what to show, pure and headlessly testable
* `controller` — the parent side, owning the HUD process
* `hud` — the child process that draws in the Wayland overlay layer

Splitting the process is forced by `LayerShellQt::Shell::useLayerShell()` being
process-global; see `hud.py`.
"""

from .model import Entry, NAME_CHARS, entries_for, lines_for  # noqa: F401
