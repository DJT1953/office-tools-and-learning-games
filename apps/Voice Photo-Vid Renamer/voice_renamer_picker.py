"""
voice_renamer_picker.py

The Voice Photo-Vid Renamer's own file picker: Details view (Name, Date taken, Date
modified, Size) in big print, sorted by a "Sort by" list or by clicking a heading,
folders first. Single clicks only: click a row, then the big button. The sort chosen
is the order the program then goes through the files.
"""

import os
import time

from PySide6.QtCore import QFileInfo, QStandardPaths, QStorageInfo, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileIconProvider, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

import voice_renamer_files as vf

CLICK_BOUNCE_S = 0.4
# Each order of voice_renamer_files.ORDERS as (column, direction) in the table.
_SORTS = {
    "name": (0, Qt.SortOrder.AscendingOrder), "name_desc": (0, Qt.SortOrder.DescendingOrder),
    "taken_old": (1, Qt.SortOrder.AscendingOrder), "taken_new": (1, Qt.SortOrder.DescendingOrder),
    "modified_old": (2, Qt.SortOrder.AscendingOrder),
    "modified_new": (2, Qt.SortOrder.DescendingOrder),
    "size_small": (3, Qt.SortOrder.AscendingOrder), "size_big": (3, Qt.SortOrder.DescendingOrder),
}
_ORDER_OF = {sort: order for order, sort in _SORTS.items()}


def when(moment) -> str:
    """1/4/2013  7:24 AM (no leading zeros)."""
    if not moment:
        return ""
    return f"{moment.month}/{moment.day}/{moment.year}  {moment.strftime('%I:%M %p').lstrip('0')}"


def megabytes(size: int) -> str:
    if size < 1_000_000:
        return f"{max(1, round(size / 1000))} KB"
    return f"{size / 1_000_000:,.1f} MB"


