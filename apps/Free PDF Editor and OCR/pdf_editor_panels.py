"""The page list and the Find panel of PDF Editor.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import time
import uuid

import pymupdf
from PySide6.QtCore import (QAbstractListModel, QEvent, QMimeData, QModelIndex, QPointF, QRect, QRectF, QSize, Qt,
                            QTimer, Signal)
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListView, QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

import pdf_editor_search as search
from pdf_editor_dialogs import Choice, button, label, pages_words
from pdf_editor_view import picture_of

SMALL, MEDIUM = 108, 132       # pixels, the longer side of a page in the list and side by side
LISTED = 2000                  # places listed at most; a search for "e" needn't fill the memory


# ---------------------------------------------------------------- the page list

class _Pages(QAbstractListModel):
    """The pages of the open PDF. Their small pictures are drawn one by one,
    when the window has nothing else to do."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.count = 0
        self.mark = uuid.uuid4().bytes     # so pages dragged from another window aren't taken for these
        self.pictures: dict[int, QPixmap] = {}
        self.wanted: list[int] = []

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else self.count

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        pno = index.row()
        if role == Qt.ItemDataRole.DisplayRole:
            return str(pno + 1)
        if role == Qt.ItemDataRole.DecorationRole:
            if pno not in self.pictures and pno not in self.wanted:
                self.wanted.append(pno)
            return self.pictures.get(pno)
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"Page {pno + 1}. Click to go there; drag to move it; right-click for more."
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled

    def supportedDropActions(self):
        return Qt.DropAction.MoveAction | Qt.DropAction.CopyAction

    def mimeTypes(self) -> list[str]:
        return ["application/x-pdf-editor-pages"]

    def mimeData(self, indexes) -> QMimeData:
        data = QMimeData()
        data.setData(self.mimeTypes()[0], self.mark)
        return data


