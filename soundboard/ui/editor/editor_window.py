"""The post-recording editor — the app's only second window.

Opens right after a mic or output recording. Everything the user asked for:
cut an interval out, crop to an interval, apply gain, fade in/out, audition the
selection or the whole sound, stop, undo/redo, save, save as, cancel.

Gain deliberately lives in a popup menu rather than a dialog, so the app keeps
its two-window promise.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QElapsedTimer, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QSlider, QToolBar,
    QToolButton, QVBoxLayout, QWidget, QWidgetAction,
)

from ...audio import dsp
from ...audio.decode import EXPORT_FORMATS, export
from ...audio.engine import AudioEngine
from ...audio.format import AudioBuffer
from .. import icons as ic
from ..metrics import LARGE, MEDIUM, metrics
from . import commands as cmd
from .document import EditDocument
from .waveform_view import WaveformView

RECORDINGS = Path.home() / ".local/share/soundboard/recordings"

_FADE_MS_CHOICES = (10, 25, 50, 100, 250, 500, 1000, 2000)


class GainPopup(QWidget):
    """Gain control with a live 'peak after gain' readout.

    Lives inside a QMenu via QWidgetAction, so applying gain does not open a
    third window.
    """

    applied = Signal(float)

    def __init__(self, doc: EditDocument, view: WaveformView, parent=None):
        super().__init__(parent)
        self.doc = doc
        self.view = view
        lay = QVBoxLayout(self)
        lay.setContentsMargins(LARGE, MEDIUM, LARGE, MEDIUM)
        lay.setSpacing(MEDIUM)

        row = QHBoxLayout()
        row.setSpacing(MEDIUM)
        self.slider = QSlider(Qt.Orientation.Horizontal, self)
        self.slider.setRange(-2400, 1200)          # centi-dB
        self.slider.setValue(0)
        self.slider.setFixedWidth(metrics.gu(11))
        self.spin = QDoubleSpinBox(self)
        self.spin.setRange(-24.0, 12.0)
        self.spin.setDecimals(1)
        self.spin.setSuffix(" dB")
        self.spin.setValue(0.0)
        row.addWidget(QLabel("Gain", self))
        row.addWidget(self.slider)
        row.addWidget(self.spin)
        lay.addLayout(row)

        self.readout = QLabel("", self)
        lay.addWidget(self.readout)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_apply = QPushButton("Apply", self)
        self.btn_apply.setDefault(True)
        btns.addWidget(self.btn_apply)
        lay.addLayout(btns)

        self.slider.valueChanged.connect(
            lambda v: self.spin.setValue(v / 100.0))
        self.spin.valueChanged.connect(
            lambda v: self.slider.setValue(int(round(v * 100))))
        self.spin.valueChanged.connect(lambda _: self._update_readout())
        self.btn_apply.clicked.connect(
            lambda: self.applied.emit(dsp.db_to_gain(self.spin.value())))
        self._update_readout()

    def _update_readout(self) -> None:
        s, e = self.doc.selection_or_all()
        # Read from the coarse peak level, so this stays instant on a long file.
        peak = self.view.peaks.peak_between(s, e)
        after = peak * dsp.db_to_gain(self.spin.value())
        db = dsp.gain_to_db(after) if after > 0 else -99.0
        txt = f"Peak after gain: {db:+.1f} dBFS"
        if after > 1.0:
            txt += "  — will clip on export"
        self.readout.setText(txt)


class EditorWindow(QDialog):
    """Edit a freshly recorded (or imported) buffer, then save it."""

    saved = Signal(Path, object, str)     # (path, AudioBuffer, name)

    def __init__(self, buf: AudioBuffer, engine: AudioEngine, name: str,
                 source_path: Path | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Edit — {name}")
        self.resize(980, 520)
        self.setMinimumSize(720, 400)
        # A real window, not a transient sheet: the user may want it beside the
        # main window while auditioning.
        self.setWindowFlag(Qt.WindowType.Window, True)

        self.engine = engine
        self.doc = EditDocument(buf, name=name, source_path=source_path)
        self.view = WaveformView(self.doc, self)

        self._play_from = 0
        self._play_to = 0
        self._elapsed = QElapsedTimer()
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(16)
        self._play_timer.timeout.connect(self._tick_playhead)

        self._build()
        self._sync_actions()
        # Bound methods, not lambdas: Qt tracks a QObject receiver and
        # disconnects when it dies. With a lambda there is no receiver to track,
        # so the undo stack outlives this dialog and every late emission raises
        # "Internal C++ object already deleted".
        self.doc.selection_changed.connect(self._on_selection_changed)
        self.doc.changed.connect(self._sync_actions)
        self.doc.undo.canUndoChanged.connect(self._on_can_undo_changed)
        self.doc.undo.canRedoChanged.connect(self._on_can_undo_changed)
        cmd.sweep_spill()

    def _on_selection_changed(self, start: int, end: int) -> None:
        self._sync_actions()

    def _on_can_undo_changed(self, can: bool) -> None:
        self._sync_actions()

    # -- construction -----------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        tb = QToolBar(self)
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)

        self.act_undo = QAction("Undo", self)
        self.act_undo.setShortcut(QKeySequence.StandardKey.Undo)
        ic.icons.themed(self.act_undo, "edit-undo", self.act_undo.setIcon)
        self.act_undo.triggered.connect(self.doc.undo.undo)
        tb.addAction(self.act_undo)

        self.act_redo = QAction("Redo", self)
        self.act_redo.setShortcut(QKeySequence.StandardKey.Redo)
        ic.icons.themed(self.act_redo, "edit-redo", self.act_redo.setIcon)
        self.act_redo.triggered.connect(self.doc.undo.redo)
        tb.addAction(self.act_redo)
        tb.addSeparator()

        self.act_cut = QAction("Delete Selection", self)
        self.act_cut.setShortcut(QKeySequence(Qt.Key.Key_Delete))
        self.act_cut.setToolTip("Remove the selected interval and join the rest")
        ic.icons.themed(self.act_cut, "edit-delete", self.act_cut.setIcon)
        self.act_cut.triggered.connect(self._delete_selection)
        tb.addAction(self.act_cut)

        self.act_crop = QAction("Crop to Selection", self)
        self.act_crop.setShortcut(QKeySequence("Ctrl+Shift+X"))
        self.act_crop.setToolTip("Keep only the selected interval")
        ic.icons.themed(self.act_crop, "edit-cut", self.act_crop.setIcon)
        self.act_crop.triggered.connect(self._crop)
        tb.addAction(self.act_crop)
        tb.addSeparator()

        # Gain, as a popup menu — deliberately not a third window.
        self.btn_gain = QToolButton(self)
        self.btn_gain.setText("Gain…")
        self.btn_gain.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_gain.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        ic.icons.themed(self.btn_gain, "audio-volume-high")
        menu = QMenu(self.btn_gain)
        self._gain_popup = GainPopup(self.doc, self.view, menu)
        wa = QWidgetAction(menu)
        wa.setDefaultWidget(self._gain_popup)
        menu.addAction(wa)
        self._gain_popup.applied.connect(self._apply_gain)
        self._gain_popup.applied.connect(menu.hide)
        self.btn_gain.setMenu(menu)
        tb.addWidget(self.btn_gain)

        self.act_norm = QAction("Normalize", self)
        self.act_norm.setToolTip("Scale so the loudest peak sits just below full scale")
        self.act_norm.triggered.connect(self._normalize)
        tb.addAction(self.act_norm)

        self.act_fade_in = QAction("Fade In", self)
        ic.icons.themed(self.act_fade_in, "go-bottom", self.act_fade_in.setIcon)
        self.act_fade_in.triggered.connect(lambda: self._fade(True))
        tb.addAction(self.act_fade_in)

        self.act_fade_out = QAction("Fade Out", self)
        ic.icons.themed(self.act_fade_out, "go-top", self.act_fade_out.setIcon)
        self.act_fade_out.triggered.connect(lambda: self._fade(False))
        tb.addAction(self.act_fade_out)

        self.fade_len = QComboBox(self)
        for ms in _FADE_MS_CHOICES:
            self.fade_len.addItem(f"{ms} ms" if ms < 1000 else f"{ms // 1000} s", ms)
        self.fade_len.setCurrentIndex(4)          # 250 ms
        self.fade_len.setToolTip("Fade length, used when nothing is selected")
        tb.addWidget(self.fade_len)
        tb.addSeparator()

        self.act_zoom_in = QAction("Zoom In", self)
        self.act_zoom_in.setShortcut(QKeySequence.StandardKey.ZoomIn)
        ic.icons.themed(self.act_zoom_in, "zoom-in", self.act_zoom_in.setIcon)
        self.act_zoom_in.triggered.connect(lambda: self.view.zoom_in())
        tb.addAction(self.act_zoom_in)

        self.act_zoom_out = QAction("Zoom Out", self)
        self.act_zoom_out.setShortcut(QKeySequence.StandardKey.ZoomOut)
        ic.icons.themed(self.act_zoom_out, "zoom-out", self.act_zoom_out.setIcon)
        self.act_zoom_out.triggered.connect(lambda: self.view.zoom_out())
        tb.addAction(self.act_zoom_out)

        self.act_fit = QAction("Fit", self)
        self.act_fit.setShortcut(QKeySequence("Ctrl+0"))
        ic.icons.themed(self.act_fit, "zoom-fit-best", self.act_fit.setIcon)
        self.act_fit.triggered.connect(self.view.fit)
        tb.addAction(self.act_fit)
        outer.addWidget(tb)

        outer.addWidget(self.view, 1)

        # transport
        row = QWidget(self)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(LARGE, MEDIUM, LARGE, MEDIUM)
        rl.setSpacing(MEDIUM)

        self.btn_play_sel = QPushButton("Play Selection", row)
        ic.icons.themed(self.btn_play_sel, "media-playback-start")
        self.btn_play_sel.setToolTip("Audition just the selected interval")
        self.btn_play_sel.clicked.connect(self._play_selection)
        rl.addWidget(self.btn_play_sel)

        self.btn_play_all = QPushButton("Play All", row)
        ic.icons.themed(self.btn_play_all, "media-playback-start")
        self.btn_play_all.setShortcut(QKeySequence(Qt.Key.Key_Space))
        self.btn_play_all.clicked.connect(self._play_all)
        rl.addWidget(self.btn_play_all)

        self.btn_stop = QPushButton("Stop", row)
        ic.icons.themed(self.btn_stop, "media-playback-stop")
        self.btn_stop.clicked.connect(self._stop)
        rl.addWidget(self.btn_stop)

        rl.addSpacing(LARGE)
        self.lbl_info = QLabel("", row)
        rl.addWidget(self.lbl_info)
        rl.addStretch(1)

        self.chk_snap = QCheckBox("Snap to zero crossing", row)
        self.chk_snap.setChecked(True)
        self.chk_snap.setToolTip("Nudge selection edges onto a zero crossing, "
                                 "so cuts do not click")
        self.chk_snap.toggled.connect(lambda on: setattr(self.view, "_snap", on))
        rl.addWidget(self.chk_snap)

        self.fmt = QComboBox(row)
        for key in ("wav24", "wav16", "flac24", "ogg", "mp3"):
            if key in EXPORT_FORMATS:
                self.fmt.addItem(key.upper(), key)
        self.fmt.setToolTip("Save format")
        rl.addWidget(self.fmt)
        outer.addWidget(row)

        # save row
        box = QDialogButtonBox(self)
        self.btn_save = box.addButton("Save", QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_save_as = box.addButton("Save As…",
                                         QDialogButtonBox.ButtonRole.ActionRole)
        self.btn_cancel = box.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.btn_save.setShortcut(QKeySequence.StandardKey.Save)
        self.btn_save.clicked.connect(self._save)
        self.btn_save_as.clicked.connect(self._save_as)
        self.btn_cancel.clicked.connect(self.reject)
        box.setContentsMargins(LARGE, 0, LARGE, MEDIUM)
        outer.addWidget(box)

    # -- state ------------------------------------------------------------
    def _sync_actions(self) -> None:
        has = self.doc.has_selection
        self.act_cut.setEnabled(has)
        self.act_crop.setEnabled(has)
        self.btn_play_sel.setEnabled(has)
        self.act_undo.setEnabled(self.doc.undo.canUndo())
        self.act_redo.setEnabled(self.doc.undo.canRedo())
        self.act_undo.setText(f"Undo {self.doc.undo.undoText()}".strip())
        self.act_redo.setText(f"Redo {self.doc.undo.redoText()}".strip())

        total = self.doc.seconds
        if has:
            s, e = self.doc.selection
            self.lbl_info.setText(
                f"{total:.2f}s total   ·   selection {self.doc.selection_seconds:.3f}s "
                f"({s / self.doc.rate:.3f}–{e / self.doc.rate:.3f}s)   ·   "
                f"peak {self.doc.peak_of(s, e):.3f}")
        else:
            self.lbl_info.setText(f"{total:.2f}s total   ·   peak {self.doc.peak():.3f}"
                                  f"   ·   drag to select")

    # -- edits ------------------------------------------------------------
    def _delete_selection(self) -> None:
        s, e = self.doc.selection
        c = cmd.delete_selection(self.doc, s, e)
        if c is not None:
            self._stop()
            self.doc.undo.push(c)
            self.doc.clear_selection()

    def _crop(self) -> None:
        if not self.doc.has_selection:
            return
        self._stop()
        s, e = self.doc.selection
        self.doc.undo.push(cmd.CropCommand(self.doc, s, e))
        self.doc.clear_selection()
        self.view.fit()

    def _apply_gain(self, factor: float) -> None:
        s, e = self.doc.selection_or_all()
        self.doc.undo.push(cmd.GainCommand(self.doc, s, e, factor))

    def _normalize(self) -> None:
        self.doc.undo.push(cmd.NormalizeCommand(self.doc))

    def _fade(self, rising: bool) -> None:
        if self.doc.has_selection:
            s, e = self.doc.selection
        else:
            n = dsp.ms_to_frames(self.fade_len.currentData(), self.doc.rate)
            n = min(n, self.doc.frames)
            s, e = (0, n) if rising else (self.doc.frames - n, self.doc.frames)
        if e > s:
            self.doc.undo.push(cmd.FadeCommand(self.doc, s, e, rising))

    # -- playback ---------------------------------------------------------
    def _play_span(self, start: int, end: int) -> None:
        if end <= start:
            return
        self._stop()
        self.engine.preview_selection(self.doc.buffer, start, end)
        self._play_from, self._play_to = start, end
        self._elapsed.restart()
        self.view.set_playhead(start)
        self._play_timer.start()

    def _play_selection(self) -> None:
        self._play_span(*self.doc.selection)

    def _play_all(self) -> None:
        self._play_span(0, self.doc.frames)

    def _stop(self) -> None:
        self._play_timer.stop()
        self.engine.stop_key("__editor__")
        self.view.set_playhead(None)

    def _tick_playhead(self) -> None:
        elapsed_frames = int(self._elapsed.elapsed() / 1000.0 * self.doc.rate)
        pos = self._play_from + elapsed_frames
        if pos >= self._play_to:
            self._stop()
            return
        self.view.set_playhead(pos)

    # -- save -------------------------------------------------------------
    def _target_path(self) -> Path:
        if self.doc.source_path is not None:
            return self.doc.source_path
        RECORDINGS.mkdir(parents=True, exist_ok=True)
        ext = {"ogg": "ogg", "mp3": "mp3"}.get(self.fmt.currentData(), None)
        if ext is None:
            ext = "flac" if self.fmt.currentData().startswith("flac") else "wav"
        return RECORDINGS / f"{self.doc.name}.{ext}"

    def _save(self) -> None:
        self._write(self._target_path())

    def _save_as(self) -> None:
        start = self._target_path()
        path, _ = QFileDialog.getSaveFileName(
            self, "Save sound as", str(start),
            "Audio (*.wav *.flac *.ogg *.mp3);;All files (*)")
        if path:
            self._write(Path(path))

    def _write(self, path: Path) -> None:
        self._stop()
        try:
            export(self.doc.buffer, path, self.fmt.currentData())
        except Exception as e:
            QMessageBox.warning(self, "Could not save", str(e))
            return
        self.doc.mark_saved()
        self.saved.emit(path, self.doc.buffer, path.stem)
        self.accept()

    # -- lifecycle --------------------------------------------------------
    def reject(self) -> None:
        if self.doc.dirty:
            r = QMessageBox.question(
                self, "Discard edits?",
                f"“{self.doc.name}” has unsaved edits. Discard them?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if r != QMessageBox.StandardButton.Discard:
                return
        super().reject()

    def closeEvent(self, ev) -> None:
        self._play_timer.stop()
        self._stop()
        # QUndoCommand ownership passes to C++, so __del__ is not a reliable
        # cleanup hook for spilled payloads — release them explicitly.
        for i in range(self.doc.undo.count()):
            c = self.doc.undo.command(i)
            if isinstance(c, cmd._DocCommand):
                c.release()
        super().closeEvent(ev)