class Row(QTreeWidgetItem):
    """A row that sorts by real dates and sizes (not their words), folders always first."""

    def __init__(self, path: str, is_folder: bool):
        super().__init__()
        self.path = path
        self.is_folder = is_folder
        name = os.path.basename(path.rstrip("\\/")) or path
        self.setText(0, name)
        self.setIcon(0, QFileIconProvider().icon(QFileInfo(path)))
        if is_folder:
            self.keys = (vf.natural_key(name), None, None, None)
            return
        taken, changed, size = vf.date_taken(path), vf.modified(path), vf.size(path)
        self.setText(1, when(taken))
        self.setText(2, when(changed))
        self.setText(3, megabytes(size))
        self.setTextAlignment(3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # Without a camera date a file counts by its date modified, as when going through them.
        self.keys = (vf.natural_key(path), taken or changed, changed, size)

    def __lt__(self, other):
        tree = self.treeWidget()
        column = tree.sortColumn() if tree else 0
        ascending = not tree or tree.header().sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        if self.is_folder != other.is_folder:
            # Qt reverses the comparison for a descending sort; folders stay on top either way.
            return self.is_folder if ascending else other.is_folder
        if self.is_folder or self.keys[column] == other.keys[column]:
            return self.keys[0] < other.keys[0] if ascending else self.keys[0] > other.keys[0]
        return self.keys[column] < other.keys[column]


class PickerDialog(QDialog):

    def __init__(self, parent, folder: str, order: str):
        super().__init__(parent)
        self.setWindowTitle("Pick the first picture, video or song")
        self.folder = ""
        self.chosen: str | None = None
        self.last_click = 0.0
        base = QApplication.font().pointSizeF() or 10.0

        def font(scale, bold=False):
            f = QFont(QApplication.font())
            f.setPointSizeF(base * scale)
            f.setBold(bold)
            return f

        def button(text, slot, height, bold=False):
            b = QPushButton(text)
            b.setMinimumHeight(height)
            b.setFont(font(1.1 if bold else 1.0, bold))
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda: self._clicked(slot))
            return b

        self.places = QComboBox()
        self.places.setFont(font(1.0))
        self.places.setMinimumHeight(40)
        self.places.addItem("(pick a place)", None)
        for label, path in self._place_list():
            self.places.addItem(label, path)
        self.places.activated.connect(self._place_chosen)
        self.up_button = button("Up one folder", self.up, 44)
        self.folder_label = QLabel("")
        self.folder_label.setFont(font(1.05, True))
        self.folder_label.setWordWrap(True)
        self.sort_by = QComboBox()
        self.sort_by.setFont(font(1.0))
        self.sort_by.setMinimumHeight(40)
        for key, label in vf.ORDERS.items():
            self.sort_by.addItem(label, key)
        self.sort_by.currentIndexChanged.connect(self._sort_chosen)

        self.table = QTreeWidget()
        self.table.setColumnCount(4)
        self.table.setHeaderLabels(["Name", "Date taken", "Date modified", "Size"])
        self.table.setRootIsDecorated(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)     # keep .jpg in view
        self.table.setFont(font(1.0))
        self.table.setSortingEnabled(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setStyleSheet("QTreeView::item { padding: 5px 2px; }")
        header = self.table.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.sortIndicatorChanged.connect(self._heading_clicked)
        self.table.currentItemChanged.connect(lambda *_: self._button_words())
        self.table.itemDoubleClicked.connect(lambda *_: self.go())

        self.note = QLabel("Click a file, then the big button. Click a folder to look inside it.")
        self.note.setWordWrap(True)
        self.note.setFont(font(1.0, True))
        self.start_button = button("Start with this file", self.go, 64, bold=True)
        self.cancel_button = button("Cancel", self.reject, 64)

        top = QHBoxLayout()
        look = QLabel("Look in:")
        look.setFont(font(1.0, True))
        top.addWidget(look)
        top.addWidget(self.places, 1)
        top.addWidget(self.up_button)
        sort_row = QHBoxLayout()
        sort_label = QLabel("Sort by:")
        sort_label.setFont(font(1.0, True))
        sort_row.addWidget(sort_label)
        sort_row.addWidget(self.sort_by)
        sort_row.addStretch(1)
        actions = QHBoxLayout()
        actions.addWidget(self.start_button, 2)
        actions.addWidget(self.cancel_button, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.folder_label)
        layout.addLayout(sort_row)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.note)
        layout.addLayout(actions)

        screen = (parent.screen() if parent else None) or QApplication.primaryScreen()
        room = screen.availableGeometry() if screen else None
        self.resize(min(1100, room.width() - 60) if room else 1000,
                    min(800, room.height() - 60) if room else 700)
        self.sort_by.setCurrentIndex(max(0, self.sort_by.findData(order)))
        self.open_folder(folder)
        self._sort_chosen()

    # --- where to look
    @staticmethod
    def _place_list() -> list[tuple[str, str]]:
        places = []
        for label, kind in (("Pictures", QStandardPaths.StandardLocation.PicturesLocation),
                            ("Desktop", QStandardPaths.StandardLocation.DesktopLocation),
                            ("Documents", QStandardPaths.StandardLocation.DocumentsLocation),
                            ("Downloads", QStandardPaths.StandardLocation.DownloadLocation)):
            path = QStandardPaths.writableLocation(kind)
            if path and os.path.isdir(path):
                places.append((label, os.path.normpath(path)))
        for volume in QStorageInfo.mountedVolumes():
            if volume.isValid() and volume.isReady():
                root = os.path.normpath(volume.rootPath())
                name = volume.displayName()
                label = root if not name or name == volume.rootPath() else f"{root}  {name}"
                places.append((label, root))
        return places

    def open_folder(self, folder: str) -> None:
        folder = os.path.normpath(folder) if folder else folder
        try:
            names = os.listdir(folder)
        except (OSError, TypeError):
            self.note.setText(f"That folder can't be opened (is the flash drive still in?): "
                              f"{folder}")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)   # reading camera dates
        try:
            self.table.setSortingEnabled(False)
            self.table.clear()
            for name in names:
                path = os.path.join(folder, name)
                if os.path.isdir(path):
                    self.table.addTopLevelItem(Row(path, True))
                elif os.path.isfile(path) and vf.is_listed(path):
                    self.table.addTopLevelItem(Row(path, False))
            self.table.setSortingEnabled(True)
        finally:
            QApplication.restoreOverrideCursor()
        self.folder = folder
        self.folder_label.setText(folder)
        here = next((i for i in range(1, self.places.count())
                     if os.path.normcase(self.places.itemData(i)) == os.path.normcase(folder)), 0)
        self.places.setCurrentIndex(here)         # "(pick a place)" unless it is one of them
        self._sort_chosen()
        self.table.setCurrentItem(None)
        self._button_words()
        files = sum(not self.table.topLevelItem(i).is_folder
                    for i in range(self.table.topLevelItemCount()))
        self.note.setText("Click a file, then the big button. Click a folder to look inside it."
                          if files else "No pictures, videos or songs here. Click a folder to look "
                          "inside it, or pick another place in Look in.")

    def _place_chosen(self, index: int) -> None:
        place = self.places.itemData(index)
        if place:
            self.open_folder(place)

    def up(self) -> None:
        parent = os.path.dirname(self.folder.rstrip("\\/"))
        if parent and os.path.normcase(parent) != os.path.normcase(self.folder):
            self.open_folder(parent)
        else:
            self.note.setText("This is the top of the drive. Pick another place in Look in.")

    # --- sorting
    def _sort_chosen(self, *_) -> None:
        column, direction = _SORTS.get(self.sort_by.currentData(), _SORTS["name"])
        self.table.header().blockSignals(True)
        self.table.sortItems(column, direction)
        self.table.header().blockSignals(False)

    def _heading_clicked(self, column: int, direction) -> None:
        order = _ORDER_OF.get((column, direction))
        if order:
            self.sort_by.blockSignals(True)
            self.sort_by.setCurrentIndex(self.sort_by.findData(order))
            self.sort_by.blockSignals(False)

    # --- picking
    def _clicked(self, slot) -> None:
        now = time.monotonic()
        if now - self.last_click < CLICK_BOUNCE_S:      # a shaky second click
            return
        self.last_click = now
        slot()

    def _button_words(self) -> None:
        item = self.table.currentItem()
        self.start_button.setText("Open this folder" if item is not None and item.is_folder
                                  else "Start with this file")

    def go(self) -> None:
        item = self.table.currentItem()
        if item is None:
            self.note.setText("Click a file in the list first (or a folder to look inside it).")
            return
        if item.is_folder:
            self.open_folder(item.path)
            return
        self.chosen = item.path
        self.accept()

    @property
    def order(self) -> str:
        return self.sort_by.currentData()

    def choose(self) -> tuple[str, str] | None:
        """Show it; returns (the file picked, the sort order chosen), or None."""
        if self.exec() == QDialog.DialogCode.Accepted and self.chosen:
            return self.chosen, self.order
        return None
