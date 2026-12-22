"""The question windows of PDF Editor, and its look.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

Each window only asks: the main window does what was answered. Every question
goes through Asking.exec(), and every plain message through say() or ask().
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import os
import re
from contextlib import contextmanager

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QRadioButton, QSizePolicy, QVBoxLayout, QWidget)

import pdf_editor_markup as markup
import pdf_editor_sheet as sheet
from pdf_editor_area import Piece, see_through
from pdf_editor_doc import KEEP, PICTURE_TYPES, parse_page_list
from pdf_editor_scan import whiten

TITLE = "Free PDF Editor and OCR"
LOOK = """
QWidget { color: black; font-family: "Segoe UI"; font-size: 10pt; }
QMainWindow, QDialog, QScrollArea, #panel { background: #f1f3f5; }
QPushButton { background: #ffffff; border: 1px solid #6d747b; border-radius: 5px; padding: 5px 7px;
              font-weight: 600; }
QPushButton:hover { background: #e3eefc; border-color: #1c64d8; }
QPushButton:pressed { background: #c9defa; }
QPushButton:focus { border: 2px solid #1c64d8; padding: 4px 6px; }
QPushButton[on="true"] { background: #cfe1fb; border: 2px solid #1c64d8; padding: 4px 6px; }
QPushButton[off="true"] { color: #8d9297; background: #f1f3f5; border-color: #c3c8cc; }
QPushButton[tall="true"] { padding: 1px 4px; }
QPushButton[main="true"] { background: #dcebff; border: 2px solid #1c64d8; font-size: 12pt;
                           padding: 9px 16px; }
QLabel[group="true"] { font-weight: 700; font-size: 9.5pt; }
QLabel[heading="true"] { font-weight: 700; font-size: 14pt; }
QLabel[problem="true"] { font-weight: 600; color: #a51313; }
QFrame[band="true"] { background: #ffe97a; border: 1px solid #c9a800; border-radius: 4px; }
QFrame[band="true"] QLabel { background: transparent; }
QFrame[flash="true"] { background: #ff9d2e; border: 1px solid #a34f00; border-radius: 4px; }
#marks { background: #f1f3f5; border: 2px solid #1c64d8; }
#result { background: white; border: 2px solid #1c64d8; border-radius: 6px; }
#result QLabel { background: transparent; }
#matched { background: white; border: 2px solid #1c64d8; border-radius: 6px; padding: 6px 10px; }
QLabel[result="true"] { font-weight: 700; font-size: 18pt; }
QLineEdit, QPlainTextEdit, QComboBox, QListView, QTreeWidget { background: white; border: 1px solid #8a9198;
              border-radius: 3px; padding: 3px; }
QListView::item:selected, QTreeWidget::item:selected, QComboBox QAbstractItemView::item:selected,
QMenu::item:selected { background: #cfe1fb; color: black; }
QRadioButton, QCheckBox { padding: 3px; }
QScrollBar:vertical { background: #e2e5e8; width: 16px; margin: 0; }
QScrollBar:horizontal { background: #e2e5e8; height: 16px; margin: 0; }
QScrollBar::handle { background: #8d959c; border-radius: 5px; margin: 2px; }
QScrollBar::handle:vertical { min-height: 34px; }
QScrollBar::handle:horizontal { min-width: 34px; }
QScrollBar::handle:hover { background: #5f676e; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QToolTip { color: black; background: #fffbe6; border: 1px solid #8a9198; }
"""


class TallButton(QPushButton):
    """A button of the top row: a little narrower where the window is short of room."""

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.setProperty("tall", True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return super().sizeHint() + QSize(10, 0)

    def minimumSizeHint(self) -> QSize:
        return super().sizeHint()


class StepButton(TallButton):
    """[Undo] or [Redo], and under it what that takes back: all of it when the
    window has room, and always the same width, whatever the words are."""
    LEAST, MOST = 70, 118

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.word, self.what = words, ""
        self.setMinimumWidth(self.LEAST)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(self.MOST, super().sizeHint().height())

    def show_step(self, what: str) -> None:
        self.what = what
        short = self.fontMetrics().elidedText(what, Qt.TextElideMode.ElideRight, self.width() - 10)
        self.setText(self.word + (f"\n{short}" if what else ""))
        self.setToolTip(f"{self.word}: {what}" if what else f"Nothing to {self.word.lower()} yet")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.show_step(self.what)


def button(words: str, pressed=None, main: bool = False, kind=QPushButton) -> QPushButton:
    made = kind(words.replace("&", "&&"))
    made.setProperty("main", main)
    if pressed is not None:
        made.clicked.connect(lambda: pressed())
    return made


def label(words: str, **look) -> QLabel:
    made = QLabel(words)
    made.setWordWrap(True)
    for name, value in look.items():
        made.setProperty(name, value)
    return made


class Asking(QDialog):
    """A window with a heading, what belongs to the question (self.body) and a
    row of buttons at the bottom."""

    def __init__(self, parent, heading: str, band: bool = False, wide: int = 480) -> None:
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.setStyleSheet(LOOK)
        self.setMinimumWidth(wide)
        self.answer = None
        outside = QVBoxLayout(self)
        outside.setSpacing(12)
        self.heading = label(heading, heading=True)
        if band:
            strip = QFrame()
            strip.setProperty("band", True)
            QVBoxLayout(strip).addWidget(self.heading)
            outside.addWidget(strip)
        else:
            outside.addWidget(self.heading)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        outside.addLayout(self.body)
        self.problem = label("", problem=True)
        self.problem.hide()
        outside.addWidget(self.problem)
        self.row = QHBoxLayout()
        outside.addLayout(self.row)

    def add_button(self, words: str, pressed=None, main: bool = False) -> QPushButton:
        made = button(words, pressed or self.reject, main)
        made.setAutoDefault(main)
        made.setDefault(main)
        self.row.addWidget(made, 2 if main else 1)
        return made

    def show_problem(self, words: str) -> None:
        """Say in the window what isn't right yet."""
        self.problem.setText(words)
        self.problem.show()
        self._room_for_words()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._room_for_words()

    def _room_for_words(self) -> None:
        """On a small screen Qt makes the window narrower than it planned, and
        the last line of the words would be cut off."""
        self.layout().activate()
        need = self.layout().totalHeightForWidth(self.width())
        if need > self.height():
            self.resize(self.width(), need)

    def done_with(self, answer) -> None:
        self.answer = answer
        self.accept()

    def ask(self):
        """Show the window; what was answered, or None when it was closed."""
        self.exec()
        return self.answer


def ask(parent, heading: str, text: str = "", choices=(("OK", "ok"),), band: bool = False,
        tick: str = ""):
    """A question with big buttons, the first one the likely answer: (words, answer) each.
    Returns the answer, or None when the window was closed. With `tick` (a box to
    tick) it returns (answer, ticked)."""
    window = Asking(parent, heading, band)
    if text:
        window.body.addWidget(label(text))
    box = QCheckBox(tick) if tick else None
    if box is not None:
        window.body.addWidget(box)
    for number, (words, answer) in enumerate(choices):
        window.add_button(words, lambda answer=answer: window.done_with(answer), main=number == 0)
    answer = window.ask()
    return (answer, box.isChecked()) if box is not None else answer


def say(parent, heading: str, text: str = "") -> None:
    """A plain message."""
    ask(parent, heading, text)


# ---------------------------------------------------------------- asking for words

class AskText(Asking):
    """One line to type; `read` turns it into the answer, or raises ValueError
    with a sentence that says what is wrong."""

    def __init__(self, parent, heading: str, text: str = "", start: str = "", go: str = "OK",
                 read=str, secret: bool = False) -> None:
        super().__init__(parent, heading)
        self.read = read
        if text:
            self.body.addWidget(label(text))
        self.line = QLineEdit(start)
        if secret:
            self.line.setEchoMode(QLineEdit.EchoMode.Password)
        self.line.selectAll()
        self.body.addWidget(self.line)
        self.add_button(go, self.go, main=True)
        self.add_button("Cancel")
        self.line.setFocus()

    def go(self) -> None:
        try:
            self.done_with(self.read(self.line.text().strip()))
        except ValueError as error:
            self.show_problem(str(error))


def ask_password(parent, name: str, try_number: int) -> str | None:
    text = ("That password didn't work. Try again." if try_number > 1 else
            "Type the password that opens it. It stays on this computer.")
    return AskText(parent, f"{name} has a password", text, go="Open it", secret=True).ask()


def ask_page(parent, count: int, now: int) -> int | None:
    """The page to go to (0-based)."""
    def read(text: str) -> int:
        if not text.isdigit() or not 1 <= int(text) <= count:
            raise ValueError(f"Type a page number from 1 to {count}.")
        return int(text) - 1

    return AskText(parent, "Go to which page?", f"This PDF has {count} pages.", str(now + 1), "Go", read).ask()


def read_length(text: str, unit: str) -> markup.Scale:
    """A real length, as the scale 1" = it. A unit typed behind the number
    (25' 6", 18 in, 7.5 m) counts for more than the one that was picked."""
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text.strip())        # 1,000, but not 100,5
    try:
        if re.fullmatch(r"\d*\.?\d+|\d+\.", text):
            return markup.calibrate((0, 0), (72, 0), float(text) * markup.UNITS[unit][1], unit)
        return markup.parse_scale('1" = ' + text)
    except ValueError:
        raise ValueError("Type the length as a number, like 25 or 148.6. For feet and inches: 25' 6\".") from None


class AskLength(AskText):
    """How long the line between two clicks really is, and in what unit."""

    def __init__(self, parent, count: int, unit: str) -> None:
        super().__init__(parent, "How long is that line really?",
                         "Everything you measure after this is worked out from it, in the same unit.",
                         go="Use it and measure",
                         read=lambda text: read_length(text, self.unit.currentData()))
        self.body.removeWidget(self.line)
        self.unit = QComboBox()
        for name, (words, *_) in markup.UNITS.items():
            self.unit.addItem(words, name)
        self.unit.setCurrentIndex(max(self.unit.findData(unit), 0))
        across = QGridLayout()
        for column, (words, box) in enumerate((("Length", self.line), ("Unit", self.unit))):
            across.addWidget(label(words, group=True), 0, column)
            across.addWidget(box, 1, column)
        self.body.addLayout(across)
        self.tick = QCheckBox(f"All {count} pages have this scale")
        if count > 1:
            self.body.addWidget(self.tick)
        self.line.setFocus()


def ask_distance(parent, count: int = 1, unit: str = "ft") -> tuple[markup.Scale, bool] | None:
    """The real length between two clicks, and whether the scale is for all pages."""
    window = AskLength(parent, count, unit)
    known = window.ask()
    return None if known is None else (known, window.tick.isChecked())


# ---------------------------------------------------------------- which pages

class Choice(QWidget):
    """Round buttons, one under another: [(words, value)]."""

    def __init__(self, choices, start=None, changed=None) -> None:
        super().__init__()
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(2)
        self.group, self.values, self.rows = QButtonGroup(self), [], rows
        for number, (words, value) in enumerate(choices):
            made = QRadioButton(words)
            self.group.addButton(made, number)
            self.values.append(value)
            rows.addWidget(made)
            made.setChecked(value == start or (start is None and number == 0))
        if changed is not None:
            self.group.idToggled.connect(lambda _, on: on and changed())

    @property
    def value(self):
        return self.values[self.group.checkedId()]

    def pick(self, value) -> None:
        self.group.button(self.values.index(value)).setChecked(True)


class PagePick(QWidget):
    """Which pages: this one, the ones picked in the page list, all, or typed."""

    def __init__(self, count: int, here: int, picked: list[int], start: str = "", changed=None) -> None:
        super().__init__()
        self.count, self.here, self.picked = count, here, picked
        if count == 1:                                        # nothing to choose
            start, picked = "here", []
        choices = [(f"This page (page {here + 1})", "here")]
        if len(picked) > 1:
            choices.append((f"The {len(picked)} pages picked in the page list", "picked"))
        choices += [(f"All {count} pages", "all"), ("These pages:", "typed")]
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, 0)
        self.choice = Choice(choices, start or ("picked" if len(picked) > 1 else "here"), changed)
        rows.addWidget(self.choice)
        self.typed = QLineEdit()
        self.typed.setPlaceholderText("like 1-5, 8")
        self.typed.textEdited.connect(lambda: self.choice.pick("typed"))
        if changed is not None:
            self.typed.textChanged.connect(lambda: changed())
        rows.addWidget(self.typed)
        if count == 1:
            for other in (*self.choice.group.buttons()[1:], self.typed):
                other.hide()

    def pages(self) -> list[int]:
        """0-based; ValueError with a plain sentence when the typed ones can't be read."""
        what = self.choice.value
        if what == "typed":
            return parse_page_list(self.typed.text(), self.count)
        return {"here": [self.here], "picked": self.picked, "all": list(range(self.count))}[what]


def pages_words(count: int) -> str:
    return "1 page" if count == 1 else f"{count} pages"


class PagesAsk(Asking):
    """Asks which pages, with a line that says what will happen to them."""
    heading_words, go_words, start = "Which pages?", "OK", ""

    def __init__(self, parent, count: int, here: int, picked: list[int], heading: str = "",
                 go: str = "", start: str = "") -> None:
        super().__init__(parent, heading or self.heading_words)
        self.pick = PagePick(count, here, picked, start or self.start, self.update_line)
        self.body.addWidget(self.pick)
        self.add_more()
        self.line = label("", group=True)
        self.body.addWidget(self.line)
        self.add_button(go or self.go_words, self.go, main=True)
        self.add_button("Cancel")
        self.update_line()

    def add_more(self) -> None:
        """What else the window asks."""

    def words_for(self, count: int) -> str:
        return f"{pages_words(count)} picked."

    def result_for(self, pages: list[int]):
        return pages

    def update_line(self) -> None:
        if not hasattr(self, "line"):
            return
        self.problem.hide()
        self.line.show()
        try:
            self.line.setText(self.words_for(len(self.pick.pages())))
        except ValueError:
            self.line.setText("")
        if self.isVisible():
            self._room_for_words()

    def show_problem(self, words: str) -> None:
        """In place of the line that says what will happen: both may be too much for a small screen."""
        self.line.hide()
        super().show_problem(words)

    def columns(self) -> tuple[QVBoxLayout, QVBoxLayout]:
        """For a window that asks much: which pages at the left, the rest beside it."""
        row, left, right = QHBoxLayout(), QVBoxLayout(), QVBoxLayout()
        row.setSpacing(18)
        self.body.removeWidget(self.pick)
        left.addWidget(self.pick)
        for column in (left, right):
            row.addLayout(column, 1)
        self.body.addLayout(row)
        return left, right

    def go(self) -> None:
        try:
            pages = self.pick.pages()
            result = self.result_for(pages)
        except ValueError as error:
            return self.show_problem(str(error))
        self.done_with(result)


class PrintAsk(PagesAsk):
    """Answers (pages, whether at their real size)."""
    heading_words, go_words = "Print which pages?", "Pick the printer..."

    def __init__(self, parent, doc, here: int, picked: list[int]) -> None:
        self._doc = doc
        super().__init__(parent, doc.page_count, here, picked, start="picked" if len(picked) > 1 else "all")

    def add_more(self) -> None:
        self.body.addWidget(label("How large?", group=True))
        self.size = Choice((("As large as the paper allows", False), ("Real size, for drawings to scale", True)),
                           changed=self.update_line)
        self.body.addWidget(self.size)

    def words_for(self, count: int) -> str:
        words = f"{pages_words(count)} will be printed"
        if not self.size.value:
            return f"{words}, each as large as the paper allows."
        sizes = {tuple(sorted(self._doc[pno].rect.br)) for pno in self.pick.pages()}
        largest = sheet.size_words(max(short for short, _ in sizes), max(long for _, long in sizes))
        return (f"{words} at real size. {'That' if len(sizes) == 1 else 'The largest'} takes paper of {largest}. "
                "A printer can't reach the outer edge of the paper.")

    def result_for(self, pages):
        return pages, self.size.value


class RemovePages(PagesAsk):
    heading_words, go_words = "Remove which pages?", "Remove them"

    def words_for(self, count: int) -> str:
        return f"{pages_words(count)} will be removed. Undo brings them back."

    def result_for(self, pages):
        if len(pages) >= self.pick.count:
            raise ValueError("A PDF needs at least one page, so they can't all be removed.")
        return pages


class RotatePages(PagesAsk):
    """Answers (pages, degrees)."""
    heading_words, go_words = "Rotate which pages?", "Rotate them"
    WAYS = (("Right (clockwise)", 90), ("Left", -90), ("Upside down", 180))

    def add_more(self) -> None:
        self.body.addWidget(label("Which way?", group=True))
        self.way = Choice(self.WAYS, changed=self.update_line)
        self.body.addWidget(self.way)

    def words_for(self, count: int) -> str:
        way = {90: "to the right", -90: "to the left", 180: "upside down"}[self.way.value]
        return f"{pages_words(count)} will be rotated {way}."

    def result_for(self, pages):
        return pages, self.way.value


# ---------------------------------------------------------------- sheet size and edges

class SheetPick(QWidget):
    """A size of paper from a list, or typed, and how it lies: ways is [(words, way)].
    start: the place in the list that is picked at first."""

    def __init__(self, ways, changed, start: int = 0) -> None:
        super().__init__()
        self.ways, self.changed = ways, changed
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, 0)
        self.list = QComboBox()
        for name, wide, tall in sheet.SHEETS:
            self.list.addItem(f"{name}, {wide:g} x {tall:g} in", (wide, tall))
        self.list.addItem("Another size: type it", None)
        self.list.setMaxVisibleItems(self.list.count())
        self.list.setCurrentIndex(start)
        rows.addWidget(self.list)
        self.typed = QWidget()
        row = QHBoxLayout(self.typed)
        row.setContentsMargins(0, 0, 0, 0)
        self.wide, self.tall = QLineEdit(), QLineEdit()
        for line, words, hint in ((self.wide, "Width", "8.5"), (self.tall, "Height", "11")):
            line.setPlaceholderText(f"like {hint}")
            line.textEdited.connect(self._typed)
            words = label(words)
            words.setWordWrap(False)
            row.addWidget(words)
            row.addWidget(line, 1)
        words = label("inches")
        words.setWordWrap(False)
        row.addWidget(words)
        rows.addWidget(self.typed)
        rows.addWidget(label("How does the sheet lie?", group=True))
        self.way = Choice(ways, changed=changed)
        rows.addWidget(self.way)
        self.typed.hide()
        self.list.currentIndexChanged.connect(self._picked)

    def _picked(self) -> None:
        self.typed.setVisible(self.list.currentData() is None)
        if self.list.currentData() is None:
            self.wide.setFocus()
        self.changed()

    def _typed(self) -> None:
        """A typed width and height say already how the sheet lies."""
        try:
            wide, tall = self.typed_size()
        except ValueError:
            pass
        else:
            self.way.pick("sideways" if wide > tall else "upright")
        self.changed()

    def typed_size(self) -> tuple[float, float]:
        try:
            wide, tall = (markup._number(line.text().strip().rstrip("\"").removesuffix("in").strip())
                          for line in (self.wide, self.tall))
        except (ValueError, ZeroDivisionError):
            wide = tall = 0
        if not (wide and tall):
            raise ValueError("Type the width and the height in inches, like 8.5 and 11.")
        if min(wide, tall) < sheet.SMALLEST or max(wide, tall) > sheet.LARGEST:
            raise ValueError(f"A sheet can be from {sheet.SMALLEST} to {sheet.LARGEST} inches wide and high.")
        return wide, tall

    def size(self) -> tuple[float, float]:
        """Width and height in points."""
        wide, tall = self.list.currentData() or self.typed_size()
        return wide * sheet.INCH, tall * sheet.INCH


class NewPdf(Asking):
    """Answers (width, height) in points."""

    def __init__(self, parent) -> None:
        super().__init__(parent, "Start a new PDF")
        self.body.addWidget(label("How big is the sheet?", group=True))
        self.sheet = SheetPick((("Upright", "upright"), ("Sideways", "sideways")), self.problem.hide)
        self.body.addWidget(self.sheet)
        self.body.addWidget(label("It starts with one empty page. [Edit], [Add pages] adds more."))
        self.add_button("Start it", self.go, main=True)
        self.add_button("Cancel")

    def go(self) -> None:
        try:
            short, long = sorted(self.sheet.size())
        except ValueError as error:
            return self.show_problem(str(error))
        self.done_with((long, short) if self.sheet.way.value == "sideways" else (short, long))


class SheetSize(PagesAsk):
    """Answers (pages, (width, height) in points, way, enlarge).
    size: that of page `here` now, in points.
    tells: a function that says, for such an answer, what will happen."""
    heading_words, go_words = "Change the sheet size", "Change the size"

    def __init__(self, parent, count: int, here: int, picked: list[int], size, tells) -> None:
        self._size, self._tells = size, tells
        super().__init__(parent, count, here, picked)
        self.setMinimumWidth(640)

    def add_more(self) -> None:
        left, right = self.columns()
        left.insertWidget(0, label("Which pages?", group=True))
        left.addWidget(label(f"Page {self.pick.here + 1} is {sheet.size_words(*self._size)} now."))
        left.addStretch(1)
        right.addWidget(label("Which size?", group=True))
        self.sheet = SheetPick((("The way each page lies", "page"), ("Upright", "upright"), ("Sideways", "sideways")),
                               self.update_line, sheet.nearest(*self._size))
        right.addWidget(self.sheet)
        right.addWidget(label("What is on the page:", group=True))
        self.enlarge = Choice((("Make it larger or smaller, to fit", True),
                               ("Keep it as large as it is, if it fits", False)), changed=self.update_line)
        right.addWidget(self.enlarge)
        right.addStretch(1)

    def words_for(self, count: int) -> str:
        return self._tells(*self.result_for(self.pick.pages()))

    def result_for(self, pages):
        return pages, self.sheet.size(), self.sheet.way.value, self.enlarge.value


class _Edges(QWidget):
    """A picture of the page, with a blue line at each side to drag in."""
    ROOM, RIM = 290, 9                                        # dots: the longest side, and around it

    def __init__(self, picture: QImage, width: float, height: float, dragged) -> None:
        super().__init__()
        self.picture, self.dragged = picture, dragged
        self.width_, self.height_ = width, height             # of the page, in points
        self.scale = self.ROOM / max(width, height)
        self.trims = [0.0, 0.0, 0.0, 0.0]                     # left, top, right, bottom, in points
        self.held: list[int] = []
        self.setMouseTracking(True)
        self.setFixedSize(round(width * self.scale) + 2 * self.RIM, round(height * self.scale) + 2 * self.RIM)

    def lines(self) -> list[float]:
        """Where the four lines are, in dots: x, y, x, y."""
        left, top, right, bottom = self.trims
        return [self.RIM + place * self.scale for place in (left, top, self.width_ - right, self.height_ - bottom)]

    def near(self, spot) -> list[int]:
        """The line at the mouse, or two at a corner."""
        found = []
        for one, other, place in ((0, 2, spot.x()), (1, 3, spot.y())):
            lines = self.lines()
            far = {side: abs(lines[side] - place) for side in (one, other)}
            closest = min(far, key=far.get)
            if far[closest] <= 14:
                found.append(closest)
        return found

    def mousePressEvent(self, event) -> None:
        self.held = self.near(event.position())

    def mouseReleaseEvent(self, event) -> None:
        self.held = []

    def mouseMoveEvent(self, event) -> None:
        shapes = {(): Qt.CursorShape.ArrowCursor, (0,): Qt.CursorShape.SizeHorCursor, (1,): Qt.CursorShape.SizeVerCursor,
                  (0, 0): Qt.CursorShape.SizeFDiagCursor, (0, 1): Qt.CursorShape.SizeBDiagCursor}
        sides = self.held or self.near(event.position())
        self.setCursor(shapes[tuple(side % 2 for side in sides) if len(sides) < 2 else
                              (0, int((sides[0] == 0) != (sides[1] == 1)))])
        if not self.held:
            return
        size = (self.width_, self.height_)
        for side in self.held:
            along = (event.position().x(), event.position().y())[side % 2] - self.RIM
            trim = along / self.scale if side < 2 else size[side % 2] - along / self.scale
            most = size[side % 2] - self.trims[(side + 2) % 4] - sheet.LEAST
            self.trims[side] = max(0.0, min(trim, most))
        self.update()
        self.dragged(self.trims)

    def show_trims(self, trims) -> None:
        self.trims = list(trims)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        page = QRectF(self.RIM, self.RIM, self.width_ * self.scale, self.height_ * self.scale)
        painter.drawImage(page, self.picture)
        painter.setPen(QPen(QColor("#8a9198"), 1))
        painter.drawRect(page)
        left, top, right, bottom = self.lines()
        kept = QRectF(QPointF(left, top), QPointF(right, bottom))
        cut = QPainterPath()
        cut.addRect(page)
        inside = QPainterPath()
        inside.addRect(kept)
        painter.fillPath(cut.subtracted(inside), QColor(60, 66, 72, 150))
        painter.setPen(QPen(QColor("#1c64d8"), 3))
        painter.drawRect(kept)
        for x, y in ((left, (top + bottom) / 2), (right, (top + bottom) / 2), ((left + right) / 2, top),
                     ((left + right) / 2, bottom)):
            painter.fillRect(QRectF(x - 6, y - 6, 12, 12), QColor("#1c64d8"))


class CropEdges(PagesAsk):
    """Answers (pages, trims, same size): what to take off the left, top, right
    and bottom, in points, and whether what is left is enlarged to fill the
    sheet; or (pages, None, False) to bring trimmed edges back.
    scales(pages): a warning about their scales, if they have any."""
    heading_words, go_words = "Crop: trim the edges of pages", "Trim the edges"
    SIDES = ("Left", "Top", "Right", "Bottom")

    def __init__(self, parent, doc, here: int, picked: list[int], picture: QImage, scales) -> None:
        self._doc, self._here, self._picture, self._scales = doc, here, picture, scales
        super().__init__(parent, doc.page_count, here, picked)
        back = button("Bring back trimmed edges", self.bring_back)
        back.setAutoDefault(False)
        self.row.insertWidget(1, back, 1)
        self.setMinimumWidth(720)

    def add_more(self) -> None:
        left, right = self.columns()
        self.edges = _Edges(self._picture, *self._doc[self._here].rect.br, self._dragged)
        left.removeWidget(self.pick)
        left.addWidget(label(f"Drag a blue line in from an edge of page {self._here + 1}:", group=True))
        left.addWidget(self.edges, 0, Qt.AlignmentFlag.AlignHCenter)
        left.addStretch(1)
        right.addWidget(label("Or type how much to trim off:", group=True))
        grid, self.fields = QGridLayout(), []
        grid.setVerticalSpacing(4)
        for number, side in enumerate(self.SIDES):
            field = QDoubleSpinBox()
            field.setRange(0, sheet.LARGEST)
            field.setSingleStep(0.1)
            field.setSuffix(" in")
            field.valueChanged.connect(self._typed)
            self.fields.append(field)
            grid.addWidget(label(side), number // 2, 2 * (number % 2))
            grid.addWidget(field, number // 2, 2 * (number % 2) + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        right.addLayout(grid)
        right.addWidget(label("On which pages?", group=True))
        right.addWidget(self.pick)
        right.addWidget(label("And the page afterwards?", group=True))
        self.after = Choice((("Same sheet size: enlarge what is left to fill it", True),
                             ("Smaller page: everything keeps its size", False)), changed=self.update_line)
        right.addWidget(self.after)
        right.addStretch(1)

    def trims(self) -> list[float]:
        return [field.value() * sheet.INCH for field in self.fields]

    def _dragged(self, trims) -> None:
        for field, trim in zip(self.fields, trims):
            field.blockSignals(True)
            field.setValue(trim / sheet.INCH)
            field.blockSignals(False)
        self.update_line()

    def _typed(self) -> None:
        self.edges.show_trims(self.trims())
        self.update_line()

    def words_for(self, count: int) -> str:
        if not any(self.trims()):
            return "Nothing is trimmed yet."
        pages, factors = self.pick.pages(), []
        for pno in pages:
            try:
                size, kept = self._doc[pno].rect, sheet.left_over(self._doc, pno, self.trims())
            except ValueError as error:                       # too much: say so before the button is pressed
                return str(error)
            factors.append(min(size.width / kept.width, size.height / kept.height))
        if not self.after.value:
            return (f"{pages_words(count)} will be trimmed" +
                    (f" to {sheet.size_words(kept.width, kept.height)}" if count == 1 else ", the same on each") +
                    ". What is trimmed is only hidden: it stays in the file.")
        least, most = (f"{round(100 * by)}%" for by in (min(factors), max(factors)))
        return (f"{pages_words(count)} will be trimmed" +
                (f" and stay {sheet.size_words(size.width, size.height)}. " if count == 1 else " and keep their size. ") +
                ("What is left keeps its size, in the middle of the sheet: it can only get larger when you trim "
                 "both the width and the height." if most == "100%" else
                 f"What is left becomes {least if least == most else f'{least} to {most}'} of its size now." +
                 self._scales(pages)) +
                " The edges stay hidden in the file; only [Undo] brings them back.")

    def result_for(self, pages):
        if not any(self.trims()):
            raise ValueError("Nothing is trimmed yet. Drag a blue line in from an edge, or type how much.")
        for pno in pages:
            sheet.left_over(self._doc, pno, self.trims())
        return pages, self.trims(), self.after.value

    def bring_back(self) -> None:
        try:
            pages = self.pick.pages()
        except ValueError as error:
            return self.show_problem(str(error))
        if not any(sheet.is_trimmed(self._doc, pno) for pno in pages):
            return self.show_problem(("That page has" if len(pages) == 1 else "Those pages have") + " no hidden edges. "
                                     "After [Same sheet size], only [Undo] brings them back.")
        self.done_with((pages, None, False))


class ExportPages(PagesAsk):
    """Answers (pages, kind): kind is pdf, png, jpg, docx or txt."""
    heading_words, go_words = "Export which pages?", "Choose where to save..."
    KINDS = (("A new PDF", "pdf"), ("Pictures, PNG (sharpest)", "png"), ("Pictures, JPG (smaller files)", "jpg"),
             ("A Word file (just the words)", "docx"), ("A text file (just the words)", "txt"))

    def add_more(self) -> None:
        self.body.addWidget(label("Save them as:", group=True))
        self.kind = Choice(self.KINDS, changed=self.update_line)
        self.body.addWidget(self.kind)

    def words_for(self, count: int) -> str:
        if self.kind.value in ("png", "jpg"):
            return f"{count} picture{'s' * (count != 1)} will be saved. This PDF stays as it is."
        return f"{pages_words(count)} will be saved. This PDF stays as it is."

    def result_for(self, pages):
        return pages, self.kind.value


class AddPages(Asking):
    """Answers (what, at): what is blank, pdf or pictures; at is the place (0-based)."""

    def __init__(self, parent, count: int, here: int) -> None:
        super().__init__(parent, "Add pages")
        self.body.addWidget(label("Where?", group=True))
        self.where = Choice(((f"After this page (page {here + 1})", here + 1), ("Before this page", here),
                             ("At the end", count)) if here + 1 < count else
                            (("At the end (after this page)", count), ("Before this page", here)))
        self.body.addWidget(self.where)
        self.body.addWidget(label("What?", group=True))
        for words, what in (("Pages from another PDF...", "pdf"),
                            ("Pictures (JPG, PNG, TIFF...), one page each", "pictures"), ("A blank page", "blank")):
            self.body.addWidget(button(words, lambda what=what: self.done_with((what, self.where.value))))
        self.body.addWidget(label("Word and Excel files: open them in Word or Excel, save them as PDF, "
                                  "and add that PDF here."))
        self.add_button("Cancel")


# ---------------------------------------------------------------- saving

class SaveChoices(Asking):
    """Answers {"over": True or False, "options": what PdfDoc's save takes}."""

    def __init__(self, parent, name: str | None, has_password: bool, can_unflatten: bool = False) -> None:
        super().__init__(parent, "More saving choices")
        choices = [("Save a copy (the file you opened stays as it is)", False)]
        if name:
            choices.append((f"Save over {name}", True))
        self.where = Choice(choices)
        self.body.addWidget(self.where)
        self.body.addWidget(label("If you want:", group=True))
        self.lock = QCheckBox("Flatten markups and form answers in the saved file (permanent)")
        self.scrub = QCheckBox("Take out hidden details (author, title, program, dates)")
        self.shrink = QCheckBox("Make the file smaller: pictures at")
        self.dpi = QComboBox()
        for words, dpi in (("200 dots per inch (letters and forms)", 200), ("300 dots per inch (plan sheets)", 300),
                           ("150 dots per inch (only for looking at)", 150)):
            self.dpi.addItem(words, dpi)
        self.dpi.activated.connect(lambda: self.shrink.setChecked(True))
        row = QHBoxLayout()
        row.addWidget(self.shrink)
        row.addWidget(self.dpi, 1)
        self.body.addWidget(self.lock)
        self.body.addWidget(self.scrub)
        self.body.addLayout(row)
        if can_unflatten:
            self.body.addWidget(label("This PDF's flattening can be undone later. In a file made smaller "
                                      "it is permanent."))
        self.body.addWidget(label("Password:", group=True))
        self.password = Choice((("Keep the one it has", "keep"), ("Take it off", "none"), ("Give it a new one:", "new"))
                               if has_password else (("None", "keep"), ("Add one:", "new")))
        self.body.addWidget(self.password)
        self.first, self.second = QLineEdit(), QLineEdit()
        row = QHBoxLayout()
        for line, hint in ((self.first, "password"), (self.second, "the same again")):
            line.setEchoMode(QLineEdit.EchoMode.Password)
            line.setPlaceholderText(hint)
            line.textEdited.connect(lambda: self.password.pick("new"))
            row.addWidget(line)
        self.body.addLayout(row)
        self.add_button("Save", self.go, main=True)
        self.add_button("Cancel")

    def go(self) -> None:
        password = {"keep": KEEP, "none": None, "new": self.first.text()}[self.password.value]
        if self.password.value == "new":
            if not password:
                return self.show_problem("Type the password, twice.")
            if password != self.second.text():
                return self.show_problem("The two passwords aren't the same. Type them again.")
            answer = ask(self, "Write the password down",
                         "Without it nobody can open the saved file again, not even this program.",
                         (("I have it. Save", True), ("Go back", False)))
            if not answer:
                return
        self.done_with({"over": self.where.value, "options": {
            "flatten": self.lock.isChecked(), "scrub": self.scrub.isChecked(), "new_password": password,
            "shrink_dpi": self.dpi.currentData() if self.shrink.isChecked() else None}})


# ---------------------------------------------------------------- scale

class ScaleAsk(PagesAsk):
    """The drawing scale: answers (pages, text of the scale), or "click" to set it by clicking."""
    heading_words, go_words = "What is the scale of the drawing?", "Use this scale"
    COMMON = ('1" = 10\'', '1" = 20\'', '1" = 30\'', '1" = 40\'', '1" = 50\'', '1" = 100\'', '1/4" = 1\'', '1/8" = 1\'')

    def __init__(self, parent, count: int, here: int, picked: list[int], now: str = "") -> None:
        self._now = now
        super().__init__(parent, count, here, picked)

    def add_more(self) -> None:
        self.body.addWidget(label("Scale, as the title block has it:", group=True))
        self.text = QLineEdit(markup.short_scale(self._now))
        self.text.setPlaceholderText("like 1\" = 20' or 1:240")
        self.body.addWidget(self.text)
        grid = QGridLayout()
        for number, words in enumerate(self.COMMON):
            grid.addWidget(button(words, lambda words=words: self.text.setText(words)), number // 4, number % 4)
        self.body.addLayout(grid)
        self.body.addWidget(label("Half-size sheets, or not sure? Set it by something whose real length you know:"))
        self.body.addWidget(button("Click both ends of a known length...", lambda: self.done_with("click")))

    def words_for(self, count: int) -> str:
        return f"The scale will be used on {pages_words(count)}."

    def result_for(self, pages):
        typed = self.text.text().strip()
        markup.parse_scale(typed)                             # says what is wrong
        return pages, self._now if self._now and typed == markup.short_scale(self._now) else typed


# ---------------------------------------------------------------- the signature

class _Ink(QWidget):
    """White paper to sign on with the mouse."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(520, 180)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.path = QPainterPath()
        self.drawn = False

    def mousePressEvent(self, event) -> None:
        self.path.moveTo(event.position())

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.path.lineTo(event.position())
            self.drawn = True
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.white)
        painter.setPen(QPen(Qt.GlobalColor.gray, 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.drawLine(30, 140, self.width() - 30, 140)
        self.draw(painter)

    def draw(self, painter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(Qt.GlobalColor.black, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(self.path)

    def clear(self) -> None:
        self.path, self.drawn = QPainterPath(), False
        self.update()

    def picture(self) -> np.ndarray:
        """The ink, black on white, at four times its size."""
        image = QImage(self.size() * 4, QImage.Format.Format_RGB888)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        painter.scale(4, 4)
        self.draw(painter)
        painter.end()
        return pixels_of(image)


@contextmanager
def waiting():
    """Show the waiting mouse pointer during work that takes a second or so."""
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


def pixels_of(image: QImage) -> np.ndarray:
    """A Qt picture as rows x columns x 3 (RGB)."""
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    rows = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine())
    return rows[:, :image.width() * 3].reshape(image.height(), image.width(), 3).copy()


def signature_png(pixels: np.ndarray) -> bytes:
    """Only the ink of a signature, with the paper see-through; ValueError if there is none."""
    ink = np.argwhere(pixels.min(axis=2) < 160)
    if not len(ink):
        raise ValueError("There is no writing in that picture.")
    (top, left), (bottom, right) = ink.min(axis=0), ink.max(axis=0)
    return see_through(pixels[max(top - 8, 0):bottom + 9, max(left - 8, 0):right + 9])


class SignaturePad(Asking):
    """Answers the signature as a see-through PNG (bytes), or "old" to use the one kept."""

    def __init__(self, parent, has_old: bool) -> None:
        super().__init__(parent, "Your signature", wide=560)
        self.body.addWidget(label("Sign with the mouse. It is kept on this computer only, for the next time."))
        self.ink = _Ink()
        self.body.addWidget(self.ink)
        row = QHBoxLayout()
        row.addWidget(button("Clear", self.ink.clear))
        row.addWidget(button("Use a photo or scan of my signature...", self.from_picture))
        if has_old:
            row.addWidget(button("Use the one I made before", lambda: self.done_with("old")))
        self.body.addLayout(row)
        self.add_button("Use this signature", self.go, main=True)
        self.add_button("Cancel")

    def go(self) -> None:
        if not self.ink.drawn:
            return self.show_problem("Sign in the white box first: hold the left mouse button down and write.")
        self.done_with(signature_png(self.ink.picture()))

    def from_picture(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Picture of your signature", "", picture_filter())
        if not path:
            return
        image = QImage(path)
        if image.isNull():
            return self.show_problem(f"{os.path.basename(path)} can't be read as a picture.")
        if max(image.width(), image.height()) > 2400:
            image = image.scaled(QSize(2400, 2400), Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        try:
            with waiting():
                ink = signature_png(whiten(pixels_of(image)))
            self.done_with(ink)
        except ValueError as error:
            self.show_problem(str(error))


def picture_filter() -> str:
    return "Pictures (" + " ".join("*" + kind for kind in PICTURE_TYPES) + ")"


# ---------------------------------------------------------------- a piece of a page

class PieceAsk(Asking):
    """What to do with the box that was dragged: copy it, save it, make it a stamp.

    page: the page it is on (the window must not outlive it); folder: where
    saving starts; name: for the files."""

    def __init__(self, parent, page, rect, folder: str, name: str) -> None:
        super().__init__(parent, "What's in the box", wide=560)
        self.page, self.rect, self.folder, self.name = page, rect, folder, name
        self.pieces: dict[bool, Piece | str] = {}
        self.stamped = False
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setFixedHeight(230)
        self.picture.setStyleSheet("background: white; border: 1px solid #8a9198;")
        self.body.addWidget(self.picture)
        self.way = Choice((("Everything in the box, cut off at its edges", False),
                           ("Only things that are all the way inside the box", True)), changed=self.show_piece)
        self.body.addWidget(self.way)
        self.body.addWidget(label("These make a copy. The PDF itself isn't changed."))
        grid = QGridLayout()
        for number, (words, pressed) in enumerate((
                ("Copy the picture", self.copy_picture), ("Copy the words", self.copy_words),
                ("New stamp...", self.new_stamp), ("Save as PNG picture...", self.save_png),
                ("Save as PDF...", self.save_pdf))):
            grid.addWidget(button(words, pressed), number // 3, number % 3)
        self.body.addLayout(grid)
        self.line = label("", group=True)
        self.body.addWidget(self.line)
        self.add_button("Done", self.accept)
        self.show_piece()

    def piece(self) -> Piece | None:
        """What the round buttons say now; None after showing why there isn't any."""
        whole = self.way.value
        if whole not in self.pieces:
            try:
                with waiting():
                    self.pieces[whole] = Piece(self.page, self.rect, whole)
            except ValueError as error:
                self.pieces[whole] = str(error)
        found = self.pieces[whole]
        if isinstance(found, str):
            self.show_problem(found)
            return None
        self.problem.hide()
        return found

    def show_piece(self) -> None:
        piece = self.piece()
        if piece is None:
            return self.picture.clear()
        pixmap = QPixmap.fromImage(image_of(piece.pixels))
        self.picture.setPixmap(pixmap.scaled(520, 222, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))

    def copy_picture(self) -> None:
        if piece := self.piece():
            QApplication.clipboard().setImage(image_of(piece.pixels))
            self.line.setText("Copied. Press Ctrl+V in Word, in an email, or on a page here.")

    def copy_words(self) -> None:
        if piece := self.piece():
            words = piece.text()
            if not words:
                return self.show_problem("There are no words to copy there. On a scan, press "
                                         "[Make searchable] in part 3 first.")
            QApplication.clipboard().setText(words)
            self.line.setText(f"Copied {len(words.split())} words.")

    def _save(self, kind: str, save) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save what's in the box",
                                              os.path.join(self.folder, f"{self.name}.{kind}"),
                                              f"{kind.upper()} (*.{kind})")
        if not path:
            return
        try:
            with waiting():
                save(path)
        except OSError as error:
            return self.show_problem(f"It couldn't be saved there: {error.strerror or error}.")
        self.folder = os.path.dirname(path)
        self.line.setText(f"Saved {os.path.basename(path)}.")

    def save_png(self) -> None:
        if piece := self.piece():
            self._save("png", piece.save_png)

    def save_pdf(self) -> None:
        if piece := self.piece():
            self._save("pdf", piece.save_pdf)

    def new_stamp(self) -> None:
        if not (piece := self.piece()):
            return

        def read(text: str) -> str:
            if not re.search(r"\w", text):
                raise ValueError("Type a name for the stamp.")
            return text

        name = AskText(self, "Name the stamp", go="Keep the stamp", start="My stamp", read=read).ask()
        if not name:
            return
        try:
            with waiting():
                path = piece.save_stamp(name)
        except OSError as error:
            return self.show_problem(f"The stamp couldn't be kept: {error.strerror or error}.")
        self.stamped = True
        self.line.setText(f"Kept as \"{os.path.basename(path)[:-4]}\". You'll find it under [Edit], [Stamp].")


def image_of(pixels: np.ndarray) -> QImage:
    """Rows x columns x 3 (RGB) as a Qt picture."""
    height, width = pixels.shape[:2]
    return QImage(np.ascontiguousarray(pixels).data, width, height, width * 3, QImage.Format.Format_RGB888).copy()


# ---------------------------------------------------------------- reading a text

class ShowText(Asking):
    """A longer text to read, such as the guide."""

    def __init__(self, parent, heading: str, text: str) -> None:
        super().__init__(parent, heading, wide=700)
        box = QPlainTextEdit(text)
        box.setReadOnly(True)
        box.setMinimumHeight(380)
        box.setStyleSheet("font-size: 11pt;")
        self.body.addWidget(box)
        self.add_button("Close", self.accept, main=True)
