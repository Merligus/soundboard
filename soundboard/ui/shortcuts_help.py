"""The keyboard shortcuts panel.

Reads the **live** bindings rather than a hardcoded table: in-app keys come from
the `QAction`/`QAbstractButton` objects themselves, and global hotkeys come from
the hotkey manager, which in turn reports what KDE actually assigned. A static
list would drift the first time a shortcut changed — and global hotkeys are
reassignable from System Settings, entirely outside this app's control.

`F1` would be the conventional key for this, but it is bound to pad-01 and, under
the portal backend, is *consumed* — so it can never reach the app. `Ctrl+?` and
the toolbar entry are the way in.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton, QDialog, QDialogButtonBox, QFrame, QGridLayout, QLabel,
    QScrollArea, QVBoxLayout, QWidget,
)

from ..hotkeys.base import Slot
from ..hotkeys.triggers import pretty
from .metrics import LARGE, MEDIUM, SMALL, metrics


def _seq(obj) -> str:
    """A readable shortcut for an action or button, or '' if it has none."""
    if isinstance(obj, QAction):
        s = obj.shortcut()
    elif isinstance(obj, QAbstractButton):
        s = obj.shortcut()
    else:
        return ""
    if s.isEmpty():
        return ""
    # PortableText, not NativeText: the system locale here is pt_BR and
    # NativeText would render "Ctrl" and friends in Portuguese inside an
    # otherwise-English UI.
    return s.toString(QKeySequence.SequenceFormat.PortableText)


class ShortcutsHelp(QDialog):
    """A read-only summary of every binding, gathered from live objects."""

    def __init__(self, window, parent=None):
        super().__init__(parent or window)
        self.setWindowTitle("Keyboard Shortcuts")
        self.resize(metrics.gu(30), metrics.gu(31))
        self._window = window

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget(scroll)
        self._lay = QVBoxLayout(body)
        self._lay.setContentsMargins(LARGE * 2, LARGE, LARGE * 2, LARGE)
        self._lay.setSpacing(LARGE)
        self._populate()
        self._lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        box.rejected.connect(self.reject)
        box.setContentsMargins(LARGE, MEDIUM, LARGE, MEDIUM)
        outer.addWidget(box)

    # -- content ----------------------------------------------------------
    def _section(self, title: str, rows: list[tuple[str, str]],
                 note: str | None = None) -> None:
        if not rows:
            return
        head = QLabel(title, self)
        f = head.font()
        f.setBold(True)
        head.setFont(f)
        self._lay.addWidget(head)

        if note:
            n = QLabel(note, self)
            n.setWordWrap(True)
            n.setEnabled(False)          # reads as secondary without a stylesheet
            self._lay.addWidget(n)

        grid = QWidget(self)
        g = QGridLayout(grid)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(LARGE * 2)
        g.setVerticalSpacing(SMALL)
        g.setColumnStretch(1, 1)
        for r, (keys, what) in enumerate(rows):
            k = QLabel(keys or "—", grid)
            kf = k.font()
            kf.setFamily("monospace")
            k.setFont(kf)
            k.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            k.setMinimumWidth(metrics.gu(7))
            k.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            d = QLabel(what, grid)
            d.setWordWrap(True)
            g.addWidget(k, r, 0)
            g.addWidget(d, r, 1)
        self._lay.addWidget(grid)

        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        self._lay.addWidget(line)

    def _populate(self) -> None:
        w = self._window

        # -- global hotkeys, straight from the backend --------------------
        hk = getattr(w, "hotkeys", None)
        if hk is not None and hk.running:
            from ..audio.speed import SPEEDS

            triggers = hk.triggers
            pads, actions, speeds = [], [], []
            for slot, trig in sorted(triggers.items(), key=lambda kv: kv[0].value):
                label = pretty(trig) if trig else ""
                if slot.is_pad:
                    sound = w.lib.for_slot(slot.value)
                    what = (f"Play “{sound.name}”" if sound
                            else f"Pad {slot.pad_number} (no sound assigned)")
                    pads.append((label, what))
                elif slot.is_speed:
                    i = slot.speed_index
                    rate = SPEEDS[i] if i is not None and i < len(SPEEDS) else "?"
                    marker = "  ← current" if (
                        i is not None and i < len(SPEEDS)
                        and abs(SPEEDS[i] - getattr(w, "_speed", 1.0)) < 1e-9) else ""
                    speeds.append((label, f"Playback speed {rate:g}×{marker}"))
                else:
                    names = {
                        Slot.RECORD_MIC: "Record microphone",
                        Slot.RECORD_OUTPUT: "Record system output",
                        Slot.STOP_ALL: "Stop all sounds",
                        Slot.TOGGLE_ARMED: "Mute / unmute hotkeys",
                        Slot.TOGGLE_OVERLAY:
                            "Show / hide the on-screen overlay",
                    }
                    actions.append((label, names.get(slot, slot.value)))
            consumed = ("These work while any other application has focus, and the "
                        "key does NOT reach that application — that is what makes "
                        "them work in a fullscreen game."
                        if hk.consumes_keys else
                        "These work globally, but the key ALSO reaches the focused "
                        "application.")
            self._section("Global hotkeys — " + ("armed" if hk.armed else "muted"),
                          actions + pads, consumed)
            self._section("Playback speed (global)", speeds,
                          "Changing speed affects every sound, including the pads.")
        else:
            self._section("Global hotkeys", [("", "Not enabled")],
                          "Turn on “Enable Hotkeys” in the toolbar to play sounds "
                          "from inside other applications.")

        # -- main window, read off the real widgets ----------------------
        main_rows = []
        for obj, desc in (
                (getattr(w, "act_new_group", None), "New group"),
                (getattr(w, "act_import", None), "Import sounds"),
                (getattr(w, "act_edit", None), "Edit the selected sound"),
                (getattr(w, "btn_stop", None), "Stop everything"),
        ):
            if obj is not None:
                main_rows.append((_seq(obj), desc))
        main_rows += [
            ("Space", "Preview on your own speakers"),
            ("Enter", "Play as mic (also double-click)"),
            ("Del", "Remove from library (keeps the file)"),
            ("Shift+Del", "Delete the file from disk"),
            ("F2", "Rename (a sound, or the selected group)"),
        ]
        sort = getattr(getattr(w, "lib", None), "sort_mode", None)
        if sort is not None:
            main_rows.append(
                ("Click a header", f"Sort the list — currently {sort.label}"))
        self._section("Main window", main_rows,
                      "Right-click the list or its header for “Sort by”. "
                      "Clicking the active column again reverses it.")

        # -- editor -------------------------------------------------------
        self._section("Waveform editor", [
            ("Space", "Play all"),
            ("Del", "Delete the selection"),
            ("Ctrl+Shift+X", "Crop to the selection"),
            ("Ctrl+Z", "Undo"),
            ("Ctrl+Shift+Z", "Redo"),
            ("Ctrl+S", "Save"),
            ("Ctrl++ / Ctrl+-", "Zoom in / out"),
            ("Ctrl+0", "Fit the whole sound"),
            ("Ctrl+Wheel", "Zoom around the pointer"),
            ("Double-click", "Select everything"),
        ], "Drag to select. Selection edges can be grabbed and moved.")
