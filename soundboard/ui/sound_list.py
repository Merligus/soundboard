"""The sound list for the selected group.

Columns: name (editable), duration, bound hotkey. Multi-select, drag out to the
sidebar to regroup, and a context menu carrying the destructive actions.

Removal is deliberately **two** separate actions, because they are not the same
thing: "Remove from Library" forgets the entry and leaves the file alone, while
"Delete File…" unlinks it and says so first. Collapsing them into one item is how
a user loses audio they cannot get back.

Ordering is the library's job, not the view's. `setSortingEnabled` is left off
and the header only *reports* the sort: sorting in the widget would order the
`QTreeWidgetItem`s lexically — F1, F10, F11, F2 for hotkeys and "0:04.1" as a
string for durations — and the result would not survive a refresh, let alone a
restart.

Every sort is computed, never hand-arranged. A drag-to-reorder "custom" mode was
built and removed: it fought the list's existing drag-out-to-regroup gesture and
its extended selection, so a keyboard nudge moved whatever happened to be
selected rather than the row under the cursor.
"""

from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDrag, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QMenu, QTreeWidget, QTreeWidgetItem,
)

from ..library.model import Library, Sound, SortMode
from . import icons as ic
from .metrics import metrics

_ID = Qt.ItemDataRole.UserRole
MIME = "application/x-soundboard-sounds"

#: Which column reports which sort mode. Date added and Custom have no column,
#: so the header shows no indicator for them.
_COLUMN_MODE = {0: SortMode.NAME, 1: SortMode.DURATION, 2: SortMode.HOTKEY}
_MODE_COLUMN = {m: c for c, m in _COLUMN_MODE.items()}


