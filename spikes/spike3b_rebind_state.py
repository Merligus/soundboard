#!/usr/bin/env python3
"""M0 spike 3b — what happens when you re-bind an app id whose shortcuts are
already known to KDE but assigned no key?

Context: spike 3's approval dialog went unanswered and timed out. KDE persisted
`[soundboard]` in kglobalshortcutsrc with every entry's ACTIVE field set to
`none`. The design claims denied shortcuts are remembered and never re-prompt,
which would leave the app permanently unable to fire via the portal.

This settles it without any interaction: re-run CreateSession + BindShortcuts
with the SAME shortcut ids and a short timeout.

  Response arrives fast with empty trigger_description  -> remembered-as-denied
                                                           CONFIRMED; recovery
                                                           must be ConfigureShortcuts
  Response never arrives (a dialog is waiting)          -> it DOES re-prompt

Also calls ListShortcuts, which reports what KDE currently thinks is bound.
Read-only apart from the session it opens and closes.
"""

import secrets
import sys
import threading

import gi
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

APP_ID = "soundboard"
PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
IF_SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
IF_REQUEST = "org.freedesktop.portal.Request"
IF_SESSION = "org.freedesktop.portal.Session"

SHORTCUTS = [
    ("pad-01", "Play sound 1", "F1"),
    ("pad-02", "Play sound 2", "F2"),
    ("pad-03", "Play sound 3", "F3"),
    ("record-mic", "Record microphone", "CTRL+ALT+r"),
    ("record-output", "Record system output", "CTRL+ALT+p"),
    ("stop-all", "Stop all sounds", "CTRL+ALT+x"),
]
WAIT = 20.0


class T:
    def __init__(self):
        self.bus = None
        self.session = None

    def call(self, iface, method, params, rtype, timeout=25000):
        return self.bus.call_sync(PORTAL, PATH, iface, method, params,
                                  GLib.VariantType(rtype) if rtype else None,
                                  Gio.DBusCallFlags.NONE, timeout, None)

    def tok(self):
        return "sb_" + secrets.token_hex(8)

    def expect(self, token, cb):
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"{PATH}/request/{sender}/{token}"
        self.bus.signal_subscribe(PORTAL, IF_REQUEST, "Response", path, None,
                                  Gio.DBusSignalFlags.NONE, cb)
        return path

    def run(self, loop):
        addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        self.bus = Gio.DBusConnection.new_for_address_sync(
            addr,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.bus.set_exit_on_close(False)
        self.call("org.freedesktop.host.portal.Registry", "Register",
                  GLib.Variant("(sa{sv})", (APP_ID, {})), None)
        print(f"  Register OK, app id {APP_ID!r}")

        # CreateSession
        done, st = threading.Event(), {}
        t = self.tok()
        self.expect(t, lambda *a: (st.update(code=a[5].unpack()[0],
                                             res=a[5].unpack()[1]), done.set()))
        self.call(IF_SHORTCUTS, "CreateSession",
                  GLib.Variant("(a{sv})", ({"handle_token": GLib.Variant("s", t),
                                            "session_handle_token": GLib.Variant("s", self.tok())},)),
                  "(o)")
        if not done.wait(20):
            print("  CreateSession: no response")
            return loop.quit()
        self.session = st["res"]["session_handle"]
        print("  CreateSession OK")

        # ListShortcuts — what does KDE think is bound right now?
        done2, st2 = threading.Event(), {}
        t2 = self.tok()
        self.expect(t2, lambda *a: (st2.update(code=a[5].unpack()[0],
                                               res=a[5].unpack()[1]), done2.set()))
        self.call(IF_SHORTCUTS, "ListShortcuts",
                  GLib.Variant("(oa{sv})", (self.session,
                                            {"handle_token": GLib.Variant("s", t2)})), "(o)")
        print("\n  ListShortcuts:")
        if done2.wait(15):
            lst = st2["res"].get("shortcuts", [])
            if not lst:
                print("    (empty — KDE reports nothing bound for this session)")
            for sid, props in lst:
                td = props.get("trigger_description", "")
                print(f"    {sid:<16} trigger={td!r}")
        else:
            print("    no response")

        # BindShortcuts again, same ids
        print(f"\n  BindShortcuts (same 6 ids), waiting up to {WAIT:.0f}s...")
        print("  A dialog appearing now = it DOES re-prompt.")
        done3, st3 = threading.Event(), {}
        t3 = self.tok()
        self.expect(t3, lambda *a: (st3.update(code=a[5].unpack()[0],
                                               res=a[5].unpack()[1]), done3.set()))
        shortcuts = [(sid, {"description": GLib.Variant("s", d),
                            "preferred_trigger": GLib.Variant("s", tr)})
                     for sid, d, tr in SHORTCUTS]
        try:
            self.call(IF_SHORTCUTS, "BindShortcuts",
                      GLib.Variant("(oa(sa{sv})sa{sv})",
                                   (self.session, shortcuts, "",
                                    {"handle_token": GLib.Variant("s", t3)})),
                      "(o)", timeout=int(WAIT * 1000) + 5000)
        except GLib.Error as e:
            print(f"    call failed: {str(e)[:100]}")

        if done3.wait(WAIT):
            code = st3["code"]
            print(f"\n    Response arrived, code={code} "
                  f"({'success' if code == 0 else 'cancelled/denied'})")
            got = st3["res"].get("shortcuts", [])
            assigned = unassigned = 0
            for sid, props in got:
                td = props.get("trigger_description", "")
                if td:
                    assigned += 1
                    print(f"    {sid:<16} ASSIGNED  {td}")
                else:
                    unassigned += 1
                    print(f"    {sid:<16} <no trigger>")
            print(f"\n  VERDICT: responded WITHOUT waiting for a dialog.")
            print(f"           {assigned} assigned, {unassigned} unassigned.")
            if unassigned and not assigned:
                print("           -> 'remembered as denied' CONFIRMED. The app id is")
                print("              stuck until the user assigns keys. Recovery must be")
                print("              ConfigureShortcuts / System Settings, NOT a re-bind.")
        else:
            print(f"\n  VERDICT: no response in {WAIT:.0f}s — a dialog IS waiting,")
            print("           so it DOES re-prompt. Not permanently poisoned.")
            print("           (Dismiss the dialog; nothing was changed.)")

        try:
            self.bus.call_sync(PORTAL, self.session, IF_SESSION, "Close", None, None,
                               Gio.DBusCallFlags.NONE, 3000, None)
            print("\n  session closed")
        except GLib.Error:
            pass
        loop.quit()


def main():
    t = T()
    loop = GLib.MainLoop()
    threading.Thread(target=lambda: t.run(loop), daemon=True).start()
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