class _Painter(QStyledItemDelegate):
    """A page's picture with its number under it."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(self.parent().thumb + 14, self.parent().thumb + 30)

    def paint(self, painter, option, index) -> None:
        picked = bool(option.state & QStyle.StateFlag.State_Selected)
        if picked:
            painter.fillRect(option.rect, QColor("#cfe1fb"))
        picture = index.data(Qt.ItemDataRole.DecorationRole)
        thumb = self.parent().thumb
        size = picture.size() / picture.devicePixelRatio() if picture else QSize(thumb * 3 // 4, thumb)
        area = option.rect
        place = QRect(area.center().x() - round(size.width() / 2), area.top() + 4 + (thumb - round(size.height())),
                      round(size.width()), round(size.height()))
        if picture:
            painter.drawPixmap(place, picture)
        else:
            painter.fillRect(place, Qt.GlobalColor.white)
        painter.setPen(QPen(QColor("#1c64d8" if picked else "#6d747b"), 2 if picked else 1))
        painter.drawRect(place)
        painter.setPen(Qt.GlobalColor.black)
        painter.drawText(QRect(area.left(), area.bottom() - 21, area.width(), 20), Qt.AlignmentFlag.AlignCenter,
                         index.data())


class PageList(QListView):
    """All pages, small and in order: one under another, or in rows when there
    is room. Dragging moves the pages that are picked."""
    went = Signal(int)                     # a page was clicked
    moved = Signal(list, int)              # these pages were dragged to before this one
    remove_asked = Signal()                # the Delete key

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.pdf = None
        self.thumb = SMALL
        self.drop_at: int | None = None    # while dragging: the pages go before this one
        self.may_draw = lambda: True       # the pages in the big view go first
        self.pages = _Pages(self)
        self.setModel(self.pages)
        self.setItemDelegate(_Painter(self))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDropIndicatorShown(False)  # paintEvent shows a plainer one
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(40)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.clicked.connect(lambda index: self.went.emit(index.row()))
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._draw_next)

    def set_document(self, pdf) -> None:
        self.pdf = pdf
        self.refresh(None)
        self.scrollToTop()

    def refresh(self, pnos: list[int] | None) -> None:
        """These pages look different now (None: any of them, or their order)."""
        pages = self.pages
        count = self.pdf.page_count if self.pdf else 0
        if pnos is None or count != pages.count:
            at = self.verticalScrollBar().value()
            pages.beginResetModel()
            pages.count, pages.pictures, pages.wanted = count, {}, []
            pages.endResetModel()
            self.doItemsLayout()
            self.verticalScrollBar().setValue(at)
        else:
            for pno in pnos:
                pages.pictures.pop(pno, None)
            self.viewport().update()
        self._timer.start() if self.pdf else self._timer.stop()

    def set_medium(self, medium: bool) -> None:
        """Bigger pictures, for arranging pages side by side, or small ones."""
        self.thumb = MEDIUM if medium else SMALL
        self.refresh(None)

    def hold(self, held: bool) -> None:
        """Stop drawing while a long job has the PDF, or go on again."""
        if held or self.pdf is None:
            self._timer.stop()
        else:
            self._timer.start()

    def _draw_next(self) -> None:
        pages = self.pages
        if not pages.wanted or not self.may_draw():
            return
        seen = [pno for pno in pages.wanted if self.visualRect(pages.index(pno)).intersects(self.viewport().rect())]
        pages.wanted = []                  # those still missing are asked for again when painted
        for pno in seen[:1]:
            ratio = self.devicePixelRatioF()
            try:
                page = self.pdf.doc[pno]
                zoom = self.thumb * ratio / max(page.rect.width, page.rect.height)
                picture = QPixmap.fromImage(picture_of(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                                                       alpha=False)))
            except Exception:              # a damaged page: a blank one stands in
                picture = QPixmap(round(self.thumb * ratio * 0.75), round(self.thumb * ratio))
                picture.fill(Qt.GlobalColor.white)
            picture.setDevicePixelRatio(ratio)
            pages.pictures[pno] = picture
            index = pages.index(pno)
            pages.dataChanged.emit(index, index)
            self.viewport().update()

    def picked(self) -> list[int]:
        """The pages that are picked, in order."""
        return sorted(index.row() for index in self.selectedIndexes())

    def pick(self, pnos: list[int]) -> None:
        self.clearSelection()
        for pno in pnos:
            if pno < self.pages.count:
                self.selectionModel().select(self.pages.index(pno), self.selectionModel().SelectionFlag.Select)

    def follow(self, pno: int) -> None:
        """The view shows this page now: bring it into sight here, and pick it
        unless several are picked."""
        if pno >= self.pages.count:
            return
        index = self.pages.index(pno)
        if len(self.selectedIndexes()) <= 1:
            self.setCurrentIndex(index)
        self.scrollTo(index)

    @property
    def in_rows(self) -> bool:
        """Whether pages are side by side."""
        return self.pages.count > 1 and self.visualRect(self.pages.index(1)).left() > (
            self.visualRect(self.pages.index(0)).left())

    def place_at(self, spot) -> int:
        """Pages dropped here go before this page (page count: at the end)."""
        places = [self.visualRect(self.pages.index(pno)) for pno in range(self.pages.count)]
        if not self.in_rows:
            return sum(spot.y() > place.center().y() for place in places)
        row = [pno for pno, place in enumerate(places) if place.top() <= spot.y() <= place.bottom()]
        if not row:
            return 0 if spot.y() < places[0].top() else self.pages.count
        return row[0] + sum(spot.x() > places[pno].center().x() for pno in row)

    def _ours(self, event) -> bool:
        """Whether it is this list's own pages that are being dragged."""
        return event.mimeData().data(self.pages.mimeTypes()[0]).data() == self.pages.mark

    def dragEnterEvent(self, event) -> None:
        super().dragEnterEvent(event)
        event.setAccepted(self._ours(event))

    def dragMoveEvent(self, event) -> None:
        super().dragMoveEvent(event)           # scrolls when the mouse is near the edge
        event.setAccepted(self._ours(event))
        if self._ours(event):
            self._show_drop(self.place_at(event.position().toPoint()))

    def dragLeaveEvent(self, event) -> None:
        super().dragLeaveEvent(event)
        self._show_drop(None)

    def _show_drop(self, at: int | None) -> None:
        if at != self.drop_at:
            self.drop_at = at
            self.viewport().update()

    def dropEvent(self, event) -> None:
        self._show_drop(None)
        if not self._ours(event):
            return event.ignore()
        event.setDropAction(Qt.DropAction.CopyAction)        # nothing for Qt to take away
        event.accept()
        pnos, before = self.picked(), self.place_at(event.position().toPoint())
        QTimer.singleShot(0, lambda: self.moved.emit(pnos, before))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.drop_at is None or not self.pages.count:
            return
        last = self.drop_at == self.pages.count              # a thick line where the pages will go
        place = self.visualRect(self.pages.index(self.drop_at - last))
        if self.in_rows:
            line = QRect(place.right() - 2 if last else place.left() - 2, place.top() + 4, 5, place.height() - 8)
        else:
            line = QRect(place.left() + 4, place.bottom() - 2 if last else place.top() - 2, place.width() - 8, 5)
        QPainter(self.viewport()).fillRect(line, QColor("#1c64d8"))

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Delete and self.picked():
            return self.remove_asked.emit()
        super().keyPressEvent(event)
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home,
                           Qt.Key.Key_End):
            self.went.emit(self.currentIndex().row())


