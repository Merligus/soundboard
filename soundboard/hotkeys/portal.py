"""The `org.freedesktop.portal.GlobalShortcuts` backend.

Primary backend, because it is the only one where KWin **consumes** the key:
pressing F1 fires the pad and the focused application never sees it. Verified on
this machine (Plasma 6.7.3 Wayland) — F1/F2/F3 fired while another window had
focus and that window did not react.

Every step below encodes something that went wrong in a spike:

* `Registry.Register` is **mandatory and first** on this connection. Without it
  the app id stays empty and KDE's component becomes `token_<random>` — a fresh
  garbage component every launch, so nothing persists.
* A **`.desktop` file must exist**; xdg-desktop-portal rejects an empty app id
  outright ("An app id is required").
* `results["session_handle"]` arrives typed **`s`, not `o`** — a documented
  upstream erratum.
* **Exactly one session, ever.** KDE's component is per app-id, not per session,
  and its dispatch filter never checks that a shortcut belongs to the session
  receiving it, so two sessions each get every `Activated` (double audio) and
  closing one kills the other's pads.
* `BindShortcuts` can return **code 0 while binding nothing**. The only proof a
  shortcut works is a non-empty `trigger_description`, per shortcut.
"""

from __future__ import annotations

import secrets
from typing import Callable

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from .. import paths
from .base import Backend, HotkeyBackend, ShortcutSpec, Slot
from .glibbus import PORTAL_PATH, GLibBus

APP_ID = "soundboard"
IF_REGISTRY = "org.freedesktop.host.portal.Registry"
IF_SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
IF_SESSION = "org.freedesktop.portal.Session"

DESKTOP_BODY = """[Desktop Entry]
Type=Application
Name=Soundboard
GenericName=Soundboard
Comment=Play sounds into your microphone
Exec={exec_line}
Icon=soundboard
Terminal=false
Categories=AudioVideo;Audio;
StartupWMClass=soundboard
X-KDE-StartupNotify=true
"""


def ensure_desktop_file() -> bool:
    """Write the .desktop file the portal needs. Returns True if present."""
    path = paths.desktop_file()
    if path.exists():
        return True
    try:
        import sys
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DESKTOP_BODY.format(
            exec_line=f"{sys.executable} -m soundboard"))
        return True
    except OSError:
        return False


