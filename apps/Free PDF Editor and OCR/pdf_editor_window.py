"""The main window of PDF Editor: the buttons, and what each one does.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

Every button has a name; pressing it calls the method do_<name>, unless
button_reason(name) says why it can't work now. The window is also the "desk"
of the tools (see pdf_editor_tools): all changes to the PDF go through it.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import os
import time
import webbrowser

import pymupdf
from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (QApplication, QColorDialog, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QMainWindow, QMenu, QScrollArea, QSplitter, QStackedWidget, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import pdf_editor_area as area
import pdf_editor_dialogs as dialogs
import pdf_editor_flat as flat
import pdf_editor_fonts as fonts
import pdf_editor_forms as forms
import pdf_editor_jobs as jobs
import pdf_editor_markup as markup
import pdf_editor_ocr as ocr
import pdf_editor_scan as scan
import pdf_editor_settings as settings
import pdf_editor_sheet as sheet
import pdf_editor_tools as tools
import pdf_editor_typing as typing_tools
from pdf_editor_dialogs import TITLE, ask, button, label, pages_words, say
from pdf_editor_doc import (PICTURE_TYPES, OpenError, PdfDoc, SaveError, clean_work_folder, pages_in,
                            suggested_copy_name)
from pdf_editor_panels import FindPanel, MarkMenu, PageList, ResultBox
from pdf_editor_view import PageView, picture_of

GUIDES = ("PDF Editor - How to use.txt", "How to use.txt")     # the second in downloaded copies
SAFE_EVERY = 120                 # seconds, at least, between two safety copies of work that isn't saved yet
SAFE_BIGGEST = 300_000_000       # bytes; copying a bigger file would hold up the window for too long
OPEN_FIRST = "Open a PDF first: press [Open] in part 1."
NOT_FLAT = ("There is nothing to unflatten. [Unflatten] works on a PDF that was flattened with this program's "
            "[Flatten] button, in the way that can be undone later.")

# The groups of buttons: (heading, [(words on the button, its name, what it does)]).
TOP = (
    ("1  OPEN", (
        ("Open", "open", "Open a PDF, or make one from pictures (Ctrl+O)"),
        ("New\nPDF", "new", "Start with an empty page: pick the size of the sheet (Ctrl+N)"),
        ("Recent", "recent", "The files opened last"),
        ("Unflatten", "unflatten", "Bring back markups and form boxes that were flattened in this program, "
                                   "in the way that can be undone"),
        ("Print", "print", "Print pages (Ctrl+P)"),
        ("Find\nwords", "find", "Find words in the whole PDF (Ctrl+F)"),
        ("Go to\npage", "go_to_page", "Go to a page by its number (Ctrl+G)"))),
    ("4  EDIT", (
        ("Edit \u25be", "edit", "Type, draw, stamp and highlight; add, remove, rotate, crop or resize pages"),
        ("Select", "select", "Drag across words to copy them. Click a markup to move, resize or delete it"),
        ("Delete\nmarkup", "delete_mark", "Take the picked markup off the page (Delete)"))),
    ("TAKE IT BACK", (
        ("Undo", "undo", "Take back the last change (Ctrl+Z)"),
        ("Redo", "redo", "Do again what was taken back (Ctrl+Y)"))),
    ("6  FLATTEN", (
        ("Flatten", "flatten", "Make all markups and form answers part of the page, so nobody can move, change or "
                               "delete them"),)),
    ("7  SAVE", (
        ("Save", "save", "Save. The first time, it asks where to put a copy (Ctrl+S)"),
        ("More saving\nchoices", "save_more", "Save over the original, make it smaller, add a password, flatten only the saved file"))),
    ("HELP", (
        ("Check for\nupdates", "updates", "See whether there is a newer version"),
        ("How\nto use", "guide", "How everything works"))),
)
LEFT = (
    ("2  CLEAN UP SCANS", (
        ("Straighten", "straighten", "Turn a crooked scan level"),
        ("Whiten", "whiten", "Make gray or yellow paper white"),
        ("Remove specks", "despeckle", "Take away small dots of dirt"),
        ("Clean up all scans", "clean_all", "All three, on every scanned page"))),
    ("3  READ TEXT", (
        ("Make searchable", "read", "Read the words in scans and drawings, so they can be found"),
        ("Save words to Word", "words_docx", "All the words, as a Word file"),
        ("Save words as text", "words_txt", "All the words, as a plain text file"),
        ("Copy page text", "copy_text", "Copy the words of this page"))),
    ("LOOK OF MARKUPS", ()),
    ("MEASURE", (
        ("Measure length", "length", "Click two spots to see how far apart they are. The first time, "
                                     "click both ends of a length you know"),
        ("Measure area", "area", "How many square feet, square yards..."),
        ("Set scale", "scale", "Type the scale of the drawing, such as 1\" = 20', or change it"))),
    ("5  FORMS", (
        ("Fill in form", "form", "Type in the boxes of a fillable form"),)),
)
MARKS = (                                                     # the markup tools [Edit] drops down
    ("WORDS", (
        ("Type", "type", "Click anywhere on the page and type. The words look like the ones printed beside them"),
        ("Type over", "type_over", "A white box over printed words, with new words on it in the same lettering. "
                                   "The old words stay in the file, under the white"),
        ("Text box", "text", "Words in a box of their own"),
        ("Callout", "callout", "Words with an arrow to a spot"),
        ("Sticky note", "note", "A small note that opens when pointed at"),
        ("Highlight", "highlight", "Color words yellow"))),
    ("LINES AND SHAPES", (
        ("Line", "line", "A straight line"),
        ("Arrow", "arrow", "A line with an arrowhead"),
        ("Box", "box", "A rectangle"),
        ("Circle", "circle", "A circle or oval"),
        ("Cloud", "cloud", "A revision cloud"),
        ("Pen", "pen", "Draw with the mouse"))),
    ("STAMPS AND PICTURES", (
        ("Stamp \u25be", "stamp", "APPROVED, DRAFT, a check mark, today's date, or your own"),
        ("Signature", "signature", "Put your signature on the page"),
        ("Picture", "picture", "Put a picture on the page"))),
    ("COVER OR COPY", (
        ("White-out", "whiteout", "Cover something in white. It only covers: the words under it stay in the file"),
        ("Copy or clip", "piece", "Drag a box, then copy it, save it as PNG or PDF, or make it a stamp"))),
)
PAGES = (                                                     # and beside them, what it does to whole pages
    ("PAGES", (
        ("Add pages", "add_pages", "From a PDF or pictures, or blank"),
        ("Remove pages", "remove_pages", "Take pages out"),
        ("Rotate pages", "rotate_pages", "Rotate pages right, left or upside down"),
        ("Arrange pages", "arrange", "See all pages small, side by side, and drag them into order"),
        ("Sheet size", "sheet_size", "Put pages on a standard size of paper, such as Letter or 11 x 17"),
        ("Crop edges", "crop", "Trim the edges of pages"),
        ("Export pages", "export_pages", "Save pages as a new PDF, pictures, Word or text"))),
)
MARK_WORDS = {name: words.rstrip("\u25be ") for _, made in MARKS for words, name, _ in made}
KEEP_LOCKED = ("edit", "undo", "redo", "save", "copy", "find", "go_to_page", "zoom_in", "zoom_out", "fit_width",
               "fit_page")                                    # every other button ends a locked tool
TOOLS = {
    "type": typing_tools.TypeTool, "type_over": typing_tools.TypeOverTool, "words": typing_tools.words_tool,
    "select": tools.SelectTool, "form": tools.FormTool, "piece": tools.AreaTool,
    "text": lambda desk: tools.TextTool(desk, "text"), "callout": lambda desk: tools.TextTool(desk, "callout"),
    "note": lambda desk: tools.TextTool(desk, "note"), "highlight": tools.HighlightTool, "pen": tools.PenTool,
    "line": tools.LineTool, "arrow": lambda desk: tools.LineTool(desk, arrow=True),
    "box": lambda desk: tools.ShapeTool(desk, "box"), "circle": lambda desk: tools.ShapeTool(desk, "circle"),
    "whiteout": lambda desk: tools.ShapeTool(desk, "whiteout"), "cloud": lambda desk: tools.PolyTool(desk, "cloud"),
    "area": lambda desk: tools.PolyTool(desk, "area"), "length": tools.MeasureTool, "calibrate": tools.CalibrateTool,
    "stamp": tools.StampTool, "picture": tools.PictureTool, "signature": tools.PictureTool,
}
MATCH = "Match the page"                                      # the longest words in LOOK OF MARKUPS
ALWAYS = ("open", "new", "recent", "updates", "guide")        # buttons that need no PDF
COLORS = (("Red", "#d90000"), ("Blue", "#1450c8"), ("Green", "#0a7d28"), ("Black", "#000000"),
          ("Orange", "#e87400"), ("Purple", "#8a1fb0"))
WIDTHS = (("Thin", 0.75), ("Medium", 1.5), ("Thick", 3.0), ("Very thick", 6.0))
SIZES = (8, 9, 10, 11, 12, 14, 16, 18, 24, 30, 36, 48, 72)
BIG_SHEET = 1000                                              # points; plan sheets start with bigger marks
STAMPS = {"APPROVED": "APPROVED", "DRAFT": "DRAFT", "REVIEWED": "REVIEWED", "CHECK": "Check mark",
          "X": "X mark", "DATE": "Today's date"}


# Changes after which words are in another place on their page.
MOVES_WORDS = ("Rotate", "Straighten", "Clean up", "Make searchable", "Sheet size", "Crop", "Uncrop")


def swatch(color: str) -> QIcon:
    picture = QPixmap(40, 16)
    picture.fill(QColor(color))
    return QIcon(picture)


class Picker(QComboBox):
    """A list to pick from that the mouse wheel scrolls past, without changing it."""

    def wheelEvent(self, event) -> None:
        event.ignore()


class Panel(QWidget):
    """The left side: the groups of buttons."""

    def __init__(self, window) -> None:
        super().__init__()
        self.setObjectName("panel")
        rows = QVBoxLayout(self)
        rows.setContentsMargins(8, 4, 8, 8)
        rows.setSpacing(4)
        for heading, made in LEFT:
            rows.addWidget(label(heading, group=True))
            grid = QGridLayout()
            grid.setSpacing(4)
            row = column = 0
            for number, (words, name, tip) in enumerate(made):
                one = window.make_button(words, name, tip)
                # Two in a row where both have short words, else one across.
                short = [len(each[0]) <= 13 for each in made[number:number + 2]]
                if column or short == [True, True]:
                    grid.addWidget(one, row, column)
                    column = 1 - column
                    row += column == 0
                else:
                    grid.addWidget(one, row, 0, 1, 2)
                    row += 1
            rows.addLayout(grid)
            if not made:
                rows.addLayout(window.make_looks())
            rows.addSpacing(5)
        rows.addStretch(1)


class MainWindow(QMainWindow):
    def __init__(self, version: str = "", updates_page: str = "") -> None:
        super().__init__()
        self.version, self.updates_page = version, updates_page
        self.pdf: PdfDoc | None = None
        self.buttons, self._tool_name = {}, "select"
        self._arranging = False                   # the page list takes half the window
        self._lock = False                        # whether the tool that is turned on stays on
        self.style = markup.Style()
        self._look = "look"                       # the setting that keeps the style
        self._scales: dict[int, str] = {}         # page object number: its scale as typed
        self._mark_anyway: set[int] | None = set()   # scans not to ask about again (None: any)
        self.safety: settings.SafetyCopy | None = None
        self._safe_next = 0.0                     # when the next safety copy may be made
        self._safe_timer = QTimer(self, interval=10_000, timeout=self.keep_safe)
        self._safe_timer.start()
        self.folder = settings.load().get("folder", "")
        self.setStyleSheet(dialogs.LOOK)
        self.setAcceptDrops(True)
        self._build()
        self._shortcuts()
        self._show_look()
        self._show_state()
        self.tell("Press [Open] to start, or drop a PDF on this window.")

    # ------------------------------------------------------------ the layout

    def _build(self) -> None:
        whole = QWidget()
        whole.setObjectName("panel")
        rows = QVBoxLayout(whole)
        rows.setContentsMargins(6, 2, 6, 4)
        rows.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        for heading, made in TOP:
            group = QVBoxLayout()
            group.setSpacing(1)
            words = label(heading, group=True)
            words.setWordWrap(False)
            group.addWidget(words)
            line = QHBoxLayout()
            line.setSpacing(3)
            for words, name, tip in made:
                line.addWidget(self.make_button(words, name, tip, kind=(
                    dialogs.StepButton if name in ("undo", "redo") else dialogs.TallButton)))
            group.addLayout(line)
            top.addLayout(group)
        top.addStretch(1)
        rows.addLayout(top)
        self.marks = MarkMenu(self, MARKS, PAGES, self.make_button)
        self.marks.chosen.connect(self.press)

        self.view = PageView()
        self.view.page_changed.connect(self._page_changed)
        self.view.page_turned.connect(lambda pno: self.pages.refresh([pno]))
        self.view.zoom_changed.connect(lambda _: self._show_page())
        self.result = ResultBox(self.view)
        self.pages = PageList()
        self.pages.may_draw = self.view.is_sharp
        self.pages.went.connect(self._go_to)
        self.pages.moved.connect(lambda pnos, before: self.attempt(self._move_pages, pnos, before))
        self.pages.remove_asked.connect(lambda: self.press("remove_pages"))
        self.pages.customContextMenuRequested.connect(self._page_menu)
        self.chapters = QTreeWidget()
        self.chapters.setHeaderHidden(True)
        self.chapters.itemClicked.connect(lambda row, _: self._go_to(row.data(0, Qt.ItemDataRole.UserRole)))
        self.arranged = button("Done arranging", lambda: self.press("arrange"), main=True)
        self.arranged.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.arranged.hide()
        self.lists, listed = QTabWidget(), QWidget()
        rows_of_list = QVBoxLayout(listed)
        rows_of_list.setContentsMargins(0, 0, 0, 0)
        rows_of_list.setSpacing(4)
        rows_of_list.addWidget(self.arranged)
        rows_of_list.addWidget(self.pages, 1)
        self.lists.addTab(listed, "Pages")
        self.lists.addTab(self.chapters, "Chapters")
        self.finder = FindPanel()
        self.finder.show_hits.connect(self.view.show_hits)
        self.finder.go_to.connect(self._go_to)
        self.finder.read_asked.connect(lambda: self.press("read"))
        self.finder.closed.connect(self._close_finder)
        self.finder.hide()

        scroller = QScrollArea()
        scroller.setWidget(Panel(self))
        scroller.setWidgetResizable(True)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroller.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroller = scroller

        self.middle = QStackedWidget()
        self.middle.addWidget(self._welcome())
        self.middle.addWidget(self.view)
        parts = QSplitter()
        for part in (self.lists, self.middle, self.finder):
            parts.addWidget(part)
        parts.setStretchFactor(0, 0)
        parts.setStretchFactor(1, 1)
        parts.setStretchFactor(2, 0)
        self.parts = parts
        parts.setChildrenCollapsible(False)
        self.lists.setMinimumWidth(140)
        self.finder.setMinimumWidth(260)
        self.finder.setMaximumWidth(420)
        across = QHBoxLayout()
        across.setSpacing(4)
        across.addWidget(scroller)
        across.addWidget(parts, 1)
        rows.addLayout(across, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        for words, name, tip in (("  -  ", "zoom_out", "Smaller (Ctrl and the mouse wheel)"),
                                 ("Fit width", "fit_width", "The page as wide as the window"),
                                 ("Fit page", "fit_page", "The whole page in the window"),
                                 ("  +  ", "zoom_in", "Bigger (Ctrl and the mouse wheel)")):
            bottom.addWidget(self.make_button(words, name, tip))
        self.where = label("")
        self.where.setWordWrap(False)
        self.where.setMinimumWidth(250)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(100)
        bottom.addWidget(self.where)
        bottom.addWidget(self.status, 1)
        rows.addLayout(bottom)
        self.setCentralWidget(whole)

    def _welcome(self) -> QWidget:
        """What is shown while no PDF is open."""
        page = QWidget()
        rows = QVBoxLayout(page)
        rows.addStretch(2)
        words = label("Open a PDF to read it, mark it up, clean it or change its pages.", heading=True)
        words.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rows.addWidget(words)
        rows.addSpacing(12)
        line = QHBoxLayout()
        line.addStretch(1)
        line.addWidget(button("Open a PDF or pictures...", lambda: self.press("open"), main=True))
        line.addSpacing(12)
        line.addWidget(button("Start a new PDF...", lambda: self.press("new"), main=True))
        line.addStretch(1)
        rows.addLayout(line)
        words = label("Or drop a file on this window.")
        words.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rows.addWidget(words)
        rows.addStretch(3)
        return page

    def make_button(self, words: str, name: str, tip: str, pressed=None, **kind):
        made = button(words, pressed or (lambda: self.press(name)), **kind)
        made.setToolTip(tip)
        made.setFocusPolicy(Qt.FocusPolicy.TabFocus)      # a click leaves the keys to the page
        self.buttons[name] = made
        return made

    def make_looks(self) -> QGridLayout:
        """Color, thickness, text size and font."""
        grid = QGridLayout()
        grid.setSpacing(4)
        self.color, self.width_box, self.size_box, self.font_box = Picker(), Picker(), Picker(), Picker()
        self.color.setIconSize(QSize(28, 14))
        for words, color in COLORS:
            self.color.addItem(swatch(color), words, color)
        self.color.addItem("Other...", None)
        for words, width in WIDTHS:
            self.width_box.addItem(words, width)
        for size in SIZES:
            self.size_box.addItem(str(size), size)
        self.size_box.setEditable(True)
        self.size_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for box in (self.color, self.size_box.lineEdit()):
            box.setPlaceholderText(MATCH)
        self.font_box.addItem(MATCH, "")
        for face in fonts.usual_faces():
            self.font_box.addItem(face.title, face.name)
        self.font_box.setToolTip("For words made with [Type] and [Type over]")
        for row, (words, box) in enumerate((("Color", self.color), ("Thickness", self.width_box),
                                            ("Text size", self.size_box), ("Font", self.font_box))):
            grid.addWidget(QLabel(words), row, 0)
            grid.addWidget(box, row, 1)
        grid.setColumnStretch(1, 1)
        self.color.activated.connect(self._pick_color)
        self.width_box.activated.connect(lambda: self._restyle(width=self.width_box.currentData()))
        self.size_box.textActivated.connect(self._pick_size)
        self.font_box.activated.connect(self._pick_font)
        self.size_box.lineEdit().editingFinished.connect(lambda: self._pick_size(self.size_box.currentText()))
        return grid

    def first_size(self) -> None:
        """As big as fits the screen, but no bigger than is handy."""
        room = self.screen().availableGeometry()
        self.resize(min(1500, room.width() - 20), min(950, room.height() - 50))
        self.move(room.center() - self.rect().center())
        if room.width() < 1500:
            self.showMaximized()

    def showEvent(self, event) -> None:
        """Now the letters have their real size: make room for the widest buttons."""
        super().showEvent(event)
        if event.spontaneous():                   # only back from the taskbar
            return
        for box in (self.color, self.width_box, self.size_box, self.font_box):       # and for the words in the lists
            box.setMinimumWidth(box.fontMetrics().horizontalAdvance(MATCH) + 36)
        self.scroller.widget().layout().activate()          # count with the new widths right away
        self.scroller.setFixedWidth(self.scroller.widget().minimumSizeHint().width()
                                    + self.scroller.verticalScrollBar().sizeHint().width() + 4)
        for made in self.buttons.values():
            if made.property("tall"):
                made.setFixedHeight(2 * made.fontMetrics().lineSpacing() + 10)
        self.status.setFixedHeight(2 * self.status.fontMetrics().lineSpacing() + 2)     # room for a long message
        made = self.buttons["edit"]
        made.setFixedWidth(12 + max(made.fontMetrics().horizontalAdvance(f"{words} (locked)")
                                    for words in MARK_WORDS.values()))
        self._share_room()

    def _share_room(self) -> None:
        """The page list and the Find panel narrow, the pages wide; or half the
        room for the page list, to arrange pages."""
        finder = 280 if self.finder.isVisibleTo(self) else 0
        room = self.parts.width() - finder
        lists = max(round(room * 0.55), 150) if self._arranging else 150
        self.parts.setSizes([lists, max(room - lists, 200), finder])

    def _shortcuts(self) -> None:
        for keys, name in (("Ctrl+O", "open"), ("Ctrl+N", "new"), ("Ctrl+P", "print"), ("Ctrl+F", "find"), ("Ctrl+G", "go_to_page"),
                           ("Ctrl+Z", "undo"), ("Ctrl+Y", "redo"), ("Ctrl+S", "save"), ("Ctrl++", "zoom_in"),
                           ("Ctrl+=", "zoom_in"), ("Ctrl+-", "zoom_out"), ("Ctrl+C", "copy"),
                           ("Ctrl+V", "paste")):
            QShortcut(QKeySequence(keys), self).activated.connect(lambda name=name: self.press(name))
        QShortcut(QKeySequence("F3"), self).activated.connect(lambda: self._next_place(1))
        QShortcut(QKeySequence("Shift+F3"), self).activated.connect(lambda: self._next_place(-1))

    # ------------------------------------------------------------ the state

    def button_reason(self, name: str) -> str | None:
        """Why a button can't work in the window as it is now; None if it can."""
        if name in ALWAYS:
            return None
        if self.pdf is None:
            return OPEN_FIRST
        if name == "undo" and not self.pdf.history.can_undo:
            return "There is nothing to undo yet."
        if name == "redo" and not self.pdf.history.can_redo:
            return "There is nothing to redo. [Redo] brings back what [Undo] took away."
        if name == "delete_mark" and self._selecting("picked_mark") is None:
            return "Pick a markup first: press [Select], then click the markup."
        if name == "unflatten" and not flat.can_unflatten(self.pdf.doc):
            return NOT_FLAT + (" To take back the flattening you just did, press [Undo]."
                               if self.pdf.history.undo_label == "Flatten" else "")
        return None

    def _selecting(self, what: str):
        """What the Select tool's `what()` gives; None while another tool is on."""
        return getattr(self.view.tool, what)() if isinstance(self.view.tool, tools.SelectTool) else None

    def pick_changed(self) -> None:
        self._show_look()
        self._show_state()

    def press(self, name: str, lock: bool = False) -> None:
        """What a button, a key or a menu starts. lock: the tool stays on after one markup."""
        self.result.put_away()
        reason = self.button_reason(name)
        if reason:
            return say(self, reason)
        self.finish_typing()
        if self.view.tool is not None and self.view.tool.locked and name not in KEEP_LOCKED:
            self.use("select")
        self._lock = lock
        self.attempt(getattr(self, "do_" + name))

    def attempt(self, command, *given) -> None:
        """Do what a button, a menu or a drag asks; if it can't be done, say why."""
        try:
            command(*given)
        except (OpenError, SaveError, ValueError, OSError, ocr.SaveWordsError) as error:
            say(self, "That didn't work", str(error))
        self._show_state()

    def finish_typing(self) -> None:
        """Keep what is being typed on the page before anything else happens."""
        self.result.put_away()
        if isinstance(self.view.tool, tools.TypingTool):
            self.view.tool.finish()
        self.view.turn_back()

    def tell(self, text: str) -> None:
        """The line at the bottom."""
        self.status.setText(text)
        self.status.setToolTip(text)

    def _show_state(self) -> None:
        """Buttons black or gray, the title, the tool that is on."""
        for name, made in self.buttons.items():
            look = {"off": self.button_reason(name) is not None, "on": self.pdf is not None and (
                name == self._tool_name or (name == "arrange" and self._arranging)
                or (name == "edit" and self._tool_name in MARK_WORDS)
                or (self._tool_name == "calibrate" and name == self.view.tool.then))}
            if any(made.property(key) != value for key, value in look.items()):
                for key, value in look.items():
                    made.setProperty(key, value)
                made.style().unpolish(made)
                made.style().polish(made)
        words, made = MARK_WORDS.get(self._tool_name) if self.pdf else None, self.buttons["edit"]
        locked = self.view.tool is not None and self.view.tool.locked
        made.setText("Edit \u25be" + (f"\n{words} ({'locked' if locked else 'once'})" if words else ""))
        history = self.pdf.history if self.pdf else None
        for name, what in (("undo", history and history.undo_label), ("redo", history and history.redo_label)):
            self.buttons[name].show_step(what or "")
        self.setWindowTitle(f"{self.name}{' (not saved yet)' if history.changed else ''} - {TITLE}" if self.pdf else TITLE)
        self._show_page()

    def _show_page(self) -> None:
        pno = self.view.current_page()
        size = self.view.size_of(pno) if self.pdf else (0, 0)
        self.where.setText(f"Page {pno + 1} of {self.pdf.page_count}   {round(self.view.zoom * 100)}%   "
                           f"{sheet.inches(size[0])} x {sheet.inches(size[1])} in" if self.pdf else "")

    @property
    def name(self) -> str:
        path = self.pdf.copy_path or self.pdf.path
        return os.path.basename(path) if path else "New PDF"

    def _page_changed(self, pno: int) -> None:
        self.pages.follow(pno)
        self._show_page()

    def _go_to(self, pno: int) -> None:
        self.finish_typing()
        self.view.go_to(pno)

    def here(self) -> list[int]:
        """The pages a page button works on: this one, or those picked in the
        list if this is one of them."""
        picked, here = self.pages.picked(), self.view.current_page()
        return picked if here in picked else [here]

    def changed(self, pnos: list[int] | None) -> None:
        """These pages were changed (None: pages came, went or moved)."""
        self.view.refresh(pnos)
        self.pages.refresh(pnos)
        if pnos is None:
            self._forget_places()
            self._show_chapters()
            self.pages.follow(self.view.current_page())
        self._show_state()

    def _forget_places(self) -> None:
        """What was found isn't where it was any more."""
        self.finder.clear()
        self.view.show_hits([])

    def _show_chapters(self) -> None:
        self.chapters.clear()
        above = [self.chapters.invisibleRootItem()]
        for level, title, page, *_ in self.pdf.doc.get_toc() if self.pdf else []:
            row = QTreeWidgetItem([title])
            row.setData(0, Qt.ItemDataRole.UserRole, max(page - 1, 0))
            row.setToolTip(0, f"{title} (page {page})")
            del above[max(level, 1):]
            above[-1].addChild(row)
            above.append(row)
        self.lists.setTabEnabled(1, self.chapters.topLevelItemCount() > 0)
        self.lists.setTabToolTip(1, "" if self.lists.isTabEnabled(1) else "This PDF has no list of chapters.")

    # ------------------------------------------------------------ what the tools need

    def change(self, pno: int, name: str, fn):
        """Change a page as one undo step; None after showing why it can't be done."""
        try:
            made = self.pdf.history.change_pages(self.pdf.doc, name, [pno], lambda: fn(self.pdf.doc[pno]))
        except Exception as error:
            say(self, "That didn't work", str(error))
            self.changed([pno])
            return None
        self.changed([pno])
        self._show_look()
        self.tell(f"{name}: done. [Undo] takes it back." + (
            f" [{MARK_WORDS[self._tool_name]}] is still on: Esc or another button stops it."
            if self.view.tool is not None and self.view.tool.locked else ""))
        return made

    def fill(self, pno: int, field, value) -> None:
        doc, xref = self.pdf.doc, field.xref
        page = doc[pno]
        before = forms.state(page, xref)
        try:
            forms.set_value(page, xref, value)
        except ValueError as error:
            return say(self, "That didn't work", str(error))
        after = forms.state(page, xref)
        if before == after:
            return
        pnos = forms.pages_showing(doc, xref, pno)
        self.pdf.history.record("Fill in form", lambda: forms.put_back(doc[pno], xref, before),
                                lambda: forms.put_back(doc[pno], xref, after), pnos)
        self.changed(pnos)

    def may_mark(self, pno: int, ready: bool = False) -> bool:
        """On a scan that isn't cleaned: straighten it first? True when the mark can be made now.
        ready: it is finished, so [Mark up anyway] lets it go on the page."""
        page = self.pdf.doc[pno]
        if (self._mark_anyway is None or page.xref in self._mark_anyway or scan.page_kind(page) != "scan"
                or scan.is_straightened(page)):
            return True
        answer, never = ask(
            self, "This page is a scan. You must first straighten, whiten and remove specks before marking up.",
            "Markups won't turn with the page if it is straightened later.",
            (("Straighten + whiten + remove specks now", "clean"), ("Mark up anyway", "anyway")),
            band=True, tick="Don't ask again for this PDF")
        if answer and never:
            self._mark_anyway = None
        if answer == "clean":
            self._clean([pno], straighten=True, whiten=True, despeckle=True)
        if answer and self._mark_anyway is not None:
            self._mark_anyway.add(page.xref)
        if ready and answer == "anyway":
            return True
        if answer:
            self.tell("The page is clean, and may have moved a little. Do that again." if ready else
                      "Ready. Now make your mark.")
        return False                              # the mouse button is up by now: start again

    def scale_for(self, pno: int):
        text = self._scales.get(self.pdf.doc.page_xref(pno))
        if text:
            return markup.parse_scale(text)
        self.use("calibrate", then=self._tool_name)
        self.tell(f"Page {pno + 1} has no scale yet. {self.view.tool.hint}")
        return None

    def set_scale(self, pno: int, scale, everywhere: bool) -> None:
        """From two clicks and a real length."""
        self._keep_scale(list(range(self.pdf.page_count)) if everywhere else [pno], markup.scale_text(scale))

    def _keep_scale(self, pnos: list[int], text: str) -> None:
        for pno in pnos:
            self._scales[self.pdf.doc.page_xref(pno)] = text
        self._remember_scales()

    def _remember_scales(self) -> None:
        """For the next time: by page number, for the file they are in."""
        for path in {self.pdf.copy_path, self.pdf.path if not self.pdf.copy_path else None} - {None}:
            scales = {}
            for pno in range(self.pdf.page_count):
                xref = self.pdf.doc.page_xref(pno)
                if xref in self._scales:          # the file still has the size it was saved with
                    scales[pno] = (markup.scale_when_resized(self._scales[xref], 1 / self._resized[xref])
                                   if xref in self._resized else self._scales[xref])
            settings.set_page_scales(path, scales)

    def _pages_resized(self, factors: dict[int, float]) -> None:
        """Pages were made larger or smaller, or that was undone: their scales go along."""
        for xref, by in factors.items():
            if abs(by - 1) > 1e-9:
                self._resized[xref] = self._resized.get(xref, 1.0) * by
                if xref in self._scales:
                    self._scales[xref] = markup.scale_when_resized(self._scales[xref], by)

    def ask_distance(self):
        answer = dialogs.ask_distance(self, self.pdf.page_count, settings.load().get("unit", "ft"))
        if answer:
            settings.remember("unit", answer[0].unit)
        return answer

    def show_result(self, name: str, words: str, spots, gone, keep) -> ResultBox:
        self.result.show_result(name, words, spots, gone, keep)
        return self.result

    def show_words(self, text: str, spots, highlight) -> None:
        self.result.show_words(f"{tools.count_words(text)} picked", text, spots, highlight)

    def open_link(self, address: str) -> None:
        if not address.lower().startswith(("http://", "https://", "mailto:")):
            return say(self, "That link isn't a web address", address[:300])
        if ask(self, "Open this link in your web browser?", address[:300], (("Open it", True), ("Don't open", False))):
            webbrowser.open(address)

    def take_piece(self, pno: int, rect) -> None:
        stem = os.path.splitext(self.name)[0]
        QTimer.singleShot(0, lambda: self._ask_piece(pno, rect, f"{stem} - clip from page {pno + 1}"))

    def _ask_piece(self, pno: int, rect, name: str) -> None:
        window = dialogs.PieceAsk(self, self.pdf.doc[pno], rect, self.folder, name)
        window.exec()
        if self._tool_name == "piece" and not self.view.tool.locked:
            self.use("select")
        self.tell("Your stamp is under [Edit], [Stamp]." if window.stamped else
                  "Drag another box. Esc or another button stops it." if self._tool_name == "piece" else
                  "The clip is finished. The PDF itself isn't changed.")

    def use(self, name: str, **more):
        """Turn a tool on."""
        tool = TOOLS[name](self, **more)
        tool.locked = self._lock and name in MARK_WORDS
        self.view.set_tool(tool)
        if isinstance(self.view.tool, tools.WordsTool):
            name = "type" if isinstance(self.view.tool, typing_tools.TypedWordsTool) else "text"
        self._tool_name = name
        if tool.locked:
            self.tell(f"[{MARK_WORDS[name]}] stays on until you press Esc or another button. {tool.hint}")
        elif tool.hint and "picked" not in more:
            self.tell(tool.hint)
        self._show_look()
        self._show_state()
        return tool

    # ------------------------------------------------------------ color, thickness, text size

    def _pick_color(self) -> None:
        color = self.color.currentData()
        if color is None:
            picked = QColorDialog.getColor(tools.qt_color(self._look_now()["color"] or (0, 0, 0)), self, "Pick a color")
            if not picked.isValid():
                return self._show_look()
            color = picked.name()
        value = QColor(color)
        self._restyle(color=(value.redF(), value.greenF(), value.blueF()))

    def _pick_font(self) -> None:
        name, tool = self.font_box.currentData(), self.view.tool
        if "font" not in self._tool_look():
            self._show_look()
            return self.tell("The font is for words made with [Type] or [Type over], under [Edit].")
        if not name and isinstance(tool, tools.SelectTool):
            page = self.pdf.doc[tool.picked[0]]
            name = typing_tools.font_beside(page, markup.typed_line(page, tool.picked[1])[0])
        self._restyle(font=name)

    def _pick_size(self, text: str) -> None:
        if not text and self._look_now()["font_size"] is None:
            return                                # left empty: as the page has it
        try:
            size = float(text)
        except ValueError:
            size = 0
        if not 4 <= size <= 300:
            self.tell("Type a text size from 4 to 300.")
            return self._show_look()
        if size != self._look_now()["font_size"]:
            self._restyle(font_size=size)

    def _restyle(self, **look) -> None:
        """The look of the next markups, and of the one that is picked."""
        if isinstance(self.view.tool, typing_tools.PageTyping | typing_tools.TypedWordsTool):
            self.view.setFocus()
            self.view.tool.restyle(**look)        # only for words typed on the page
            return self._show_look()
        for name, value in look.items():
            if name != "font":                    # the next typed words match their page again
                setattr(self.style, name, value)
        kept = {"color": list(self.style.color), "width": self.style.width, "font_size": self.style.font_size}
        settings.remember(self._look, kept)
        tool = self.view.tool
        if self.pdf is not None:
            self.view.setFocus()                  # so that Delete and the arrow keys go to the page again
        if not (isinstance(tool, tools.SelectTool) and tool.restyle(**look)):
            self.tell("That is how the next markup will look.")
        self._show_look()

    def _look_now(self) -> dict:
        """What the four lists show: the look of the markup that is picked, or
        else of the next one. None: as the page has it."""
        style = self.style
        return {"color": style.color, "width": style.width, "font_size": style.font_size, "font": "", **self._tool_look()}

    def _tool_look(self) -> dict:
        """The look of what is picked or being typed."""
        tool = self.view.tool
        return (tool.picked_look() if hasattr(tool, "picked_look") else None) or {}

    def _show_look(self) -> None:
        look = self._look_now()
        name = QColor.fromRgbF(*look["color"]).name() if look["color"] else ""
        at = self.color.findData(name) if name else -1
        if name and at < 0:                       # a color of the person's own
            at = self.color.count() - 1
            self.color.setItemIcon(at, swatch(name))
        self.color.setCurrentIndex(at)
        self.width_box.setCurrentIndex(self.width_box.findData(look["width"]))     # empty: one of another program
        self.size_box.setCurrentText(f"{look['font_size']:.3g}" if look["font_size"] else "")
        self.font_box.setPlaceholderText(fonts.face_like(look["font"]).title if look["font"] else "")
        self.font_box.setCurrentIndex(self.font_box.findData(look["font"]))

    def _look_for(self, pdf) -> None:
        """Plan sheets and letters each keep a look of their own."""
        size = pdf.doc[0].rect
        big = min(size.width, size.height) > BIG_SHEET
        self._look = "look on big sheets" if big else "look"
        self.style = markup.Style(width=3.0, font_size=24) if big else markup.Style()
        kept = settings.load().get(self._look, {})
        try:
            self.style.color = tuple(min(max(float(part), 0), 1) for part in kept["color"])[:3]
            self.style.width, self.style.font_size = float(kept["width"]), float(kept["font_size"])
        except (KeyError, TypeError, ValueError):
            pass
        self._show_look()

    # ------------------------------------------------------------ 1 open

    def start(self, given: list[str]) -> None:
        """After the window is up: offer rescued work, then open what was dropped on the start file."""
        clean_work_folder()
        for one in settings.pending_recoveries():
            when = f"{one['written']:%b} {one['written'].day}, {one['written']:%I:%M %p}".replace(" 0", " ")
            answer = ask(self, f"The program closed before saving \"{one['name']}\"",
                         f"A copy from {when} was kept. Open it?",
                         (("Open it", "open"), ("Keep it for later", "later"), ("Delete it", "delete")))
            if answer == "delete":
                settings.delete_recovery(one["path"])
            elif answer == "open":
                return self._open_rescued(one)
        if given:
            self.open_files(given)

    def _open_rescued(self, one: dict) -> None:
        try:
            pdf = PdfDoc.open(one["path"], lambda number: dialogs.ask_password(self, one["name"], number))
        except OpenError as error:
            return say(self, "The rescued copy can't be opened", str(error))
        pdf.path = one["original"]
        pdf.history.mark_never_saved()
        self._take(pdf)
        self._rescued = one["path"]               # goes away once this work is saved
        self.tell("This is the rescued copy. Press [Save] to keep it.")

    def do_open(self) -> None:
        kinds = " ".join("*" + kind for kind in (".pdf", *PICTURE_TYPES))
        paths, _ = QFileDialog.getOpenFileNames(self, "Open a PDF or pictures", self.folder,
                                                f"PDFs and pictures ({kinds});;PDFs (*.pdf)")
        if paths:
            self.open_files(paths)

    def do_new(self) -> None:
        size = dialogs.NewPdf(self).ask()
        if size is None or not self._may_leave():
            return
        self._drop_safety()
        self._take(PdfDoc.blank(*size))
        self.tell(f"A new PDF, {sheet.size_words(*size)}. [Edit] has the tools to type and draw, and [Add pages].")

    def open_files(self, paths: list[str]) -> None:
        """A PDF, or pictures that become a new PDF."""
        paths = [os.path.abspath(path) for path in paths]
        pictures = [path for path in paths if path.lower().endswith(PICTURE_TYPES)]
        others = [path for path in paths if path not in pictures]
        if not self._may_leave():
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if others:
                pdf = PdfDoc.open(others[0], lambda number: self._password(others[0], number))
            else:
                pdf = PdfDoc.from_pictures(pictures)
        except OpenError as error:
            QApplication.restoreOverrideCursor()
            return say(self, "That can't be opened", str(error))
        QApplication.restoreOverrideCursor()
        self._drop_safety()
        self._take(pdf)
        self.folder = os.path.dirname(paths[0])
        settings.remember("folder", self.folder)
        if others:
            settings.remember_recent(others[0])
        more = len(paths) - 1 if others else 0
        self.tell(f"Opened {self.name}: {pages_words(pdf.page_count)}." +
                  (f" To add the other {'file' if more == 1 else f'{more} files'} to it, press [Add pages]."
                   if more else ""))
        if self._has_form(pdf):
            self.use("form")
            self.tell(f"Opened {self.name}. It is a form: click a blue box to fill it in.")
        elif flat.can_unflatten(pdf.doc):
            self.tell(f"Opened {self.name}. It was flattened: [Unflatten] brings its markups back.")

    @staticmethod
    def _has_form(pdf) -> bool:
        return bool(pdf.doc.is_form_pdf)

    def _password(self, path: str, number: int):
        QApplication.setOverrideCursor(Qt.CursorShape.ArrowCursor)
        try:
            return dialogs.ask_password(self, os.path.basename(path), number)
        finally:
            QApplication.restoreOverrideCursor()

    def _take(self, pdf) -> None:
        """Show this PDF in place of the one that is open."""
        old, self.pdf = self.pdf, None
        self.view.set_tool(None)
        self.finder.set_document(None)
        self.pdf = pdf
        self._mark_anyway, self._rescued = set(), None
        self._scales = {pdf.doc.page_xref(pno): text for pno, text in settings.page_scales(pdf.path).items()
                        if pno < pdf.page_count}
        self._resized, pdf.scaled = {}, self._pages_resized
        self.safety = settings.SafetyCopy(pdf.path)
        self._look_for(pdf)
        self.middle.setCurrentWidget(self.view)
        self.view.set_document(pdf)
        self.pages.set_document(pdf)
        self.finder.set_document(pdf)
        self._show_chapters()
        self.pages.follow(0)
        self.use("select")
        self.view.setFocus()
        if old is not None:
            old.close()

    def do_recent(self) -> None:
        files = settings.recent()
        if not files:
            return say(self, "No files yet", "The PDFs you open are listed here.")
        menu = QMenu(self)
        for path in files:
            action = menu.addAction(os.path.basename(path).replace("&", "&&"))
            action.setToolTip(path)
            action.triggered.connect(lambda _=False, path=path: self.open_files([path]))
        menu.setToolTipsVisible(True)
        self._show_menu(menu, "recent")

    def _show_menu(self, menu: QMenu, name: str) -> None:
        self._menu = menu                         # kept, or it would vanish at once
        made = self.buttons[name]
        menu.popup(made.mapToGlobal(made.rect().bottomLeft()))

    def do_print(self) -> None:
        picked = self.pages.picked()
        answer = dialogs.PrintAsk(self, self.pdf.doc, self.view.current_page(), picked).ask()
        if not answer:
            return
        pnos, real_size = answer
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setDocName(self.name)
        window = QPrintDialog(printer, self)
        window.setOption(QPrintDialog.PrintDialogOption.PrintPageRange, False)
        if window.exec() != QPrintDialog.DialogCode.Accepted:
            return self.tell("Nothing was printed.")
        if real_size and (large := jobs.too_large(self.pdf.doc, pnos, printer)):
            paper = printer.pageLayout().pageSize().sizePoints()
            size = self.pdf.doc[large[0]].rect
            how = ask(self, "The paper is smaller than the page",
                      f"Page {large[0] + 1} is {sheet.size_words(size.width, size.height)}, and the paper in the printer is "
                      f"{sheet.size_words(paper.width(), paper.height())}. At real size its edges would be cut off.",
                      (("Fit it to the paper", "fit"), ("Real size anyway", "real"), ("Don't print", None)))
            if how is None:
                return self.tell("Nothing was printed.")
            real_size = how == "real"
        job, count = self.run_job("Printing", jobs.print_pages(self.pdf.doc, pnos, printer, real_size))
        self.tell("Printing was stopped." if job.stopped else f"Sent {pages_words(count)} to the printer.")

    def do_find(self) -> None:
        if not self.finder.isVisible():
            self.finder.show()
            self._share_room()
        self.finder.open()

    def _next_place(self, way: int) -> None:
        if self.finder.isVisible():
            self.finder.step(way)
        else:
            self.press("find")

    def _close_finder(self) -> None:
        self._forget_places()
        self.finder.hide()
        self.view.setFocus()

    def do_go_to_page(self) -> None:
        pno = dialogs.ask_page(self, self.pdf.page_count, self.view.current_page())
        if pno is not None:
            self._go_to(pno)

    def _step_history(self, name: str) -> None:
        what = getattr(self.pdf.history, name)()
        if what.startswith(MOVES_WORDS):
            self._forget_places()
        self.changed(self.pdf.history.last_pnos)
        pnos = self.pdf.history.last_pnos
        if pnos and not set(pnos) & set(self.view.pages_in_view()):
            self.view.go_to(pnos[0])              # show what changed
        self._show_look()
        self.tell(f"{'Took back' if name == 'undo' else 'Did again'}: {what}.")

    def do_undo(self) -> None:
        self._step_history("undo")

    def do_redo(self) -> None:
        self._step_history("redo")

    # ------------------------------------------------------------ 2 clean up, 3 read

    def run_job(self, heading: str, steps, stop: str = "Stop"):
        """Run a long job while nothing else touches the PDF: (the Job, its result)."""
        for part in (self.view, self.pages, self.finder):
            part.hold(True)
        job = jobs.Job(self, heading, steps, stop)
        try:
            return job, job.run()
        finally:
            for part in (self.view, self.pages, self.finder):
                part.hold(False)

    def _clean(self, pnos: list[int], **what):
        """Clean these scans as one undo step, and say what was done."""
        history = self.pdf.history
        history.open_group()
        try:
            job, done = self.run_job("Cleaning up", jobs.clean_up(self.pdf, pnos, self.safety, **what))
        finally:
            names = [words for words, on in (("Straighten", what["straighten"]), ("Whiten", what["whiten"]),
                                             ("Remove specks", what["despeckle"])) if on]
            made = history.close_group(names[0] if len(names) == 1 else "Clean up")
            self._forget_places()
            self.changed(pnos)
        words = ("Stopped. " if job.stopped else "") + jobs.cleaned_words(done)
        if done.left or done.words_gone or len(pnos) > 1:
            say(self, "Cleaned up" if made else "Nothing was changed", words)
        self.tell(words.split("\n")[0] or "Nothing was changed.")
        if made and len(pnos) > 3:
            self._offer_save()
        return done

    def do_straighten(self) -> None:
        self._clean(self.here(), straighten=True, whiten=False, despeckle=False)

    def do_whiten(self) -> None:
        self._clean(self.here(), straighten=False, whiten=True, despeckle=False)

    def do_despeckle(self) -> None:
        self._clean(self.here(), straighten=False, whiten=False, despeckle=True)

    def _look_over(self, pnos: list[int]):
        job, look = self.run_job("Looking at the pages", jobs.look_over(self.pdf.doc, pnos))
        return None if job.stopped else look

    def do_clean_all(self) -> None:
        look = self._look_over(list(range(self.pdf.page_count)))
        if look is None:
            return self.tell("Stopped. Nothing was changed.")
        if not look.scans:
            return say(self, "There are no scans in this PDF",
                       "Its pages were made by a computer, so they are already level and clean.")
        if ask(self, f"Clean up {'1 scan' if len(look.scans) == 1 else f'all {len(look.scans)} scans'}?",
               "Each one is straightened, whitened and freed of specks. The other pages stay as they are. "
               "[Undo] takes it all back.", (("Clean them up", True), ("Cancel", False))):
            self._clean(look.scans, straighten=True, whiten=True, despeckle=True)

    def do_read(self) -> None:
        picked = self.pages.picked()
        count = self.pdf.page_count
        pnos = dialogs.PagesAsk(self, count, self.view.current_page(), picked, "Read the words on which pages?",
                                "Read them", "picked" if len(picked) > 1 else "all").ask() if count > 1 else [0]
        if pnos:
            self.read_pages(pnos)

    def read_pages(self, pnos: list[int]) -> None:
        look = self._look_over(pnos)
        if look is None:
            return self.tell("Stopped. Nothing was changed.")
        had = look.has_words + look.was_read
        already = (f"{pages_words(had)} already {'has' if had == 1 else 'have'} words, so "
                   f"{'it is' if had == 1 else 'they are'} skipped. ") if had else ""
        if not look.to_read:
            return say(self, "Nothing to read", already + "[Find words] finds the words that are there." if had else
                       "There is no writing on " + ("that page." if len(pnos) == 1 else "those pages."))
        dirty = [pno for pno in look.dirty_scans if pno in look.to_read]
        clean = ()
        if dirty:
            answer = ask(
                self, ("This page is a scan that hasn't" if len(look.to_read) == 1 else
                       f"{len(dirty)} of these {len(look.to_read)} pages " +
                       ("is a scan that hasn't" if len(dirty) == 1 else "are scans that haven't")) +
                " been cleaned. Straighten, whiten and remove specks first (recommended).",
                "The words are placed on the straightened page, so they stay lined up. If you read now and "
                "straighten later, those pages have to be read again.",
                (("Clean them, then read", "clean"), ("Read them as they are", "read"), ("Cancel", None)), band=True)
            if not answer:
                return self.tell("Nothing was read.")
            clean = dirty if answer == "clean" else ()
        if not ocr.models_present() and not ask(
                self, "Get the reader first?", "The first time, the program fetches its reading files from the "
                "internet (about 30 MB). After that it reads without the internet.",
                (("Get them and read", True), ("Cancel", False))):
            return
        history = self.pdf.history
        history.open_group()
        try:
            job, done = self.run_job(f"Reading {pages_words(len(look.to_read))}", jobs.read_words(
                self.pdf, look.to_read, self.safety, clean), "Stop (keep the pages that are done)")
        finally:
            history.close_group("Make searchable")
            self._forget_places()
            self.changed(look.to_read)
        left = len(look.to_read) - len(done.pages) - len(done.empty) - len(done.failed)
        words = already + jobs.read_summary(done)
        if left:
            words += f"\n{pages_words(left)} not read yet. Press [Make searchable] again to go on from there."
        self.tell(jobs.read_summary(done).split("\n")[0])
        self._offer_save("Stopped" if job.stopped else "The reading is done", words)

    def _offer_save(self, heading: str = "That took a while. Save it now?", words: str = "") -> None:
        """After a long job: keep the work."""
        if ask(self, heading, words, (("Save now", True), ("Not now", False))):
            self.do_save()

    def _has_words(self, pnos: list[int]) -> bool:
        """Whether any of these pages has words; if not, says how to get them."""
        if any(self.pdf.doc[pno].get_text().strip() for pno in pnos):
            return True
        say(self, "There are no words yet", "These pages are pictures. Press [Make searchable] in part 3 first, "
                                            "and the program reads them.")
        return False

    def _save_words(self, kind: str, pnos: list[int]) -> None:
        if not self._has_words(pnos):
            return
        kinds = {"docx": ("Word file", ocr.words_to_docx), "txt": ("Text file", ocr.words_to_txt)}
        path = self._ask_where("Save the words", f"{os.path.splitext(self.name)[0]} - words.{kind}",
                               f"{kinds[kind][0]} (*.{kind})", kind)
        if path:
            self.run_job("Saving the words", jobs.in_one_go(lambda: kinds[kind][1](self.pdf, path, pnos)), "")
            self._saved(path)

    def _ask_where(self, title: str, name: str, kinds: str, kind: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, title, os.path.join(self.folder, name), kinds)
        if path and not path.lower().endswith("." + kind):
            path += "." + kind
        return path

    def _saved(self, path: str) -> None:
        self.tell(f"Saved {os.path.basename(path)} in {os.path.dirname(path)}.")

    def do_words_docx(self) -> None:
        self._save_words("docx", list(range(self.pdf.page_count)))

    def do_words_txt(self) -> None:
        self._save_words("txt", list(range(self.pdf.page_count)))

    def do_copy_text(self) -> None:
        pnos = self.here()
        if self._has_words(pnos):
            words = "\n\n".join(ocr.page_text_in_order(self.pdf.doc[pno]) for pno in pnos)
            QApplication.clipboard().setText(words)
            self.tell(f"Copied {len(words.split()):,} words from {jobs.pages_listed(pnos)}. Ctrl+V pastes them.")

    # ------------------------------------------------------------ 4 edit: mark up

    def do_edit(self) -> None:
        self.marks.open_under(self.buttons["edit"])

    def do_stamp(self) -> None:
        menu = QMenu(self)
        for kind in markup.STAMP_KINDS:
            menu.addAction(STAMPS[kind]).triggered.connect(lambda _=False, kind=kind: self.use("stamp", kind=kind))
        own = area.own_stamps()
        if own:
            menu.addSeparator()
        for name, path in own:
            action = menu.addAction(QIcon(path), name.replace("&", "&&"))
            action.triggered.connect(lambda _=False, path=path: self._use_picture(path, "Add stamp"))
        menu.addSeparator()
        menu.addAction("Make a new stamp from a page...").triggered.connect(self._start_stamp)
        if own:
            away = menu.addMenu("Delete one of my stamps")
            for name, path in own:
                away.addAction(name.replace("&", "&&")).triggered.connect(
                    lambda _=False, name=name, path=path: self._delete_stamp(name, path))
        self._show_menu(menu, "edit")

    def _start_stamp(self) -> None:
        self._lock = False
        self.use("piece")
        self.tell("Drag a box around what is to be the stamp, then press [New stamp...].")

    def _delete_stamp(self, name: str, path: str) -> None:
        if ask(self, f"Delete the stamp \"{name}\"?", "Pages it is already on keep it.",
               (("Delete it", True), ("Keep it", False))):
            area.remove_stamp(path)
            self.tell(f"The stamp \"{name}\" is gone.")

    def _use_picture(self, path: str, name: str) -> None:
        try:
            with open(path, "rb") as file:
                data = file.read()
            pymupdf.Pixmap(data)
        except Exception:
            return say(self, "That picture can't be used", f"{os.path.basename(path)} can't be read. Use a PNG or "
                                                           "JPG picture.")
        self._place_picture(data, name)

    def _place_picture(self, data: bytes, name: str, button_name: str = "picture") -> None:
        self.use(button_name, picture=data, label=name)

    def do_signature(self) -> None:
        kept = settings.signature_path()
        answer = dialogs.SignaturePad(self, os.path.isfile(kept)).ask()
        if answer is None:
            return
        if answer == "old":
            with open(kept, "rb") as file:
                answer = file.read()
        else:
            with open(kept, "wb") as file:
                file.write(answer)
        self._place_picture(answer, "Add signature", "signature")

    def do_picture(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Picture to put on the page", self.folder,
                                              dialogs.picture_filter())
        if path:
            self._use_picture(path, "Add picture")

    def do_delete_mark(self) -> None:
        self.view.tool.delete()

    def do_copy(self) -> None:
        """Ctrl+C: the words that are picked."""
        words = self._selecting("copied")
        if not words:
            return self.tell("No words are picked. Press [Select], drag across words, then copy.")
        QApplication.clipboard().setText(words)
        self.tell(f"Copied {tools.count_words(words)}. Ctrl+V pastes them.")

    def do_paste(self) -> None:
        """Ctrl+V: a picture that was copied, here or in another program."""
        image = QApplication.clipboard().image()
        if image.isNull():
            return self.tell("There is no copied picture to paste. [Edit], [Copy or clip] copies one from a page.")
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        self._place_picture(bytes(buffer.data()), "Paste picture")

    def _measure(self, name: str) -> None:
        """Measure; first, on a page without a scale, two clicks on a length that is known."""
        known = self.pdf.doc.page_xref(self.view.current_page()) in self._scales
        self.use(name) if known else self.use("calibrate", then=name)

    def do_length(self) -> None:
        self._measure("length")

    def do_area(self) -> None:
        self._measure("area")

    def do_scale(self) -> None:
        pno = self.view.current_page()
        now = self._scales.get(self.pdf.doc.page_xref(pno), "")
        answer = dialogs.ScaleAsk(self, self.pdf.page_count, pno, self.pages.picked(), now).ask()
        if answer == "click":
            self.use("calibrate", then="length")
        elif answer:
            pnos, text = answer
            self._keep_scale(pnos, text)
            if pno in pnos:
                self.use("length")
            self.tell(f"The scale of {jobs.pages_listed(pnos)} is {markup.short_scale(text)}. "
                      "Now click two spots to measure between them.")

    def do_form(self) -> None:
        if not self._has_form(self.pdf):
            return say(self, "This PDF has no boxes to fill in",
                       "It may still look like a form. Use [Edit], [Text box] to type on it.")
        self.use("form")
        pno = self.view.current_page()
        for page in (*range(pno, self.pdf.page_count), *range(pno)):
            if self.view.tool.fields(page):
                if page not in self.view.pages_in_view():
                    self.view.go_to(page)
                return

    # ------------------------------------------------------------ 4 edit: pages

    def do_add_pages(self) -> None:
        answer = dialogs.AddPages(self, self.pdf.page_count, self.view.current_page()).ask()
        if answer is None:
            return
        (what, at), before = answer, self.pdf.page_count
        if what == "blank":
            self.pdf.add_blank(at, self.view.current_page())
        elif what == "pictures":
            paths, _ = QFileDialog.getOpenFileNames(self, "Pictures to add", self.folder, dialogs.picture_filter())
            if not paths:
                return
            self.pdf.add_pictures(paths, at)
        else:
            path, _ = QFileDialog.getOpenFileName(self, "PDF to add pages from", self.folder, "PDFs (*.pdf)")
            if not path:
                return
            count = pages_in(path)
            pnos = None if count == 1 else dialogs.PagesAsk(
                self, count, 0, [], f"Which pages of {os.path.basename(path)}?", "Add them", "all").ask()
            if pnos is None and count > 1:
                return
            self.pdf.add_from_pdf(path, at, pnos)
        self._pages_changed(at)
        added = self.pdf.page_count - before
        self.pages.pick(list(range(at, at + added)))
        self.tell(f"Added {pages_words(added)}. [Undo] takes {'it' if added == 1 else 'them'} out again.")

    def _pages_changed(self, show: int) -> None:
        self.changed(None)
        self.view.go_to(min(show, self.pdf.page_count - 1))

    def do_remove_pages(self) -> None:
        pnos = dialogs.RemovePages(self, self.pdf.page_count, self.view.current_page(), self.pages.picked()).ask()
        if pnos:
            self.pdf.remove_pages(pnos)
            self._pages_changed(pnos[0])
            self.tell(f"Removed {pages_words(len(pnos))}. [Undo] brings {'it' if len(pnos) == 1 else 'them'} back.")

    def do_rotate_pages(self) -> None:
        answer = dialogs.RotatePages(self, self.pdf.page_count, self.view.current_page(), self.pages.picked()).ask()
        if answer:
            self._turn(*answer)

    def _turn(self, pnos: list[int], degrees: int) -> None:
        self.finish_typing()
        self.pdf.turn(pnos, degrees)
        self._forget_places()
        self.changed(pnos)
        self.tell(f"Rotated {pages_words(len(pnos))}.")

    def _move_pages(self, pnos: list[int], before: int) -> None:
        """Pages were dragged in the page list."""
        steps = self.pdf.history.undo_label, self.pdf.history.can_undo
        self.finish_typing()
        scrolled = self.pages.verticalScrollBar().value()
        self.pdf.move_pages(pnos, before)
        at = before - sum(pno < before for pno in pnos)
        self._pages_changed(at)
        self.pages.pick(list(range(at, at + len(pnos))))
        self.pages.verticalScrollBar().setValue(scrolled)      # the list stays where it was
        if steps != (self.pdf.history.undo_label, self.pdf.history.can_undo) or pnos != [at]:
            self.tell(f"Moved {pages_words(len(pnos))}. [Undo] puts {'it' if len(pnos) == 1 else 'them'} back.")

    def do_arrange(self) -> None:
        """Split the window: all pages small on the left, the page itself on the right."""
        self._arranging = not self._arranging
        self.lists.setCurrentIndex(0)
        self.pages.set_medium(self._arranging)
        self.arranged.setVisible(self._arranging)
        self._share_room()
        self.pages.follow(self.view.current_page())
        self.tell("Drag a page to its new place. Hold Ctrl and click to pick several and drag them together. "
                  "Press [Done arranging] when you are done." if self._arranging else "The page list is narrow again.")

    def _new_paper(self, pnos: list[int], words: str) -> None:
        """Pages have other edges now."""
        self._forget_places()
        self.changed(pnos)
        self.tell(words)

    def do_sheet_size(self) -> None:
        here = self.view.current_page()
        answer = dialogs.SheetSize(self, self.pdf.page_count, here, self.pages.picked(),
                                   self.pdf.doc[here].rect.br, self._sheet_words).ask()
        if not answer:
            return
        pnos, (wide, tall), way, enlarge = answer
        changed = self.pdf.put_on_sheet(pnos, wide, tall, way, enlarge)
        if not changed:
            return self.tell("Those pages were that size already.")
        sizes = [self.pdf.doc[pno].rect.br for pno in changed]
        self._new_paper(changed, f"{pages_words(len(changed))} changed to {self._size_list(sizes)}. [Undo] takes it back.")

    @staticmethod
    def _size_list(sizes) -> str:
        """The size of these sheets, some of which may lie sideways."""
        wide, tall = sizes[0]
        if all(abs(one[0] - wide) < 1 for one in sizes):
            return sheet.size_words(wide, tall)
        return f"{sheet.size_words(*sorted((wide, tall)))}, some of them sideways"

    def _sheet_words(self, pnos: list[int], size, way: str, enlarge: bool) -> str:
        """What a new sheet size will do, before it is done."""
        factors, changing, sizes = [], [], []
        for pno in pnos:
            page = self.pdf.doc[pno]
            lies = sheet.sheet_for(page, *size, way)
            if not sheet.is_same(page, *lies):
                factors.append(sheet.factor_for(page, *lies, enlarge))
                changing.append(pno)
                sizes.append(lies)
        if not factors:
            return "That size already: nothing to change."
        words = f"{pages_words(len(factors))} will change to {self._size_list(sizes)}"
        words += f"; {len(pnos) - len(factors)} already that size. " if len(factors) < len(pnos) else ". "
        least, most = (f"{round(100 * by)}%" for by in (min(factors), max(factors)))
        if least == most == "100%":
            return words + "What is on the page keeps its size."
        return (words + f"What is on the page becomes {least if least == most else f'{least} to {most}'} of its size now."
                + self._scale_words(changing))

    def _scale_words(self, pnos: list[int]) -> str:
        """What happens to the scales of pages that become larger or smaller."""
        pages = [self.pdf.doc[pno] for pno in pnos]
        if any(page.xref in self._scales for page in pages):
            return " The scale you set for measuring changes with it; one printed on a drawing won't fit any more."
        if any(min(page.rect.width, page.rect.height) > BIG_SHEET for page in pages):
            return " A scale printed on a drawing won't fit any more."
        return ""

    def do_crop(self) -> None:
        here = self.view.current_page()
        page = self.pdf.doc[here]
        zoom = 660 / max(page.rect.width, page.rect.height)
        picture = picture_of(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False))
        answer = dialogs.CropEdges(self, self.pdf.doc, here, self.pages.picked(), picture, self._scale_words).ask()
        if not answer:
            return
        pnos, trims, same_size = answer
        if trims is None:
            pnos = self.pdf.uncrop(pnos)
            return self._new_paper(pnos, f"The trimmed edges of {jobs.pages_listed(pnos)} are back.")
        self.pdf.crop(pnos, trims, same_size)
        self._new_paper(pnos, f"Trimmed {pages_words(len(pnos))}. " + (
            "The sheet size is the same. [Undo] takes it back." if same_size else
            "[Undo] takes it back. So does [Crop edges], [Bring back trimmed edges], also later."))

    def do_export_pages(self) -> None:
        answer = dialogs.ExportPages(self, self.pdf.page_count, self.view.current_page(), self.pages.picked()).ask()
        if not answer:
            return
        pnos, kind = answer
        if kind in ("docx", "txt"):
            return self._save_words(kind, pnos)
        if kind == "pdf":
            stem = os.path.splitext(self.name)[0]
            path = self._ask_where("Save these pages as a new PDF", f"{stem} - {jobs.pages_listed(pnos)}.pdf",
                                   "PDF (*.pdf)", "pdf")
            if path:
                self.run_job("Saving the pages", jobs.in_one_go(lambda: self.pdf.extract(pnos, path)), "")
                self._saved(path)
            return
        folder = QFileDialog.getExistingDirectory(self, "Folder for the pictures", self.folder)
        if folder:
            job, made = self.run_job("Saving pictures", jobs.page_by_page(
                pnos, lambda pno: self.pdf.export_pictures([pno], folder, fmt=kind), "Saving page {}"))
            self.tell("Stopped." if job.stopped else f"Saved {len(made)} picture{'s' * (len(made) != 1)} in {folder}.")

    def _page_menu(self, spot) -> None:
        """A right click in the page list."""
        if self.pdf is None:
            return
        index = self.pages.indexAt(spot)
        if index.isValid() and index.row() not in self.pages.picked():
            self.pages.pick([index.row()])
            self._go_to(index.row())
        pnos = self.pages.picked() or [self.view.current_page()]
        menu = QMenu(self)
        menu.addAction("Rotate right").triggered.connect(lambda: self.attempt(self._turn, pnos, 90))
        menu.addAction("Rotate left").triggered.connect(lambda: self.attempt(self._turn, pnos, -90))
        menu.addSeparator()
        for words, name in (("Add pages...", "add_pages"), ("Remove pages...", "remove_pages"),
                            ("Sheet size...", "sheet_size"), ("Crop edges...", "crop"),
                            ("Export pages...", "export_pages")):
            menu.addAction(words).triggered.connect(lambda _=False, name=name: self.press(name))
        self._menu = menu
        menu.popup(self.pages.viewport().mapToGlobal(spot))

    # ------------------------------------------------------------ 7 flatten

    def do_flatten(self) -> None:
        """Ask which way, then make every markup and form answer part of its page."""
        found, kept = flat.to_flatten(self.pdf.doc), flat.can_unflatten(self.pdf.doc)
        if not found and not kept:
            return say(self, "There is nothing to flatten", "This PDF has no markups and no form boxes. "
                       "[Flatten] makes those part of the page.")
        if found:
            notes = ("" if not found.notes else "\n\nSticky notes: only the small picture stays on the page. "
                     "The words in them won't show any more.")
            keep = ask(
                self, "Flatten all markups and form answers?",
                "They become part of the page, on every page. Nobody can move, change or delete them after that."
                "\n\nPermanent: once it is saved, not even this program can bring them back."
                "\n\nCan be undone later: the file keeps them inside. Anyone who opens it in this program can "
                f"press [Unflatten] and change them again.{notes}",
                (("Permanent", False), ("Can be undone later", True), ("Cancel", None)))
        else:
            keep = ask(self, "This PDF is flattened already",
                       "It was done in the way that can be undone later. You can make it permanent: once it is "
                       "saved, not even this program can bring the markups back.",
                       (("Make it permanent", False), ("Leave it", None)))
        if keep is None:
            return self.tell("Nothing was flattened.")
        self.use("select")
        self.run_job("Flattening", jobs.in_one_go(lambda: self.pdf.flatten(keep)), "")
        self.changed(found.pages)
        what = f"Flattened {self._things(found)}" if found else "Flattened"
        self.tell(f"{what}, {'and it can be undone later' if keep else 'for good'}. "
                  "Now press [Save]. Until you close the PDF, [Undo] takes it back.")

    def do_unflatten(self) -> None:
        self.use("select")
        found = self.run_job("Unflattening", jobs.in_one_go(self.pdf.unflatten), "")[1]
        self.changed(found.pages)
        if found.stuck:
            say(self, "Some pages stay flat", "These pages were written anew after the PDF was flattened, "
                "often by another program, so the markups there can't be taken out of the page: "
                f"{', '.join(str(pno + 1) for pno in found.stuck)}.")
        self.tell(f"Brought back {self._things(found)}. They can be changed again." if found else
                  "The pages that were flattened aren't in this PDF any more, or can't be changed back.")

    @staticmethod
    def _things(found) -> str:
        """Such as "3 markups and 1 form box"."""
        return " and ".join(f"{count} {one if count == 1 else many}" for count, one, many in (
            (found.markups, "markup", "markups"), (found.boxes, "form box", "form boxes")) if count)

    # ------------------------------------------------------------ 8 save

    def do_save(self) -> bool:
        """Save to the copy; the first time, ask where that is to be."""
        path = self.pdf.copy_path
        if not path:
            start = suggested_copy_name(self.pdf.path) if self.pdf.path else os.path.join(self.folder, "New PDF.pdf")
            path, _ = QFileDialog.getSaveFileName(self, "Save a copy", start, "PDF (*.pdf)")
            if not path:
                self.tell("Nothing was saved.")
                return False
            path += "" if path.lower().endswith(".pdf") else ".pdf"
        return self._save_copy(path, {})

    def _save_copy(self, path: str, options: dict) -> bool:
        if self.pdf.path and os.path.normcase(os.path.abspath(path)) == os.path.normcase(self.pdf.path):
            return self._save_over(options)           # the original was picked: that is asked about
        saved = self._write(lambda: self.pdf.save_copy(path, **options), path)
        if saved and self.pdf.other_lock:
            say(self, "Saved, but not locked the same way", self.pdf.other_lock)
            self.pdf.other_lock = ""                  # once is enough
        return saved

    def _write(self, save, path: str) -> bool:
        """Save, with a message when it can't be done."""
        try:
            self.run_job(f"Saving {os.path.basename(path)}", jobs.in_one_go(save), "")
        except (SaveError, OSError) as error:
            say(self, "It wasn't saved", str(error))
            return False
        self._drop_safety()
        self.safety = settings.SafetyCopy(self.pdf.path)
        self._resized.clear()
        self._remember_scales()
        settings.remember_recent(path)
        self._show_state()
        self._saved(path)
        if self.pdf.pending_redactions():
            say(self, "Saved, without the blackout boxes", "This PDF has blackout boxes from another program that "
                "were never applied. They aren't in the saved copy, and nothing under them is hidden.")
        return True

    def _save_over(self, options: dict) -> bool:
        name = os.path.basename(self.pdf.path)
        if not ask(self, f"Save over {name}?", "The file you opened is replaced by what you see now. "
                   "That can't be undone once the program is closed." + f"\n\n{self.pdf.other_lock}".rstrip(),
                   (("Save over it", True), ("Cancel", False))):
            self.tell("Nothing was saved.")
            return False
        return self._write(lambda: self.pdf.save_over_original(**options), self.pdf.path)

    def do_save_more(self) -> None:
        original = os.path.basename(self.pdf.path) if self.pdf.path else None
        answer = dialogs.SaveChoices(self, original, bool(self.pdf.password),
                                     flat.can_unflatten(self.pdf.doc)).ask()
        if answer is None:
            return
        if answer["over"]:
            self._save_over(answer["options"])
            return
        start = self.pdf.copy_path or (suggested_copy_name(self.pdf.path) if self.pdf.path else "New PDF.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Save a copy", start, "PDF (*.pdf)")
        if path:
            path += "" if path.lower().endswith(".pdf") else ".pdf"
            self._save_copy(path, answer["options"])

    def keep_safe(self) -> None:
        """Now and then: a copy of the work that isn't saved yet, in case the program
        or the PC stops. Not while the hands are busy, and less often for big files."""
        app, pdf, started = QApplication, self.pdf, time.monotonic()
        if (pdf is None or not pdf.history.changed or self.safety is None or started < self._safe_next
                or pdf.history.state == self.safety.state or getattr(self.view.tool, "box", None) is not None
                or app.mouseButtons() or app.activeModalWidget() or app.activePopupWidget()):
            return
        try:
            if pdf.work_path is None or os.path.getsize(pdf.work_path) <= SAFE_BIGGEST:
                self.safety.refresh(pdf)
        except (SaveError, OSError):
            pass                                  # a full disk is told about when it matters: on [Save]
        done = time.monotonic()
        self._safe_next = done + max(SAFE_EVERY, 100 * (done - started))

    def _drop_safety(self) -> None:
        """The work is saved, or not wanted: the safety copy can go."""
        if self.safety is not None:
            self.safety.delete()
            self.safety = None
        if getattr(self, "_rescued", None):
            settings.delete_recovery(self._rescued)
            self._rescued = None

    def _may_leave(self) -> bool:
        """Before the open PDF goes away: save it? False to stay."""
        if self.pdf is None:
            return True
        self.finish_typing()
        if not self.pdf.history.changed:
            return True
        answer = ask(self, f"Save the changes to {self.name}?", "",
                     (("Save", "save"), ("Don't save", "leave"), ("Cancel", None)))
        return answer == "leave" or (answer == "save" and self.do_save())

    def closeEvent(self, event) -> None:
        if not self._may_leave():
            return event.ignore()
        self._drop_safety()
        self.view.set_tool(None)
        self.view.set_document(None)
        self.pages.set_document(None)
        self.finder.set_document(None)
        if self.pdf is not None:
            self.pdf.close()
            self.pdf = None
        event.accept()

    # ------------------------------------------------------------ help, zoom, dropped files

    def do_updates(self) -> None:
        if not webbrowser.open(self.updates_page):
            return say(self, "The web browser didn't open", f"To look for a newer version, go to {self.updates_page}")
        self.tell(f"The web page shows the newest version. This is {self.version}.")

    def do_guide(self) -> None:
        # In the built program __file__ is among its inner parts; the guide is beside the .exe.
        program = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
        for name in GUIDES:
            try:
                with open(os.path.join(os.path.dirname(program), name), encoding="utf-8") as file:
                    text = file.read()
                break
            except OSError:
                continue
        else:
            return say(self, "The guide is missing", f"\"{GUIDES[-1]}\" belongs in the same folder as the program.")
        dialogs.ShowText(self, f"How to use {TITLE} {self.version}", text).exec()

    def _zoom(self, change, already: str) -> None:
        """Change the zoom; if that changes nothing, say so."""
        def seen():
            return self.view.zoom, self.view.verticalScrollBar().value(), self.view.horizontalScrollBar().value()

        before = seen()
        change()
        self._show_page()
        if seen() == before:
            self.tell(already)

    def do_zoom_in(self) -> None:
        self._zoom(lambda: self.view.zoom_by(1.25), "The page is as big as it can be shown.")

    def do_zoom_out(self) -> None:
        self._zoom(lambda: self.view.zoom_by(0.8), "The page is as small as it can be shown.")

    def do_fit_width(self) -> None:
        self._zoom(self.view.fit_width, "The page fills the width already.")

    def do_fit_page(self) -> None:
        self._zoom(self.view.fit_page, "The whole page is in view already.")

    def __getattr__(self, name: str):
        """Every other button of part 4 turns on the tool with its name."""
        if name.startswith("do_") and name[3:] in TOOLS:
            return lambda: self.use(name[3:])
        raise AttributeError(name)

    def keyPressEvent(self, event) -> None:
        """Esc stops a tool wherever the keys go (the color list, the page list...)."""
        if event.key() == Qt.Key.Key_Escape and self.view.tool is not None:
            self.view.setFocus()
            self.view.tool.key(event)
        else:
            super().keyPressEvent(event)

    @staticmethod
    def _dropped(event) -> list[str]:
        """The PDFs and pictures among the files that are dropped."""
        paths = [os.path.normpath(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        return [path for path in paths if path.lower().endswith((".pdf", *PICTURE_TYPES)) and os.path.isfile(path)]

    def dragEnterEvent(self, event) -> None:
        if self._dropped(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = self._dropped(event)
        event.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.open_files(paths))