# ---------------------------------------------------------------- finding words

def words_around(page_words, rect, most: int = 70) -> str:
    """The line of the page that a place is on, cut to about `most` letters."""
    middle = (rect.tl + rect.br) / 2
    at = next((k for k, word in enumerate(page_words)
               if (pymupdf.Rect(word[:4]) + (-1, -1, 1, 1)).contains(middle)), None)
    if at is None:
        return ""
    first = last = at
    text = page_words[at][4]
    while True:
        before = first > 0 and page_words[first - 1][5:7] == page_words[at][5:7]
        after = last + 1 < len(page_words) and page_words[last + 1][5:7] == page_words[at][5:7]
        if not (before or after) or len(text) > most:
            return ("... " if before else "") + text + (" ..." if after else "")
        if before:
            first -= 1
            text = page_words[first][4] + " " + text
        if after:
            last += 1
            text += " " + page_words[last][4]


class MarkMenu(QFrame):
    """What [Edit] drops down: a button for every markup tool, and beside those
    the commands for whole pages, which start at once.

    One click on a tool turns it on for one markup; a second click soon after
    locks it: then it stays on. Until the second click can't come any more (the
    mouse left, or the time is up), the choice waits."""
    chosen = Signal(str, bool)                # the tool's name, and whether it is locked
    TIP = "Click a tool to use it one time. Double-click to lock it on, until you press Esc or another button."
    WAIT = 1.0                                # seconds; long, for hands that aren't quick

    def __init__(self, parent, groups, beside, make_button) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("marks")
        self.buttons, self.first, self._since = {}, None, 0.0
        across = QHBoxLayout(self)
        across.setContentsMargins(10, 8, 10, 10)
        across.setSpacing(16)
        rows, side = QVBoxLayout(), QVBoxLayout()
        for column in (rows, side):
            column.setSpacing(5)
            across.addLayout(column)
        self.band = QFrame()
        self.band.setProperty("band", True)
        self.tip = label(self.TIP)
        self.tip.setStyleSheet("font-weight: 600;")
        QVBoxLayout(self.band).addWidget(self.tip)
        rows.addWidget(self.band)
        for heading, made in groups:
            rows.addWidget(label(heading, group=True))
            grid = QGridLayout()
            grid.setSpacing(5)
            for number, (words, name, tip) in enumerate(made):
                one = make_button(words, name, tip, lambda name=name: self.clicked(name))
                one.setMinimumSize(112, 32)
                self.buttons[name] = one
                grid.addWidget(one, number // 3, number % 3)
            grid.setColumnStretch(3, 1)
            rows.addLayout(grid)
        rows.addStretch(1)
        for heading, made in beside:
            side.addWidget(label(heading, group=True))
            for words, name, tip in made:
                one = make_button(words, name, tip, lambda name=name: self.start(name))
                one.setMinimumSize(132, 32)
                side.addWidget(one)
        side.addStretch(1)
        self._timer = QTimer(self, interval=40, timeout=self._wait)
        self._flashes = 0
        self._flash_timer = QTimer(self, interval=260, timeout=self._flash)

    def open_under(self, made) -> None:
        self.first = None
        self._look_on(None)
        self._say(self.TIP)
        self.adjustSize()
        room, at = self.screen().availableGeometry(), made.mapToGlobal(made.rect().bottomLeft())
        self.move(max(room.left(), min(at.x(), room.right() - self.width())),
                  max(room.top(), min(at.y() + 2, room.bottom() - self.height())))
        self.show()
        self.band.setFixedHeight(self.band.height())          # no button may move between two clicks

    def clicked(self, name: str) -> None:
        if name == self.first:
            return self.decide(True)
        self.first, self._since = name, time.monotonic()
        self._look_on(name)
        self._say(f"Click [{self.buttons[name].text().rstrip(chr(0x25be) + ' ')}] again now to lock it on.")
        self._timer.start()

    def start(self, name: str) -> None:
        """A command, not a tool: there is nothing to lock."""
        self.first = None
        self.hide()
        self.chosen.emit(name, False)

    def decide(self, locked: bool) -> None:
        """The choice is made: close, and turn the tool on."""
        name, self.first = self.first, None
        self._timer.stop()
        self.hide()
        if name is not None:
            self.chosen.emit(name, locked)

    def _wait(self) -> None:
        if time.monotonic() - self._since > self.WAIT or not self.mouse_inside():
            self.decide(False)

    def mouse_inside(self) -> bool:
        return self.rect().contains(self.mapFromGlobal(QCursor.pos()))

    def _look_on(self, name: str | None) -> None:
        for each, made in self.buttons.items():
            if bool(made.property("on")) != (each == name):
                made.setProperty("on", each == name)
                made.style().unpolish(made)
                made.style().polish(made)

    def _say(self, words: str) -> None:
        """Say it, and flash it three times."""
        self.tip.setText(words)
        self._flashes = 6
        self._flash_timer.start()
        self._flash()

    def _flash(self) -> None:
        self._flashes -= 1
        self.band.setProperty("flash", self._flashes > 0 and self._flashes % 2 == 1)
        self.band.style().unpolish(self.band)
        self.band.style().polish(self.band)
        if self._flashes <= 0:
            self._flash_timer.stop()

    def mousePressEvent(self, event) -> None:
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)    # a click beside it only closes it
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.first = None
            self.hide()
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()
        self._flash_timer.stop()
        if self.first is not None:                # closed by a click beside it, after one on a tool
            QTimer.singleShot(0, lambda: self.decide(False))


