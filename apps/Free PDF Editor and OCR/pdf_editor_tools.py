"""The tools that work on the pages in PDF Editor: picking, drawing, typing,
measuring and filling in forms.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

A tool gets the mouse from PageView. It draws its work as it goes, and when it
is finished it hands the change to the window (the "desk"), as one undo step.
The desk has:
    view, pdf                 the page view and the open PdfDoc
    style                     the Style picked in the window
    change(pno, label, fn)    run fn(page) as one undo step and show the page
                              again; returns what fn returned, or None after
                              showing why it couldn't be done
    fill(pno, field, value)   the same for a form field
    tell(text)                the line at the bottom of the window
    may_mark(pno, ready)      asks, on a scan that isn't cleaned, whether to mark
                              it up; False: not now. ready: the mark is finished,
                              so after a yes it can go on the page at once
    scale_for(pno)            the page's Scale (asks for one if it has none) or None
    set_scale(pno, scale)     remember it
    ask_distance()            (the real length, for all pages?), or None
    pick_changed()            the Select tool picked another markup, or none
    show_words(text, spots, highlight)
                              the words that were picked, in the same pop-up;
                              highlight() marks them yellow
    show_result(name, words, spots, gone, keep)
                              a measurement in a pop-up (panels.ResultBox) beside
                              those spots of the view; calls gone() when it closes,
                              keep(label) to put it on the page
    use(name, **more)         change to another tool, and return it
    open_link(address)        open a web address, after asking
    take_piece(pno, rect)     asks what to do with an area that was marked out
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import math

import pymupdf
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF, QTextCursor
from PySide6.QtWidgets import QApplication, QFrame, QMenu, QTextEdit, QToolTip

import pdf_editor_forms as forms
import pdf_editor_markup as markup

NEAR = 6                       # pixels: close enough to a line or a word to mean it
STILL = 8                      # pixels: a mouse that moved less was clicked, not dragged (a hand may shake)
HANDLE = 5                     # pixels from the middle of a corner handle to its side
GRAB = 12                      # pixels from its middle where it can still be grabbed
PICKED = QColor("#1c64d8")
SWEPT = QColor("#a9ccff")      # words that are picked
NOTE_PAPER = "#fff7a8"


def qt_color(color) -> QColor:
    return QColor.fromRgbF(*color)


def _apart(a: QPointF, b: QPointF) -> float:
    return math.hypot(a.x() - b.x(), a.y() - b.y())


def _from_line(p, a, b) -> float:
    """How far point p is from the line a to b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    long = dx * dx + dy * dy
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / long)) if long else 0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _shift() -> bool:
    return bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)


def _straight(a, b):
    """b moved so that the line from a goes straight across, up or at 45 degrees."""
    angle, long = math.atan2(b[1] - a[1], b[0] - a[0]), math.hypot(b[0] - a[0], b[1] - a[1])
    angle = round(angle / (math.pi / 4)) * math.pi / 4
    return pymupdf.Point(a[0] + long * math.cos(angle), a[1] + long * math.sin(angle))


def _box(a, b) -> pymupdf.Rect:
    return pymupdf.Rect(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))


def _turned(rect, matrix) -> pymupdf.Rect:
    """A rectangle from page space to shown space, or the other way."""
    rect = pymupdf.Rect(rect) * matrix
    return _box(rect.tl, rect.br)


def _page_share(page) -> float:
    """How much bigger than a letter page it is: marks on a plan sheet start bigger."""
    return max(1.0, min(page.rect.width, page.rect.height) / 612)


def _alike(one, two) -> bool:
    """Whether two looks (a font, a size, or the three parts of a color) can't be told apart."""
    if isinstance(one, str):
        return one == two
    pairs = zip(one, two) if isinstance(one, tuple) else ((one, two),)
    return all(abs(a - b) < 0.003 for a, b in pairs)


def _say_at(painter, spot: QPointF, words: str) -> None:
    """A small sign beside the mouse, on the side where there is room."""
    if not words:
        return
    font = painter.font()
    font.setPointSizeF(11)
    font.setBold(True)
    painter.setFont(font)
    box = QRectF(painter.fontMetrics().boundingRect(words)).adjusted(-5, -3, 5, 3)
    box.moveBottomLeft(QPointF(spot.x() + 14, spot.y() - 10))
    if box.right() > painter.window().right():
        box.moveRight(spot.x() - 14)
    if box.top() < painter.window().top():
        box.moveTop(spot.y() + 22)
    painter.fillRect(box, QColor("#fff7c8"))
    painter.setPen(Qt.GlobalColor.black)
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, words)


