"""Parent side of the overlay: owns the HUD process and feeds it state.

The HUD lives in a separate process because `useLayerShell()` is process-global
(see `hud.py`). That makes the boundary a pipe rather than a function call, so
the protocol is deliberately trivial: one JSON object per line, carrying the
*complete* state every time. No incremental updates, no acknowledgements, no
sequence numbers — a dropped message is corrected by the next one, and the HUD
can be restarted at any point without resynchronising anything.

The child is killed on exit and inherits nothing that could keep it alive: a
HUD stranded on top of every window with no visible owner would be a genuinely
bad failure, so it also quits by itself when stdin closes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys


class OverlayController:
    """Starts, feeds and stops the HUD process. Safe to call when it is off."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self.error: str | None = None

    # -- lifecycle --------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> bool:
        if self.running:
            return True
        self.error = None
        root = os.fspath(_project_root())
        env = dict(os.environ)
        env["PYTHONPATH"] = (root + os.pathsep + env["PYTHONPATH"]
                             if env.get("PYTHONPATH") else root)
        try:
            self._proc = subprocess.Popen(
                [sys.executable, "-m", "soundboard.overlay"],
                stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, cwd=root, text=True, bufsize=1,
                start_new_session=False,
            )
        except OSError as e:
            self._proc = None
            self.error = f"could not start the overlay process: {e}"
            return False

        # A child that cannot use layer-shell exits immediately. Without this
        # check the first write lands in the pipe buffer and *succeeds*, so the
        # HUD would simply never appear with nothing said about why.
        if self._proc.poll() is not None or _died_within(self._proc, 0.25):
            self.error = self._drain_stderr() or (
                "the overlay process exited immediately")
            self._proc = None
            return False
        return True

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()          # the child exits on EOF
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    # -- state ------------------------------------------------------------
    def push(self, lines: list[str], corner: str, opacity: float,
             visible: bool) -> bool:
        """Send the whole state. Starts the child on demand, stops it when
        the HUD is hidden so nothing lingers."""
        if not visible:
            if self.running:
                self.stop()
            return True
        if not self.running and not self.start():
            return False
        return self._send({"type": "state", "lines": lines, "corner": corner,
                           "opacity": opacity, "visible": True})

    def _send(self, payload: dict) -> bool:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
            return True
        except (BrokenPipeError, ValueError, OSError):
            # The child died — surface why, if it said anything.
            self.error = self._drain_stderr() or "the overlay process stopped"
            self._proc = None
            return False

    def _drain_stderr(self) -> str:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return ""
        try:
            proc.stderr.flush()
        except (OSError, ValueError):
            pass
        try:
            os.set_blocking(proc.stderr.fileno(), False)
            return (proc.stderr.read() or "").strip()
        except (OSError, ValueError):
            return ""


def _died_within(proc, seconds: float) -> bool:
    """True if the child exits inside `seconds`. Costs that wait only on the
    failure path — a healthy child makes this return False immediately."""
    try:
        proc.wait(timeout=seconds)
        return True
    except subprocess.TimeoutExpired:
        return False
    except (OSError, ValueError):
        return True


def _project_root():
    from pathlib import Path
    return Path(__file__).resolve().parents[2]
