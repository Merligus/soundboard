#!/usr/bin/env python3
"""M0 spike 3 — global hotkeys via org.freedesktop.portal.GlobalShortcuts.

The decisive question: can a plain (non-flatpak) app grab F1-F12 on Plasma 6.7
Wayland such that the key is CONSUMED — fires our callback and does NOT reach
the focused window?

Exercises every trap the design flagged:
  * private Gio.DBusConnection, held by a STRONG reference
  * Registry.Register FIRST, on that same connection (else the KGlobalAccel
    component becomes token_<random> and nothing persists)
  * a .desktop file must exist (portal hard-rejects an empty app id)
  * subscribe to the Request path BEFORE issuing the call (Response can race)
  * session_handle comes back typed 's', not 'o'
  * ONE BindShortcuts call carrying every shortcut
  * empty trigger_description == denied

INTERACTIVE. KDE will show an approval dialog. Approve it, then press the keys.

  python3 spike3_portal_hotkey.py

Watch for: press F1 with Firefox focused — the sound trigger should fire here
while Firefox does NOT open Help. That is the whole point of this backend.
"""

import os
import secrets
import sys
import threading
import time
from pathlib import Path

import gi
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

APP_ID = "soundboard"
PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
IF_REGISTRY = "org.freedesktop.host.portal.Registry"
IF_SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
IF_REQUEST = "org.freedesktop.portal.Request"
IF_SESSION = "org.freedesktop.portal.Session"

DESKTOP = Path.home() / ".local/share/applications" / f"{APP_ID}.desktop"
DESKTOP_BODY = f"""[Desktop Entry]
Type=Application
Name=Soundboard
GenericName=Soundboard
Comment=Play sounds into your microphone
Exec={sys.executable} -m soundboard
Icon={APP_ID}
Terminal=false
Categories=AudioVideo;Audio;
StartupWMClass={APP_ID}
X-KDE-StartupNotify=true
"""

# slot id -> (human description, preferred trigger)
SHORTCUTS = [
    ("pad-01", "Play sound 1", "F1"),
    ("pad-02", "Play sound 2", "F2"),
    ("pad-03", "Play sound 3", "F3"),
    ("record-mic", "Record microphone", "CTRL+ALT+r"),
    ("record-output", "Record system output", "CTRL+ALT+p"),
    ("stop-all", "Stop all sounds", "CTRL+ALT+x"),
]