class ResultBox(QFrame):
    """A small pop-up beside what was measured, or beside words that were picked:
    [Copy], and buttons that put something on the page. It is gone at the next
    click anywhere else, and that click still does its own work."""

    def __init__(self, view) -> None:
        super().__init__(view)
        self.view, self._gone, self._keep, self._text = view, None, None, ""
        self.setObjectName("result")
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)      # its own clicks stay in it
        self.name, self.words = label(""), label("", result=True)
        self.words.setWordWrap(False)
        self.copy = button("Copy", self._copy)
        self.highlight = button("Highlight", lambda: self._put_on_page(True))
        self.line = button("", lambda: self._put_on_page(False))
        self.labeled = button("", lambda: self._put_on_page(True))
        for one in (self.copy, self.highlight, self.line, self.labeled):
            one.setMinimumSize(140, 34)
            one.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        rows = QVBoxLayout(self)
        rows.setContentsMargins(12, 6, 12, 10)
        rows.setSpacing(3)
        self.measured = self.words, label("Put on the page:"), self.line, self.labeled    # not for picked words
        for part in (self.name, self.words, self.copy, self.highlight, *self.measured[1:]):
            rows.addWidget(part)
        self.hide()

    def show_result(self, name: str, words: str, spots, gone, keep) -> None:
        """spots: what was measured, in the view, the last click last. gone() is called
        when the box closes, keep(label) to put the line on the page."""
        line = "Outline" if name == "Area" else "Line"
        self.line.setText(line)
        self.labeled.setText(f"{line} and label")
        self.words.setText(words)
        self._open(name, words, spots, gone, keep, True)

    def show_words(self, name: str, text: str, spots, highlight) -> None:
        """Words that were picked: name says how many, highlight() marks them yellow."""
        self._open(name, text, spots, lambda: None, lambda _: highlight(), False)

    def _open(self, name: str, text: str, spots, gone, keep, measured: bool) -> None:
        self.put_away()
        self.name.setText(name)
        self.copy.setText("Copy")
        for part in self.measured:
            part.setVisible(measured)
        self.highlight.setVisible(not measured)
        self._text, self._gone, self._keep = text, gone, keep
        self.layout().activate()
        self.adjustSize()
        self.place(spots)
        self.show()
        self.raise_()
        QApplication.instance().installEventFilter(self)

    def put_away(self) -> None:
        gone, self._gone = self._gone, None
        if gone is not None:
            QApplication.instance().removeEventFilter(self)
            self.hide()
            gone()

    def place(self, spots) -> None:
        """All of it in sight, off the line when there is room, and near the last spot."""
        room = QRectF(self.view.viewport().geometry().adjusted(6, 6, -6, -6))
        seen = [spot + QPointF(self.view.viewport().pos()) for spot in spots]
        parts = max(4, 80 // len(seen))
        line = [a + (b - a) * (k / parts) for a, b in zip(seen, seen[1:] + seen[:1]) for k in range(parts + 1)]
        wide, high, end = self.width(), self.height(), seen[-1]
        corners = [(x, y) for x in (end.x() + 18, end.x() - 18 - wide, end.x() - wide / 2)
                   for y in (end.y() + 18, end.y() - 18 - high, end.y() - high / 2)]
        corners += [(room.left() + (room.width() - wide) * k / 6, room.top() + (room.height() - high) * n / 6)
                    for k in range(7) for n in range(7)]
        places = []
        for x, y in corners:
            box = QRectF(max(room.left(), min(x, room.right() - wide)), max(room.top(), min(y, room.bottom() - high)),
                         wide, high)
            way = box.center() - end
            places.append((sum(box.adjusted(-8, -8, 8, 8).contains(spot) for spot in line),
                           way.x() ** 2 + way.y() ** 2, box.x(), box.y()))
        self.move(*(round(part) for part in min(places)[2:]))

    def _copy(self) -> None:
        QApplication.clipboard().setText(self._text)
        self.copy.setText("Copied")

    def _put_on_page(self, with_label: bool) -> None:
        keep = self._keep
        self.put_away()
        keep(with_label)

    def eventFilter(self, watched, event) -> bool:
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget)
                and watched is not self and not self.isAncestorOf(watched)):
            self.put_away()
        return False