class Tool:
    """What every tool has. `pno` is the page the mouse went down on; a drag
    stays on that page."""
    cursor = Qt.CursorShape.CrossCursor
    pans = False                   # whether a drag that the tool doesn't want moves the pages
    hint = ""
    locked = False                 # whether it stays on after a markup is made

    def __init__(self, desk) -> None:
        self.desk = desk
        self.view = desk.view
        self.pno = -1

    def press(self, pno: int, point, mods) -> bool:
        """The left button went down on a page. False: the tool doesn't want it."""
        return False

    def mouse_at(self, pos: QPointF) -> None:
        pass

    def mouse_up(self, pos: QPointF) -> None:
        pass

    def double_click(self, pno: int, point) -> None:
        self.press(pno, point, Qt.KeyboardModifier.NoModifier)

    def key(self, event) -> bool:
        if event.key() == Qt.Key.Key_Escape:
            self.desk.use("select")
            return True
        return False

    def paint(self, painter) -> None:
        pass

    def scrolled(self) -> None:
        """The pages moved under the mouse, or the zoom changed."""

    def pages_changed(self, pnos) -> None:
        """Something on these pages changed (None: any page, or their order)."""

    def made(self, pno: int, xref) -> None:
        """One markup is finished: it is picked now, unless the tool stays on."""
        if xref and not self.locked and self.view.tool is self:
            self.desk.use("select", picked=(pno, xref))

    def leave(self) -> None:
        """Another tool takes over: finish what is half done."""

    def _pen(self) -> QPen:
        style = self.desk.style
        return QPen(qt_color(style.color), max(1.0, style.width * self.view.scale), Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

    def _dashes(self, painter, box: QRectF) -> None:
        painter.setPen(QPen(PICKED, 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(box)


# ---------------------------------------------------------------- the words of a page

class _Words:
    """The words of one page, to pick some of them by dragging. Words may run up,
    down or upside down, as on plan sheets and pages that were rotated: `level`
    has each word's box as it would be with its line running straight across."""

    def __init__(self, page) -> None:
        read = page.get_textpage(flags=pymupdf.TEXTFLAGS_WORDS)
        self.all = read.extractWORDS()             # (x0, y0, x1, y1, word, its block, its line, its number)
        ways = {}                                  # (block, line): the quarter turn its words run in
        for block in read.extractDICT()["blocks"]:
            for number, line in enumerate(block.get("lines", ())):
                ways[block["number"], number] = round(math.atan2(line["dir"][1], line["dir"][0]) / (math.pi / 2)) % 4
        self.ways = [ways.get(word[5:7], 0) for word in self.all]
        self.level = []
        for (x0, y0, x1, y1, *_), way in zip(self.all, self.ways):
            self.level.append(((x0, y0, x1, y1), (y0, -x1, y1, -x0), (-x1, -y1, -x0, -y0), (-y1, x0, -y0, x1))[way])
        self.piece = []                            # which piece of a line it is in: a wide gap starts another column
        for k, (x0, y0, _, y1) in enumerate(self.level):
            goes_on = k and self._same_line(k - 1, k) and -(y1 - y0) < x0 - self.level[k - 1][2] < 3 * (y1 - y0)
            self.piece.append(self.piece[-1] if goes_on else k)

    def nearest(self, point, way: int | None = None) -> tuple[int, float]:
        """(the word closest to a spot, how far it is). way: only words that run this way."""
        x, y = point
        far = [math.hypot(max(word[0] - x, 0, x - word[2]), max(word[1] - y, 0, y - word[3]))
               if way is None or way == runs else math.inf for word, runs in zip(self.all, self.ways)]
        return far.index(min(far)), min(far)

    def at(self, point, near: float) -> int | None:
        found, far = self.nearest(point) if self.all else (None, 0)
        return found if far <= near else None

    def _same_line(self, k: int, n: int) -> bool:
        if self.all[k][5:7] == self.all[n][5:7]:
            return True
        one, two = self.level[k], self.level[n]
        return self.ways[k] == self.ways[n] and one[1] <= (two[1] + two[3]) / 2 <= one[3]

    def between(self, a, b, near: float) -> list[int]:
        """The words from the one at a to the one closest to b, as reading goes;
        none when there is no word at a."""
        first = self.at(a, near)
        if first is None:
            return []
        way = self.ways[first]
        last = self.nearest(b, way)[0]
        if self.piece[first] == self.piece[last]:
            return list(range(min(first, last), max(first, last) + 1))
        # The lines from one to the other, as wide as the two pieces of text they are in.
        one, two = sorted((self.level[first], self.level[last]), key=lambda box: box[1] + box[3])
        sides = {}
        for piece, box in zip(self.piece, self.level):
            left, right = sides.get(piece, (box[0], box[2]))
            sides[piece] = min(left, box[0]), max(right, box[2])
        ends = sides[self.piece[first]], sides[self.piece[last]]
        left, right = min(end[0] for end in ends), max(end[1] for end in ends)
        level = one[1] <= (two[1] + two[3]) / 2 <= one[3]            # both on one line
        start, stop = (min(one[0], two[0]), max(one[2], two[2])) if level else (one[0], two[2])
        picked = []
        for k, box in enumerate(self.level):
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            side = sides[self.piece[k]]
            shared = min(side[1], right) - max(side[0], left)
            if (self.ways[k] == way and one[1] <= y <= max(one[3], two[3]) and shared > 0.5 * min(side[1] - side[0], right - left)
                    and not (y <= one[3] and x < start) and not (y >= two[1] and x > stop)):
                picked.append(k)
        return self._in_order(picked)

    def inside(self, area) -> list[int]:
        """The words an area touches."""
        return [k for k, word in enumerate(self.all) if word[0] < area.x1 and word[2] > area.x0
                and word[1] < area.y1 and word[3] > area.y0]

    def _in_order(self, picked: list[int]) -> list[int]:
        """Line by line, each from left to right."""
        lines = []
        for k in sorted(picked, key=lambda k: self.level[k][1] + self.level[k][3]):
            if lines and self._same_line(lines[-1][0], k):
                lines[-1].append(k)
            else:
                lines.append([k])
        return [k for line in lines for k in sorted(line, key=lambda k: self.level[k][0])]

    def _lines(self, picked: list[int]) -> list[list[int]]:
        lines = []
        for k in picked:
            if lines and self._same_line(lines[-1][-1], k):
                lines[-1].append(k)
            else:
                lines.append([k])
        return lines

    def bands(self, picked: list[int]) -> list[pymupdf.Rect]:
        """A rectangle on the page for each line of those words."""
        bands = []
        for line in self._lines(picked):
            boxes = [self.all[k][:4] for k in line]
            bands.append(pymupdf.Rect(min(box[0] for box in boxes), min(box[1] for box in boxes),
                                      max(box[2] for box in boxes), max(box[3] for box in boxes)))
        return bands

    def text(self, picked: list[int]) -> str:
        return "\n".join(" ".join(self.all[k][4] for k in line) for line in self._lines(picked))


# ---------------------------------------------------------------- picking and moving

# What [Color], [Thickness] and [Text size] can change on each kind of markup.
CHANGES = {"FreeText": {"color", "width", "font_size"}, "Highlight": {"color"}, "Text": {"color"}, "Stamp": set(),
           "label": {"color", "font_size"}, "shape": {"color", "width", "font_size"},
           "typed": {"color", "font_size", "font"}, "cover": set()}


class _Mark:
    """What the Select tool knows of one markup on a page."""

    def __init__(self, annot, part: str = "") -> None:
        self.xref = annot.xref
        self.kind = annot.type[1]
        self.part = part                      # see markup.special_parts
        self.rect = pymupdf.Rect(annot.rect)
        self.words = annot.info["content"] if self.kind == "Text" else ""
        points = annot.vertices if self.kind in ("Line", "Ink", "PolyLine") else None
        self.lines = (points if self.kind == "Ink" else [points]) if points else []
        self.clear = self.kind in ("Highlight", "Underline", "StrikeOut", "Squiggly") or (      # see the words under it
            self.kind in ("Square", "Circle", "Polygon") and (not annot.colors.get("fill") or 0 <= annot.opacity < 1))
        self.looks = CHANGES.get(part or self.kind, {"color", "width"})
        if self.kind == "Square" and tuple(annot.colors.get("fill") or ()) == (1, 1, 1) and not annot.border.get("width"):
            self.looks = set()                # white-out stays white

    def holds(self, point, near: float) -> bool:
        if self.lines:
            return any(_from_line(point, line[k], line[min(k + 1, len(line) - 1)]) <= near
                       for line in self.lines for k in range(max(1, len(line) - 1)))
        return (self.rect + (-near, -near, near, near)).contains(pymupdf.Point(point))


def mark_at(view, marks: list[_Mark], point) -> _Mark | None:
    """The markup there: a line first, then the smallest, so one inside a big one
    can be picked; of two alike, the one on top. The patch under typed words comes last."""
    there = [mark for mark in marks if mark.holds(point, NEAR / view.scale)]
    return min(reversed(there), default=None,
               key=lambda mark: (mark.part == "cover", 0 if mark.lines else abs(mark.rect.width * mark.rect.height)))


class SelectTool(Tool):
    """Picks words, to copy them, and markups, to change them. Inside a box that
    was drawn round words, a click picks the box and a drag the words."""
    cursor = Qt.CursorShape.ArrowCursor
    pans = True
    hint = "Drag across words to copy them. Click a markup to change it. Drag blank paper to move around."

    def __init__(self, desk, picked: tuple[int, int] | None = None) -> None:
        super().__init__(desk)
        self._picked = picked                 # (page, markup number)
        self.swept: tuple[int, list[int]] | None = None      # (page, numbers of the words that are picked)
        self._marks: dict[int, list[_Mark]] = {}
        self._links: dict[int, list] = {}
        self._fields: dict[int, list] = {}
        self._words: dict[int, _Words] = {}
        self._start = None                    # where in the view the mouse went down
        self._from = None                     # the same, on the page
        self._moved = False                   # it has gone far enough since to mean a drag
        self._corner = -1                     # the handle being pulled
        self._now = None                      # the markup's box while it is dragged, or a line's end
        self._sweeping = False                # the mouse went down on words
        self._under = None                    # the see-through markup over those words
        self._link = None

    # -- what is there --

    @property
    def picked(self) -> tuple[int, int] | None:
        return self._picked

    @picked.setter
    def picked(self, now) -> None:
        if now != self._picked:
            self._picked = now
            self.desk.pick_changed()

    def marks(self, pno: int) -> list[_Mark]:
        if pno not in self._marks:
            page = self.desk.pdf.doc[pno]      # kept in a name: its markups die with it
            parts = markup.special_parts(page)
            self._marks[pno] = [_Mark(annot, parts.get(annot.xref, "")) for annot in page.annots()]
        return self._marks[pno]

    def words(self, pno: int) -> _Words:
        if pno not in self._words:
            self._words[pno] = _Words(self.desk.pdf.doc[pno])
        return self._words[pno]

    def picked_mark(self) -> _Mark | None:
        if self.picked is None or self.picked[0] >= self.desk.pdf.page_count:
            return None
        return next((mark for mark in self.marks(self.picked[0]) if mark.xref == self.picked[1]), None)

    def pages_changed(self, pnos) -> None:
        for kept in (self._marks, self._links, self._fields, self._words):
            for pno in list(kept) if pnos is None else pnos:
                kept.pop(pno, None)
        if pnos is None or (self.picked and self.picked_mark() is None):
            self._picked = None               # (the window looks at its buttons after every change)
        if pnos is None or (self.swept and self.swept[0] in pnos):
            self.swept = None
        self._let_go()

    def _let_go(self) -> None:
        self._start = self._now = self._link = self._under = None
        self._sweeping, self._corner = False, -1

    def _link_at(self, pno: int, point):
        if pno not in self._links:
            self._links[pno] = self.desk.pdf.doc[pno].get_links()
        return next((link for link in self._links[pno] if link["from"].contains(point)), None)

    def _field_at(self, pno: int, point) -> bool:
        if pno not in self._fields:
            self._fields[pno] = [one for one in forms.fields(self.desk.pdf.doc[pno])
                                 if one.kind in forms.FILLED_IN and not one.locked]
        return any(one.rect.contains(point) for one in self._fields[pno])

    def _handles(self, mark: _Mark, rect) -> list[QPointF]:
        """Where the picked markup can be pulled, when its box is at rect: the two
        ends of a line, the corners of anything else. A measurement, a note and
        words typed on the page keep their size."""
        if mark.part in ("shape", "label", "typed") or mark.kind == "Text":
            return []
        rect = pymupdf.Rect(rect)
        spots = (rect.tl, rect.tr, rect.br, rect.bl)          # the order _dragged() has them in
        if mark.kind == "Line":
            spots = [pymupdf.Point(end) + (rect.tl - mark.rect.tl) for end in mark.lines[0]]
        return [self.view.page_to_view(self.picked[0], spot) for spot in spots]

    def _handle_at(self, pno: int, spot: QPointF) -> int:
        """The handle near a spot of the view, or -1."""
        mark = self.picked_mark()
        handles = self._handles(mark, mark.rect) if mark is not None and self.picked[0] == pno else []
        if not handles:
            return -1
        far = [_apart(spot, handle) for handle in handles]
        roomy = max(mark.rect.width, mark.rect.height) * self.view.scale > 50      # else the middle is hard to hit
        return far.index(min(far)) if min(far) <= (GRAB if roomy else HANDLE + 2) else -1

    # -- the mouse --

    def press(self, pno, point, mods) -> bool:
        self._let_go()
        self._start, self._from, self._moved, self.pno = self.view.page_to_view(pno, point), point, False, pno
        self.swept = None
        self._corner = self._handle_at(pno, self._start)
        if self._corner >= 0:
            self._now = pymupdf.Rect(self.picked_mark().rect)
            return True
        mark, words = mark_at(self.view, self.marks(pno), point), self.words(pno)
        on_words = words.at(point, NEAR / self.view.scale) is not None
        if mark is not None and not (mark.clear and on_words and self.picked != (pno, mark.xref)):
            self._pick(pno, mark)
            self._now = pymupdf.Rect(mark.rect)
            return True
        self.picked = None
        if mark is None and self._field_at(pno, point):
            self.desk.use("form", back=True).press(pno, point, mods)
            return True
        self._link = self._link_at(pno, point) if mark is None else None
        self._under, self._sweeping = mark, on_words
        if on_words or self._link is not None:
            return True
        self._start = None
        bars = self.view.horizontalScrollBar(), self.view.verticalScrollBar()
        if not words.all:
            self.desk.tell("There are no words to pick on this page. If it is a scan, press [Make searchable] first.")
        elif not any(bar.maximum() > bar.minimum() for bar in bars):
            self.desk.tell("The whole page is in view, so it can't move. Drag across words to copy them.")
        else:
            self.desk.tell(self.hint)
        return False

    def _pick(self, pno: int, mark: _Mark) -> None:
        self.picked = pno, mark.xref
        self.desk.tell({
            "label": "Picked the label. Drag it to move it, or press [Delete markup]. The measured line stays.",
            "shape": "Picked. Drag it to move it, or press [Delete markup]. For another length, measure again.",
            "typed": "Picked. Drag it to move it, or press [Delete markup]. Double-click to change the words.",
            "cover": "Picked the patch that hides the old words. Pull a corner to make it bigger or smaller.",
        }.get(mark.part) or ("Picked. Drag it to move it" + (", pull an end" if mark.kind == "Line" else
              "" if mark.kind == "Text" else ", pull a corner to resize it") + ", or press [Delete markup]."
              + (" Double-click to change the words." if mark.kind in ("FreeText", "Text") else "")))

    def _dragged(self, pos: QPointF):
        """The markup's box with the mouse at pos, or where a line's end is then."""
        mark, at = self.picked_mark(), self.view.point_on(self.pno, pos)
        rect = mark.rect
        if self._corner < 0:
            dx, dy = at.x - self._from.x, at.y - self._from.y
            return rect + (dx, dy, dx, dy)
        if mark.kind == "Line":
            return pymupdf.Point(_straight(mark.lines[0][1 - self._corner], at) if _shift() else at)
        across = rect.x1 if self._corner in (0, 3) else rect.x0      # the corner that stays
        down = rect.y1 if self._corner in (0, 1) else rect.y0
        return _box((across, down), at)

    def mouse_at(self, pos) -> None:
        if self._start is None:
            return self._point_out(pos)
        self._moved = self._moved or _apart(pos, self._start) > STILL
        if not self._moved:
            return
        if self._sweeping:
            picked = self.words(self.pno).between(self._from, self.view.point_on(self.pno, pos), NEAR / self.view.scale)
            self.swept = self.pno, picked
        elif self._now is not None and self.picked_mark() is not None:
            self._now = self._dragged(pos)

    def _point_out(self, pos) -> None:
        """Nothing is held down: the mouse shows what a drag would do here."""
        spot, look = self.view.view_to_page(pos), self.cursor
        if spot:
            mark, corner = mark_at(self.view, self.marks(spot[0]), spot[1]), self._handle_at(spot[0], pos)
            on_words = self.words(spot[0]).at(spot[1], NEAR / self.view.scale) is not None
            if mark is not None and mark.words:
                QToolTip.showText(self.view.viewport().mapToGlobal(pos.toPoint()), mark.words, self.view)
            if corner >= 0:
                look = Qt.CursorShape.CrossCursor
            elif mark is not None and not (mark.clear and on_words and self.picked != (spot[0], mark.xref)):
                look = Qt.CursorShape.SizeAllCursor
            elif mark is None and self._link_at(*spot):
                look = Qt.CursorShape.PointingHandCursor
            elif on_words:
                look = Qt.CursorShape.IBeamCursor
        self.view.viewport().setCursor(look)

    def mouse_up(self, pos) -> None:
        if self._start is None:
            return
        self.mouse_at(pos)
        moved, sweeping, link, under = self._moved, self._sweeping, self._link, self._under
        mark, corner, now = self.picked_mark(), self._corner, self._now
        self._let_go()
        if sweeping and moved:
            self._show_swept(pos)
        elif link is not None:
            if not moved:
                self._follow(link)
        elif under is not None:
            self._pick(self.pno, under)
        elif sweeping:
            self.desk.tell("Drag across words to pick them, or double-click to pick one word.")
        elif mark is not None and moved:
            pno, xref = self.picked
            if corner < 0:
                dx, dy = now.x0 - mark.rect.x0, now.y0 - mark.rect.y0
                self.desk.change(pno, "Move markup", lambda page: markup.move_annot(page, xref, dx, dy))
            elif mark.kind == "Line":
                self.desk.change(pno, "Move line end", lambda page: markup.move_end(page, xref, corner, now))
            else:
                self.desk.change(pno, "Resize markup", lambda page: markup.resize_annot(page, xref, now))

    def _follow(self, link) -> None:
        if link["kind"] in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED) and link.get("page", -1) >= 0:
            self.view.go_to(link["page"])
            self.desk.tell(f"The link led to page {link['page'] + 1}.")
        elif link.get("uri"):
            self.desk.open_link(link["uri"])
        else:
            self.desk.tell("That link leads to another file, which this program doesn't open.")

    def double_click(self, pno, point) -> None:
        mark = mark_at(self.view, self.marks(pno), point)
        if mark is not None and mark.part == "label":
            self.desk.tell("A measurement writes its own label. Measure again for another length.")
        elif mark is not None and mark.kind in ("FreeText", "Text"):
            self.desk.use("words", pno=pno, xref=mark.xref)
        elif mark is None or mark.clear:
            word = self.words(pno).at(point, NEAR / self.view.scale)
            if word is not None:
                self.picked, self.swept = None, (pno, [word])
                self._show_swept(self.view.page_to_view(pno, point))

    # -- words --

    def _show_swept(self, pos: QPointF) -> None:
        """The words are picked: say so beside them, with [Copy] and [Highlight]."""
        (pno, picked), spots = self.swept, []
        for band in self.words(pno).bands(picked):
            box = self.view.rect_to_view(pno, band)
            spots += [QPointF(box.left(), box.center().y()), QPointF(box.right(), box.center().y())]
        text = self.words(pno).text(picked)
        self.desk.tell(f"Picked {count_words(text)}. Press [Copy] or Ctrl+C to copy.")
        self.desk.show_words(text, [*spots, pos], lambda: self._highlight(pno, picked))

    def _highlight(self, pno: int, picked: list[int]) -> None:
        bands = self.words(pno).bands(picked)
        if self.desk.may_mark(pno, ready=True):
            xref = self.desk.change(pno, "Highlight", lambda page: markup.add_highlight(page, bands))
            self.picked = (pno, xref) if xref else None

    def copied(self) -> str:
        """What Ctrl+C takes: the words that are picked, or those of the picked text box or note."""
        if self.swept is not None:
            return self.words(self.swept[0]).text(self.swept[1])
        mark = self.picked_mark()
        if mark is None or mark.kind not in ("FreeText", "Text"):
            return ""
        return markup.words_of(self.desk.pdf.doc[self.picked[0]], mark.xref)

    # -- the keys and the buttons --

    def key(self, event) -> bool:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if not self.delete():
                self.desk.tell("Those words are part of the page. Only markups can be deleted." if self.swept else
                               "Click a markup first. Then Delete takes it off the page.")
            return True
        if event.key() == Qt.Key.Key_Escape and (self.picked or self.swept):
            self.picked = self.swept = None
            self.desk.tell(self.hint)
            return True
        return False

    def delete(self) -> bool:
        """Remove the picked markup; False when nothing is picked."""
        mark = self.picked_mark()
        if mark is None:
            return False
        pno, xref = self.picked
        self.view.show_place(pno, mark.rect)          # it may be pages away by now
        self.desk.change(pno, "Delete markup", lambda page: markup.delete_annot(page, xref))
        return True

    def picked_look(self) -> dict | None:
        """The color, width, font_size and font of the picked markup, those that can be changed."""
        mark = self.picked_mark()
        if mark is None:
            return None
        page = self.desk.pdf.doc[self.picked[0]]
        style = markup.style_of(page, mark.xref)
        return {name: getattr(style, name) for name in mark.looks}

    def restyle(self, **look) -> bool:
        """Give the picked markup another color, width, font_size or font."""
        mark = self.picked_mark()
        if mark is None:
            return False
        pno, xref = self.picked
        look = {name: value for name, value in look.items() if name in mark.looks}
        if not look:
            self.desk.tell("The picked markup has no such thing to change. The next markup will look like that.")
            return True
        now = self.picked_look()
        if all(_alike(now[name], value) for name, value in look.items()):
            self.desk.tell("The picked markup looks like that already.")
            return True

        def change(page):
            style = markup.style_of(page, xref)
            for name, value in look.items():
                setattr(style, name, value)
            markup.restyle(page, xref, style)

        self.desk.change(pno, "Change markup", change)
        return True

    def leave(self) -> None:
        self._picked = self.swept = None
        self._let_go()

    def paint(self, painter) -> None:
        pages = self.view.pages_in_view()
        if self.swept is not None and self.swept[0] in pages:
            _tint(painter, self.view, self.swept[0], self.words(self.swept[0]).bands(self.swept[1]), SWEPT)
        mark = self.picked_mark()
        if mark is None or self.picked[0] not in pages:
            return
        pulled = isinstance(self._now, pymupdf.Point)
        box = mark.rect if pulled or self._now is None else self._now
        handles = self._handles(mark, box)
        if mark.kind == "Line" and handles:
            if pulled:
                handles[self._corner] = self.view.page_to_view(self.picked[0], self._now)
            painter.setPen(QPen(PICKED, 1.5, Qt.PenStyle.DashLine))
            painter.drawLine(*handles)
        else:
            self._dashes(painter, self.view.rect_to_view(self.picked[0], box).adjusted(-2, -2, 2, 2))
        painter.setPen(QPen(PICKED, 1.5))
        painter.setBrush(Qt.GlobalColor.white)
        for spot in handles:
            painter.drawRect(QRectF(spot.x() - HANDLE, spot.y() - HANDLE, 2 * HANDLE, 2 * HANDLE))


def count_words(text: str) -> str:
    count = len(text.split())
    return f"{count:,} word{'s' * (count != 1)}"


def _tint(painter, view, pno: int, rects, color: QColor) -> None:
    """Color places on a page like a marker pen: what is under it stays readable."""
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
    for rect in rects:
        painter.fillRect(view.rect_to_view(pno, rect), color)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)


# ---------------------------------------------------------------- drawing by dragging

class DragTool(Tool):
    """Tools that go from where the mouse goes down to where it comes up."""
    still = STILL

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self.a = self.b = None                # points on the page
        self._start = None

    def press(self, pno, point, mods) -> bool:
        if self.desk.may_mark(pno):
            self.pno, self.a, self.b = pno, point, point
            self._start = self.view.page_to_view(pno, point)
        return True

    def _end(self, pos):
        b = self.view.point_on(self.pno, pos)
        return self.squared(b) if _shift() else b

    def squared(self, b):
        """Where b goes while Shift is held: a square box."""
        side = max(abs(b.x - self.a.x), abs(b.y - self.a.y))
        return pymupdf.Point(self.a.x + math.copysign(side, b.x - self.a.x),
                             self.a.y + math.copysign(side, b.y - self.a.y))

    def mouse_at(self, pos) -> None:
        if self.a is not None:
            self.b = self._end(pos)

    def mouse_up(self, pos) -> None:
        if self.a is None:
            return
        a, b = self.a, self._end(pos)
        self.a = self.b = None
        if _apart(pos, self._start) > self.still:
            self.dragged(a, b)
        else:
            self.clicked(a)

    def clicked(self, point) -> None:
        """A click without a drag: it may have been meant for a markup that is there."""
        page = self.desk.pdf.doc[self.pno]
        mark = mark_at(self.view, [_Mark(annot) for annot in page.annots()], point)
        if mark is not None and not self.locked:
            self.desk.use("select", picked=(self.pno, mark.xref))
        else:
            self.desk.tell("Press the mouse button, drag, and let go to draw.")

    def dragged(self, a, b) -> None:
        raise NotImplementedError

    def leave(self) -> None:
        self.a = self.b = None

    def key(self, event) -> bool:
        if event.key() == Qt.Key.Key_Escape and self.a is not None:
            self.a = self.b = None
            return True
        return super().key(event)

    def _rect_in_view(self) -> QRectF:
        return self.view.rect_to_view(self.pno, _box(self.a, self.b))


class ShapeTool(DragTool):
    ADD = {"box": ("Add box", markup.add_box), "circle": ("Add circle", markup.add_circle),
           "whiteout": ("Add white-out", lambda page, rect, style: markup.add_whiteout(page, rect))}
    hint = "Drag from one corner to the other. Hold Shift for a square or a round circle."

    def __init__(self, desk, kind: str) -> None:
        super().__init__(desk)
        self.kind = kind
        if kind == "whiteout":
            self.hint = ("Drag over what to cover in white. The words under it stay in the PDF, "
                         "so don't use it to hide anything private.")

    def dragged(self, a, b) -> None:
        label, add = self.ADD[self.kind]
        self.made(self.pno, self.desk.change(self.pno, label, lambda page: add(page, _box(a, b), self.desk.style)))

    def paint(self, painter) -> None:
        if self.a is None:
            return
        white = self.kind == "whiteout"
        painter.setPen(QPen(QColor("#555555"), 1, Qt.PenStyle.DashLine) if white else self._pen())
        painter.setBrush(Qt.GlobalColor.white if white else Qt.BrushStyle.NoBrush)
        (painter.drawEllipse if self.kind == "circle" else painter.drawRect)(self._rect_in_view())


class TwoPointTool(DragTool):
    """Lines: drag from one end to the other, or click both ends."""

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self._waiting = False                 # one end was clicked; the next click is the other

    def squared(self, b):
        return _straight(self.a, b)

    def may_start(self, pno: int) -> bool:
        return self.desk.may_mark(pno)

    def press(self, pno, point, mods) -> bool:
        if self._waiting and pno != self.pno:
            self.desk.tell(f"The other end must be on page {self.pno + 1}. Esc starts over.")
        elif not self._waiting and self.may_start(pno):
            self.pno, self.a, self.b = pno, point, point
            self._start = self.view.page_to_view(pno, point)
        return True

    def mouse_up(self, pos) -> None:
        if self.a is None:
            return
        a, b = self.a, self._end(pos)
        if not self._waiting and _apart(pos, self._start) <= STILL:
            self._waiting = True
            self.desk.tell("Now click the other end. Esc starts over.")
            return
        if _apart(pos, self.view.page_to_view(self.pno, a)) <= STILL:
            return                            # the same end again: still waiting for the other
        self._waiting, self.a, self.b = False, None, None
        self.dragged(a, b)

    def double_click(self, pno, point) -> None:
        pass                                  # the second click of a double click is the same end

    def leave(self) -> None:
        super().leave()
        self._waiting = False

    def key(self, event) -> bool:
        if event.key() == Qt.Key.Key_Escape:
            self._waiting = False
        return super().key(event)

    def words(self) -> str:
        """Shown beside the mouse while the line is drawn."""
        return ""

    def paint(self, painter) -> None:
        if self.a is None or self.a == self.b:
            return
        a, b = self.view.page_to_view(self.pno, self.a), self.view.page_to_view(self.pno, self.b)
        painter.setPen(self._pen())
        painter.drawLine(a, b)
        _say_at(painter, b, self.words())


class LineTool(TwoPointTool):
    hint = "Drag from one end to the other, or click both ends. Hold Shift to keep it straight."

    def __init__(self, desk, arrow: bool = False) -> None:
        super().__init__(desk)
        self.arrow = arrow
        if arrow:
            self.hint = "Drag from the tail to the spot the arrow points at. Hold Shift to keep it straight."

    def dragged(self, a, b) -> None:
        self.made(self.pno, self.desk.change(
            self.pno, "Add arrow" if self.arrow else "Add line",
            lambda page: markup.add_line(page, a, b, self.desk.style, arrow=self.arrow)))


class Measuring:
    """What measuring lengths and areas share. The result is in a pop-up until the
    next click; its buttons put the line on the page, with or without a label."""
    scale = None
    _shown = _box = None                      # (page, points) of the result, and its pop-up

    def may_start(self, pno) -> bool:
        self.scale = self.desk.scale_for(pno)
        return self.scale is not None

    def measured(self, name: str, points, words: str, add) -> None:
        """A measurement is finished: its name is Length, Area or Known length.
        add(page, label) puts it on the page."""
        pno = self.pno

        def keep(label: bool) -> None:
            if self.desk.may_mark(pno, ready=True):
                self.desk.change(pno, f"Add {name.lower()}", lambda page: add(page, label))

        self._shown = (pno, points)
        self._box = self.desk.show_result(name, words, self._spots(), self._forget, keep)

    def _spots(self) -> list[QPointF]:
        pno, points = self._shown
        return [self.view.page_to_view(pno, point) for point in points]

    def _forget(self) -> None:
        """The pop-up has closed."""
        self._shown = self._box = None
        self.view.viewport().update()

    def _put_away(self) -> None:
        if self._box is not None:
            self._box.put_away()

    def scrolled(self) -> None:
        super().scrolled()
        if self._box is not None:
            self._box.place(self._spots())

    def pages_changed(self, pnos) -> None:
        super().pages_changed(pnos)
        self._put_away()

    def leave(self) -> None:
        super().leave()
        self._put_away()

    def paint_shown(self, painter) -> None:
        """What was measured, for as long as the result shows."""
        if self._shown is not None:
            painter.setPen(self._pen())
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(QPolygonF(self._spots()))


class MeasureTool(Measuring, TwoPointTool):
    hint = "Drag from one end of the length to the other, or click both ends. Hold Shift to keep it straight."

    def words(self) -> str:
        return markup.length_words(markup.length_feet(self.a, self.b, self.scale), self.scale)

    def dragged(self, a, b) -> None:
        words = markup.length_words(markup.length_feet(a, b, self.scale), self.scale)
        self.measured("Length", [a, b], words, lambda page, label: markup.add_measure_length(
            page, a, b, self.scale, self.desk.style, label=label))
        self.desk.tell(f"Length: {words}. Click two more spots for the next one. Esc stops.")

    def paint(self, painter) -> None:
        super().paint(painter)
        self.paint_shown(painter)


class CalibrateTool(TwoPointTool):
    """Sets the scale: two clicks, and how long that really is. Then the tool
    `then` measures; the known length is its first result."""
    hint = "First click both ends of something whose real length you know, such as the bar scale or a dimension."

    def __init__(self, desk, then: str = "length") -> None:
        super().__init__(desk)
        self.then = then
        self._mouse = self._known = None

    def may_start(self, pno) -> bool:
        return True                           # it marks nothing

    def mouse_at(self, pos) -> None:
        self._mouse = pos
        super().mouse_at(pos)

    def words(self) -> str:
        return "Now the other end"

    def dragged(self, a, b) -> None:
        pno, self._known = self.pno, (a, b)   # the line is seen while its length is asked
        self.view.viewport().update()
        answer = self.desk.ask_distance()
        self._known = None
        if answer is None:
            return self.desk.tell("No scale was set. Click both ends of a length you know, or press Esc.")
        known, everywhere = answer
        scale = markup.calibrate(a, b, known.real_feet, known.unit)
        self.desk.set_scale(pno, scale, everywhere)
        words = markup.exact_words(known.real_feet, known.unit)
        tool = self.desk.use(self.then)
        tool.pno = pno
        tool.measured("Known length", [a, b], words, lambda page, label: markup.add_measure_length(
            page, a, b, scale, self.desk.style, words, label=label))
        self.desk.tell("The scale is set. Now click any two spots to see how far apart they are. Esc stops."
                       if self.then == "length" else f"The scale is set. {self.view.tool.hint}")

    def paint(self, painter) -> None:
        super().paint(painter)
        if self._known:
            painter.setPen(self._pen())
            painter.drawLine(*(self.view.page_to_view(self.pno, point) for point in self._known))
        elif self.a is None and self._mouse is not None:
            _say_at(painter, self._mouse, "Click one end of a length you know")


class PenTool(DragTool):
    hint = "Hold the mouse button down and draw."
    still = 2                                 # the dot on an i is short
    points = ()

    def press(self, pno, point, mods) -> bool:
        self.points = [point]
        return super().press(pno, point, mods)

    def mouse_at(self, pos) -> None:
        if self.a is not None:
            point = self.view.point_on(self.pno, pos)
            if abs(point - self.points[-1]) * self.view.scale >= 1.5:
                self.points.append(point)

    def dragged(self, a, b) -> None:
        points = self.points if len(self.points) > 1 else [a, b]
        self.made(self.pno, self.desk.change(self.pno, "Add pen line",
                                             lambda page: markup.add_pen(page, [points], self.desk.style)))

    def paint(self, painter) -> None:
        if self.a is not None:
            painter.setPen(self._pen())
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(self.view.outline(self.pno, self.points))


class HighlightTool(DragTool):
    hint = "Drag across the words to highlight them."
    _words = None

    def press(self, pno, point, mods) -> bool:
        super().press(pno, point, mods)
        if self.a is not None:
            self._words = _Words(self.desk.pdf.doc[pno])
        return True

    def _rects(self, a, b) -> list:
        """The words between the two ends, a rectangle for each line; with no
        words there (a scan that isn't read), the place itself."""
        picked = self._words.between(a, b, NEAR / self.view.scale) or self._words.inside(_box(a, b))
        return self._words.bands(picked) or [_box(a, b)]

    def dragged(self, a, b) -> None:
        rects = self._rects(a, b)
        self.made(self.pno, self.desk.change(self.pno, "Highlight", lambda page: markup.add_highlight(page, rects)))

    def paint(self, painter) -> None:
        if self.a is None or self.a == self.b:
            return
        _tint(painter, self.view, self.pno, self._rects(self.a, self.b), QColor("#ffff00"))


class PlaceTool(DragTool):
    """Stamps and pictures: a click puts it there at its usual size, a drag makes
    it as big as the box dragged. Then it is picked, ready to be moved."""
    label = ""

    def size(self, page) -> tuple[float, float]:
        """Its usual size as seen on this page, in points."""
        raise NotImplementedError

    def put(self, page, rect) -> int:
        raise NotImplementedError

    def clicked(self, point) -> None:
        page = self.desk.pdf.doc[self.pno]
        wide, tall = self.size(page)
        shown = pymupdf.Point(point) * page.rotation_matrix
        left = min(max(shown.x - wide / 2, 0), max(page.rect.width - wide, 0))
        top = min(max(shown.y - tall / 2, 0), max(page.rect.height - tall, 0))
        self._place(_turned((left, top, left + wide, top + tall), page.derotation_matrix))

    def dragged(self, a, b) -> None:
        self._place(_box(a, b))

    def _place(self, rect) -> None:
        self.made(self.pno, self.desk.change(self.pno, self.label, lambda page: self.put(page, rect)))

    def paint(self, painter) -> None:
        if self.a is not None and self.a != self.b:
            self._dashes(painter, self._rect_in_view())


class StampTool(PlaceTool):
    label = "Add stamp"
    hint = "Click where the stamp goes."

    def __init__(self, desk, kind: str) -> None:
        super().__init__(desk)
        self.kind = kind

    def size(self, page):
        share = _page_share(page)
        return (26 * share, 26 * share) if self.kind in ("CHECK", "X") else (150 * share, 42 * share)

    def put(self, page, rect) -> int:
        return markup.add_stamp(page, rect, self.kind)


class PictureTool(PlaceTool):
    hint = "Click where it goes, or drag a box to set its size."

    def __init__(self, desk, picture: bytes, label: str = "Add picture") -> None:
        super().__init__(desk)
        self.picture, self.label = picture, label
        pixmap = QPixmap()
        pixmap.loadFromData(picture)
        self._shape = pixmap.height() / pixmap.width() if pixmap.width() else 1

    def size(self, page):
        wide = min(180 * _page_share(page), page.rect.width * 0.8, page.rect.height * 0.8 / self._shape)
        return wide, wide * self._shape

    def put(self, page, rect) -> int:
        return markup.add_picture(page, rect, self.picture)


class AreaTool(DragTool):
    """Marks out an area of a page, to copy it or save it on its own."""
    hint = "Drag a box around what you want to copy, save or make into a stamp."

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self.area = None                      # (page, box) of the area that is marked out

    def press(self, pno, point, mods) -> bool:
        self.area, self.pno, self.a, self.b = None, pno, point, point    # nothing is added to the page
        self._start = self.view.page_to_view(pno, point)
        return True

    def clicked(self, point) -> None:
        self.desk.tell(self.hint)

    def dragged(self, a, b) -> None:
        self.area = self.pno, _box(a, b)
        self.view.viewport().update()
        self.desk.take_piece(*self.area)

    def pages_changed(self, pnos) -> None:
        self.area = None

    def paint(self, painter) -> None:
        if self.a is not None and self.a != self.b:
            self._dashes(painter, self._rect_in_view())
        elif self.area is not None and self.area[0] in self.view.pages_in_view():
            self._dashes(painter, self.view.rect_to_view(*self.area))


# ---------------------------------------------------------------- shapes with many corners

class PolyTool(Measuring, Tool):
    """The cloud and the area: click each corner, double-click the last."""

    def __init__(self, desk, kind: str) -> None:
        super().__init__(desk)
        self.kind = kind                      # "cloud" or "area"
        self.hint = f"Click each corner of the {kind}. Double-click the last one to finish."
        self.points = []
        self._mouse = None

    def press(self, pno, point, mods) -> bool:
        if not self.points:
            if not (self.may_start(pno) if self.kind == "area" else self.desk.may_mark(pno)):
                return True
            self.pno = pno
        elif pno != self.pno:
            self.desk.tell(f"Finish on page {self.pno + 1} first: double-click, or Esc to start over.")
            return True
        elif len(self.points) > 2 and _apart(self.view.page_to_view(pno, point),
                                             self.view.page_to_view(pno, self.points[0])) <= 8:
            self.finish()                     # back at the first corner
            return True
        self.points.append(_straight(self.points[-1], point) if _shift() and self.points else point)
        self._mouse = self.points[-1]
        return True

    def mouse_at(self, pos) -> None:
        if self.points:
            at = self.view.point_on(self.pno, pos)
            self._mouse = _straight(self.points[-1], at) if _shift() else at

    def double_click(self, pno, point) -> None:
        self.finish()                         # its first click has set the last corner

    def finish(self) -> None:
        if not self.points:
            return                            # a second click at the first corner: it is done already
        if len(self.points) < 3:
            self.desk.tell("It needs at least 3 corners. Click the next one.")
            return
        points, self.points = self.points, []
        if self.kind == "cloud":
            self.made(self.pno, self.desk.change(self.pno, "Add cloud",
                                                 lambda page: markup.add_cloud(page, points, self.desk.style)))
        else:
            words = markup.area_words(markup.area_sqft(points, self.scale), self.scale)
            self.measured("Area", points, words, lambda page, label: markup.add_measure_area(
                page, points, self.scale, self.desk.style, label=label))
            self.desk.tell(f"Area: {words}. Click the corners of the next one. Esc stops.")

    def key(self, event) -> bool:
        if self.points and event.key() == Qt.Key.Key_Escape:
            self.points = []
        elif self.points and event.key() == Qt.Key.Key_Backspace:
            self.points.pop()
        elif self.points and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish()
        else:
            return super().key(event)
        return True

    def leave(self) -> None:
        super().leave()
        self.points = []

    def pages_changed(self, pnos) -> None:
        super().pages_changed(pnos)
        if pnos is None:
            self.points = []

    def paint(self, painter) -> None:
        if not self.points:
            return self.paint_shown(painter)
        points = self.points + [self._mouse]
        painter.setPen(self._pen())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(self.view.outline(self.pno, points))
        painter.setBrush(Qt.GlobalColor.white)
        painter.setPen(QPen(PICKED, 1.5))
        for corner in self.points:
            painter.drawEllipse(self.view.page_to_view(self.pno, corner), 4, 4)
        if self.kind == "area" and len(points) > 2:
            _say_at(painter, self.view.page_to_view(self.pno, points[-1]),
                    markup.area_words(markup.area_sqft(points, self.scale), self.scale))


# ---------------------------------------------------------------- typing

class Typing(QTextEdit):
    """A box to type in, lying on the page where the words will go.

    shown: where it is on the page as seen, in points. It grows as it fills up,
    unless on_tab is given (a form box with room for one line): then Tab and
    Enter call on_tab(1), and Shift+Tab on_tab(-1)."""

    def __init__(self, view, pno: int, shown, text: str, size: float, color: str = "#000000",
                 paper: str = "#ffffff", on_tab=None, one_line: bool = False) -> None:
        super().__init__(view.viewport())
        self.view, self.pno, self.shown, self.size = view, pno, pymupdf.Rect(shown), size
        self.on_tab, self.one_line, self._font = on_tab, one_line, None
        self.setAcceptRichText(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._paper = paper
        self.recolor(color)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if one_line:
            self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.document().setDocumentMargin(1)
        self.setPlainText(text)
        self.moveCursor(QTextCursor.MoveOperation.End)
        self.textChanged.connect(self.place)
        self.place()
        self.show()
        self.setFocus()

    def recolor(self, color: str) -> None:
        self.setStyleSheet(f"QTextEdit {{ color: {color}; background: {self._paper}; border: 2px solid #1c64d8; }}")

    @property
    def words(self) -> str:
        return self.toPlainText().rstrip()

    def letter(self, font: QFont) -> None:
        """The font of the words. (The window's own look would win over setFont.)"""
        self._font = font
        if font != self.document().defaultFont():
            self.document().setDefaultFont(font)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and self._font is not None:      # Qt puts the window's font back
            self.letter(self._font)

    def place(self) -> None:
        """Put it over its spot on the page, at the size the words will have."""
        scale = self.view.scale
        font = QFont("Arial")
        font.setPixelSize(max(6, round(self.size * scale)))
        self.letter(font)
        area = self.view.area_of(self.pno)
        wide, tall = round(self.shown.width * scale) + 4, round(self.shown.height * scale) + 4
        if not self.one_line:
            self.document().setTextWidth(wide - 4)
            tall = max(tall, round(self.document().size().height()) + 6)
        self.setGeometry(round(area.x() + self.shown.x0 * scale) - 2, round(area.y() + self.shown.y0 * scale) - 2,
                         max(wide, 24), max(tall, 18))

    def keyPressEvent(self, event) -> None:
        key, enter = event.key(), event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if key == Qt.Key.Key_Escape or (enter and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.view.tool.finish()
        elif self.on_tab and key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.on_tab(1 if key == Qt.Key.Key_Tab else -1)
        elif self.on_tab and self.one_line and enter:
            self.on_tab(1)
        else:
            super().keyPressEvent(event)


class TypingTool(Tool):
    """Tools that open a Typing box. finish() keeps what was typed."""
    cursor = Qt.CursorShape.IBeamCursor

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self.box: Typing | None = None

    def finish(self) -> None:
        box, self.box = self.box, None
        if box is not None:
            words = box.words
            box.hide()
            box.deleteLater()
            self.view.turn_back()
            self.view.setFocus()
            self.typed(words)

    def typed(self, words: str) -> None:
        raise NotImplementedError

    def leave(self) -> None:
        self.finish()

    def scrolled(self) -> None:
        if self.box is not None:
            self.box.place()

    def _shown(self, pno: int, rect) -> pymupdf.Rect:
        return _turned(rect, self.desk.pdf.doc[pno].rotation_matrix)

    def _note_size(self) -> float:
        """The text size, in points, that looks like ordinary type at any zoom."""
        return 16 / self.view.scale


class TextTool(TypingTool):
    """Text boxes, callouts and sticky notes: pick the place, type, click outside."""
    HINTS = {"text": "Drag a box for the words, or just click where they start. Then type.",
             "callout": "Press on the spot to point at, drag to where the words go, and let go. Then type.",
             "note": "Click where the note goes. Then type."}
    LABELS = {"text": "Add text box", "callout": "Add callout", "note": "Add note"}

    def __init__(self, desk, kind: str) -> None:
        super().__init__(desk)
        self.kind, self.hint = kind, self.HINTS[kind]
        self.a = self.b = self._start = None
        self._style = desk.style
        self._shown_box = None                # where the words go, as seen

    def press(self, pno, point, mods) -> bool:
        if self.box is not None:              # a click outside finishes the typing
            self.finish()
        elif self.desk.may_mark(pno):
            self.pno, self.a, self.b = pno, point, point
            self._start = self.view.page_to_view(pno, point)
        return True

    def double_click(self, pno, point) -> None:
        pass

    def mouse_at(self, pos) -> None:
        if self.a is not None:
            self.b = self.view.point_on(self.pno, pos)

    def mouse_up(self, pos) -> None:
        if self.a is None:
            return
        page, style = self.desk.pdf.doc[self.pno], self.desk.style
        a, b = self.a, self.view.point_on(self.pno, pos)
        dragged = _apart(pos, self._start) > STILL
        self.a = self.b = None
        if self.kind == "callout" and not dragged:
            return self.desk.tell("Press on the spot to point at, then drag to where the words go.")
        wide, tall = style.font_size * 15, style.font_size * 1.2 + 4
        start, end = a * page.rotation_matrix, b * page.rotation_matrix
        if self.kind == "callout":
            left = end.x if end.x >= start.x else end.x - wide
            box = pymupdf.Rect(left, end.y - tall / 2, left + wide, end.y + tall / 2)
        elif self.kind == "text" and dragged:
            box = _box(start, end)
            box = pymupdf.Rect(box.x0, box.y0, max(box.x1, box.x0 + style.font_size * 2), max(box.y1, box.y0 + tall))
        else:
            box = pymupdf.Rect(start.x, start.y, start.x + wide, start.y + tall)
        self.spot, self._style = a, style
        if self.kind == "note":
            size = self._note_size()
            box = pymupdf.Rect(start.x, start.y, start.x + size * 16, start.y + size * 3)
            self.box = Typing(self.view, self.pno, box, "", size, paper=NOTE_PAPER)
        else:
            self._shown_box = self._fitted(page, box)
            self.box = Typing(self.view, self.pno, self._shown_box, "", style.font_size,
                              qt_color(style.color).name())
        self.desk.tell("Type the words. Click outside the box when you are done.")

    @staticmethod
    def _fitted(page, box) -> pymupdf.Rect:
        """A box as seen, moved (or made narrower) so that it lies on the page."""
        wide = min(box.width, page.rect.width - 2)
        left = min(max(box.x0, 1), page.rect.width - wide - 1)
        top = max(1, min(box.y0, page.rect.height - box.height - 1))
        return pymupdf.Rect(left, top, left + wide, top + box.height)

    def typed(self, words: str) -> None:
        """Make the markup, and leave it picked so that it can be moved."""
        if not words.strip():
            return self.desk.tell("Nothing was typed, so nothing was added.")
        pno, style, shown = self.pno, self._style, self._shown_box

        def add(page):
            if self.kind == "note":
                return markup.add_note(page, self.spot, words)
            tall = markup.height_for(words, style.font_size, shown.width, shown.height)
            box = _turned(self._fitted(page, pymupdf.Rect(shown.tl, shown.x1, shown.y0 + tall)),
                          page.derotation_matrix)
            if self.kind == "callout":
                return markup.add_callout(page, box, words, self.spot, style)
            return markup.add_text_box(page, box, words, style)

        self.made(pno, self.desk.change(pno, self.LABELS[self.kind], add))

    def key(self, event) -> bool:
        if event.key() == Qt.Key.Key_Escape and self.a is not None:
            self.a = self.b = None
            return True
        return super().key(event)

    def paint(self, painter) -> None:
        if self.a is None or self.a == self.b or self.kind == "note":
            return
        if self.kind == "callout":
            painter.setPen(self._pen())
            painter.drawLine(self.view.page_to_view(self.pno, self.a), self.view.page_to_view(self.pno, self.b))
        else:
            self._dashes(painter, self.view.rect_to_view(self.pno, _box(self.a, self.b)))


class WordsTool(TypingTool):
    """Changes what a text box, callout or note says (a double click opens it)."""
    hint = "Change the words. Click outside the box when you are done."

    def __init__(self, desk, pno: int, xref: int) -> None:
        super().__init__(desk)
        self.pno, self.xref = pno, xref
        page = desk.pdf.doc[pno]
        self.before = markup.words_of(page, xref)
        self._open(page)

    def _open(self, page) -> None:
        pno, xref = self.pno, self.xref
        box = self._shown(pno, markup.box_of(page, xref))
        if any(annot.xref == xref and annot.type[1] == "Text" for annot in page.annots()):
            size = self._note_size()
            self.box = Typing(self.view, pno, (box.x0, box.y1, box.x0 + size * 16, box.y1 + size * 3),
                              self.before, size, paper=NOTE_PAPER)
        else:
            look = markup.style_of(page, xref)
            self.box = Typing(self.view, pno, box, self.before, look.font_size, qt_color(look.color).name())

    def press(self, pno, point, mods) -> bool:
        self.finish()
        return True

    def double_click(self, pno, point) -> None:
        pass

    def typed(self, words: str) -> None:
        pno, xref, empty = self.pno, self.xref, not words.strip()
        if empty:
            self.desk.change(pno, "Delete markup", lambda page: markup.delete_annot(page, xref))
        elif words != self.before:
            self.desk.change(pno, "Change words", lambda page: markup.set_words(page, xref, words))
        if self.view.tool is self:
            self.desk.use("select", picked=None if empty else (pno, xref))


# ---------------------------------------------------------------- forms

class FormTool(TypingTool):
    cursor = Qt.CursorShape.ArrowCursor
    pans = True
    hint = "Click a blue box and type, or click to tick it. Tab goes to the next box."

    def __init__(self, desk, back: bool = False) -> None:
        super().__init__(desk)
        self._back = back                     # a box was clicked with [Select] on: anything else goes back to it
        self._fields: dict[int, list[forms.Field]] = {}
        self.at: forms.Field | None = None
        self.menu: QMenu | None = None

    def fields(self, pno: int) -> list[forms.Field]:
        if pno not in self._fields:
            self._fields[pno] = [one for one in forms.fields(self.desk.pdf.doc[pno]) if one.kind != "button"]
        return self._fields[pno]

    def pages_changed(self, pnos) -> None:
        for pno in list(self._fields) if pnos is None else pnos:
            self._fields.pop(pno, None)

    def press(self, pno, point, mods) -> bool:
        self.finish()
        one = next((one for one in self.fields(pno) if one.rect.contains(point)), None)
        if one is not None:
            self.open(pno, one)
        elif self._back:
            return self.desk.use("select").press(pno, point, mods)
        return one is not None

    def open(self, pno: int, one: forms.Field) -> None:
        """Fill in this box: tick it, or open it for typing."""
        self.pno, self.at = pno, one
        if one.locked:
            self.desk.tell("That box is locked by the form's maker, so it can't be changed.")
        elif one.kind == "check":
            self.desk.fill(pno, one, not one.value)
        elif one.kind == "radio":
            if not one.value:
                self.desk.fill(pno, one, True)
        elif one.kind == "choice":
            self.menu = QMenu(self.view)
            for choice in one.choices:
                action = self.menu.addAction(choice.replace("&", "&&"))
                action.triggered.connect(lambda _=False, choice=choice: self.desk.fill(pno, one, choice))
            spot = self.view.rect_to_view(pno, one.rect).bottomLeft().toPoint()
            self.menu.popup(self.view.viewport().mapToGlobal(spot))
        elif one.kind == "signature":
            self.desk.tell("This box is for a signature. Press [Mark up], [Signature] to put yours here.")
        else:
            shown = self._shown(pno, one.rect)
            size = 11 if one.multiline else min(max(shown.height * 0.65, 5), 14)
            self.box = Typing(self.view, pno, shown, str(one.value), size, paper="#eef4ff",
                              on_tab=self.go_on, one_line=not one.multiline)
            self.box.selectAll()

    def typed(self, words: str) -> None:
        one = self.at
        if not one.multiline:
            words = " ".join(words.split("\n"))
        if one.max_length:
            words = words[:one.max_length]
        if words != one.value:
            self.desk.fill(self.pno, one, words)

    def go_on(self, step: int) -> None:
        """Tab: on to the next box that is typed in, on this page or a later one."""
        at, here = self.at.xref, self.pno
        self.finish()
        for pno in range(here, self.desk.pdf.page_count) if step > 0 else range(here, -1, -1):
            boxes = [one for one in self.fields(pno) if one.kind == "text" and not one.locked][::step]
            if pno == here:
                boxes = boxes[next((k for k, one in enumerate(boxes) if one.xref == at), -1) + 1:]
            if boxes:
                self.view.show_place(pno, boxes[0].rect)
                return self.open(pno, boxes[0])
        self.desk.tell("That was the last box to type in." if step > 0 else "That was the first box to type in.")

    def paint(self, painter) -> None:
        painter.setPen(QPen(PICKED, 1))
        painter.setBrush(QColor(90, 150, 255, 50))
        for pno in self.view.pages_in_view():
            for one in self.fields(pno):
                if not one.locked:
                    painter.drawRect(self.view.rect_to_view(pno, one.rect))
