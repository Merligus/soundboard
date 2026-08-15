"""Raw `/dev/input` backend. Secondary, opt-in.

Chosen when the user *wants* the key to also reach the focused application, or if
the portal is unavailable. The trade-off is unavoidable: this backend **cannot
consume** a key. F1 fires the pad *and* opens Help in Firefox.

**`EVIOCGRAB` is never used.** It is the only way to make evdev consume a key,
and it grabs the entire keyboard exclusively — KWin stops seeing Alt+Tab and the
lock screen stops receiving the password. If someone later tries to "fix" the
leak, that is the wrong fix.

Privacy is the other hard constraint. This process can see every keystroke on the
machine, so:

* Events are discarded by keycode **before** any name lookup or formatting, so
  nothing outside the bound set is ever materialised.
* A **lock gate** closes every `/dev/input` fd while the session is locked,
  because otherwise this process observes the login password.
* There is no debug path that prints an event.

This machine has four `event*` nodes across two physical keyboards, and the two
"Keyboard" nodes carry the F-keys but **no modifiers at all** — so modifier state
is tracked per `(vendor, product)` pair, unioned across that pair's nodes.
Per-fd tracking silently breaks `Shift+R`.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from .base import HotkeyBackend, ShortcutSpec, Slot
from .triggers import MODIFIER_CODES, parse_trigger

#: Duplicate suppression window for one physical press arriving on two nodes.
DEDUP_S = 0.020


class EvdevBackend(HotkeyBackend):
    def __init__(self, on_activated: Callable[[Slot], None]):
        super().__init__(on_activated)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._devices: list = []
        #: keycode -> list of (frozenset(modifiers), slot)
        self._bindings: dict[int, list[tuple[frozenset, Slot]]] = {}
        #: The ONLY keycodes this process will look at.
        self._interest: frozenset[int] = frozenset()
        #: (vendor, product) -> set of held modifier names
        self._mods: dict[tuple[int, int], set[str]] = {}
        self._last: dict[tuple[int, int, int], float] = {}
        self._triggers: dict[Slot, str] = {}
        self._locked = False
        self._lock_watch = None

    # -- properties -------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def triggers(self) -> dict[Slot, str]:
        return dict(self._triggers)

    @property
    def consumes_keys(self) -> bool:
        return False        # the defining limitation of this backend

    # -- lifecycle --------------------------------------------------------
    def start(self, specs: list[ShortcutSpec]) -> bool:
        try:
            import evdev
        except ImportError:
            self.error = "python-evdev is not installed"
            return False

        self._bindings.clear()
        self._triggers.clear()
        for spec in specs:
            if not spec.preferred_trigger:
                self._triggers[spec.slot] = ""
                continue
            parsed = parse_trigger(spec.preferred_trigger)
            if parsed is None:
                self._triggers[spec.slot] = ""
                continue
            mods, code = parsed
            self._bindings.setdefault(code, []).append((frozenset(mods), spec.slot))
            self._triggers[spec.slot] = spec.preferred_trigger
        self._interest = frozenset(self._bindings)

        if not self._open_devices():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._read_loop, name="hotkey-evdev",
                                        daemon=True)
        self._thread.start()
        self._start_lock_gate()
        return True

    def _open_devices(self) -> bool:
        import evdev
        self._close_devices()
        try:
            paths = evdev.list_devices()
        except OSError as e:
            self.error = f"cannot list /dev/input: {e}"
            return False
        wanted = []
        for p in paths:
            try:
                d = evdev.InputDevice(p)
            except (OSError, PermissionError):
                continue
            caps = d.capabilities().get(evdev.ecodes.EV_KEY) or []
            # Only keyboards that actually carry a key we care about.
            if self._interest & set(caps):
                wanted.append(d)
            else:
                d.close()
        if not wanted:
            self.error = ("no readable keyboard in /dev/input carries the bound "
                          "keys (is your user in the 'input' group?)")
            return False
        self._devices = wanted
        return True

    def _close_devices(self) -> None:
        for d in self._devices:
            try:
                d.close()
            except OSError:
                pass
        self._devices = []

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._close_devices()
        self._stop_lock_gate()

    # -- the reader -------------------------------------------------------
    def _read_loop(self) -> None:
        import selectors

        import evdev
        sel = selectors.DefaultSelector()
        for d in self._devices:
            try:
                sel.register(d, selectors.EVENT_READ)
            except (OSError, ValueError):
                pass
        try:
            while not self._stop.is_set():
                for key, _mask in sel.select(timeout=0.25):
                    dev = key.fileobj
                    try:
                        for ev in dev.read():
                            self._handle(dev, ev)
                    except OSError:
                        # Unplugged mid-read: drop it and keep the others alive.
                        try:
                            sel.unregister(dev)
                        except (OSError, ValueError, KeyError):
                            pass
        finally:
            try:
                sel.close()
            except Exception:      # noqa: BLE001
                pass

    def _handle(self, dev, ev) -> None:
        import evdev
        if ev.type != evdev.ecodes.EV_KEY:
            return
        if ev.value == 2:
            return                      # autorepeat: one press, one trigger
        pair = (dev.info.vendor, dev.info.product)

        if ev.code in MODIFIER_CODES:
            held = self._mods.setdefault(pair, set())
            name = MODIFIER_CODES[ev.code]
            if ev.value == 1:
                held.add(name)
            else:
                held.discard(name)
            return

        # PRIVACY GATE: anything not explicitly bound is discarded here, before
        # any name lookup, formatting or logging can touch it.
        if ev.code not in self._interest:
            return
        if ev.value != 1:
            return

        now = time.monotonic()
        k = (pair[0], pair[1], ev.code)
        if now - self._last.get(k, 0.0) < DEDUP_S:
            return                      # same press on this pair's other node
        self._last[k] = now

        held = frozenset(self._mods.get(pair, ()))
        for mods, slot in self._bindings.get(ev.code, ()):
            if mods == held:
                self.on_activated(slot)
                return

    def resync(self) -> None:
        """Rebuild modifier state after a dropped-event storm."""
        for d in self._devices:
            try:
                active = set(d.active_keys())
            except OSError:
                continue
            pair = (d.info.vendor, d.info.product)
            held = self._mods.setdefault(pair, set())
            for code, name in MODIFIER_CODES.items():
                if code in active:
                    held.add(name)
                else:
                    held.discard(name)

    # -- lock gate --------------------------------------------------------
    def _start_lock_gate(self) -> None:
        """Close every input fd while the screen is locked.

        Uses QtDBus rather than another GLib loop, since the app already runs a
        Qt event loop on the main thread.
        """
        try:
            from PySide6.QtDBus import QDBusConnection
        except ImportError:
            return
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return
        self._lock_watch = _LockWatcher(self)
        for service, path, iface, signal in (
                ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
                 "org.freedesktop.ScreenSaver", "ActiveChanged"),
                ("org.kde.screensaver", "/ScreenSaver",
                 "org.freedesktop.ScreenSaver", "ActiveChanged")):
            bus.connect(service, path, iface, signal,
                        self._lock_watch, b"__on_lock_changed(bool)")

    def _stop_lock_gate(self) -> None:
        self._lock_watch = None

    def _on_locked(self, locked: bool) -> None:
        if locked and not self._locked:
            self._locked = True
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=1.0)
                self._thread = None
            self._close_devices()       # hold ZERO input fds while locked
        elif not locked and self._locked:
            self._locked = False
            if self._open_devices():
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._read_loop, name="hotkey-evdev", daemon=True)
                self._thread.start()


try:
    from PySide6.QtCore import QObject, Slot as QtSlot

    class _LockWatcher(QObject):
        """Receives the screensaver signal on the Qt event loop."""

        def __init__(self, backend: EvdevBackend):
            super().__init__()
            self._backend = backend

        @QtSlot(bool)
        def __on_lock_changed(self, locked: bool) -> None:      # noqa: N807
            self._backend._on_locked(bool(locked))
except ImportError:      # pragma: no cover
    _LockWatcher = None      # type: ignore
