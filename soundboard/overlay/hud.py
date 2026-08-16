"""The on-screen HUD, drawn in the Wayland *overlay* layer.

Runs in its own process. That is not tidiness: `LayerShellQt::Shell::useLayerShell()`
switches the shell integration for the **whole process**, so every window created
afterwards becomes a layer surface. Calling it in the main app would turn the
main window and every dialog into anchored panels.

LayerShellQt is C++ with no Python bindings, but its API is `Q_PROPERTY`-based,
so `ctypes` gets us the object and Qt's meta-object system does the rest. Two
things verified on KDE Plasma 6.7 / KWin 6.7.4 rather than assumed:

* the overlay *layer* is what draws above a fullscreen window — a plain
  always-on-top window cannot, since Wayland has no client-side stacking and
  KWin puts fullscreen above the "keep above" layer;
* enum-typed properties can be **written** but not read back — `property("layer")`
  raises `Can't find converter for 'LayerShellQt::Window::Layer'`.

State arrives as one JSON object per line on stdin, so the parent can drive this
without a D-Bus service.
"""

from __future__ import annotations

import ctypes
import json
import sys
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication, QWidget

# LayerShellQt::Window::Layer
_LAYER_OVERLAY = 3
# LayerShellQt::Window::KeyboardInteractivity
_KBD_NONE = 0
# LayerShellQt::Window::Anchor
_ANCHOR_TOP, _ANCHOR_BOTTOM, _ANCHOR_LEFT, _ANCHOR_RIGHT = 1, 2, 4, 8

_CORNER_ANCHORS = {
    "top-left": _ANCHOR_TOP | _ANCHOR_LEFT,
    "top-right": _ANCHOR_TOP | _ANCHOR_RIGHT,
    "bottom-left": _ANCHOR_BOTTOM | _ANCHOR_LEFT,
    "bottom-right": _ANCHOR_BOTTOM | _ANCHOR_RIGHT,
}

_MANGLED_USE_LAYER_SHELL = "_ZN12LayerShellQt5Shell13useLayerShellEv"
_MANGLED_WINDOW_GET = "_ZN12LayerShellQt6Window3getEP7QWindow"

_PAD = 6            # px around the text block
_RADIUS = 6


class LayerShellUnavailable(RuntimeError):
    pass


def use_layer_shell():
    """Switch this process to layer-shell. Must precede any window creation."""
    try:
        lib = ctypes.CDLL("libLayerShellQtInterface.so")
    except OSError as e:
        raise LayerShellUnavailable(
            "layer-shell-qt is not installed — the overlay needs it to draw "
            "above fullscreen windows") from e
    try:
        fn = getattr(lib, _MANGLED_USE_LAYER_SHELL)
    except AttributeError as e:
        raise LayerShellUnavailable(
            "libLayerShellQtInterface.so has no useLayerShell symbol; the "
            "package is a different build than expected") from e
    fn.restype = None
    fn()
    return lib


def configure(lib, window, corner: str) -> bool:
    """Put `window`'s surface in the overlay layer, anchored to `corner`."""
    import shiboken6

    handle = window.windowHandle()
    if handle is None:
        return False
    get = getattr(lib, _MANGLED_WINDOW_GET)
    get.argtypes = [ctypes.c_void_p]
    get.restype = ctypes.c_void_p
    addr = get(ctypes.c_void_p(shiboken6.getCppPointer(handle)[0]))
    if not addr:
        return False
    ls = shiboken6.wrapInstance(addr, QObject)
    ls.setProperty("layer", _LAYER_OVERLAY)
    # Never take keyboard focus: the point is that the game keeps receiving
    # every key, including the pads this HUD is describing.
    ls.setProperty("keyboardInteractivity", _KBD_NONE)
    ls.setProperty("anchors", _CORNER_ANCHORS.get(corner, _ANCHOR_TOP | _ANCHOR_RIGHT))
    ls.setProperty("scope", "soundboard-overlay")
    ls.setProperty("exclusionZone", 0)      # never reserve space from panels
    return True


