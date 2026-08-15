"""The group sidebar: virtual groups, user groups, and drop-to-move.

Uses `QTreeWidget` rather than a custom `QAbstractItemModel`. At this scale the
model machinery buys nothing and costs a few hundred lines; ids live in
`Qt.UserRole` so nothing depends on row positions.

The KDE sidebar look comes from a palette trick (`Base := Window`) rather than a
stylesheet, and it has to be re-applied on `PaletteChange` — a theme switch
silently undoes it otherwise.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QMenu, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..library.model import ALL_SOUNDS, RECENT, UNGROUPED, Library
from . import icons as ic
from .metrics import SMALL, metrics

_ID = Qt.ItemDataRole.UserRole
_IS_GROUP = Qt.ItemDataRole.UserRole + 1
#: The group's real name, kept apart from the display text, which also carries
#: the "  (n)" sound count.
_NAME = Qt.ItemDataRole.UserRole + 2


class _SidebarTree(QTreeWidget):
    """A tree whose editor shows the bare group name, not the display text.

    `QTreeWidgetItem` aliases `EditRole` onto `DisplayRole` (verified — setting
    one returns the other), so an editable row cannot simply carry a separate
    edit value. Stripping the count here instead means every edit trigger goes
    through one place: F2, the toolbar button, and the context menu all open an
    editor reading "Effects" rather than "Effects  (3)".
    """

    def edit(self, index, trigger, event) -> bool:
        if (trigger != QAbstractItemView.EditTrigger.NoEditTriggers
                and index.isValid()):
            item = self.itemFromIndex(index)
            if item is not None and item.data(0, _IS_GROUP):
                raw = item.data(0, _NAME) or item.text(0)
                if item.text(0) != raw:
                    # Must not emit itemChanged: the handler would read this
                    # as a rename and rebuild the tree out from under us.
                    blocked = self.signalsBlocked()
                    self.blockSignals(True)
                    item.setText(0, raw)
                    self.blockSignals(blocked)
        return super().edit(index, trigger, event)


class GroupSidebar(QWidget):
    group_selected = Signal(str)
    new_group_requested = Signal()
    remove_group_requested = Signal(str)
    group_renamed = Signal(str, str)
    sounds_dropped = Signal(list, str)      # (sound ids, group id)

    def __init__(self, lib: Library, parent=None):
        super().__init__(parent)
        self.lib = lib
        self._current = ALL_SOUNDS

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.tree = _SidebarTree(self)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setFrameShape(QTreeWidget.Shape.NoFrame)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed
                                  | QAbstractItemView.EditTrigger.SelectedClicked)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.tree.setAcceptDrops(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.currentItemChanged.connect(self._on_current_changed)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        self.tree.viewport().installEventFilter(self)
        lay.addWidget(self.tree, 1)

        footer = QWidget(self)
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(SMALL, SMALL, SMALL, SMALL)
        fl.setSpacing(SMALL)
        self.btn_add = QToolButton(footer)
        self.btn_add.setAutoRaise(True)
        self.btn_add.setToolTip("New group (Ctrl+Shift+N)")
        ic.icons.themed(self.btn_add, "list-add")
        self.btn_add.clicked.connect(self.new_group_requested)
        self.btn_del = QToolButton(footer)
        self.btn_del.setAutoRaise(True)
        self.btn_del.setToolTip("Delete the selected group (its sounds are kept)")
        ic.icons.themed(self.btn_del, "list-remove")
        self.btn_del.clicked.connect(self._remove_current)
        self.btn_rename = QToolButton(footer)
        self.btn_rename.setAutoRaise(True)
        self.btn_rename.setToolTip("Rename the selected group (F2)")
        ic.icons.themed(self.btn_rename, "edit-rename")
        self.btn_rename.clicked.connect(self._rename_current)
        for b in (self.btn_add, self.btn_del, self.btn_rename):
            fl.addWidget(b)
        fl.addStretch(1)
        lay.addWidget(footer)

        self._apply_sidebar_palette()
        self.refresh()

    # -- look -------------------------------------------------------------
    def _apply_sidebar_palette(self) -> None:
        from PySide6.QtGui import QPalette
        pal = self.tree.palette()
        window = pal.color(QPalette.ColorRole.Window)
        pal.setColor(QPalette.ColorRole.Base, window)
        pal.setColor(QPalette.ColorRole.AlternateBase, window)
        self.tree.setPalette(pal)
        self.tree.setAutoFillBackground(True)

    def changeEvent(self, ev) -> None:
        if ev.type() == QEvent.Type.PaletteChange:
            # A theme switch resets the palette we patched above.
            self._apply_sidebar_palette()
        super().changeEvent(ev)

    # -- population -------------------------------------------------------
    def refresh(self) -> None:
        keep = self._current
        self.tree.blockSignals(True)
        self.tree.clear()

        self._add_row("All Sounds", ALL_SOUNDS, "audio-x-generic",
                      self.lib.count_in(ALL_SOUNDS))
        self._add_row("Recently Recorded", RECENT, "chronometer",
                      self.lib.count_in(RECENT))
        if self.lib.in_group(UNGROUPED):
            self._add_row("Ungrouped", UNGROUPED, "folder",
                          self.lib.count_in(UNGROUPED))

        header = QTreeWidgetItem(["GROUPS"])
        header.setFlags(Qt.ItemFlag.NoItemFlags)
        f = header.font(0)
        f.setBold(True)
        f.setPointSizeF(max(6.5, f.pointSizeF() - 1.5))
        header.setFont(0, f)
        self.tree.addTopLevelItem(header)

        for g in self.lib.sorted_groups():
            self._add_row(g.name, g.id, "folder-sound", self.lib.count_in(g.id),
                          editable=True, is_group=True)

        self.tree.blockSignals(False)
        self._select(keep)
        self._sync_buttons()

    def _add_row(self, label: str, gid: str, icon: str, count: int,
                 editable: bool = False, is_group: bool = False) -> QTreeWidgetItem:
        item = QTreeWidgetItem([label])
        item.setData(0, _ID, gid)
        item.setData(0, _IS_GROUP, is_group)
        item.setData(0, _NAME, label)
        item.setIcon(0, ic.icon(icon, 16))
        item.setToolTip(0, f"{label} — {count} sound{'s' if count != 1 else ''}")
        if count:
            item.setText(0, f"{label}  ({count})")
        if editable:
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.tree.addTopLevelItem(item)
        return item

    def _select(self, gid: str) -> None:
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.data(0, _ID) == gid:
                self.tree.setCurrentItem(item)
                return
        if self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    # -- state ------------------------------------------------------------
    @property
    def current_group(self) -> str:
        return self._current

    def _current_is_user_group(self) -> bool:
        item = self.tree.currentItem()
        return bool(item and item.data(0, _IS_GROUP))

    def _sync_buttons(self) -> None:
        real = self._current_is_user_group()
        self.btn_del.setEnabled(real)
        self.btn_rename.setEnabled(real)

    # -- events -----------------------------------------------------------
    def _on_current_changed(self, cur, _prev) -> None:
        if cur is None:
            return
        gid = cur.data(0, _ID)
        if gid:
            self._current = gid
            self.group_selected.emit(gid)
        self._sync_buttons()

    def _on_item_changed(self, item, _col) -> None:
        if not item.data(0, _IS_GROUP):
            return
        gid = item.data(0, _ID)
        # The editor is fed the bare name (see _SidebarTree.edit), but a stray
        # suffix here would silently become part of the group name.
        text = item.text(0).rsplit("  (", 1)[0].strip()
        if not text or text == item.data(0, _NAME):
            # Nothing actually changed. Emitting anyway makes the window
            # rebuild this tree, deleting the very item being edited.
            return
        item.setData(0, _NAME, text)
        self.group_renamed.emit(gid, text)

    def _rename_current(self) -> None:
        item = self.tree.currentItem()
        if item is not None and item.data(0, _IS_GROUP):
            # No text surgery here — the tree strips the count on edit(), for
            # every trigger rather than just this one.
            self.tree.editItem(item, 0)

    def _remove_current(self) -> None:
        if self._current_is_user_group():
            self.remove_group_requested.emit(self._current)

    def _on_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        menu.addAction(ic.icon("list-add", 16), "New Group…",
                       self.new_group_requested.emit)
        if item is not None and item.data(0, _IS_GROUP):
            gid = item.data(0, _ID)
            menu.addSeparator()
            menu.addAction(ic.icon("edit-rename", 16), "Rename", self._rename_current)
            menu.addAction(ic.icon("list-remove", 16), "Delete Group",
                           lambda: self.remove_group_requested.emit(gid))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, ev):
        """Accept sound drops onto a group row."""
        if obj is self.tree.viewport():
            if ev.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                if ev.mimeData().hasFormat("application/x-soundboard-sounds"):
                    item = self.tree.itemAt(ev.position().toPoint())
                    if item is not None and item.data(0, _ID):
                        ev.acceptProposedAction()
                        return True
                ev.ignore()
                return True
            if ev.type() == QEvent.Type.Drop:
                md = ev.mimeData()
                if md.hasFormat("application/x-soundboard-sounds"):
                    item = self.tree.itemAt(ev.position().toPoint())
                    if item is not None and item.data(0, _ID):
                        ids = bytes(md.data(
                            "application/x-soundboard-sounds")).decode().split(",")
                        self.sounds_dropped.emit([i for i in ids if i],
                                                 item.data(0, _ID))
                        ev.acceptProposedAction()
                        return True
                ev.ignore()
                return True
        return super().eventFilter(obj, ev)