class SoundList(QTreeWidget):
    play_local = Signal(str)
    play_mic = Signal(str)
    edit_requested = Signal(str)
    remove_requested = Signal(list, bool)     # (ids, delete_files)
    rename_requested = Signal(str, str)
    move_requested = Signal(list, str)
    assign_slot_requested = Signal(str)
    files_dropped = Signal(list)
    selection_changed = Signal()
    sort_changed = Signal()

    def __init__(self, lib: Library, parent=None):
        super().__init__(parent)
        self.lib = lib
        self._group = None
        self._drag_start = None

        self.setHeaderLabels(["Name", "Duration", "Hotkey"])
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSortingEnabled(False)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDropIndicatorShown(False)

        hdr = self.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hdr.setStretchLastSection(False)
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(True)
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.sectionClicked.connect(self._on_header_clicked)
        hdr.customContextMenuRequested.connect(self._on_header_menu)
        self.setColumnWidth(1, metrics.gu(4.5))
        self.setColumnWidth(2, metrics.gu(5.5))

        self.customContextMenuRequested.connect(self._on_context_menu)
        self.itemDoubleClicked.connect(self._on_double_click)
        self.itemChanged.connect(self._on_item_changed)
        self.itemSelectionChanged.connect(self.selection_changed)
        self._sync_sort_indicator()

    # -- population -------------------------------------------------------
    def show_group(self, group_id: str) -> None:
        self._group = group_id
        self.refresh()

    def refresh(self) -> None:
        keep = set(self.selected_ids())
        self.blockSignals(True)
        self.clear()
        for s in self.lib.in_group(self._group, self.lib.sort_mode,
                                   self.lib.sort_reverse):
            self.addTopLevelItem(self._make_item(s))
        self.blockSignals(False)
        self._sync_sort_indicator()
        if keep:
            for i in range(self.topLevelItemCount()):
                item = self.topLevelItem(i)
                if item.data(0, _ID) in keep:
                    item.setSelected(True)
        if self.currentItem() is None and self.topLevelItemCount():
            self.setCurrentItem(self.topLevelItem(0))

    def _make_item(self, s: Sound) -> QTreeWidgetItem:
        dur = "—" if s.duration < 0 else f"{int(s.duration // 60)}:{s.duration % 60:04.1f}"
        slot = _slot_label(s.slot)
        item = QTreeWidgetItem([s.name, dur, slot])
        item.setData(0, _ID, s.id)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        if s.missing:
            item.setIcon(0, ic.icon("emblem-warning", 16))
            item.setToolTip(0, f"File is missing:\n{s.path}")
        else:
            item.setIcon(0, ic.icon("audio-x-generic", 16))
            item.setToolTip(0, str(s.path))
        item.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight
                                     | Qt.AlignmentFlag.AlignVCenter))
        item.setTextAlignment(2, int(Qt.AlignmentFlag.AlignCenter))
        return item

    # -- sorting ----------------------------------------------------------
    def _sync_sort_indicator(self) -> None:
        """Point the header arrow at the active mode, or hide it."""
        hdr = self.header()
        col = _MODE_COLUMN.get(self.lib.sort_mode)
        blocked = hdr.blockSignals(True)
        hdr.setSortIndicatorShown(col is not None)
        if col is not None:
            hdr.setSortIndicator(
                col, Qt.SortOrder.DescendingOrder if self.lib.sort_reverse
                else Qt.SortOrder.AscendingOrder)
        hdr.blockSignals(blocked)

    def set_sort(self, mode: SortMode, reverse: bool | None = None) -> None:
        """Change the sort. Re-picking the active mode flips the direction."""
        if reverse is None:
            reverse = (not self.lib.sort_reverse
                       if mode == self.lib.sort_mode else False)
        self.lib.sort_mode = mode
        self.lib.sort_reverse = bool(reverse)
        self.refresh()
        self.sort_changed.emit()

    def _on_header_clicked(self, col: int) -> None:
        mode = _COLUMN_MODE.get(col)
        if mode is not None:
            self.set_sort(mode)

    def _sort_menu(self, parent: QMenu | None = None) -> QMenu:
        menu = QMenu("Sort by", parent)
        for mode in (SortMode.HOTKEY, SortMode.NAME, SortMode.DURATION,
                     SortMode.ADDED):
            act = menu.addAction(
                mode.label, lambda _=False, m=mode: self.set_sort(m))
            act.setCheckable(True)
            act.setChecked(self.lib.sort_mode == mode)
        menu.addSeparator()
        rev = menu.addAction(
            "Reverse order",
            lambda: self.set_sort(self.lib.sort_mode,
                                  not self.lib.sort_reverse))
        rev.setCheckable(True)
        rev.setChecked(self.lib.sort_reverse)
        return menu

    def _on_header_menu(self, pos) -> None:
        # Hold the menu in a local: an unparented QMenu is destroyed as soon
        # as the last Python reference goes, taking its actions with it.
        menu = self._sort_menu(self)
        menu.exec(self.header().mapToGlobal(pos))

    # -- selection --------------------------------------------------------
    def selected_ids(self) -> list[str]:
        return [i.data(0, _ID) for i in self.selectedItems() if i.data(0, _ID)]

    def current_id(self) -> str | None:
        item = self.currentItem()
        return item.data(0, _ID) if item is not None else None

    # -- events -----------------------------------------------------------
    def _on_double_click(self, item, _col) -> None:
        sid = item.data(0, _ID)
        if sid:
            self.play_mic.emit(sid)

    def _on_item_changed(self, item, col) -> None:
        if col != 0:
            return
        sid = item.data(0, _ID)
        text = item.text(0).strip()
        if sid and text:
            self.rename_requested.emit(sid, text)

    def keyPressEvent(self, ev) -> None:
        key, mods = ev.key(), ev.modifiers()
        ids = self.selected_ids()
        if key == Qt.Key.Key_Delete and ids:
            # Shift+Del deletes the file, plain Del only forgets the entry.
            self.remove_requested.emit(
                ids, bool(mods & Qt.KeyboardModifier.ShiftModifier))
            return
        if key == Qt.Key.Key_Space and ids:
            self.play_local.emit(ids[0])
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and ids:
            self.play_mic.emit(ids[0])
            return
        super().keyPressEvent(ev)

    def _on_context_menu(self, pos) -> None:
        self.build_context_menu(pos).exec(self.viewport().mapToGlobal(pos))

    def build_context_menu(self, pos) -> QMenu:
        """Assemble the row menu. Separate from exec() so it is testable —
        exec() spins a modal loop and cannot be driven from a test."""
        item = self.itemAt(pos)
        ids = self.selected_ids()
        menu = QMenu(self)
        if item is not None and ids:
            sid = item.data(0, _ID)
            menu.addAction(ic.icon("media-playback-start", 16), "Preview\tSpace",
                           lambda: self.play_local.emit(sid))
            menu.addAction(ic.icon("audio-input-microphone", 16), "Play as Mic\tEnter",
                           lambda: self.play_mic.emit(sid))
            menu.addSeparator()
            menu.addAction(ic.icon("document-edit", 16), "Edit…\tCtrl+E",
                           lambda: self.edit_requested.emit(sid))
            menu.addAction(ic.icon("input-keyboard", 16), "Assign Hotkey…",
                           lambda: self.assign_slot_requested.emit(sid))
            menu.addAction(ic.icon("edit-rename", 16), "Rename\tF2",
                           lambda: self.editItem(item, 0))

            move = menu.addMenu(ic.icon("folder-sound", 16), "Move to Group")
            groups = self.lib.sorted_groups()
            for g in groups:
                move.addAction(g.name, lambda _=False, gid=g.id:
                               self.move_requested.emit(ids, gid))
            if groups:
                move.addSeparator()
            move.addAction("Ungrouped",
                           lambda: self.move_requested.emit(ids, ""))

            menu.addSeparator()
            n = len(ids)
            what = "sound" if n == 1 else f"{n} sounds"
            menu.addAction(ic.icon("list-remove", 16),
                           f"Remove {what} from Library\tDel",
                           lambda: self.remove_requested.emit(ids, False))
            act_del = menu.addAction(ic.icon("edit-delete", 16),
                                     f"Delete {what} from Disk…\tShift+Del",
                                     lambda: self.remove_requested.emit(ids, True))
            act_del.setToolTip("Permanently delete the audio file")
        else:
            menu.addAction("Nothing selected").setEnabled(False)
        menu.addSeparator()
        menu.addMenu(self._sort_menu(menu))
        return menu

    # -- drag out ---------------------------------------------------------
    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton:
            self._drag_start = ev.position().toPoint()
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        if (self._drag_start is not None
                and ev.buttons() & Qt.MouseButton.LeftButton
                and (ev.position().toPoint() - self._drag_start).manhattanLength()
                >= metrics.gu(0.6)):
            ids = self.selected_ids()
            if ids:
                md = QMimeData()
                md.setData(MIME, ",".join(ids).encode())
                drag = QDrag(self)
                drag.setMimeData(md)
                drag.exec(Qt.DropAction.MoveAction)
                self._drag_start = None
                return
        super().mouseMoveEvent(ev)

    # -- drop in (external files) -----------------------------------------
    def dragEnterEvent(self, ev) -> None:
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev) -> None:
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dropEvent(self, ev) -> None:
        if not ev.mimeData().hasUrls():
            ev.ignore()
            return
        files = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        if files:
            self.files_dropped.emit(files)
            ev.acceptProposedAction()


def _slot_label(slot: str | None) -> str:
    if not slot:
        return "—"
    if slot.startswith("pad-"):
        try:
            return f"F{int(slot.split('-')[1])}"
        except (ValueError, IndexError):
            return slot
    return slot
