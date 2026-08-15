"""Owns the `pw-loopback` child processes that make up the virtual microphone.

Deliberately spawns child processes rather than `pactl load-module`: a daemon
module outlives a crash and leaves a phantom microphone in Discord permanently,
and a `pipewire.conf.d` drop-in would need a PipeWire restart, which drops audio
in every running application.

### Crash safety, honestly scoped

The full design (§3.6) forks a single-threaded supervisor before Qt or GStreamer
start, so it can use `preexec_fn=PR_SET_PDEATHSIG`. That is M7 work. This version
deliberately does **not** use `preexec_fn`, because it is unsafe once the process
has threads — and by the time the UI enables the virtual mic, Qt and GStreamer
both have. Instead:

* `stop()` on every exit path, wired through `atexit`.
* An **orphan sweep at startup** that kills leftover `pw-loopback` processes
  carrying our `--name` tag.

The gap: `kill -9` of the GUI leaves the children running until the next launch
sweeps them. `soundboard --cleanup` also does it on demand.
"""

from __future__ import annotations

import atexit
import json
import signal
import subprocess
import time
from dataclasses import dataclass, field

from .plan import OWNED_NODES, OWNED_TAGS, LoopbackSpec, RoutingSettings, build_plan


@dataclass
class ChildState:
    spec: LoopbackSpec
    proc: subprocess.Popen | None = None
    restarts: int = 0
    last_error: str | None = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


def sweep_orphans() -> int:
    """Kill leftover pw-loopback processes from a previous run. Returns the count."""
    killed = 0
    for tag in OWNED_TAGS:
        try:
            r = subprocess.run(["pgrep", "-f", f"pw-loopback.*{tag}"],
                               capture_output=True, text=True, timeout=5)
            for line in (r.stdout or "").split():
                try:
                    pid = int(line)
                except ValueError:
                    continue
                try:
                    import os
                    os.kill(pid, signal.SIGTERM)
                    killed += 1
                except (ProcessLookupError, PermissionError):
                    pass
        except (subprocess.SubprocessError, OSError):
            continue
    if killed:
        time.sleep(0.3)
    return killed


def live_nodes() -> set[str]:
    """Which of our node names currently exist in the graph."""
    try:
        r = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=10)
        objects = json.loads(r.stdout or "[]")
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
        return set()
    found = set()
    for o in objects:
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        name = (o.get("info", {}).get("props", {}) or {}).get("node.name")
        if name in OWNED_NODES:
            found.add(name)
    return found


def orphaned_nodes() -> set[str]:
    """Our nodes present in the graph while we own no children — i.e. leftovers."""
    return live_nodes()


class VirtualMic:
    """Starts, monitors and stops the loopback children."""

    def __init__(self) -> None:
        self.children: list[ChildState] = []
        self.cfg = RoutingSettings()
        self._registered_atexit = False
        self.last_error: str | None = None

    # -- lifecycle --------------------------------------------------------
    def start(self, cfg: RoutingSettings) -> str | None:
        """(Re)start to match `cfg`. Returns an error string, or None."""
        self.stop()
        self.cfg = cfg
        self.last_error = None

        plan = build_plan(cfg)
        if not plan:
            return None

        sweep_orphans()
        for spec in plan:
            try:
                proc = subprocess.Popen(
                    list(spec.argv),
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    start_new_session=False)
            except (OSError, subprocess.SubprocessError) as e:
                self.last_error = f"could not start {spec.tag}: {e}"
                self.stop()
                return self.last_error
            self.children.append(ChildState(spec=spec, proc=proc))
            # The bridge must exist before micmix can target its bus.
            if spec.requires:
                time.sleep(0.15)

        if not self._registered_atexit:
            atexit.register(self.stop)
            self._registered_atexit = True

        err = self._wait_healthy()
        if err:
            self.last_error = err
            return err
        return None

    def _wait_healthy(self, timeout: float = 3.0) -> str | None:
        """Wait until the expected nodes appear, or explain why they did not."""
        expected = {n for c in self.children for n in c.spec.provides}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for c in self.children:
                if not c.running:
                    stderr = ""
                    if c.proc is not None and c.proc.stderr is not None:
                        try:
                            stderr = c.proc.stderr.read().decode(errors="replace")
                        except Exception:
                            pass
                    return (f"{c.spec.tag} exited immediately"
                            + (f": {stderr.strip()[:160]}" if stderr.strip() else ""))
            if expected <= live_nodes():
                return None
            time.sleep(0.1)
        missing = sorted(expected - live_nodes())
        return f"virtual mic nodes did not appear: {', '.join(missing)}"

    def stop(self) -> None:
        for c in self.children:
            p = c.proc
            if p is None or p.poll() is not None:
                continue
            try:
                p.terminate()
            except (ProcessLookupError, OSError):
                continue
        deadline = time.monotonic() + 0.5
        for c in self.children:
            p = c.proc
            if p is None:
                continue
            try:
                p.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                    p.wait(timeout=0.5)
                except (subprocess.TimeoutExpired, ProcessLookupError, OSError):
                    pass
        self.children.clear()

    # -- state ------------------------------------------------------------
    @property
    def running(self) -> bool:
        return bool(self.children) and all(c.running for c in self.children)

    def is_healthy(self) -> bool:
        """Processes alive AND the nodes actually present.

        Both halves matter: spike 2 confirmed that a sink aimed at a missing node
        accepts buffers forever without complaint, so process liveness alone is
        not evidence that audio is going anywhere.
        """
        if not self.running:
            return False
        expected = {n for c in self.children for n in c.spec.provides}
        return expected <= live_nodes()

    def status(self) -> str:
        if not self.children:
            return "disabled"
        if not self.running:
            return "failed"
        return "active" if self.is_healthy() else "starting"

    def restart_dead(self) -> None:
        """Respawn any child that died. Called from a periodic health check."""
        for c in self.children:
            if c.running or c.restarts >= 5:
                continue
            try:
                c.proc = subprocess.Popen(
                    list(c.spec.argv), stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, start_new_session=False)
                c.restarts += 1
            except (OSError, subprocess.SubprocessError) as e:
                c.last_error = str(e)
