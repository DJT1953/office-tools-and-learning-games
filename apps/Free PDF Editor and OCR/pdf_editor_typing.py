"""PDF Editor: typing on the page itself, and typing over what is printed there.

Part of PDF Editor, free software under the GNU Affero General Public License,
version 3 (AGPL-3.0); see licenses\\AGPL-3.0.txt.

The words come out in the lettering of what is printed beside (or under) them,
see pdf_editor_fonts. While one of these tools is on, the lists for color, text
size and font are about the words being typed: what is picked there wins over
what the page has.

Words are always typed level: a page on which they run up, down or upside down
is shown turned until they are typed.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from dataclasses import replace

import pymupdf
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import QLabel, QTextEdit

import pdf_editor_fonts as fonts
import pdf_editor_markup as markup
import pdf_editor_scan as scan
from pdf_editor_fonts import Lettering, Run
from pdf_editor_tools import (NEAR, STILL, SWEPT, Typing, TypingTool, WordsTool, _apart, _box, _Mark, _tint, _turned,
                              mark_at, qt_color)

FRAME = 3                         # pixels from the side of the typing box to its letters
EDGE = 4                          # points that typed lines stay away from the side of the page
TURNED = "\nThe page is turned upright while you type. It turns back when you are done."
ANY_LENGTH = 100_000              # points: room for a line that is never broken


class _FontNote(QLabel):
    """A small pop-up by the typing box that says which font the words get, and why.
    It is gone when the typing is done, or when it is clicked."""

    def __init__(self, view) -> None:
        super().__init__(view.viewport())
        self.setObjectName("matched")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def mousePressEvent(self, event) -> None:
        self.setText("")
        self.hide()


class LineTyping(Typing):
    """A box to type in that looks like the words will: their font, size and
    color, standing on their line. It grows as it fills up.

    start: where the first letter stands, on the page as seen; room: how long a
    line may get, in points; least: how wide the box is at least; note: what
    the pop-up beside it says."""

    def __init__(self, view, pno: int, start, text: str, look: Lettering, room: float, least: float = 0,
                 paper: str = "rgba(255, 255, 255, 215)", note: str = "") -> None:
        self.start, self.room, self.least, self.look = pymupdf.Point(start), room, least, look
        self.note = _FontNote(view)
        self.note.setText(note)
        super().__init__(view, pno, pymupdf.Rect(), text, look.size, qt_color(look.color).name(), paper)

    def follow(self) -> None:
        """Scroll so that the place where the typing goes on is in sight."""
        seen, at = self.view.viewport().rect(), self.cursorRect().translated(self.pos())
        for bar, low, high, first, last in (
                (self.view.horizontalScrollBar(), at.left() - 30, at.right() + 30, seen.left(), seen.right()),
                (self.view.verticalScrollBar(), at.top() - 12, at.bottom() + 12, seen.top(), seen.bottom())):
            bar.setValue(bar.value() + (low - first if low < first else max(0, high - last)))

    def relook(self, look: Lettering, note: str) -> None:
        self.look, self.size = look, look.size
        self.recolor(qt_color(look.color).name())
        self.note.setText(note)
        self.place()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not event.spontaneous():                      # not when the window is only made small
            self.note.hide()
            self.note.deleteLater()

    def place(self) -> None:
        scale, face = self.view.scale, self.look.face
        font = QFont(face.family)
        font.setBold(face.bold)
        font.setItalic(face.italic)
        font.setStretch(round(100 * self.look.wide))
        font.setPixelSize(max(6, round(self.look.size * scale)))
        self.letter(font)
        metrics, room = QFontMetricsF(font), max(round(self.room * scale), 24)
        longest = max(metrics.horizontalAdvance(line) for line in self.toPlainText().split("\n")) + 4
        mode = QTextEdit.LineWrapMode.FixedPixelWidth if longest > room else QTextEdit.LineWrapMode.NoWrap
        if mode != self.lineWrapMode() or room != self.lineWrapColumnOrWidth():
            self.setLineWrapMode(mode)
            self.setLineWrapColumnOrWidth(room)
        wide = max(min(longest, room) + metrics.averageCharWidth(), self.least * scale + 2, 24)
        area = self.view.area_of(self.pno)
        self.setGeometry(round(area.x() + self.start.x * scale) - FRAME,
                         round(area.y() + self.start.y * scale - metrics.ascent()) - FRAME,
                         round(wide) + 2 * FRAME, round(self.document().size().height()) + 2 * FRAME - 2)
        self._place_note()

    def _place_note(self) -> None:
        """Under the box, or over it where there is no room; all of it in sight."""
        seen, note, box = self.view.viewport().rect(), self.note, self.geometry()
        note.adjustSize()
        below, above = box.bottom() + 10, box.top() - 10 - note.height()
        note.move(max(4, min(box.left(), seen.right() - note.width() - 4)),
                  below if below + note.height() <= seen.bottom() or above < 4 else above)
        note.setVisible(bool(note.text()) and seen.intersects(box))
        note.raise_()


class PageTyping(TypingTool):
    """What the tools share: the words of the pages, and the look of the new ones."""

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self.own = {}                     # what was picked in the lists: color, font_size, font
        self.look: Lettering | None = None
        self._runs: dict[int, list[Run]] = {}

    def runs(self, pno: int) -> list[Run]:
        if pno not in self._runs:
            self._runs[pno] = fonts.runs(self.desk.pdf.doc[pno])
        return self._runs[pno]

    def pages_changed(self, pnos) -> None:
        if pnos is None:
            self._runs.clear()
        for pno in pnos or ():
            self._runs.pop(pno, None)

    def double_click(self, pno, point) -> None:
        pass

    def done_typing(self) -> bool:
        """The mouse went down. False: that only ended the typing. (A tool that is
        locked on starts the next words with the same click.)"""
        if self.box is None:
            return True
        self.finish()
        return self.locked and self.view.tool is self

    def picked_look(self) -> dict:
        """For the lists. None: as the page has it."""
        if self.box is None:
            return {"color": self.own.get("color"), "font_size": self.own.get("font_size"), "font": self.own.get("font", "")}
        return {"color": self.look.color, "font_size": self.look.size, "font": self.look.font}

    def restyle(self, **look) -> None:
        """The lists were used: for the words being typed, and the next ones."""
        self.own.update((name, value) for name, value in look.items() if name != "width")
        if not self.own.get("font", "?"):
            del self.own["font"]                         # back to the font of the page
        if "width" in look:
            self.desk.tell("Typed words have no lines, so thickness does nothing for them.")
        elif self.box is None:
            self.desk.tell("That is how the next words you type will look.")
        else:
            self.look = self._with_own(replace(self.look, font=self._page_look.font, wide=self._page_look.wide))
            self.box.relook(self.look, self._note())
            self._tell_how()
        if self.box is not None:
            self.box.setFocus()

    def _with_own(self, look: Lettering) -> Lettering:
        font = self.own.get("font", look.font)
        return replace(look, font=font, size=self.own.get("font_size", look.size), color=self.own.get("color", look.color),
                       wide=look.wide if font == look.font else 1.0)

    def _tell_how(self) -> None:
        self.desk.tell(f"Type the words ({self.look.face.title}, {self.look.size:.3g} point). "
                       "Click outside the box when you are done.")

    def _note(self) -> str:
        """What the pop-up beside the box says about the font, and a page that is turned."""
        return self._font_note() + (TURNED if self.view.is_turned else "")

    def _font_note(self) -> str:
        font = f"{self.look.face.title}, {self.look.size:.3g} point"
        if "font" in self.own:
            return f"Font: {font}. You picked it in the Font list.\nTo match the words next to it, pick Match the page there."
        if self.runs(self.pno):
            return (f"The font is matched to the words next to it: {font}.\n"
                    "For another one, use the Font and Text size lists on the left.")
        if scan.page_kind(self.desk.pdf.doc[self.pno]) == "scan":
            return f"Font: {font}. To match the words on this scan,\npress [Make searchable] first."
        return f"Font: {font}. This page has no words to match.\nFor another one, use the Font list on the left."

    def _open(self, start, text: str, page_look: Lettering, way, room: float = ANY_LENGTH, **more) -> None:
        """Open the box. start: where the words go, on the page; way: the direction
        of their line; room: how long a line may get."""
        page = turn_upright(self.view, self.pno, way, start)
        self._page_look, self.look = page_look, self._with_own(page_look)
        self._way, self._at = way, start
        shown, rest = seen_start(page, start, way, self.look.size)
        self._room = min(room, rest)
        self.box = LineTyping(self.view, self.pno, shown, text, self.look, self._room, note=self._note(), **more)
        self.box.textChanged.connect(self.box.follow)
        self.box.follow()
        self.desk.pick_changed()                         # the lists show the look of these words
        self._tell_how()


def turn_upright(view, pno: int, way, spot):
    """Show the page so that lines in this direction are level, until the typing is
    done (see TypingTool.finish). Returns the page."""
    page = view.pdf.doc[pno]
    angle = markup.upright_angle(page, way)
    if angle != page.rotation:
        view.turn_page(pno, angle, spot)
    return view.pdf.doc[pno]


def seen_start(page, start, way, size: float) -> tuple[pymupdf.Point, float]:
    """(where the typing box's first line starts on the page as seen, the room to
    the side of the page). Words on a slanting line are typed level, too."""
    shown = start * page.rotation_matrix
    if abs(way - markup.level_way(page)) < 0.1:
        return shown, max(page.rect.width - shown.x - EDGE, 5 * size)
    return pymupdf.Point(min(max(shown.x, EDGE), page.rect.width - 60),
                         min(max(shown.y, 20), page.rect.height - EDGE)), ANY_LENGTH


def _under(spot, way, size: float) -> pymupdf.Point:
    """Where words stand whose middle is at this spot."""
    return spot + pymupdf.Point(-way.y, way.x) * (0.35 * size)


class TypeTool(PageTyping):
    """Types on the page: no box round the words, and the lettering of the words
    nearest to them. A click beside printed words goes on in their line."""
    hint = "Click where the words go, and type. The font will match the words next to them."

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self._spot = None

    def press(self, pno, point, mods) -> bool:
        if self.done_typing() and self.desk.may_mark(pno):
            self.pno, self._spot = pno, point
        return True

    def mouse_up(self, pos) -> None:
        spot, self._spot = self._spot, None
        if spot is None:
            return
        page = self.desk.pdf.doc[self.pno]
        found = self.runs(self.pno)
        way = fonts.main_way(found, markup.level_way(page))
        beside = []                                      # runs whose line goes on to this spot
        for run in found:
            far = max(-run.along(spot), run.along(spot) - run.length)
            if -0.3 * run.size < run.above(spot) < 0.95 * run.size and far < (30 if abs(run.way - way) < 0.1 else 3) * run.size:
                beside.append(run)
        run = fonts.nearest(beside or found, spot)[0]
        if run is None:
            look, start = Lettering(size=self.desk.style.font_size), None
        else:
            look, start, *_ = fonts.lettering(page, run, None, found)
        if not beside:
            return self._open(_under(spot, way, self.own.get("font_size", look.size)), "", look, way)
        off = spot - start
        self._open(start + run.way * (off.x * run.way.x + off.y * run.way.y), "", look, run.way)

    def typed(self, words: str) -> None:
        if not words.strip():
            return self.desk.tell("Nothing was typed, so nothing was added.")
        look, start, way = self.look, self._at, self._way
        words = fonts.wrapped(words, look, self._room)
        self.made(self.pno, self.desk.change(
            self.pno, "Type words", lambda page: markup.add_typed(page, start, words, look, way)))


class TypeOverTool(PageTyping):
    """Types over printed words: a patch in the color of the paper hides them,
    and the new words stand on the same line in the same lettering. Where no
    words can be picked, a box is dragged, and typed in."""
    hint = "Click printed words, or drag a white box over anything. Then type: the font will match the words next to it."

    def __init__(self, desk) -> None:
        super().__init__(desk)
        self._start = None                # where the mouse went down, in the view
        self._run: Run | None = None      # the words it went down on
        self._part: Run | None = None     # the words that will be typed over
        self._area = None                 # or the box being dragged, on the page

    def _run_at(self, pno: int, point) -> Run | None:
        run, far = fonts.nearest(self.runs(pno), point)
        return run if far <= NEAR / self.view.scale else None

    def press(self, pno, point, mods) -> bool:
        if not self.done_typing():
            return True
        page = self.desk.pdf.doc[pno]
        parts = markup.special_parts(page)
        ours = mark_at(self.view, [_Mark(annot) for annot in page.annots(types=[pymupdf.PDF_ANNOT_FREE_TEXT])
                                   if parts.get(annot.xref, "typed") == "typed"], point)
        if ours is not None:                             # a markup with words: change those
            self.desk.use("words", pno=pno, xref=ours.xref)
        elif self.desk.may_mark(pno):
            self.pno, self._from, self._start = pno, point, self.view.page_to_view(pno, point)
            self._run = self._part = self._run_at(pno, point)
            self._area = None
        return True

    def mouse_at(self, pos) -> None:
        if self.box is not None:
            return
        if self._start is None:                          # show what a click would pick
            spot = self.view.view_to_page(pos)
            self.pno = spot[0] if spot else -1
            self._part = self._run_at(*spot) if spot else None
        elif _apart(pos, self._start) > STILL:
            now = self.view.point_on(self.pno, pos)
            if self._run is None:
                self._area = _box(self._from, now)
            else:
                self._part = self._run.words_between(self._run.along(self._from), self._run.along(now))

    def mouse_up(self, pos) -> None:
        if self._start is None:
            return
        self.mouse_at(pos)
        self._start, run, area = None, self._run, self._area
        self._run = self._area = None
        if run is not None:
            self._open_over(run, self._part)
        elif area is None:
            self.desk.tell("There are no words to pick there. Drag a white box over what you want to hide, and type in it.")
        elif min(area.width, area.height) < 2:
            self.desk.tell("That box is too thin. Drag it from one corner to the opposite one.")
        else:
            self._open_in(area)

    def _open_over(self, run: Run, part: Run) -> None:
        look, start, ink, self._paper = fonts.lettering(self.desk.pdf.doc[self.pno], part, run, self.runs(self.pno))
        self._old, self._end = part.text, part.length
        pad = 0.8 if part.hidden else 0.5
        if min(abs(part.way.x), abs(part.way.y)) < 0.02:
            self._cover = ink + (-pad, -pad, pad, pad)
        else:                                            # a slanting line
            low, high = -0.27 * part.size, 0.8 * part.size
            self._cover = [part.spot(*at) for at in ((-pad, low), (-pad, high), (part.length + pad, high),
                                                     (part.length + pad, low))]
        # What is printed behind these words, in their line: how far along it starts.
        self._next = [part.along(one.spot(start)) for one in self.runs(self.pno)
                      if abs(one.way - part.way) < 0.1 and abs(part.above(one.origin)) < 0.5 * part.size
                      for letter, start, _ in one.letters if not letter.isspace()]
        self._open(start, part.text, look, part.way, least=part.length, paper=qt_color(self._paper).name())
        self.box.selectAll()

    def _open_in(self, area) -> None:
        """Type in a box that was dragged: one line in its middle, or more from its top."""
        found, page = self.runs(self.pno), self.desk.pdf.doc[self.pno]
        way, run = fonts.main_way(found, markup.level_way(page)), fonts.nearest(found, (area.tl + area.br) / 2)[0]
        page = turn_upright(self.view, self.pno, way, area.tl)
        shown = _turned(area, page.rotation_matrix)
        look = fonts.lettering(page, run, None, found)[0] if run is not None else Lettering(
            size=min(self.desk.style.font_size, 0.75 * shown.height))
        self._paper = fonts.paper_at(page, area)
        size = self.own.get("font_size", look.size)
        high = shown.height / 2 if shown.height < 2.6 * size else 0.65 * size
        start = _under(pymupdf.Point(shown.x0 + 1, shown.y0 + high) * page.derotation_matrix, way, size)
        self._old, self._cover, self._next, self._end = None, pymupdf.Rect(area), [], 0
        self._open(start, "", look, way, shown.width, least=shown.width, paper=qt_color(self._paper).name())

    def typed(self, words: str) -> None:
        self._part = None
        look, start, way, cover, paper = self.look, self._at, self._way, self._cover, self._paper
        if words == self._old and look == self._page_look:
            return self.desk.tell("The words are the same as before, so nothing was changed.")
        if not words.strip():
            made = self.desk.change(self.pno, "Cover with white", lambda page: markup.add_whiteout(page, cover, paper))
            return self.made(self.pno, made)
        words = fonts.wrapped(words, look, self._room)
        made = self.desk.change(self.pno, "Type over words",
                                lambda page: markup.add_typed(page, start, words, look, way, cover, paper))
        self.made(self.pno, made)
        long = max(fonts.length_of(line, look) for line in words.split("\n"))
        if made and any(self._end - 0.1 < spot < long for spot in self._next):
            self.desk.tell("The new words run into the ones after them. Pick a smaller text size, or move them.")

    def paint(self, painter) -> None:
        if self.box is not None or not 0 <= self.pno < self.desk.pdf.page_count:
            return
        if self._area is not None:
            self._dashes(painter, self.view.rect_to_view(self.pno, self._area))
        elif self._part is not None:
            level = min(abs(self._part.way.x), abs(self._part.way.y)) < 0.02
            spots = [self._part.box + (-1, -1, 1, 1)] if level else self._part.ink
            _tint(painter, self.view, self.pno, spots, SWEPT)

    def pages_changed(self, pnos) -> None:
        super().pages_changed(pnos)
        self._start = self._run = self._part = self._area = None


class TypedWordsTool(WordsTool):
    """Changes words that were typed on the page (a double click opens them), and
    with the lists, how they look."""

    def _open(self, page) -> None:
        self._look = self._old_look = markup.typed_look(page, self.xref)
        self._spot, way = markup.typed_line(page, self.xref)
        page = turn_upright(self.view, self.pno, way, self._spot)
        shown, self._room = seen_start(page, self._spot, way, self._look.size)
        least = max(fonts.length_of(line, self._look) for line in self.before.split("\n"))
        self.box = LineTyping(self.view, self.pno, shown, self.before, self._look, self._room, least,
                              qt_color(markup.paper_under(page, self.xref)).name(),
                              TURNED.strip() if self.view.is_turned else "")
        self.box.textChanged.connect(self.box.follow)

    def picked_look(self) -> dict:
        return {"color": self._look.color, "font_size": self._look.size, "font": self._look.font}

    def restyle(self, **look) -> None:
        if "width" in look:
            self.desk.tell("Typed words have no lines, so thickness does nothing for them.")
        else:
            now = self._look
            font = look.get("font", now.font) or font_beside(self.desk.pdf.doc[self.pno], self._spot)
            self._look = replace(now, font=font, size=look.get("font_size", now.size), color=look.get("color", now.color),
                                 wide=now.wide if font == now.font else 1.0)
            self.box.relook(self._look, self.box.note.text())
            self.desk.tell(f"The words are now {self._look.face.title}, {self._look.size:.3g} point. {self.hint}")
        self.box.setFocus()

    def typed(self, words: str) -> None:
        look, pno, xref = self._look, self.pno, self.xref
        words = fonts.wrapped(words, look, self._room)
        if look == self._old_look or not words.strip():
            return super().typed(words)

        def change(page) -> None:
            markup.set_words(page, xref, words)
            markup.restyle(page, xref, markup.Style(color=look.color, font_size=look.size, font=look.font))

        self.desk.change(pno, "Change words", change)
        if self.view.tool is self:
            self.desk.use("select", picked=(pno, xref))


def words_tool(desk, pno: int, xref: int) -> WordsTool:
    """The tool that changes what a markup says."""
    typed = markup.typed_look(desk.pdf.doc[pno], xref) is not None
    return (TypedWordsTool if typed else WordsTool)(desk, pno, xref)


def font_beside(page, spot) -> str:
    """The font of the words printed nearest to a spot."""
    run = fonts.nearest(fonts.runs(page), spot)[0]
    return fonts.lettering(page, run)[0].font if run is not None else Lettering().font