class PortalBackend(HotkeyBackend):
    def __init__(self, on_activated: Callable[[Slot], None],
                 on_state_changed: Callable[[], None] | None = None):
        super().__init__(on_activated)
        self.on_state_changed = on_state_changed
        self.bus = GLibBus()
        self._session: str | None = None
        self._triggers: dict[Slot, str] = {}
        self._specs: list[ShortcutSpec] = []
        self._registered = False

    # -- properties -------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._session is not None

    @property
    def triggers(self) -> dict[Slot, str]:
        return dict(self._triggers)

    @property
    def consumes_keys(self) -> bool:
        return True

    @property
    def assigned(self) -> list[Slot]:
        return [s for s, t in self._triggers.items() if t]

    @property
    def unassigned(self) -> list[Slot]:
        return [s for s, t in self._triggers.items() if not t]

    # -- lifecycle --------------------------------------------------------
    def start(self, specs: list[ShortcutSpec]) -> bool:
        self._specs = list(specs)
        if not ensure_desktop_file():
            self.error = ("could not write ~/.local/share/applications/"
                          "soundboard.desktop, which the portal requires")
            return False
        if not self.bus.start():
            self.error = self.bus.error or "could not reach the session bus"
            return False

        if not self._register():
            return False
        if not self._create_session():
            return False
        if not self._bind(specs):
            return False

        self.bus.subscribe(IF_SHORTCUTS, "Activated", None, self._on_activated)
        self.bus.subscribe(IF_SHORTCUTS, "Deactivated", None, self._on_deactivated)
        self.bus.subscribe(IF_SHORTCUTS, "ShortcutsChanged", None, self._on_changed)
        self.bus.subscribe_name_owner(self._on_name_owner_changed)
        return True

    def stop(self) -> None:
        if self._session and self.bus.ok:
            try:
                self.bus._bus.call_sync(
                    "org.freedesktop.portal.Desktop", self._session, IF_SESSION,
                    "Close", None, None, 0, 3000, None)
            except Exception:      # noqa: BLE001
                pass
        self._session = None
        self._triggers.clear()
        self.bus.stop()

    # -- handshake --------------------------------------------------------
    def _register(self) -> bool:
        """Must be the FIRST portal call on this connection."""
        if self._registered:
            return True
        try:
            self.bus.call(IF_REGISTRY, "Register",
                          GLib.Variant("(sa{sv})", (APP_ID, {})), None)
            self._registered = True
        except GLib.Error as e:
            msg = str(e)
            if "UnknownMethod" in msg or "UnknownInterface" in msg:
                # Older portal without the Registry interface: not fatal, but
                # persistence will be poor.
                self._registered = True
            elif "already associated" in msg or "too late" in msg:
                self._registered = True
            else:
                self.error = f"Registry.Register failed: {msg}"
                return False
        return True

    def _token(self) -> str:
        return "sb_" + secrets.token_hex(8)

    def _create_session(self) -> bool:
        import threading
        done, state = threading.Event(), {}

        def on_response(code: int, results: dict) -> None:
            state["code"] = code
            state["results"] = results
            done.set()

        tok = self._token()
        expected = self.bus.await_response(tok, on_response)
        try:
            handle = self.bus.call(
                IF_SHORTCUTS, "CreateSession",
                GLib.Variant("(a{sv})", ({
                    "handle_token": GLib.Variant("s", tok),
                    "session_handle_token": GLib.Variant("s", self._token()),
                },)), "(o)").unpack()[0]
        except GLib.Error as e:
            self.error = f"CreateSession failed: {e}"
            return False
        if handle != expected:
            self.bus.await_response(tok, on_response)

        if not done.wait(30):
            self.error = "CreateSession got no response (is xdg-desktop-portal running?)"
            return False
        if state.get("code") != 0:
            self.error = f"CreateSession was refused (code {state.get('code')})"
            return False
        # Erratum: typed 's', not 'o'.
        self._session = str(state["results"].get("session_handle") or "")
        if not self._session:
            self.error = "CreateSession returned no session handle"
            return False
        return True

    def _bind(self, specs: list[ShortcutSpec], timeout: float = 300.0) -> bool:
        """One BindShortcuts call with every shortcut. Can only be done once."""
        import threading
        done, state = threading.Event(), {}

        def on_response(code: int, results: dict) -> None:
            state["code"] = code
            state["results"] = results
            done.set()

        tok = self._token()
        self.bus.await_response(tok, on_response)
        shortcuts = []
        for spec in specs:
            props: dict[str, GLib.Variant] = {
                "description": GLib.Variant("s", spec.description)}
            if spec.preferred_trigger:
                props["preferred_trigger"] = GLib.Variant(
                    "s", spec.preferred_trigger)
            shortcuts.append((spec.slot.value, props))

        try:
            self.bus.call(
                IF_SHORTCUTS, "BindShortcuts",
                GLib.Variant("(oa(sa{sv})sa{sv})",
                             (self._session, shortcuts, "",
                              {"handle_token": GLib.Variant("s", tok)})),
                "(o)", timeout_ms=int(timeout * 1000) + 5000)
        except GLib.Error as e:
            self.error = f"BindShortcuts failed: {e}"
            return False

        if not done.wait(timeout):
            self.error = ("the approval dialog was never answered — hotkeys are "
                          "registered but unassigned")
            return False
        if state.get("code") != 0:
            self.error = "the approval dialog was cancelled"
            return False

        self._read_triggers(state["results"].get("shortcuts") or [])
        # code == 0 is NOT proof of anything: KDE remembers a previously-denied
        # app id and returns success while binding nothing.
        if not self.assigned:
            self.error = ("no shortcut has a key assigned. Open System Settings → "
                          "Shortcuts → Soundboard to assign them")
        return True

    def _read_triggers(self, entries) -> None:
        self._triggers = {}
        seen = set()
        for sid, props in entries:
            try:
                slot = Slot(sid)
            except ValueError:
                continue
            seen.add(slot)
            desc = props.get("trigger_description")
            # An empty trigger_description means the shortcut is registered with
            # NO key. It will never fire, and KDE will not re-prompt.
            self._triggers[slot] = str(desc or "")
        for spec in self._specs:
            if spec.slot not in seen:
                self._triggers[spec.slot] = ""

    # -- signals ----------------------------------------------------------
    def _on_activated(self, _c, _s, _p, _i, _sig, params) -> None:
        try:
            vals = params.unpack()
            session, shortcut_id = vals[0], vals[1]
        except Exception:      # noqa: BLE001
            return
        if session != self._session:
            return
        try:
            slot = Slot(shortcut_id)
        except ValueError:
            return
        # Called straight from the D-Bus thread on purpose: the mixer's post()
        # is thread-safe and a soundboard must fire immediately.
        self.on_activated(slot)

    def _on_deactivated(self, *_a) -> None:
        # Release events are best-effort upstream, so nothing depends on them.
        pass

    def _on_changed(self, _c, _s, _p, _i, _sig, params) -> None:
        try:
            vals = params.unpack()
            if vals[0] != self._session:
                return
            self._read_triggers(vals[1] or [])
        except Exception:      # noqa: BLE001
            return
        if self.on_state_changed:
            self.on_state_changed()

    def _on_name_owner_changed(self, _c, _s, _p, _i, _sig, params) -> None:
        """The portal restarted: the session is gone, so rebuild it."""
        try:
            _name, old, new = params.unpack()
        except Exception:      # noqa: BLE001
            return
        if not new or not old:
            return
        self._session = None
        self._registered = False
        self.bus.stop()
        self.bus = GLibBus()
        if self.start(self._specs) and self.on_state_changed:
            self.on_state_changed()

    # -- user-facing helpers ----------------------------------------------
    def configure(self) -> bool:
        """Ask KDE to open its own shortcut editor for this app.

        The only recovery path once an id has been left unassigned — re-binding
        returns success and changes nothing.
        """
        if not self._session or not self.bus.ok:
            return False
        try:
            self.bus.call(IF_SHORTCUTS, "ConfigureShortcuts",
                          GLib.Variant("(osa{sv})", (self._session, "", {})), None)
            return True
        except GLib.Error:
            return False
