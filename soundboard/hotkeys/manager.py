"""Owns the active backend, the armed state, and slot dispatch.

Sits between a backend (which knows only "slot X fired") and the app (which knows
what sound a pad holds). Two backends must never run at once — enforced here
rather than by convention, because both grabbing F1 would fire every pad twice.

Dispatch runs on the backend's own thread so a keypress reaches the mixer
immediately; only UI notifications are marshalled to the GUI thread via a Qt
signal, whose queued delivery is what makes that safe.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from .base import Backend, HotkeyBackend, ShortcutSpec, Slot, default_specs


class HotkeyManager(QObject):
    """Starts a backend and routes activations."""

    #: Emitted on the GUI thread after a slot fires (for UI feedback only).
    slot_fired = Signal(str)
    #: Backend state changed — triggers reassigned, session rebuilt, error.
    state_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._backend: HotkeyBackend | None = None
        self._kind: Backend | None = None
        self._specs: list[ShortcutSpec] = default_specs()
        self._armed = True
        #: slot value -> callable, registered by the app.
        self._handlers: dict[str, callable] = {}
        self.error: str | None = None

    # -- registration -----------------------------------------------------
    def set_handler(self, slot: Slot, fn) -> None:
        self._handlers[slot.value] = fn

    def set_pad_handler(self, fn) -> None:
        """One handler for every pad; receives the pad number (1-12)."""
        for slot in Slot:
            if slot.is_pad:
                self._handlers[slot.value] = (
                    lambda s=slot: fn(s.pad_number))

    def set_speed_handler(self, fn) -> None:
        """One handler for every speed slot; receives the 0-based index."""
        for slot in Slot:
            if slot.is_speed:
                self._handlers[slot.value] = (
                    lambda s=slot: fn(s.speed_index))

    # -- lifecycle --------------------------------------------------------
    def start(self, kind: Backend = Backend.PORTAL,
              specs: list[ShortcutSpec] | None = None) -> bool:
        """Start a backend, stopping any other first."""
        self.stop()
        self._specs = list(specs) if specs else default_specs()
        self.error = None

        if kind is Backend.PORTAL:
            from .portal import PortalBackend
            backend: HotkeyBackend = PortalBackend(
                self._on_activated, self.state_changed.emit)
        else:
            from .evdev_backend import EvdevBackend
            backend = EvdevBackend(self._on_activated)

        ok = backend.start(self._specs)
        self._backend = backend
        self._kind = kind
        # A backend can start and still be unusable (registered with no keys),
        # so its error is surfaced either way.
        self.error = backend.error
        self.state_changed.emit()
        return ok

    def stop(self) -> None:
        if self._backend is not None:
            self._backend.stop()
            self._backend = None
            self._kind = None

    # -- state ------------------------------------------------------------
    @property
    def backend(self) -> HotkeyBackend | None:
        return self._backend

    @property
    def kind(self) -> Backend | None:
        return self._kind

    @property
    def running(self) -> bool:
        return self._backend is not None and self._backend.running

    @property
    def armed(self) -> bool:
        return self._armed

    def set_armed(self, armed: bool) -> None:
        """Mute mode: the session stays alive and keys stay consumed.

        Deliberately not "release" mode (closing the portal session), because
        that also releases the toggle key itself, which then needs a separate
        evdev watcher just to re-arm.
        """
        self._armed = bool(armed)
        self.state_changed.emit()

    @property
    def triggers(self) -> dict[Slot, str]:
        return self._backend.triggers if self._backend else {}

    @property
    def consumes_keys(self) -> bool:
        return bool(self._backend and self._backend.consumes_keys)

    def trigger_label(self, slot: Slot) -> str:
        return self.triggers.get(slot, "")

    @property
    def unassigned(self) -> list[Slot]:
        return [s for s, t in self.triggers.items() if not t]

    # -- dispatch ---------------------------------------------------------
    def _on_activated(self, slot: Slot) -> None:
        # Runs on the backend's thread.
        if slot is Slot.TOGGLE_ARMED:
            # The toggle must work even while disarmed, or there is no way back.
            self._armed = not self._armed
            self.slot_fired.emit(slot.value)
            self.state_changed.emit()
            return
        if not self._armed:
            return
        fn = self._handlers.get(slot.value)
        if fn is not None:
            try:
                fn()
            except Exception:      # noqa: BLE001
                # A handler raising here must not kill the D-Bus thread, or
                # every later hotkey silently stops working.
                pass
        self.slot_fired.emit(slot.value)

    def configure(self) -> bool:
        """Open the system's own shortcut editor, when the backend supports it."""
        cfg = getattr(self._backend, "configure", None)
        return bool(cfg and cfg())