class Hud(QWidget):
    """A fixed-width list of `F<n> - name` rows."""

    def __init__(self):
        super().__init__()
        # WindowTransparentForInput is the one that matters: QtWayland turns it
        # into an **empty input region** on the surface, so the compositor
        # routes pointer events to whatever is underneath instead of eating
        # them. WA_TransparentForMouseEvents alone is intra-app only and would
        # leave clicks landing on — and dying at — the HUD.
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._lines: list[str] = []
        self._opacity = 0.85

        f = QFont("monospace")
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPointSizeF(max(8.0, f.pointSizeF()))
        self.setFont(f)

    def set_state(self, lines: list[str], opacity: float) -> None:
        self._lines = list(lines)
        self._opacity = min(1.0, max(0.05, float(opacity)))
        self._resize_to_fit()
        self.update()

    def _resize_to_fit(self) -> None:
        fm = QFontMetrics(self.font())
        width = max((fm.horizontalAdvance(t) for t in self._lines), default=0)
        line_h = fm.height()
        self.resize(width + _PAD * 2, line_h * max(1, len(self._lines)) + _PAD * 2)

    def paintEvent(self, _ev) -> None:
        if not self._lines:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        path = QPainterPath()
        path.addRoundedRect(self.rect().adjusted(0, 0, -1, -1), _RADIUS, _RADIUS)
        bg = QColor(20, 22, 30)
        bg.setAlphaF(self._opacity)
        p.fillPath(path, bg)

        fg = QColor(239, 240, 241)
        fg.setAlphaF(min(1.0, self._opacity + 0.25))
        p.setPen(fg)
        fm = QFontMetrics(self.font())
        y = _PAD + fm.ascent()
        for text in self._lines:
            p.drawText(_PAD, y, text)
            y += fm.height()


class StdinReader(QObject):
    """Reads one JSON object per line from stdin on a daemon thread."""

    message = Signal(dict)
    closed = Signal()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                self.message.emit(payload)
        # Parent closed the pipe or died — never outlive it and leave a HUD
        # stuck on screen with no way to dismiss it.
        self.closed.emit()


class Controller(QObject):
    """Applies incoming state, recreating the surface when the corner moves."""

    def __init__(self, lib, app):
        super().__init__()
        self._lib = lib                 # the ctypes handle from use_layer_shell()
        self._app = app
        self._hud = Hud()
        self._corner: str | None = None
        self._visible = False

    def apply(self, msg: dict) -> None:
        if msg.get("type") == "quit":
            self._app.quit()
            return
        lines = [str(x) for x in (msg.get("lines") or [])]
        corner = msg.get("corner", "top-right")
        opacity = msg.get("opacity", 0.85)
        # Nothing bound in this group means nothing worth covering the game
        # with — an empty box in the corner is just noise.
        visible = bool(msg.get("visible", False)) and bool(lines)

        self._hud.set_state(lines, opacity)
        if not visible:
            self._hud.hide()
            self._visible = False
            return

        if not self._visible or corner != self._corner:
            # Anchors are read when the surface is created, so moving corner
            # means dropping the surface and building a new one.
            self._hud.hide()
            self._hud.show()
            configure(self._lib, self._hud, corner)
            self._hud.hide()
            self._hud.show()
            self._corner = corner
            self._visible = True
        self._hud.update()


def main(argv: list[str] | None = None) -> int:
    try:
        lib = use_layer_shell()
    except LayerShellUnavailable as e:
        print(f"soundboard-overlay: {e}", file=sys.stderr)
        return 2

    app = QApplication(argv or sys.argv)
    app.setDesktopFileName("soundboard")
    app.setQuitOnLastWindowClosed(False)

    ctl = Controller(lib, app)
    reader = StdinReader()
    reader.message.connect(ctl.apply)
    reader.closed.connect(app.quit)
    reader.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
