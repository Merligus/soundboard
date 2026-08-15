"""A private GDBus connection running its own GLib main loop on its own thread.

This exists because of a specific failure: portal `Request::Response` and
`Activated` signals are delivered through a **GLib main context**, and this app's
main thread runs Qt's event loop, not GLib's. A first attempt blocked on a
`threading.Event` waiting for a reply with no GLib loop iterating anywhere, and
deadlocked at `CreateSession` with "Response never arrived".

So: one dedicated thread pushes its own `MainContext` as thread-default *before*
creating the connection, then runs a `MainLoop` on it. Every subscription made on
that thread lands on that context, and the loop dispatches them.

Two further rules, both learned the hard way:

* The connection is **private**, which removes the `Register`-ordering hazard —
  the portal treats it as a distinct peer, keyed by D-Bus sender.
* A **strong reference** is held. If it is garbage-collected the connection
  closes and every grab is silently dropped, with no error anywhere.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

PORTAL_NAME = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
IF_REQUEST = "org.freedesktop.portal.Request"


class GLibBus:
    """Owns the thread, the context, the loop and the connection."""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._ctx: GLib.MainContext | None = None
        self._loop: GLib.MainLoop | None = None
        #: Strong reference — see the module docstring.
        self._bus: Gio.DBusConnection | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._subs: list[int] = []

    # -- lifecycle --------------------------------------------------------
    def start(self, timeout: float = 10.0) -> bool:
        if self._thread is not None:
            return self._bus is not None
        self._thread = threading.Thread(target=self._run, name="hotkey-dbus",
                                        daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self._error = "the D-Bus thread did not start in time"
            return False
        return self._bus is not None

    def _run(self) -> None:
        try:
            ctx = GLib.MainContext.new()
            ctx.push_thread_default()
            self._ctx = ctx
            self._loop = GLib.MainLoop.new(ctx, False)
            addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            self._bus = Gio.DBusConnection.new_for_address_sync(
                addr,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None, None)
            self._bus.set_exit_on_close(False)
        except (GLib.Error, Exception) as e:      # noqa: BLE001
            self._error = f"could not open a private D-Bus connection: {e}"
            self._ready.set()
            return
        self._ready.set()
        self._loop.run()

    def stop(self) -> None:
        for sid in self._subs:
            try:
                if self._bus is not None:
                    self._bus.signal_unsubscribe(sid)
            except Exception:      # noqa: BLE001
                pass
        self._subs.clear()
        loop = self._loop
        if loop is not None:
            GLib.idle_add(loop.quit)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._bus is not None:
            try:
                self._bus.close_sync(None)
            except Exception:      # noqa: BLE001
                pass
            self._bus = None
        self._loop = self._ctx = None

    # -- state ------------------------------------------------------------
    @property
    def ok(self) -> bool:
        return self._bus is not None

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def unique_name(self) -> str:
        return self._bus.get_unique_name() if self._bus else ""

    def sender_path_fragment(self) -> str:
        """The unique name as it appears in a Request object path."""
        return self.unique_name[1:].replace(".", "_") if self._bus else ""

    # -- cross-thread scheduling ------------------------------------------
    def invoke(self, fn: Callable[[], Any], timeout: float = 5.0) -> Any:
        """Run `fn` on the bus thread and wait for its result.

        This exists for one specific reason: a `signal_subscribe` is dispatched
        on whatever `MainContext` was thread-default **when it was made**. Called
        from the Qt main thread it attaches to the global default context, which
        nothing iterates — so the signal never arrives and any wait on it
        deadlocks. That is exactly how `CreateSession` hung.

        `fn` must be short and non-blocking: it runs inside the loop, so blocking
        there would stop the very dispatch it is waiting for.
        """
        if self._ctx is None:
            raise RuntimeError("bus thread is not running")
        if threading.current_thread() is self._thread:
            return fn()

        box: dict[str, Any] = {}
        done = threading.Event()

        def _cb(*_a):
            try:
                box["value"] = fn()
            except BaseException as e:      # noqa: BLE001
                box["error"] = e
            finally:
                done.set()
            return False                    # one-shot

        src = GLib.idle_source_new()
        src.set_callback(_cb)
        src.attach(self._ctx)
        if not done.wait(timeout):
            raise RuntimeError("timed out scheduling work on the bus thread")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    # -- calls ------------------------------------------------------------
    def call(self, iface: str, method: str, params: GLib.Variant | None,
             reply_type: str | None, timeout_ms: int = 25000) -> GLib.Variant:
        if self._bus is None:
            raise RuntimeError("D-Bus connection is not open")
        return self._bus.call_sync(
            PORTAL_NAME, PORTAL_PATH, iface, method, params,
            GLib.VariantType(reply_type) if reply_type else None,
            Gio.DBusCallFlags.NONE, timeout_ms, None)

    def subscribe(self, iface: str, signal: str, path: str | None,
                  handler: Callable[..., Any]) -> int:
        """Subscribe ON THE BUS THREAD, so the signal is actually dispatched."""
        if self._bus is None:
            raise RuntimeError("D-Bus connection is not open")

        def _do() -> int:
            return self._bus.signal_subscribe(
                PORTAL_NAME, iface, signal, path, None,
                Gio.DBusSignalFlags.NONE, handler)

        sid = self.invoke(_do)
        self._subs.append(sid)
        return sid

    def subscribe_name_owner(self, handler: Callable[..., Any]) -> int:
        """Watch for the portal restarting, so the session can be rebuilt."""
        if self._bus is None:
            raise RuntimeError("D-Bus connection is not open")

        def _do() -> int:
            return self._bus.signal_subscribe(
                "org.freedesktop.DBus", "org.freedesktop.DBus",
                "NameOwnerChanged", "/org/freedesktop/DBus", PORTAL_NAME,
                Gio.DBusSignalFlags.NONE, handler)

        sid = self.invoke(_do)
        self._subs.append(sid)
        return sid

    def await_response(self, token: str, on_done: Callable[[int, dict], None]) -> str:
        """Subscribe to a Request's Response *before* the call is issued.

        The Response can beat the method reply, so subscribing afterwards races.
        """
        path = f"{PORTAL_PATH}/request/{self.sender_path_fragment()}/{token}"
        holder: dict[str, int] = {}

        def cb(_conn, _sender, _path, _iface, _signal, params):
            try:
                code, results = params.unpack()
            except Exception:      # noqa: BLE001
                code, results = 2, {}
            on_done(int(code), dict(results or {}))
            sid = holder.get("id")
            if sid is not None:
                try:
                    self._bus.signal_unsubscribe(sid)
                    if sid in self._subs:
                        self._subs.remove(sid)
                except Exception:      # noqa: BLE001
                    pass

        holder["id"] = self.subscribe(IF_REQUEST, "Response", path, cb)
        return path