class FindPanel(QFrame):
    """Type words, see the places, step through them. The search runs a page at
    a time between the other things the window does."""
    show_hits = Signal(list, int)          # (the places, which one to go to)
    go_to = Signal(int)
    read_asked = Signal()                  # [Make them searchable]
    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("panel")
        self.pdf = None
        self.hits: list[tuple[int, pymupdf.Rect]] = []
        self.at = -1
        self._steps = None
        self._near_query = None            # the same words with AND, after an exact search
        self._near_steps = None            # looking for those pages, once the places are shown
        rows = QVBoxLayout(self)
        rows.setContentsMargins(8, 4, 8, 4)
        rows.setSpacing(5)
        top = QHBoxLayout()
        top.addWidget(label("FIND WORDS", group=True), 1)
        top.addWidget(button("Close", self.closed.emit))
        rows.addLayout(top)
        self.line = QLineEdit()
        self.line.setPlaceholderText("Type the words to find")
        self.line.returnPressed.connect(self.enter)
        self.line.textEdited.connect(lambda: self.count.setText(""))
        rows.addWidget(self.line)
        self.kind = Choice((("Exact words", "exact"), ("Boolean (AND, OR, NOT)", "boolean")),
                           changed=lambda: self.count.setText(""))
        rows.addWidget(self.kind)
        signs = QHBoxLayout()
        signs.setSpacing(3)
        for words, text in (("AND", " AND "), ("OR", " OR "), ("NOT", " NOT "), ('" "', '""'), ("( )", "()")):
            signs.addWidget(button(words, lambda text=text: self.put(text)))
        rows.addLayout(signs)
        self.whole = QCheckBox("Whole words only")
        self.whole.toggled.connect(lambda: self.count.setText(""))
        rows.addWidget(self.whole)
        buttons = QGridLayout()
        self.find = button("Find", self.start)
        self.previous = button("Previous", lambda: self.step(-1))
        self.next = button("Next", lambda: self.step(1))
        for column, made in enumerate((self.find, self.previous, self.next)):
            buttons.addWidget(made, 0, column)
        rows.addLayout(buttons)
        self.reading = label("")
        self.count = label("", group=True)
        self.near = button("", self.show_near)
        self.unread = label("")
        self.read = button("Make them searchable", self.read_asked.emit)
        self.results = QTreeWidget()
        self.results.setHeaderHidden(True)
        self.results.setIndentation(12)
        self.results.setWordWrap(True)
        self.results.itemClicked.connect(self._clicked)
        for part in (self.reading, self.count, self.near, self.unread, self.read):
            rows.addWidget(part)
        rows.addWidget(self.results, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._look_on)
        self.clear()

    # -- what is typed --

    def put(self, text: str) -> None:
        """Put AND, OR, NOT, quotes or brackets at the cursor, or round what is picked."""
        self.kind.pick("boolean")
        picked = self.line.selectedText()
        if text in ('""', "()"):
            self.line.insert(text[0] + picked + text[1])
            if not picked:
                self.line.cursorBackward(False)
        else:
            self.line.insert(text)
        self.line.setFocus()

    def open(self) -> None:
        self.show()
        self.line.setFocus()
        self.line.selectAll()

    def enter(self) -> None:
        """Enter finds; once found, it goes to the next place."""
        if self.hits and self.count.text() and self._steps is None:
            self.step(1)
        else:
            self.start()

    # -- searching --

    def clear(self) -> None:
        self._timer.stop()
        self._steps = self._near_query = self._near_steps = None
        self.hits, self.at = [], -1
        self.results.clear()
        self.find.setText("Find")
        for part in (self.reading, self.count, self.near, self.unread, self.read):
            part.hide()

    def set_document(self, pdf) -> None:
        self.pdf = pdf
        self.clear()

    def hold(self, held: bool) -> None:
        """Wait while a long job has the PDF, or go on again."""
        if held or (self._steps is None and self._near_steps is None):
            self._timer.stop()
        else:
            self._timer.start()

    def _say(self, part: QLabel, words: str) -> None:
        part.setText(words)
        part.setVisible(bool(words))

    def start(self) -> None:
        if self._steps is not None:                    # the button says Stop now
            return self._finish(stopped=True)
        if self.pdf is None:
            return self._say(self.count, "Open a PDF first.")
        text = self.line.text()
        try:
            query = (search.parse if self.kind.value == "boolean" else search.exact)(text)
        except search.QueryError as error:
            self.clear()
            self.show_hits.emit([], -1)
            return self._say(self.count, str(error))
        self._search(query)
        words = text.split()
        if self.kind.value == "exact" and len(words) > 1:
            try:
                self._near_query = search.parse(" AND ".join(f'"{word}"' for word in words))
            except search.QueryError:
                pass                                   # signs only, such as "- -"

    def _search(self, query) -> None:
        self.clear()
        self.query = query
        if self.kind.value == "boolean":
            self._say(self.reading, query.reading)
        self.find.setText("Stop")
        self._steps = search.search(self.pdf.doc, query, self.whole.isChecked())
        self._pages, self._not_read, self._looked = [], [], 0
        self._listed = 0
        self._timer.start()

    def _look_on(self) -> None:
        until = time.monotonic() + 0.03
        if self._steps is None:
            return self._look_near(until)
        while time.monotonic() < until:
            try:
                found = next(self._steps)
            except StopIteration:
                return self._finish()
            self._looked += 1
            if found.unread:
                self._not_read.append(found.pno)
            if found.matched:
                self._pages.append(found.pno)
                self._list(found)
        self._say(self.count, f"Looking... page {self._looked} of {self.pdf.page_count}. {self._found()}")

    def _list(self, found) -> None:
        """One page in the list, with its places."""
        rows = QTreeWidgetItem([f"Page {found.pno + 1}" + (f": {len(found.hits)} place{'s' * (len(found.hits) != 1)}"
                                                           if found.hits else "")])
        rows.setData(0, Qt.ItemDataRole.UserRole, (found.pno, -1))
        words = self.pdf.doc[found.pno].get_text("words") if found.hits and self._listed < LISTED else []
        for text, rect in found.hits:
            self.hits.append((found.pno, rect))
            if self._listed < LISTED:
                row = QTreeWidgetItem([words_around(words, rect) or text])
                row.setData(0, Qt.ItemDataRole.UserRole, (found.pno, len(self.hits) - 1))
                rows.addChild(row)
                self._listed += 1
        self.results.addTopLevelItem(rows)
        rows.setExpanded(True)

    def _found(self) -> str:
        pages = pages_words(len(self._pages))
        if self.hits:
            return f"{len(self.hits):,} place{'s' * (len(self.hits) != 1)} on {pages}."
        return f"{pages} found." if self._pages else "Nothing found yet." if self._steps else "Nothing found."

    def _finish(self, stopped: bool = False) -> None:
        self._timer.stop()
        self._steps = None
        self.find.setText("Find")
        self._say(self.count, (f"Stopped at page {self._looked}. " if stopped else "") + self._found())
        if self._not_read:
            one = len(self._not_read) == 1
            self._say(self.unread, f"{pages_words(len(self._not_read))} {'has' if one else 'have'} words that "
                                   f"haven't been read yet, so {'it was' if one else 'they were'}n't searched.")
            self.read.show()
        if self._near_query is not None and not stopped:
            self._near_steps, self._near = search.search(self.pdf.doc, self._near_query,
                                                         self.whole.isChecked()), 0
            self._timer.start()
        if self.hits:
            self.step(1)
        else:
            self.show_hits.emit([], -1)

    def _look_near(self, until: float) -> None:
        """Count the pages that have all the words, but not side by side."""
        while time.monotonic() < until:
            one = next(self._near_steps, None)
            if one is None:
                self._timer.stop()
                self._near_steps = None
                if self._near:
                    self.near.setText(f"{self._near} {'more ' if self._pages else ''}page{'s' * (self._near != 1)} "
                                      f"with all these words, apart: show")
                    self.near.show()
                return
            self._near += one.matched and one.pno not in self._pages

    def show_near(self) -> None:
        self._search(self._near_query)

    # -- stepping through --

    def step(self, way: int) -> None:
        if not self.hits:
            return self.start() if self._steps is None and self.line.text().strip() else self._say(
                self.count, "Type the words to find, then press [Find].")
        self.at = (self.at + way) % len(self.hits) if self.at >= 0 or way > 0 else len(self.hits) - 1
        self._show_place()

    def _show_place(self) -> None:
        self.show_hits.emit(self.hits, self.at)
        self._say(self.count, f"Place {self.at + 1:,} of {len(self.hits):,}, on {pages_words(len(self._pages))}.")
        for top in (self.results.topLevelItem(k) for k in range(self.results.topLevelItemCount())):
            for row in (top.child(k) for k in range(top.childCount())):
                if row.data(0, Qt.ItemDataRole.UserRole)[1] == self.at:
                    self.results.setCurrentItem(row)
                    return

    def _clicked(self, row, _column) -> None:
        pno, at = row.data(0, Qt.ItemDataRole.UserRole)
        if at >= 0:
            self.at = at
            self._show_place()
        else:
            self.go_to.emit(pno)
