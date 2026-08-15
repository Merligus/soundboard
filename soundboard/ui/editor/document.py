"""The document being edited: an audio buffer plus its undo stack.

Owns the buffer and is the only thing that mutates it. The waveform view listens
for `changed` and rebuilds its peak pyramid; commands call `replace_all` or
`splice` rather than touching `data` directly, so there is exactly one place
where a mutation can happen.

Selection lives here too rather than in the view, because commands act on it and
the toolbar's enabled-state depends on it.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QUndoStack

from ...audio.format import DTYPE, RATE, AudioBuffer

#: Undo depth. Must be set on an EMPTY stack — verified: `setUndoLimit()` on a
#: non-empty stack is silently ignored (the property reads back as 0), so it
#: cannot be lowered later to reclaim memory. Bound memory in the commands.
UNDO_LIMIT = 30


class EditDocument(QObject):
    """An audio buffer with undo/redo and a selection."""

    #: The buffer's length or contents changed; the view must rebuild peaks.
    changed = Signal()
    #: Only a region changed — (start, end). The view can repaint just that span.
    region_changed = Signal(int, int)
    selection_changed = Signal(int, int)
    dirty_changed = Signal(bool)

    def __init__(self, buf: AudioBuffer, name: str = "recording",
                 source_path: Path | None = None, parent=None):
        super().__init__(parent)
        self._buf = buf
        self.name = name
        self.source_path = source_path

        self.undo = QUndoStack(self)
        # Immediately, while empty — the only moment this takes effect.
        self.undo.setUndoLimit(UNDO_LIMIT)
        # A bound method, NOT a lambda: Qt tracks a QObject receiver and
        # disconnects when it dies. A lambda has no receiver to track, so at
        # interpreter shutdown the stack outlives this object and every emission
        # raises "Signal source has been deleted".
        self.undo.cleanChanged.connect(self._on_clean_changed)

        self._sel_start = 0
        self._sel_end = 0

    def _on_clean_changed(self, clean: bool) -> None:
        self.dirty_changed.emit(not clean)

    # -- buffer access ----------------------------------------------------
    @property
    def buffer(self) -> AudioBuffer:
        return self._buf

    @property
    def data(self) -> np.ndarray:
        return self._buf.data

    @property
    def frames(self) -> int:
        return self._buf.frames

    @property
    def channels(self) -> int:
        return self._buf.channels

    @property
    def rate(self) -> int:
        return self._buf.rate

    @property
    def seconds(self) -> float:
        return self._buf.seconds

    # -- mutation (commands only) -----------------------------------------
    def replace_all(self, data: np.ndarray) -> None:
        """Swap the whole buffer — for length-changing edits (cut, crop, insert)."""
        self._buf = AudioBuffer(data, self._buf.rate)
        self._clamp_selection()
        self.changed.emit()

    def touch_region(self, start: int, end: int) -> None:
        """Announce an in-place edit of [start:end) that kept the length."""
        self.region_changed.emit(int(start), int(end))

    # -- selection --------------------------------------------------------
    @property
    def selection(self) -> tuple[int, int]:
        return self._sel_start, self._sel_end

    @property
    def has_selection(self) -> bool:
        return self._sel_end > self._sel_start

    @property
    def selection_seconds(self) -> float:
        return (self._sel_end - self._sel_start) / self._buf.rate

    def set_selection(self, start: int, end: int) -> None:
        s, e = self._buf.clamp_range(start, end)
        if (s, e) != (self._sel_start, self._sel_end):
            self._sel_start, self._sel_end = s, e
            self.selection_changed.emit(s, e)

    def select_all(self) -> None:
        self.set_selection(0, self.frames)

    def clear_selection(self) -> None:
        self.set_selection(0, 0)

    def _clamp_selection(self) -> None:
        self.set_selection(self._sel_start, self._sel_end)

    # -- convenience ------------------------------------------------------
    @property
    def dirty(self) -> bool:
        return not self.undo.isClean()

    def mark_saved(self) -> None:
        self.undo.setClean()

    def peak(self) -> float:
        return self._buf.peak()

    def peak_of(self, start: int, end: int) -> float:
        s, e = self._buf.clamp_range(start, end)
        if e <= s:
            return 0.0
        return float(np.abs(self._buf.data[s:e]).max())

    def selection_or_all(self) -> tuple[int, int]:
        """The selection, or the whole buffer when nothing is selected."""
        return (self._sel_start, self._sel_end) if self.has_selection else (0, self.frames)