class Portal:
    def __init__(self):
        self.bus = None
        self.session = None
        self.loop = None
        self._ready = threading.Event()
        self._err = None

    # ---- plumbing --------------------------------------------------------
    def _connect_private(self):
        addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        # STRONG reference: if this is GC'd, every grab is silently dropped.
        self.bus = Gio.DBusConnection.new_for_address_sync(
            addr,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.bus.set_exit_on_close(False)
        return self.bus

    def _call(self, iface, method, params, reply_type, timeout=25000):
        return self.bus.call_sync(PORTAL, PATH, iface, method, params,
                                  GLib.VariantType(reply_type) if reply_type else None,
                                  Gio.DBusCallFlags.NONE, timeout, None)

    def _token(self):
        return "sb_" + secrets.token_hex(8)

    def _req_path(self, token):
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        return f"{PATH}/request/{sender}/{token}"

    def _await_response(self, token, on_done):
        """Subscribe BEFORE the call — the Response can beat the method reply."""
        path = self._req_path(token)
        holder = {}

        def cb(_c, _s, _p, _i, _sig, params):
            code, results = params.unpack()
            on_done(code, results)
            if "id" in holder:
                self.bus.signal_unsubscribe(holder["id"])
        holder["id"] = self.bus.signal_subscribe(
            PORTAL, IF_REQUEST, "Response", path, None,
            Gio.DBusSignalFlags.NONE, cb)
        return path

    # ---- the sequence ----------------------------------------------------
    def run(self):
        self._connect_private()
        print(f"  private bus unique name : {self.bus.get_unique_name()}")

        # Step 0 — the .desktop file
        if not DESKTOP.exists():
            DESKTOP.parent.mkdir(parents=True, exist_ok=True)
            DESKTOP.write_text(DESKTOP_BODY)
            print(f"  wrote {DESKTOP}")
        else:
            print(f"  .desktop present        : {DESKTOP}")

        # Step 1 — Register, MANDATORY, first call on this connection
        try:
            self._call(IF_REGISTRY, "Register",
                       GLib.Variant("(sa{sv})", (APP_ID, {})), None)
            print(f"  Registry.Register       : OK  (app id {APP_ID!r})")
        except GLib.Error as e:
            msg = str(e)
            if "UnknownMethod" in msg:
                print("  Registry.Register       : interface absent (tolerated)")
            else:
                print(f"  Registry.Register       : non-fatal -> {msg[:90]}")

        ver = self.bus.call_sync(
            PORTAL, PATH, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (IF_SHORTCUTS, "version")),
            GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
        print(f"  GlobalShortcuts version : {ver}")

        # Step 2 — CreateSession
        req_tok, sess_tok = self._token(), self._token()
        done = threading.Event()
        state = {}

        def on_session(code, results):
            state["code"] = code
            state["results"] = results
            done.set()

        expected = self._await_response(req_tok, on_session)
        handle = self._call(
            IF_SHORTCUTS, "CreateSession",
            GLib.Variant("(a{sv})", ({
                "handle_token": GLib.Variant("s", req_tok),
                "session_handle_token": GLib.Variant("s", sess_tok),
            },)),
            "(o)").unpack()[0]
        if handle != expected:
            print(f"  ! request handle differs, re-subscribing on {handle}")
            self._await_response(req_tok, on_session)

        if not done.wait(30):
            raise RuntimeError("CreateSession Response never arrived")
        if state["code"] != 0:
            raise RuntimeError(f"CreateSession rejected, code={state['code']}")
        # Documented erratum: session_handle is typed 's', not 'o'.
        self.session = state["results"]["session_handle"]
        print(f"  CreateSession           : OK")
        print(f"    session_handle type   : {type(self.session).__name__} "
              f"(spec says 'o', portal really sends 's')")

        # Step 3 — BindShortcuts, ONCE, with every shortcut
        done2 = threading.Event()
        state2 = {}

        def on_bind(code, results):
            state2["code"] = code
            state2["results"] = results
            done2.set()

        tok2 = self._token()
        self._await_response(tok2, on_bind)
        shortcuts = [
            (sid, {"description": GLib.Variant("s", desc),
                   "preferred_trigger": GLib.Variant("s", trig)})
            for sid, desc, trig in SHORTCUTS
        ]
        print("\n  >>> KDE should now show an approval dialog. APPROVE IT. <<<\n")
        self._call(IF_SHORTCUTS, "BindShortcuts",
                   GLib.Variant("(oa(sa{sv})sa{sv})",
                                (self.session, shortcuts, "",
                                 {"handle_token": GLib.Variant("s", tok2)})),
                   "(o)", timeout=600000)
        if not done2.wait(600):
            raise RuntimeError("BindShortcuts Response never arrived")
        if state2["code"] != 0:
            raise RuntimeError(f"BindShortcuts denied by user, code={state2['code']}")

        bound = state2["results"].get("shortcuts", [])
        print("  BindShortcuts           : OK\n")
        print("  Bound shortcuts:")
        got = set()
        for sid, props in bound:
            got.add(sid)
            td = props.get("trigger_description", "")
            if td:
                print(f"    {sid:<16} {td}")
            else:
                print(f"    {sid:<16} <DENIED — remembered with no key, will never fire>")
        for sid, desc, trig in SHORTCUTS:
            if sid not in got:
                print(f"    {sid:<16} <REJECTED OUTRIGHT — absent from the reply>")

        # Step 4 — listen
        for signal in ("Activated", "Deactivated", "ShortcutsChanged"):
            self.bus.signal_subscribe(
                PORTAL, IF_SHORTCUTS, signal, None, None,
                Gio.DBusSignalFlags.NONE, self._on_signal)

        print("\n" + "=" * 72)
        print("  LISTENING. Now do the real test:")
        print("    1. Click on Firefox / a text editor / a game so it has focus.")
        print("    2. Press F1.")
        print("       -> this window should print 'ACTIVATED pad-01'")
        print("       -> and Firefox should NOT open its Help pane.")
        print("    3. Try Ctrl+Alt+R and Ctrl+Alt+P too.")
        print("  Ctrl+C here to stop and release the shortcuts.")
        print("=" * 72 + "\n")

    def _on_signal(self, _c, _s, _p, _i, signal, params):
        vals = params.unpack()
        if signal == "ShortcutsChanged":
            print(f"  [ShortcutsChanged] {vals[1]}")
            return
        session, shortcut_id = vals[0], vals[1]
        if session != self.session:
            return
        stamp = time.strftime("%H:%M:%S")
        if signal == "Activated":
            print(f"  {stamp}  ACTIVATED   {shortcut_id}")
        else:
            print(f"  {stamp}  deactivated {shortcut_id}")

    def close(self):
        if self.session and self.bus:
            try:
                self.bus.call_sync(PORTAL, self.session, IF_SESSION, "Close",
                                   None, None, Gio.DBusCallFlags.NONE, 3000, None)
                print("\n  session closed — shortcuts released, F1 returns to other apps")
            except GLib.Error as e:
                print(f"\n  session close failed: {str(e)[:80]}")


def main():
    print("M0 spike 3 — GlobalShortcuts portal\n")
    print(f"  XDG_SESSION_TYPE = {os.environ.get('XDG_SESSION_TYPE')}")
    print(f"  XDG_CURRENT_DESKTOP = {os.environ.get('XDG_CURRENT_DESKTOP')}\n")

    # The portal's Request::Response and Activated signals are delivered through
    # a GLib main context. The worker thread pushes no thread-default context,
    # so its subscriptions land on the GLOBAL default context — which this main
    # thread must therefore be iterating, or no signal is ever dispatched.
    # (Blocking on an Event without a running loop is exactly how the first
    # version of this spike deadlocked at CreateSession.)
    p = Portal()
    loop = GLib.MainLoop()
    rc = {"code": 0}

    def work():
        try:
            p.run()
        except Exception as e:
            print(f"\n  FAILED: {e}")
            rc["code"] = 1
            GLib.idle_add(loop.quit)

    threading.Thread(target=work, daemon=True).start()
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    finally:
        p.close()
    return rc["code"]


if __name__ == "__main__":
    sys.exit(main())
