"""The main window.

Working: persistent library with groups, import (copy or reference), play locally
or into the virtual microphone, per-sound speed, record mic/output straight into
the editor, remove/delete, and virtual-mic health.

Not here yet: global hotkeys wired to pads (the portal backend is proven in
spikes but not yet driving the app), and a settings page — see docs/TODO.md.

Styling rules held to throughout: no `setStyleSheet`, no `setStyle`, sizes from
`metrics`, icons through `icons.themed` so a theme change repaints them.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QSlider,
    QSplitter, QToolBar, QToolButton, QVBoxLayout, QWidget, QWidgetAction,
)

from .. import paths
from ..settings import MIN_OPACITY as OV_MIN_OPACITY
from ..audio import devices as dv
from ..audio.decode import DecodeError, export
from ..audio.engine import AudioEngine, Dest
from ..audio.format import AudioBuffer
from ..audio.speed import SPEEDS
from ..library import store
from ..library.model import ALL_SOUNDS, RECENT, UNGROUPED, Library
from ..routing.plan import BUS_NAME, RoutingSettings
from ..routing.supervisor import VirtualMic, orphaned_nodes
from . import icons as ic
from .group_sidebar import GroupSidebar
from .metrics import LARGE, MEDIUM, SMALL, metrics
from .sound_list import SoundList


class SpeedSelector(QWidget):
    """Eight autoRaise toggles in a sunken frame — reads as a native segmented
    control under Breeze, with no custom painting.

    In-app shortcuts match the global ones (`Ctrl+Alt+1..8`) so the same keys
    work whether or not the window has focus, and there is only one thing to
    remember.
    """

    def __init__(self, on_change, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QButtonGroup, QFrame, QMenu
        from ..audio.speed import speed_label
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._value = 1.0
        self._on_change = on_change
        self._compact = False

        # -- expanded: a segmented control -------------------------------
        self._frame = QFrame(self)
        self._frame.setFrameShape(QFrame.Shape.StyledPanel)
        self._frame.setFrameShadow(QFrame.Shadow.Sunken)
        lay = QHBoxLayout(self._frame)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(1)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QToolButton] = []
        for i, s in enumerate(SPEEDS):
            b = QToolButton(self._frame)
            b.setText(speed_label(s))
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setChecked(abs(s - 1.0) < 1e-9)
            b.setToolTip(f"Play at {s:g}× — pitch changes, like a tape "
                         f"(Ctrl+Alt+{i + 1}, works globally)")
            b.clicked.connect(lambda _c, sp=s: self._pick(sp))
            self._group.addButton(b)
            lay.addWidget(b)
            self._buttons.append(b)
        outer.addWidget(self._frame)

        # -- compact: one button with a menu -----------------------------
        # Eight segments need ~325 px, which overflows the transport bar below
        # about 1120 px of window. Collapsing keeps every speed reachable
        # instead of letting the bar clip.
        self._compact_btn = QToolButton(self)
        self._compact_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._compact_btn.setToolTip("Playback speed (Ctrl+Alt+1…8)")
        menu = QMenu(self._compact_btn)
        self._menu_actions = []
        for i, s in enumerate(SPEEDS):
            act = menu.addAction(f"{speed_label(s)}\tCtrl+Alt+{i + 1}")
            act.setCheckable(True)
            act.setChecked(abs(s - 1.0) < 1e-9)
            act.triggered.connect(lambda _c=False, sp=s: self._pick(sp))
            self._menu_actions.append(act)
        self._compact_btn.setMenu(menu)
        self._compact_btn.setVisible(False)
        outer.addWidget(self._compact_btn)

        # The shortcuts live on the widget, not the buttons, so they keep
        # working in compact mode where the buttons are hidden.
        for i, s in enumerate(SPEEDS):
            act = QAction(self)
            act.setShortcut(QKeySequence(f"Ctrl+Alt+{i + 1}"))
            act.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            act.triggered.connect(lambda _c=False, sp=s: self._pick(sp))
            self.addAction(act)
        self._sync_label()

    def _pick(self, speed: float) -> None:
        self._value = speed
        self._sync_checked()
        self._on_change(speed)

    def set_index(self, index: int) -> None:
        """Select by position — used by the global hotkeys."""
        if 0 <= index < len(SPEEDS):
            self._pick(SPEEDS[index])

    def set_compact(self, compact: bool) -> None:
        if compact == self._compact:
            return
        self._compact = compact
        self._frame.setVisible(not compact)
        self._compact_btn.setVisible(compact)
        self._sync_label()

    @property
    def compact(self) -> bool:
        return self._compact

    def _sync_label(self) -> None:
        from ..audio.speed import speed_label
        self._compact_btn.setText(f"Speed {speed_label(self._value)}")

    def _sync_checked(self) -> None:
        for b, s in zip(self._buttons, SPEEDS):
            b.setChecked(abs(s - self._value) < 1e-9)
        for a, s in zip(self._menu_actions, SPEEDS):
            a.setChecked(abs(s - self._value) < 1e-9)
        self._sync_label()

    def value(self) -> float:
        return self._value


class VolumeSlider(QWidget):
    """Mute toggle + slider + percent, on Plasma's cubic curve."""

    def __init__(self, label: str, on_change, initial: int = 100, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(SMALL)
        self._muted = False
        self._pct = initial
        self._on_change = on_change

        cap = QLabel(label, self)
        self._btn = QToolButton(self)
        self._btn.setAutoRaise(True)
        self._btn.setCheckable(True)
        self._btn.setToolTip("Mute")
        ic.icons.themed(self._btn, "audio-volume-high")
        self._btn.toggled.connect(self._on_mute)
        self._slider = QSlider(Qt.Orientation.Horizontal, self)
        self._slider.setRange(0, 100)
        self._slider.setValue(initial)
        self._slider.setFixedWidth(metrics.gu(5))
        self._slider.valueChanged.connect(self._on_value)
        self._pctlabel = QLabel(f"{initial}%", self)
        self._pctlabel.setMinimumWidth(metrics.gu(2.2))
        self._pctlabel.setAlignment(Qt.AlignmentFlag.AlignRight
                                   | Qt.AlignmentFlag.AlignVCenter)
        for w in (cap, self._btn, self._slider, self._pctlabel):
            lay.addWidget(w)

    def _on_mute(self, muted: bool) -> None:
        self._muted = muted
        ic.icons.themed(self._btn,
                        "audio-volume-muted" if muted else "audio-volume-high")
        self._slider.setEnabled(not muted)
        self._on_change(self.gain())

    def _on_value(self, v: int) -> None:
        self._pct = v
        self._pctlabel.setText(f"{v}%")
        self._on_change(self.gain())

    def gain(self) -> float:
        from ..audio.dsp import ui_percent_to_gain
        return 0.0 if self._muted else ui_percent_to_gain(self._pct)


class OpacitySlider(QWidget):
    """Opacity control shaped like the mixer's volume strip.

    Lives inside a `QMenu` via `QWidgetAction`, which keeps the growing pile of
    overlay settings behind one toolbar button instead of spreading across the
    toolbar. Percentage steps were a row of checkable menu items before; a
    slider is the right control for a continuous value, and reads the same as
    the volume sliders next door.
    """

    def __init__(self, initial: float, on_preview, on_commit, parent=None):
        super().__init__(parent)
        self._on_preview = on_preview
        self._on_commit = on_commit

        lay = QHBoxLayout(self)
        lay.setContentsMargins(LARGE, SMALL, LARGE, SMALL)
        lay.setSpacing(SMALL)

        cap = QLabel("Opacity", self)
        self._slider = QSlider(Qt.Orientation.Horizontal, self)
        # Never reaches 0: an invisible HUD looks like a broken one, and the
        # user would have no way to find it again to turn it back up.
        self._slider.setRange(int(OV_MIN_OPACITY * 100), 100)
        self._slider.setValue(int(round(initial * 100)))
        self._slider.setFixedWidth(metrics.gu(8))
        self._slider.valueChanged.connect(self._on_value)
        self._slider.sliderReleased.connect(self._commit)
        self._pct = QLabel(f"{int(round(initial * 100))}%", self)
        self._pct.setMinimumWidth(metrics.gu(2.2))
        self._pct.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
        for w in (cap, self._slider, self._pct):
            lay.addWidget(w)

    def _on_value(self, v: int) -> None:
        self._pct.setText(f"{v}%")
        self._on_preview(v / 100.0)
        if not self._slider.isSliderDown():
            # Keyboard / wheel adjustment never emits sliderReleased.
            self._commit()

    def _commit(self) -> None:
        self._on_commit(self._slider.value() / 100.0)

    def set_value(self, opacity: float) -> None:
        blocked = self._slider.blockSignals(True)
        self._slider.setValue(int(round(opacity * 100)))
        self._slider.blockSignals(blocked)
        self._pct.setText(f"{int(round(opacity * 100))}%")


class MainWindow(QMainWindow):
    #: Emitted from the hotkey thread; queued delivery marshals it to the GUI
    #: thread, which is the only place a QWidget may be touched.
    speed_index_changed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Soundboard")
        self.resize(1040, 660)
        self.setMinimumSize(860, 540)

        self.engine = AudioEngine()
        self.vmic = VirtualMic()
        self.lib = store.load()
        self._editor = None
        self._recording_kind: str | None = None
        self._dirty = False
        #: Global playback speed from the toolbar selector; applies to hotkeys too.
        self._speed = 1.0
        self._warned_default_sink = False

        from .. import settings as settings_mod
        from ..overlay.controller import OverlayController
        self._settings_mod = settings_mod
        self.settings = settings_mod.load()
        self.overlay = OverlayController()

        from ..hotkeys.manager import HotkeyManager
        self.hotkeys = HotkeyManager(self)
        self.hotkeys.set_pad_handler(self._fire_pad)
        self.hotkeys.set_speed_handler(self._set_speed_index)
        self.speed_index_changed.connect(self._apply_speed_index_ui)
        self.hotkeys.slot_fired.connect(self._on_slot_fired)
        self.hotkeys.state_changed.connect(self._sync_hotkey_label)

        self._build_toolbars()
        self._build_central()
        self._build_timers()

        self.engine.start(mic_bus=False)
        self._refresh_devices()
        self._report_missing()
        self._check_orphans()
        # Restore the HUD if it was on screen last time.
        if self.settings.overlay.visible:
            self._push_overlay()

    # -- construction -----------------------------------------------------
    def _build_toolbars(self) -> None:
        tb = QToolBar("main", self)
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        self.act_new_group = QAction("New Group", self)
        self.act_new_group.setShortcut(QKeySequence("Ctrl+Shift+N"))
        ic.icons.themed(self.act_new_group, "folder-new", self.act_new_group.setIcon)
        self.act_new_group.triggered.connect(self._new_group)
        tb.addAction(self.act_new_group)

        self.act_import = QAction("Import Sounds…", self)
        self.act_import.setShortcut(QKeySequence("Ctrl+I"))
        ic.icons.themed(self.act_import, "document-import", self.act_import.setIcon)
        self.act_import.triggered.connect(self._import)
        tb.addAction(self.act_import)

        self.act_edit = QAction("Edit…", self)
        self.act_edit.setShortcut(QKeySequence("Ctrl+E"))
        self.act_edit.setToolTip("Open the selected sound in the waveform editor")
        ic.icons.themed(self.act_edit, "document-edit", self.act_edit.setIcon)
        self.act_edit.triggered.connect(self._edit_selected)
        tb.addAction(self.act_edit)

        tb.addSeparator()
        spacer = QWidget(self)
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding,
                             spacer.sizePolicy().verticalPolicy().Preferred)
        tb.addWidget(spacer)

        self.act_hotkeys = QAction("Enable Hotkeys", self)
        self.act_hotkeys.setCheckable(True)
        ic.icons.themed(self.act_hotkeys, "input-keyboard", self.act_hotkeys.setIcon)
        self.act_hotkeys.setToolTip(
            "Register F1–F12, Caps Lock and the Ctrl+Alt keys with KDE so they work while "
            "another app has focus.\nKDE will ask for permission the first time.")
        self.act_hotkeys.toggled.connect(self._toggle_hotkeys)
        tb.addAction(self.act_hotkeys)

        self.act_fix_hotkeys = QAction("Fix Hotkeys…", self)
        self.act_fix_hotkeys.setToolTip(
            "Open KDE's own shortcut editor for Soundboard.\nUse this if a key "
            "shows as unassigned — re-registering cannot fix that, only KDE can.")
        ic.icons.themed(self.act_fix_hotkeys, "configure",
                        self.act_fix_hotkeys.setIcon)
        self.act_fix_hotkeys.triggered.connect(self._fix_hotkeys)
        tb.addAction(self.act_fix_hotkeys)

        # F1 would be conventional, but it is pad-01 and the portal *consumes*
        # it, so it can never reach this app.
        self.act_help = QAction("Shortcuts", self)
        self.act_help.setShortcut(QKeySequence("Ctrl+?"))
        self.act_help.setToolTip("Show every keyboard shortcut (Ctrl+?)")
        ic.icons.themed(self.act_help, "help-about", self.act_help.setIcon)
        self.act_help.triggered.connect(self._show_shortcuts)
        tb.addAction(self.act_help)

        self._build_overlay_button(tb)

        self.act_vmic = QAction("Enable Virtual Mic", self)
        self.act_vmic.setCheckable(True)
        ic.icons.themed(self.act_vmic, "audio-input-microphone", self.act_vmic.setIcon)
        self.act_vmic.setToolTip(
            "Create a 'Soundboard Virtual Microphone' other apps can select")
        self.act_vmic.toggled.connect(self._toggle_vmic)
        tb.addAction(self.act_vmic)

        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)

        rb = QToolBar("record", self)
        rb.setMovable(False)
        rb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        rb.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, rb)

        self.btn_rec_mic = QToolButton(self)
        self.btn_rec_mic.setText("Record Mic")
        self.btn_rec_mic.setCheckable(True)
        self.btn_rec_mic.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        ic.icons.themed(self.btn_rec_mic, "media-record")
        self.btn_rec_mic.toggled.connect(lambda on: self._toggle_record("mic", on))
        rb.addWidget(self.btn_rec_mic)

        self.btn_rec_out = QToolButton(self)
        self.btn_rec_out.setText("Record Output")
        self.btn_rec_out.setCheckable(True)
        self.btn_rec_out.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        ic.icons.themed(self.btn_rec_out, "media-record")
        self.btn_rec_out.setToolTip("Record whatever is playing on your speakers")
        self.btn_rec_out.toggled.connect(lambda on: self._toggle_record("output", on))
        rb.addWidget(self.btn_rec_out)

        self.lbl_rec = QLabel("  00:00.0  ", self)
        rb.addWidget(self.lbl_rec)
        self.meter = QProgressBar(self)
        self.meter.setRange(0, 100)
        self.meter.setTextVisible(False)
        self.meter.setFixedSize(metrics.gu(4), metrics.gu(0.6))
        rb.addWidget(self.meter)

        rb.addSeparator()
        rb.addWidget(QLabel(" Mic: ", self))
        self.combo_mic = QComboBox(self)
        self.combo_mic.setFixedWidth(metrics.gu(12))
        rb.addWidget(self.combo_mic)
        rb.addWidget(QLabel("  Capture: ", self))
        self.combo_out = QComboBox(self)
        self.combo_out.setFixedWidth(metrics.gu(12))
        rb.addWidget(self.combo_out)

        spacer2 = QWidget(self)
        spacer2.setSizePolicy(spacer2.sizePolicy().horizontalPolicy().Expanding,
                              spacer2.sizePolicy().verticalPolicy().Preferred)
        rb.addWidget(spacer2)
        self.lbl_mic_warn = QLabel("", self)
        self.lbl_mic_warn.setVisible(False)
        rb.addWidget(self.lbl_mic_warn)
        rb.addWidget(QLabel("  ", self))
        self.lbl_hotkeys = QLabel("Hotkeys: off", self)
        rb.addWidget(self.lbl_hotkeys)
        rb.addWidget(QLabel("   ", self))
        self.lbl_vmic = QLabel("Virtual mic: disabled", self)
        rb.addWidget(self.lbl_vmic)

    def _build_central(self) -> None:
        central = QWidget(self)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.banner = QLabel("", central)
        self.banner.setWordWrap(True)
        self.banner.setContentsMargins(LARGE, MEDIUM, LARGE, MEDIUM)
        self.banner.setVisible(False)
        outer.addWidget(self.banner)

        split = QSplitter(Qt.Orientation.Horizontal, central)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        self.sidebar = GroupSidebar(self.lib, split)
        self.list = SoundList(self.lib, split)
        split.addWidget(self.sidebar)
        split.addWidget(self.list)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([metrics.gu(11), metrics.gu(40)])
        outer.addWidget(split, 1)

        self.sidebar.group_selected.connect(self.list.show_group)
        self.sidebar.group_selected.connect(lambda _gid: self._push_overlay())
        self.sidebar.new_group_requested.connect(self._new_group)
        self.sidebar.remove_group_requested.connect(self._remove_group)
        self.sidebar.group_renamed.connect(self._rename_group)
        self.sidebar.sounds_dropped.connect(self._move_sounds)

        self.list.play_local.connect(lambda sid: self._play(sid, Dest.LOCAL))
        self.list.play_mic.connect(lambda sid: self._play(sid, Dest.MIC))
        self.list.edit_requested.connect(self._edit_sound)
        self.list.remove_requested.connect(self._remove_sounds)
        self.list.rename_requested.connect(self._rename_sound)
        self.list.move_requested.connect(self._move_sounds)
        self.list.assign_slot_requested.connect(self._assign_slot)
        self.list.files_dropped.connect(self._import_paths)
        # The sort lives in the library file, so it only needs marking dirty —
        # the debounced save does the rest.
        self.list.sort_changed.connect(self._touch)
        self.list.show_group(ALL_SOUNDS)

        bar = QWidget(central)
        blay = QHBoxLayout(bar)
        blay.setContentsMargins(LARGE, MEDIUM, LARGE, MEDIUM)
        blay.setSpacing(LARGE)

        self.btn_preview = QPushButton("Preview", bar)
        ic.icons.themed(self.btn_preview, "media-playback-start")
        self.btn_preview.setToolTip("Play only on your speakers (Space)")
        self.btn_preview.clicked.connect(
            lambda: self._play(self.list.current_id(), Dest.LOCAL))
        blay.addWidget(self.btn_preview)

        self.btn_as_mic = QPushButton("Play as Mic", bar)
        ic.icons.themed(self.btn_as_mic, "audio-input-microphone")
        self.btn_as_mic.setToolTip("Send into the virtual mic so other apps hear it "
                                  "(Enter, or double-click)")
        self.btn_as_mic.clicked.connect(
            lambda: self._play(self.list.current_id(), Dest.MIC))
        blay.addWidget(self.btn_as_mic)

        self.btn_stop = QPushButton("Stop", bar)
        ic.icons.themed(self.btn_stop, "media-playback-stop")
        self.btn_stop.setShortcut(QKeySequence(Qt.Key.Key_Slash))
        self.btn_stop.setToolTip("Stop everything ( / )")
        self.btn_stop.clicked.connect(self.engine.stop_all)
        blay.addWidget(self.btn_stop)

        # Local monitoring of what is being sent to the mic. On by default: not
        # hearing your own soundboard is disorienting.
        self.btn_hear = QToolButton(bar)
        self.btn_hear.setText("Hear")
        self.btn_hear.setCheckable(True)
        self.btn_hear.setChecked(True)
        self.btn_hear.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        ic.icons.themed(self.btn_hear, "audio-headphones")
        self.btn_hear.setToolTip(
            "Also play through your own speakers when sending to the virtual mic.\n"
            "Turn off if you only want the other side to hear it.")
        self.btn_hear.toggled.connect(self._on_hear_toggled)
        blay.addWidget(self.btn_hear)

        self.speed = SpeedSelector(self._on_speed_changed, bar)
        blay.addWidget(self.speed)
        self.lbl_voices = QLabel("", bar)
        blay.addWidget(self.lbl_voices)
        blay.addStretch(1)

        self.vol_local = VolumeSlider("Mine", self.engine.set_local_volume, 100, bar)
        blay.addWidget(self.vol_local)
        self.vol_mic = VolumeSlider("Sent", self.engine.set_mic_volume, 100, bar)
        blay.addWidget(self.vol_mic)
        outer.addWidget(bar)
        self.setCentralWidget(central)

    def _build_timers(self) -> None:
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(100)
        self._ui_timer.timeout.connect(self._tick)
        self._ui_timer.start()
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(2000)
        self._health_timer.timeout.connect(self._tick_health)
        self._health_timer.start()
        # Coalesce library writes: an import of 50 files should write once.
        self._save_timer = QTimer(self)
        self._save_timer.setInterval(700)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._flush_library)

    # -- helpers ----------------------------------------------------------
    def _note(self, text: str) -> None:
        self.banner.setText(text)
        self.banner.setVisible(bool(text))

    def _touch(self) -> None:
        """Mark the library dirty and schedule a debounced save."""
        self._dirty = True
        self._save_timer.start()

    def _flush_library(self) -> None:
        if not self._dirty:
            return
        try:
            store.save(self.lib)
            self._dirty = False
        except OSError as e:
            self._note(f"Could not save the library: {e}")

    def _refresh_views(self) -> None:
        self.sidebar.refresh()
        self.list.refresh()
        self._push_overlay()

    def _refresh_devices(self) -> None:
        nodes = dv.enumerate_nodes()
        self.combo_mic.clear()
        for d in dv.sources(nodes):
            if d.is_ours:
                continue
            self.combo_mic.addItem(d.label, d.node_name)
            self.combo_mic.setItemData(self.combo_mic.count() - 1,
                                       f"{d.node_name} ({d.channels}ch)",
                                       Qt.ItemDataRole.ToolTipRole)
        self.combo_out.clear()
        for d in dv.sinks(nodes):
            if d.is_ours:
                continue     # our own bus: recording it would feed back
            self.combo_out.addItem(d.label, d.node_name)
            self.combo_out.setItemData(self.combo_out.count() - 1,
                                       f"{d.node_name} ({d.channels}ch)",
                                       Qt.ItemDataRole.ToolTipRole)
        for combo in (self.combo_mic, self.combo_out):
            for i in range(combo.count()):
                if "(default)" in combo.itemText(i):
                    combo.setCurrentIndex(i)
                    break

    def _report_missing(self) -> None:
        gone = self.lib.missing_sounds
        if gone:
            names = ", ".join(s.name for s in gone[:3])
            more = f" and {len(gone) - 3} more" if len(gone) > 3 else ""
            self._note(f"{len(gone)} sound file(s) are missing ({names}{more}). "
                       "They are marked in the list; remove them with Del.")

    def _check_orphans(self) -> None:
        leftover = orphaned_nodes()
        if leftover:
            self._note("A previous session left virtual mic nodes behind "
                       f"({', '.join(sorted(leftover))}). Enabling the virtual mic "
                       "will clean them up.")

    # -- groups -----------------------------------------------------------
    def _new_group(self) -> None:
        name, ok = QInputDialog.getText(self, "New group", "Group name:")
        if ok and name.strip():
            g = self.lib.add_group(name)
            self._touch()
            self._refresh_views()
            self.sidebar._select(g.id)

    def _rename_group(self, gid: str, name: str) -> None:
        if self.lib.rename_group(gid, name):
            self._touch()
            self._refresh_views()

    def _remove_group(self, gid: str) -> None:
        g = self.lib.group(gid)
        if g is None:
            return
        n = self.lib.count_in(gid)
        msg = (f"Delete the group “{g.name}”?"
               + (f"\n\nIts {n} sound(s) are kept and become Ungrouped."
                  if n else ""))
        if QMessageBox.question(self, "Delete group", msg,
                                QMessageBox.StandardButton.Yes
                                | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel
                                ) != QMessageBox.StandardButton.Yes:
            return
        self.lib.remove_group(gid)
        self._touch()
        self.sidebar._current = ALL_SOUNDS
        self._refresh_views()

    def _move_sounds(self, ids: list[str], gid: str) -> None:
        n = self.lib.move_to_group(ids, gid or None)
        if n:
            self._touch()
            self._refresh_views()
            target = self.lib.group(gid)
            self._note(f"Moved {n} sound(s) to "
                       f"{target.name if target else 'Ungrouped'}.")

    # -- import / remove --------------------------------------------------
    def _import(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Import sounds", str(Path.home()),
            "Audio (*.wav *.mp3 *.flac *.ogg *.opus *.m4a *.aac *.wma *.aiff *.webm);;"
            "All files (*)")
        self._import_paths(files)

    def _import_paths(self, files: list[str]) -> None:
        if not files:
            return
        gid = self.sidebar.current_group
        target = None if gid in (ALL_SOUNDS, RECENT, UNGROUPED) else gid
        added, failed = 0, []
        for f in files:
            try:
                store.import_file(self.lib, Path(f), group_id=target, copy=True)
                added += 1
            except DecodeError as e:
                failed.append(f"{Path(f).name}: {e}")
        if added:
            self._touch()
            self._refresh_views()
        where = self.lib.group(target).name if target else "the library"
        msg = f"Imported {added} sound(s) into {where}." if added else ""
        if failed:
            msg += ("  Could not import: " + "; ".join(failed[:2])
                    + (f" (+{len(failed) - 2} more)" if len(failed) > 2 else ""))
        self._note(msg)

    def _remove_sounds(self, ids: list[str], delete_files: bool) -> None:
        if not ids:
            return
        names = [s.name for s in (self.lib.sound(i) for i in ids) if s]
        if not names:
            return
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more"
                                       if len(names) > 3 else "")
        if delete_files:
            ok = QMessageBox.question(
                self, "Delete files from disk?",
                f"Permanently delete {len(names)} audio file(s) from disk?\n\n{shown}"
                "\n\nThis cannot be undone. Files stored outside the library "
                "folder are left alone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ok != QMessageBox.StandardButton.Yes:
                return

        for sid in ids:
            s = self.lib.sound(sid)
            if s is not None and s.slot:
                self.lib.assign_slot(sid, None)
        removed, errors = store.remove(self.lib, ids, delete_files=delete_files)
        self._touch()
        self._refresh_views()
        verb = "Deleted" if delete_files else "Removed"
        msg = f"{verb} {removed} sound(s)."
        if not delete_files:
            msg += "  The audio files are still on disk."
        if errors:
            msg += "  " + "; ".join(errors[:2])
        self._note(msg)

    def _rename_sound(self, sid: str, name: str) -> None:
        s = self.lib.sound(sid)
        if s is not None and name != s.name:
            s.name = name
            self._touch()
            self.sidebar.refresh()

    def _assign_slot(self, sid: str) -> None:
        s = self.lib.sound(sid)
        if s is None:
            return
        options = ["(none)"] + [f"F{i}" for i in range(1, 13)]
        current = 0 if not s.slot else options.index(
            f"F{int(s.slot.split('-')[1])}") if s.slot.startswith("pad-") else 0
        pick, ok = QInputDialog.getItem(
            self, "Assign hotkey", f"Pad for “{s.name}”:", options, current, False)
        if not ok:
            return
        slot = None if pick == "(none)" else f"pad-{int(pick[1:]):02d}"
        self.lib.assign_slot(sid, slot)
        self._touch()
        self._refresh_views()
        if slot:
            self._note(f"“{s.name}” is bound to {pick}. Global hotkeys are not wired "
                       "into the app yet — the binding is saved for when they are.")

    # -- playback ---------------------------------------------------------
    def _on_hear_toggled(self, on: bool) -> None:
        self.engine.hear_what_i_send = on
        self._note("You will hear what you send." if on else
                   "Sounds sent to the mic will no longer play on your speakers.")

    def _on_speed_changed(self, speed: float) -> None:
        """The selector is a GLOBAL playback speed, applied to hotkeys too.

        It used to write only to the selected sound, so pressing F7 played at
        that sound's stored speed (1.0 by default) and the selector looked
        broken. A speed picked in the toolbar now applies to everything.
        """
        self._speed = speed
        # Render the variants ahead of time. `engine.fire` only *peeks* for a
        # rendered variant and falls back to 1.0x rather than blocking a
        # keypress — so without warming, a pad would always play at 1x.
        self._warm_speed_variants(speed)

    def _warm_speed_variants(self, speed: float) -> None:
        if abs(speed - 1.0) < 1e-9:
            return
        bound = [s for s in self.lib.sounds if s.slot and not s.missing]
        if not bound:
            return

        def render():
            for s in bound:
                try:
                    buf = store.ensure_loaded(s)
                    self.engine.speeds.get(buf, speed, s.preserve_pitch)
                except Exception:      # noqa: BLE001
                    continue

        from PySide6.QtCore import QThreadPool, QRunnable

        class _Job(QRunnable):
            def run(self_inner):
                render()

        QThreadPool.globalInstance().start(_Job())

    def _play(self, sid: str | None, dest: Dest) -> None:
        if not sid:
            self._note("Select a sound first.")
            return
        s = self.lib.sound(sid)
        if s is None:
            return
        if s.missing:
            self._note(f"“{s.name}” is missing from disk ({s.path}).")
            return
        if dest & Dest.MIC and not self.vmic.is_healthy():
            # Play it locally anyway. Refusing to make ANY sound made both
            # "Play as Mic" and double-click look broken when the virtual mic
            # happened to be off — the user could not tell the difference
            # between "not sent" and "not working".
            dest = Dest.LOCAL
            self._note("Playing on your speakers only — the virtual mic is off, "
                       "so other apps are not hearing this. Enable it above to send.")
        try:
            buf = store.ensure_loaded(s)
        except DecodeError as e:
            self._note(f"Could not decode “{s.name}”: {e}")
            return
        speed = self._speed
        if speed != 1.0:
            # On the GUI thread it is fine to render synchronously.
            self.engine.speeds.get(buf, speed, s.preserve_pitch)
        self.engine.fire(buf, key=s.id, dest=dest, gain=s.gain, speed=speed,
                         preserve_pitch=s.preserve_pitch, retrigger=s.retrigger)

    # -- editor -----------------------------------------------------------
    def _edit_selected(self) -> None:
        self._edit_sound(self.list.current_id())

    def _edit_sound(self, sid: str | None) -> None:
        if not sid:
            self._note("Select a sound to edit.")
            return
        s = self.lib.sound(sid)
        if s is None:
            return
        if s.missing:
            self._note(f"“{s.name}” is missing from disk.")
            return
        try:
            buf = store.ensure_loaded(s)
        except DecodeError as e:
            self._note(f"Could not decode “{s.name}”: {e}")
            return
        self._open_editor(buf.copy(), s.name, source_path=s.path)

    def _open_editor(self, buf: AudioBuffer, name: str,
                     source_path: Path | None = None) -> None:
        from .editor.editor_window import EditorWindow
        ed = EditorWindow(buf, self.engine, name, source_path=source_path, parent=self)
        ed.saved.connect(self._on_editor_saved)
        # Hold a reference: a shown QDialog with no Python reference can be
        # garbage-collected out from under the user.
        self._editor = ed
        ed.show()
        self._note(f"Editing “{name}” — {buf.seconds:.1f}s. "
                   "Nothing is written until you press Save.")

    def _on_editor_saved(self, path: Path, buf: AudioBuffer, name: str) -> None:
        gid = self.sidebar.current_group
        target = None if gid in (ALL_SOUNDS, RECENT, UNGROUPED) else gid
        existed = self.lib.by_path(path) is not None
        store.adopt_buffer(self.lib, buf, path, name, group_id=target)
        self._touch()
        self._refresh_views()
        self._note(f"{'Updated' if existed else 'Saved'} {path.name} "
                   f"({buf.seconds:.1f}s, peak {buf.peak():.2f}).")

    # -- recording --------------------------------------------------------
    def _toggle_record(self, kind: str, on: bool) -> None:
        other = self.btn_rec_out if kind == "mic" else self.btn_rec_mic
        if not on:
            if self._recording_kind == kind:
                self._finish_recording()
            other.setEnabled(True)
            return
        target = (self.combo_mic.currentData() if kind == "mic"
                  else self.combo_out.currentData())
        if not target:
            self._note(f"No {'microphone' if kind == 'mic' else 'output device'} "
                       "available.")
            (self.btn_rec_mic if kind == "mic" else self.btn_rec_out).setChecked(False)
            return
        paths.recovery_dir().mkdir(parents=True, exist_ok=True)
        err = self.engine.start_recording(
            target, recovery=paths.recovery_dir() / f"recovery-{kind}.wav")
        if err:
            self._note(f"Recording failed: {err}")
            (self.btn_rec_mic if kind == "mic" else self.btn_rec_out).setChecked(False)
            return
        self._recording_kind = kind
        other.setEnabled(False)
        if kind == "output":
            self._note("Recording your speakers. Previewing a sound now would land "
                       "in the recording.")

    def _finish_recording(self) -> None:
        kind = self._recording_kind
        self._recording_kind = None
        buf = self.engine.stop_recording()
        if buf is None or buf.frames == 0:
            self._note("Nothing was captured.")
            return
        from datetime import datetime
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"{kind}-{stamp}"
        # Write the take immediately so a crash in the editor cannot lose it,
        # then edit that file in place.
        paths.recordings_dir().mkdir(parents=True, exist_ok=True)
        path = paths.recordings_dir() / f"{name}.wav"
        try:
            export(buf, path, "wav24")
        except Exception as e:
            self._note(f"Could not save the recording: {e}")
            return
        self._open_editor(buf, name, source_path=path)

    # -- layout -----------------------------------------------------------
    #: Collapse below this window width, expand above the upper bound. The gap
    #: is hysteresis: a single threshold makes the control flip back and forth
    #: while the user drags a resize handle.
    _SPEED_COMPACT_BELOW = 1120
    _SPEED_EXPAND_ABOVE = 1180

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        w = self.width()
        if not self.speed.compact and w < self._SPEED_COMPACT_BELOW:
            self.speed.set_compact(True)
        elif self.speed.compact and w > self._SPEED_EXPAND_ABOVE:
            self.speed.set_compact(False)

    # -- help -------------------------------------------------------------
    def _show_shortcuts(self) -> None:
        from .shortcuts_help import ShortcutsHelp
        # Rebuilt each time rather than cached, so it reflects the bindings and
        # pad assignments as they are right now.
        dlg = ShortcutsHelp(self, self)
        dlg.exec()

    # -- hotkeys ----------------------------------------------------------
    def _toggle_hotkeys(self, on: bool) -> None:
        from ..hotkeys.base import Backend, Slot
        if not on:
            self.hotkeys.stop()
            self._sync_hotkey_label()
            self._note("Hotkeys released — F1–F12 go back to your other apps.")
            return

        self.hotkeys.set_handler(Slot.STOP_ALL, self.engine.stop_all)
        self.hotkeys.set_handler(
            Slot.RECORD_MIC, lambda: self.btn_rec_mic.toggle())
        self.hotkeys.set_handler(
            Slot.RECORD_OUTPUT, lambda: self.btn_rec_out.toggle())

        self._note("Waiting for KDE's permission dialog — approve it to enable "
                   "hotkeys. It may open behind this window.")
        QApplication.processEvents()
        ok = self.hotkeys.start(Backend.PORTAL)
        self._sync_hotkey_label()
        if not ok:
            self.act_hotkeys.setChecked(False)
            self._note(f"Hotkeys could not start: {self.hotkeys.error}")
            return
        if self.hotkeys.error:
            # Started, but KDE bound no keys — a previously-dismissed dialog is
            # remembered and re-binding silently changes nothing.
            self._note(f"Hotkeys: {self.hotkeys.error}. "
                       "Use “Fix Hotkeys…” to open KDE's shortcut editor.")
            return
        bound = [f"{s.value}={t}" for s, t in self.hotkeys.triggers.items() if t]
        self._note(f"Hotkeys active — {len(bound)} bound. Assign a pad to a sound "
                   "with right-click → Assign Hotkey…, then press it from any app.")

    # -- on-screen overlay ------------------------------------------------
    def _build_overlay_button(self, tb) -> None:
        """A single toolbar button carrying the whole overlay configuration.

        A checkable action plus a menu, rather than a settings page: there are
        exactly three knobs and two of them are one-click choices.
        """
        from ..settings import CORNER_LABELS, CORNERS

        self.act_overlay = QAction("Overlay", self)
        self.act_overlay.setCheckable(True)
        self.act_overlay.setChecked(self.settings.overlay.visible)
        self.act_overlay.setToolTip(
            "Show the current group's hotkeys on top of a fullscreen game "
            "(Ctrl+Alt+O)")
        ic.icons.themed(self.act_overlay, "view-visible", self.act_overlay.setIcon)
        self.act_overlay.toggled.connect(self._set_overlay_visible)

        btn = QToolButton(tb)
        btn.setDefaultAction(self.act_overlay)
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

        menu = QMenu(btn)
        corner_menu = menu.addMenu("Corner")
        self._overlay_corner_actions = {}
        for c in CORNERS:
            act = corner_menu.addAction(
                CORNER_LABELS[c], lambda _=False, v=c: self._set_overlay_corner(v))
            act.setCheckable(True)
            act.setChecked(self.settings.overlay.corner == c)
            self._overlay_corner_actions[c] = act

        menu.addSeparator()
        self.overlay_opacity = OpacitySlider(
            self.settings.overlay.opacity,
            on_preview=self._preview_overlay_opacity,
            on_commit=self._set_overlay_opacity, parent=menu)
        holder = QWidgetAction(menu)
        holder.setDefaultWidget(self.overlay_opacity)
        menu.addAction(holder)

        btn.setMenu(menu)
        tb.addWidget(btn)

    def _save_settings(self) -> None:
        try:
            self._settings_mod.save(self.settings)
        except OSError as e:
            self._note(f"Could not save settings: {e}")

    def _set_overlay_visible(self, on: bool) -> None:
        self.settings.overlay.visible = bool(on)
        self._save_settings()
        self._push_overlay()
        if on and not self.overlay.error:
            n = len(self._overlay_lines())
            if not n:
                self._note("Overlay is on, but no sound in this group has a "
                           "hotkey yet — assign one with right-click → "
                           "Assign Hotkey…")

    def _set_overlay_corner(self, corner: str) -> None:
        self.settings.overlay.corner = corner
        for c, act in self._overlay_corner_actions.items():
            act.setChecked(c == corner)
        self._save_settings()
        self._push_overlay()

    def _preview_overlay_opacity(self, value: float) -> None:
        """Live feedback while dragging — pushed, but not written to disk."""
        self.settings.overlay.opacity = float(value)
        self._push_overlay()

    def _set_overlay_opacity(self, value: float) -> None:
        """Dragging finished. Saving on every tick would be a disk write per
        pixel of slider travel."""
        self.settings.overlay.opacity = float(value)
        self._save_settings()
        self._push_overlay()

    def _overlay_lines(self) -> list[str]:
        from ..overlay.model import lines_for
        return lines_for(self.lib, self.sidebar.current_group)

    def _push_overlay(self) -> None:
        """Send the current state to the HUD process. Cheap and idempotent."""
        ov = self.settings.overlay
        ok = self.overlay.push(self._overlay_lines(), ov.corner, ov.opacity,
                               ov.visible)
        if not ok and self.overlay.error:
            self._note(f"Overlay: {self.overlay.error}")
            self.settings.overlay.visible = False
            self.act_overlay.setChecked(False)

    def _toggle_overlay_from_hotkey(self) -> None:
        """Runs on the GUI thread via `slot_fired` — safe to touch widgets."""
        self.act_overlay.setChecked(not self.act_overlay.isChecked())

    def _set_speed_index(self, index: int) -> None:
        """Global speed hotkey. Runs on the hotkey thread.

        Only touches the widget through a queued signal — a QWidget must not be
        mutated from a non-GUI thread — while the value the audio path reads is
        set immediately so a pad pressed right after picks up the new speed.
        """
        from ..audio.speed import SPEEDS as _S
        if not (0 <= index < len(_S)):
            return
        self._speed = _S[index]
        self._warm_speed_variants(self._speed)
        self.speed_index_changed.emit(index)

    def _apply_speed_index_ui(self, index: int) -> None:
        self.speed.set_index(index)
        self._note(f"Speed {SPEEDS[index]:g}×")

    def _fire_pad(self, pad: int) -> None:
        """Called from the hotkey backend's thread — keep it short."""
        slot = f"pad-{pad:02d}"
        s = self.lib.for_slot(slot)
        if s is None or s.missing:
            return
        try:
            buf = store.ensure_loaded(s)
        except DecodeError:
            return
        dest = Dest.MIC if self.vmic.is_healthy() else Dest.LOCAL
        # Use the global selector, warmed by _on_speed_changed. Never render
        # here: this runs on the hotkey thread and a keypress must not wait.
        self.engine.fire(buf, key=s.id, dest=dest, gain=s.gain, speed=self._speed,
                         preserve_pitch=s.preserve_pitch, retrigger=s.retrigger)

    def _on_slot_fired(self, slot_value: str) -> None:
        s = self.lib.for_slot(slot_value)
        if slot_value == "toggle-overlay":
            self._toggle_overlay_from_hotkey()
            return
        if slot_value == "toggle-armed":
            self._note("Hotkeys armed." if self.hotkeys.armed
                       else "Hotkeys muted — press the toggle again to re-arm.")
        elif s is not None:
            self._note(f"▶ {s.name}")

    def _sync_hotkey_label(self) -> None:
        if not self.hotkeys.running:
            self.lbl_hotkeys.setText("Hotkeys: off")
            return
        n = len([t for t in self.hotkeys.triggers.values() if t])
        state = "armed" if self.hotkeys.armed else "muted"
        self.lbl_hotkeys.setText(f"Hotkeys: {state} ({n})")

    def _fix_hotkeys(self) -> None:
        if not self.hotkeys.running:
            self._note("Enable hotkeys first.")
            return
        if self.hotkeys.configure():
            self._note("KDE's shortcut editor is open. Assign keys there; the app "
                       "picks up the change automatically.")
        else:
            self._note("Could not open KDE's shortcut editor. Try System Settings → "
                       "Shortcuts → Soundboard.")

    # -- virtual mic ------------------------------------------------------
    def _toggle_vmic(self, on: bool) -> None:
        if not on:
            self.vmic.stop()
            self.engine.mic.stop()
            self.lbl_vmic.setText("Virtual mic: disabled")
            return
        mic_source = self.combo_mic.currentData()
        cfg = RoutingSettings(enabled=True, mic_channels=2,
                              mix_mic=bool(mic_source), mic_source=mic_source)
        err = self.vmic.start(cfg)
        if err:
            self.act_vmic.setChecked(False)
            self._note(f"Virtual mic failed: {err}")
            return
        if not self.engine.mic.start():
            self._note(f"Virtual mic is up but its audio bus failed: "
                       f"{self.engine.mic.error}")
            return
        self._note("Virtual mic ready. In Discord pick “Soundboard Virtual "
                   "Microphone” as your input, and turn OFF noise suppression "
                   "(Krisp) or your sounds will be filtered out.")
        self._refresh_devices()
        if mic_source:
            self._start_mic_check(mic_source)

    def _start_mic_check(self, mic_source: str) -> None:
        """Sample the real mic briefly and warn if it is producing silence.

        Worth doing automatically: a hardware-muted headset makes the virtual mic
        carry the soundboard but not the user's voice, which looks exactly like
        "the app only captures one or the other" and is otherwise only
        discoverable mid-call.
        """
        from ..audio.recorder import Recorder
        try:
            self._mic_check = Recorder(mic_source, max_seconds=5)
        except Exception:      # noqa: BLE001
            return
        if not self._mic_check.start():
            self._mic_check = None
            return
        QTimer.singleShot(1400, self._finish_mic_check)

    def _finish_mic_check(self) -> None:
        rec = getattr(self, "_mic_check", None)
        if rec is None:
            return
        self._mic_check = None
        try:
            buf = rec.stop()
        except Exception:      # noqa: BLE001
            return
        if buf.frames == 0:
            return
        if buf.rms() < 1e-6:
            self.lbl_mic_warn.setText("⚠ mic silent")
            self.lbl_mic_warn.setToolTip(
                "Your microphone captured pure silence.\n\n"
                "The soundboard will still work, but nobody will hear your "
                "voice through the virtual mic.\n\n"
                "Check the mute button on your headset or its inline control — "
                "this headset reports a hardware mute switch.")
            self.lbl_mic_warn.setVisible(True)
            self._note("Your microphone is producing no audio at all, so the "
                       "virtual mic will carry the soundboard but not your voice. "
                       "Check the mute button on your headset.")
        else:
            self.lbl_mic_warn.setVisible(False)

    # -- timers -----------------------------------------------------------
    def _tick(self) -> None:
        rec = self.engine.recorder
        if rec is not None and rec.running:
            self.lbl_rec.setText(f"  {int(rec.seconds // 60):02d}:"
                                 f"{rec.seconds % 60:04.1f}  {rec.megabytes:.1f} MB  ")
            self.meter.setValue(int(min(1.0, rec.level.peak) * 100))
            if rec.error:
                self._note(rec.error)
                for b in (self.btn_rec_mic, self.btn_rec_out):
                    if b.isChecked():
                        b.setChecked(False)
        else:
            self.meter.setValue(0)
        n = self.engine.active_voices
        self.lbl_voices.setText(f"{n} playing" if n else "")

    def _check_default_sink_hijack(self) -> None:
        """Warn if the soundboard bus has become the system output.

        The bus must be a sink, so it appears in every app's output list. If it
        is selected there — or becomes the default — that application's audio
        goes into the soundboard instead of the speakers, and the user simply
        stops hearing anything, with nothing obviously to blame.
        """
        if not self.vmic.running:
            return
        try:
            current = dv.default_sink_name()
        except Exception:      # noqa: BLE001
            return
        if current == BUS_NAME and not self._warned_default_sink:
            self._warned_default_sink = True
            QMessageBox.warning(
                self, "Your speakers are set to the Soundboard Bus",
                "Your system output is set to “Soundboard Bus”, which is an "
                "internal routing device, not your speakers.\n\n"
                "While it is selected you will not hear anything — including "
                "other people in a call.\n\n"
                "Fix it in System Settings → Audio, or in the app's own output "
                "setting, by choosing your headset or speakers instead.")
        elif current != BUS_NAME:
            self._warned_default_sink = False

    def _tick_health(self) -> None:
        errs = {k: v for k, v in self.engine.poll().items() if v}
        if errs:
            self._note("Audio error: "
                       + "; ".join(f"{k}: {v}" for k, v in errs.items()))
        self._check_default_sink_hijack()
        if self.act_vmic.isChecked():
            self.vmic.restart_dead()
            rt = self.engine.mic.realtime_granted
            extra = "" if rt is not False else "  (no realtime priority)"
            self.lbl_vmic.setText(f"Virtual mic: {self.vmic.status()}{extra}")

    # -- shutdown ---------------------------------------------------------
    def closeEvent(self, ev) -> None:
        self._ui_timer.stop()
        self._health_timer.stop()
        self._save_timer.stop()
        self._flush_library()
        # Before anything else: a HUD left running would sit above every
        # window with no owner to dismiss it.
        self.overlay.stop()
        try:
            self.hotkeys.stop()      # releases the keys back to other apps
        finally:
            try:
                self.engine.stop()
            finally:
                self.vmic.stop()
        super().closeEvent(ev)
