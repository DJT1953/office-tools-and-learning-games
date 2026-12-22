"""Redaction for the PDF Editor: really remove words, pictures and fields.

PDF Editor is licensed AGPL-3.0 (the license of PyMuPDF, which it uses).

A black box drawn on top of a page is not a redaction: the words and the
picture are still in the file under it. This file does it properly. A box is
first MARKED (a red outline shows where it is), and later APPLIED, which
cuts what lies under every marked box out of the page itself:

* words are removed from the page's text, including invisible text (the
  hidden words a scan-reading program adds under a scanned picture). A letter
  goes when the black covers any of its ink (for invisible text: its place),
  and only then, so the lines above and below keep their letters;
* pictures are blanked under the box: the covered pixels are set to white in
  the picture's own data, and then the black box is drawn on top;
* small drawings that lie wholly inside the box are removed. A long line
  that only crosses the box stays (road plan lines run across whole
  sheets), and shows black only under the box;
* every markup, form field and link that overlaps the box is deleted, so a
  typed number in a form field or a text box can't survive beside the box;
* the page's small preview picture (thumbnail) is dropped, since it shows
  the old page;
* the box turns solid black.

Afterwards the page is read again; any word still under a box is reported
in RedactReport.leftovers so the window can warn instead of claiming success.

Tight lines. On single-spaced text the boxes of the letters overlap, but their
ink does not, so everything here goes by the ink. find() gives rectangles that
cover all of the found letters, accents and tails included, and stay off the
neighbors' ink; where no single rectangle can do that (a comma hanging into an
accent, rows that run at a slant) the black is put together from several
(_Place.parts), still one mark. A box drawn by hand is not changed: it takes the
letters it covers, even in part. Every word that loses letters without being
the one to hide is listed in RedactReport.neighbors_cut, as (page number, the
word as it was); the window must say so. Sharing only an edge (up to SLIVER) with
a found letter doesn't cost a neighbor anything.
To take single letters out, MuPDF's redaction is given thin spots that touch no
other letter. It also shifts the rest of a line when it cuts letters out of its
middle, so the text is first rewritten with one step for each letter
(_Respeller). That is checked, letter by letter, and taken back if anything
would move.

DRAWN LETTERING MAY STAY. Lettering that is drawn as lines or outlines
instead of text (CAD plan sheets do this), and small strokes, can stay under
a box: a drawing is only removed when all of it lies inside the box, and
many letters are often one single drawing. After applying, the pieces of
drawing still inside each box are counted in RedactReport.drawn_left, as
(page number, pieces). The window warns about it. apply(...,
remove_touching_drawings=True) removes every drawing that touches a box,
including a long line that crosses it, so it is the second try, not the
first.

Finding. find() looks for the typed words in the page text and in the text
of notes and other markups. For a number (no letters, four or more digits)
it also finds digits that were drawn in pieces on one line: separate runs,
runs drawn in reverse order, one digit per box, and a number stuck to a
label ("SSN:123-45-6789"; the whole stuck word is boxed, which is the safe
side). The line may run any way on the page. Most plan sheets are stored
turned (/Rotate) and read level only as they are shown, and some labels run
up the side, so words are put together along their own writing direction,
never by how far left they are.

The words of a name or phrase are found the same way: set apart on one line
(first and last name in two form boxes), in different letter sizes, drawn in
any order, or wrapped from the end of a line to the start of the next line of
the same column, also inside a word that is broken with a hyphen. Each piece
gets its own rectangle. Joined letters (one typeset character for "ffi")
match separate letters, and text drawn twice on one spot (imitation bold)
counts once. With whole words off, parts of longer words are found too, and
also words that only follow each other in the file, such as the end of one
column and the top of the next.

It doesn't matter, on the page or as typed, which kind of apostrophe, quote or
dash it is (SAME_SIGNS), nor whether a letter has its accent: "Jose O'Brien-Lee"
finds it with a curly apostrophe, an en dash and an accent on the e. A hyphen
must still be there: "Smith Jones" doesn't find "Smith-Jones".

Not found:
* a number broken across two lines;
* words of a phrase more than MAX_GAP text heights apart on their line, or
  carried on in another column or on another page;
* a name with one letter per box, or with its letters spaced out;
* a name written another way than it was typed: "Wilson, Riley" or "Riley T.
  Wilson" for "Riley Wilson", "OBrien" for "O'Brien", "Mueller" for a u with
  two dots. Search for each way, or for the last name alone;
* with whole words on, a name with letters stuck to it ("Wilson's",
  "Wilson/Lee", one half of "Smith-Jones" with any kind of dash);
* text whose characters have no usable codes (no search can find it; black
  out the area by hand).

How it is used
--------------
The window calls these functions inside History.change_pages, so each call
is one undo step. They never touch the undo list, and they never renumber,
copy or clean up PDF objects (undo names objects by number). Unapplied
boxes are left out of any saved file by PdfDoc.save_copy; the window asks
the user to apply them first (PdfDoc.pending_redactions lists the pages).

Coordinates are in UNROTATED page space, like the markup functions: the
window converts a point the user picked with page.derotation_matrix first.

Known gaps (nothing here can reach them): bookmark titles, document details
such as title and author, and the XML metadata block may still hold the
words (Save's "Remove hidden information" clears the details and the XML
block, not bookmarks); attached files; the Alt and ActualText notes of a
tagged PDF; what "Not found" above lists; drawn lettering as above. A font
whose codes can't be told apart here (some Asian ones) is not rewritten letter
by letter, so after a cut the rest of such a line may move toward the black and
lose a letter to it (neighbors_cut then says so).
"""
from __future__ import annotations

import math
import re
import sys
import unicodedata
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache

sys.dont_write_bytecode = True

import pymupdf
from pymupdf import mupdf

BOX_FILL = (0, 0, 0)  # black once applied

NO_TEXT_MESSAGE = "Type the words or number to find."
MIN_RUN_DIGITS = 4  # a number this long (or longer) is also looked for in pieces
MAX_GAP = 3         # text heights between two pieces of one number or phrase, at most
ROW_GAP = 1         # text heights: a wider gap ends a column's line (for a name that wraps)
OFF_LINE = (0.5, 0.25)  # text heights two pieces of one line may lie apart across it
SAME_SPOT = 0.15    # text heights: equal words no further apart are one word drawn twice
SPOT_CELL = 12.0    # points: ... and never further apart than this
BIG_WORDS = 30      # this many of a page's biggest words are looked at one by one
# Signs that find takes for one another: every kind of apostrophe and single
# quote, of double quote, and of hyphen and dash (the soft hyphen, which some
# programs store for "-", included). A sign the file gives no usable code for
# (it reads as U+0000 or U+FFFD) counts as a hyphen: often it is one.
SAME_SIGNS = {
    **dict.fromkeys("\u2018\u2019\u201a\u201b\u2032\u2035`\u00b4\u02b9\u02bb\u02bc\u02bd"
                    "\u2039\u203a\uff07", "'"),
    **dict.fromkeys("\u201c\u201d\u201e\u201f\u2033\u2036\u02ba\u00ab\u00bb\u301d\u301e\u301f"
                    "\uff02", '"'),
    **dict.fromkeys("\u00ad\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\ufe58\ufe63\uff0d"
                    "\x00\ufffd", "-"),
    # Letters whose stroke or form is not an accent of its own in Unicode.
    "\u00f8": "o", "\u0142": "l", "\u0111": "d", "\u0131": "i", "\u00e6": "ae", "\u0153": "oe"}
# Accents that have a width of their own; some programs draw them over a letter.
LOOSE_ACCENTS = "`^~\u00a8\u00af\u00b4\u00b8\u02c6\u02c7\u02d8\u02d9\u02da\u02db\u02dc\u02dd"
# How the page is read: joined letters (one typeset character for "ffi") as separate ones.
WORD_FLAGS = pymupdf.TEXTFLAGS_WORDS & ~pymupdf.TEXT_PRESERVE_LIGATURES
MIN_SAME_WAY = 0.96  # cosine (about 16 degrees): the directions of two pieces of one
# number (a scan reader measures each piece's slant a little differently)


@dataclass
class RedactReport:
    """What apply did."""

    pages: int                       # pages that had boxes applied
    boxes: int                       # boxes applied
    leftovers: list[tuple[int, str]] = field(default_factory=list)
    # (0-based page number, word) for each word still under a box
    markups_removed: int = 0         # markups, form fields and links deleted
    drawn_left: list[tuple[int, int]] = field(default_factory=list)
    # (0-based page number, pieces of drawing still inside a box)
    neighbors_cut: list[tuple[int, str]] = field(default_factory=list)
    # (0-based page number, word as it was) for each word that lost letters although
    # it was not the one to hide: the black covers a part of them


# ---------------------------------------------------------------- marking

def mark(page, rect) -> int:
    """Mark a box to hide. Returns the new box's PDF object number (xref).

    The box shows a red outline until it is applied. Nothing is removed yet.
    """
    box = pymupdf.Rect(rect).normalize()
    if box.is_empty or box.is_infinite:
        raise ValueError("Drag a box with some size to mark it.")
    # The box is in unrotated page space, so compare it with the unrotated page.
    if (box & (page.rect * page.derotation_matrix)).is_empty:
        raise ValueError("That box is outside the page.")
    annot = page.add_redact_annot(box, fill=BOX_FILL)
    if isinstance(rect, _Place):
        _write_details(page.parent, annot, rect)
    return annot.xref


def _boxes_on(page) -> list[pymupdf.Rect]:
    return [pymupdf.Rect(annot.rect)
            for annot in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]


def _overlaps(a, b) -> bool:
    """True when two rectangles share some area (touching edges don't count)."""
    return a.x0 < b.x1 and b.x0 < a.x1 and a.y0 < b.y1 and b.y0 < a.y1


# ---------------------------------------------------------------- the letters as drawn
#
# MuPDF gives every letter a "cell": as wide as the letter moves the pen, and as
# tall as the whole typeface. Cells are taller than single-spaced rows, so the
# cells of two rows overlap although their ink doesn't. What a black box covers is
# decided by ink, so the ink of each letter is read here, letter by letter.

def _meets(a, b) -> bool:
    """True when two rectangles (x0, y0, x1, y1) share some area."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _around(rects) -> tuple:
    """The rectangle around these rectangles."""
    rects = list(rects)
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def _grown(rect, by: float) -> tuple:
    """The rectangle with each side moved out."""
    return rect[0] - by, rect[1] - by, rect[2] + by, rect[3] + by


SQUARE = 36.0       # points: the page is looked up in squares of this size


def _squares(rect) -> list[tuple[int, int]]:
    """The squares of the page that a rectangle lies in."""
    left, top = int(rect[0] // SQUARE), int(rect[1] // SQUARE)
    right, bottom = int(rect[2] // SQUARE), int(rect[3] // SQUARE)
    if left == right and top == bottom:
        return [(left, top)]
    return [(x, y) for x in range(left, right + 1) for y in range(top, bottom + 1)]


class _Near:
    """Finds the items whose rectangle meets a given one, without looking at all."""

    def __init__(self, items) -> None:
        """items: (rectangle, item) pairs."""
        self._squares = {}
        for number, (rect, item) in enumerate(items):
            for square in _squares(rect):
                self._squares.setdefault(square, []).append((number, rect, item))

    def meeting(self, rect) -> list:
        found = {}
        squares = _squares(rect)
        if len(squares) > len(self._squares):
            squares = list(self._squares)
        for square in squares:
            for number, other, item in self._squares.get(square, ()):
                if _meets(other, rect):
                    found[number] = item
        return [found[number] for number in sorted(found)]


class _Letter:
    """One letter as it is drawn, in unrotated page space.

    `cell` is MuPDF's box for it without a tenth of its size at each side:
    redaction takes the letter when this touches a box. `ink` is the rectangle
    around what is really drawn, None when nothing is. `hidden` letters can't be
    seen: the words a scan-reading program adds, also when the picture lies on
    top of them. `blank` is a space.
    """

    __slots__ = ("font", "glyph", "turn", "downward", "at", "cell", "whole", "ink", "swell",
                 "hidden", "blank")

    def reach(self) -> tuple:
        """The rectangle around its place and its ink."""
        a, b = self.whole, self.ink or self.whole
        return (a[0] if a[0] < b[0] else b[0], a[1] if a[1] < b[1] else b[1],
                a[2] if a[2] > b[2] else b[2], a[3] if a[3] > b[3] else b[3])

    def middle(self) -> tuple[float, float]:
        return ((self.cell[0] + self.cell[2]) / 2, (self.cell[1] + self.cell[3]) / 2)


class _LetterReader(mupdf.FzDevice2):
    """A MuPDF "device" that writes down the letters and pictures of a page
    instead of drawing them."""

    def __init__(self) -> None:
        super().__init__()
        for name in ("fill_text", "stroke_text", "clip_text", "clip_stroke_text",
                     "ignore_text", "fill_image"):
            getattr(self, "use_virtual_" + name)()
        self.runs = []      # (font, its turn, page matrix, up and down?, pen width, hidden, letters)
        self.pictures = []  # (how many runs were drawn before it, matrix)

    def _add(self, text, ctm, pen=0.0, hidden=False) -> None:
        matrix = ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f
        span = text.head
        while span:
            items = mupdf.FzTextSpan(span)
            turn = span.trm
            self.runs.append((items.font(), (turn.a, turn.b, turn.c, turn.d), matrix, span.wmode,
                              pen, hidden, [(item.x, item.y, item.gid, item.ucs) for item in
                                            map(items.items, range(span.len))]))
            span = span.next

    def fill_text(self, _, text, ctm, space, color, alpha, *rest) -> None:
        self._add(text, ctm, hidden=alpha == 0)

    def stroke_text(self, _, text, stroke, ctm, space, color, alpha, *rest) -> None:
        self._add(text, ctm, stroke.linewidth, hidden=alpha == 0)

    def clip_text(self, _, text, ctm, *rest) -> None:
        self._add(text, ctm)

    def clip_stroke_text(self, _, text, stroke, ctm, *rest) -> None:
        self._add(text, ctm, stroke.linewidth)

    def ignore_text(self, _, text, ctm) -> None:
        self._add(text, ctm, hidden=True)

    def fill_image(self, _, image, ctm, alpha, *rest) -> None:
        if alpha == 1 and not image.mask:
            self.pictures.append((len(self.runs), (ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f)))


class _OutlineReader(mupdf.FzPathWalker2):
    """Writes down a letter's outline as closed rows of points."""

    def __init__(self) -> None:
        super().__init__()
        for name in ("moveto", "lineto", "curveto", "closepath"):
            getattr(self, "use_virtual_" + name)()
        self.rings = []

    def moveto(self, _, x, y) -> None:
        self.rings.append([(x, y)])

    def lineto(self, _, x, y) -> None:
        self.rings[-1].append((x, y))

    def curveto(self, _, x1, y1, x2, y2, x3, y3) -> None:
        x0, y0 = self.rings[-1][-1]
        for step in range(1, 9):
            t = step / 8
            a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
            self.rings[-1].append((a * x0 + b * x1 + c * x2 + d * x3,
                                   a * y0 + b * y1 + c * y2 + d * y3))

    def closepath(self, _) -> None:
        pass


_PLAIN = (1.0, 0.0, 0.0, 1.0)   # no turn, size 1


def _outline(font, glyph: int) -> list | None:
    """A letter's outline at size 1, or None when the font has none (its
    letters are small drawings or pictures)."""
    try:
        path = mupdf.fz_outline_glyph(font, glyph, mupdf.FzMatrix(*_PLAIN, 0, 0))
        if not path.m_internal:
            return None
        reader = _OutlineReader()
        mupdf.fz_walk_path(path, reader, reader.m_internal)
    except (mupdf.FzErrorBase, RuntimeError, IndexError):
        return None
    return reader.rings


def _turned(points, turn) -> list[tuple[float, float]]:
    a, b, c, d = turn
    return [(x * a + y * c, x * b + y * d) for x, y in points]


def _upright(box, turn) -> tuple:
    """The rectangle around a rectangle turned by `turn`."""
    x0, y0, x1, y1 = box
    corners = _turned(((x0, y0), (x1, y0), (x0, y1), (x1, y1)), turn)
    xs, ys = [x for x, _ in corners], [y for _, y in corners]
    return min(xs), min(ys), max(xs), max(ys)


def _letter_shape(font, glyph: int, turn, downward: bool, pen: float) -> tuple:
    """(cell, ink or None) of a letter, measured from where it stands."""
    if downward:                                   # writing that runs down the page
        box = mupdf.fz_font_bbox(font)
        cell = box.x0, 0.0, box.x1, mupdf.fz_advance_glyph(font, glyph, 1)
    else:
        cell = (0.0, mupdf.fz_font_descender(font),
                mupdf.fz_advance_glyph(font, glyph, 0), mupdf.fz_font_ascender(font))
    cell = _upright(cell, turn)
    box = mupdf.fz_bound_glyph(font, glyph, mupdf.FzMatrix(*_PLAIN, 0, 0))
    if box.x1 - box.x0 < 1e-3 or box.y1 - box.y0 < 1e-3:      # nothing, or next to it
        return cell, None
    ink, most = _upright((box.x0, box.y0, box.x1, box.y1), turn), mupdf.fz_font_bbox(font)
    if (min(abs(turn[0]) + abs(turn[3]), abs(turn[1]) + abs(turn[2])) > 1e-4
            or (box.x0, box.x1) == (most.x0, most.x1)):
        # Slanted, so that the box of a box would be too big, or a font that
        # gives every letter the same box.
        rings = _outline(font, glyph)
        if rings == []:
            return cell, None
        points = [point for ring in rings or () for point in ring]
        if points:
            xs, ys = zip(*_turned(points, turn))
            ink = min(xs), min(ys), max(xs), max(ys)
    return cell, (ink[0] - pen, ink[1] - pen, ink[2] + pen, ink[3] + pen)


def _read_letters(page, places=None) -> list[_Letter]:
    """Every letter drawn on the page, in the order they are drawn. With places
    (rectangles), at least those that reach into one of them."""
    reader = _LetterReader()
    mupdf.pdf_run_page_contents(pymupdf._as_pdf_page(page), reader,
                                pymupdf.JM_matrix_from_py(page.derotation_matrix),
                                mupdf.FzCookie())
    reader.fz_close_device()
    letters, shapes, around, pictures = [], {}, {}, reader.pictures
    for number, (font, (a, b, c, d), (ma, mb, mc, md, me, mf), downward, pen, hidden,
                 run) in enumerate(reader.runs):
        turn = a * ma + b * mc, a * mb + b * md, c * ma + d * mc, c * mb + d * md
        pen = pen / 2 * max(abs(ma) + abs(mc), abs(mb) + abs(md))
        key = font.m_internal_value(), turn, downward, pen
        over = [matrix for before, matrix in pictures if before > number]
        squares = None
        if places is not None:                     # a letter stands less than this far away
            reach = 2 ** math.ceil(math.log2(4 * max(map(abs, turn)) + 2 * pen + 1))
            squares = around.get(reach)
            if squares is None:
                squares = around[reach] = {square for place in places
                                           for square in _squares(_grown(place, reach))}
        for x, y, glyph, code in run:
            if glyph < 0:                          # belongs to the joined letter before it
                continue
            x, y = x * ma + y * mc + me, x * mb + y * md + mf
            if squares is not None and (int(x // SQUARE), int(y // SQUARE)) not in squares:
                continue
            shape = shapes.get((key, glyph))
            if shape is None:
                shape = shapes[key, glyph] = _letter_shape(font, glyph, turn, downward, pen)
            (x0, y0, x1, y1), ink = shape
            letter = _Letter()
            letter.font, letter.glyph, letter.turn, letter.at = font, glyph, turn, (x, y)
            letter.downward, letter.swell = downward, pen
            letter.whole = x0 + x, y0 + y, x1 + x, y1 + y
            side, end = (x1 - x0) / 10, (y1 - y0) / 10
            letter.cell = x0 + x + side, y0 + y + end, x1 + x - side, y1 + y - end
            letter.ink = ink and (ink[0] + x, ink[1] + y, ink[2] + x, ink[3] + y)
            letter.blank = ink is None and 0 < code < 0x110000 and chr(code).isspace()
            letter.hidden = hidden or ink is None or any(
                _in_picture(letter.middle(), matrix) for matrix in over)
            letters.append(letter)
    return letters


def _in_picture(point, matrix) -> bool:
    """True when the point lies in a picture placed with this matrix."""
    a, b, c, d, e, f = matrix
    size = a * d - b * c
    if not size:
        return False
    x, y = point[0] - e, point[1] - f
    return 0 <= (x * d - y * c) / size <= 1 and 0 <= (y * a - x * b) / size <= 1


def _crosses(start, end, box) -> bool:
    """True when the straight line from start to end enters the box."""
    low, high = 0.0, 1.0
    for axis in (0, 1):
        step = end[axis] - start[axis]
        near, far = box[axis] - start[axis], box[axis + 2] - start[axis]
        if step == 0:
            if near >= 0 or far <= 0:
                return False
            continue
        if step < 0:
            near, far = far, near
        low, high = max(low, near / step), min(high, far / step)
        if low >= high:
            return False
    return True


def _ink_in(letter: _Letter, box) -> bool:
    """True when some of the letter's ink lies in the box, to the true outline."""
    ink = letter.ink
    if ink is None or not _meets(ink, box):
        return False
    if box[0] <= ink[0] and box[1] <= ink[1] and box[2] >= ink[2] and box[3] >= ink[3]:
        return True
    rings = _outline(letter.font, letter.glyph)
    if not rings:
        return True
    x, y = letter.at
    box = (box[0] - x - letter.swell, box[1] - y - letter.swell,
           box[2] - x + letter.swell, box[3] - y + letter.swell)
    middle, around = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), 0
    for ring in rings:
        points = _turned(ring, letter.turn)
        for start, end in zip(points, points[1:] + points[:1]):
            if _crosses(start, end, box):
                return True
            # How often the outline winds around the box, when it only surrounds it.
            if (start[1] <= middle[1]) != (end[1] <= middle[1]):
                at = start[0] + (middle[1] - start[1]) * (end[0] - start[0]) / (end[1] - start[1])
                if at > middle[0]:
                    around += 1 if end[1] > start[1] else -1
    return around != 0


# ---------------------------------------------------------------- fitting a box

LETTERS_KEY = "PDFEditorLetters"
LEVEL = 1e-3        # writing that runs less than this (per point) off level or upright isn't slanted
SLICE = 0.25        # points the slices of a slanted box may stick out, at most
SPILL = 0.5         # points a found box reaches past the ink of its letters, where there is room
SLIVER = 0.1        # points: a found letter's edge may stay out of the black by this much
KEEP_OFF = 0.25     # points a found box stays away from a neighbor's ink, where there is room


class _Place(pymupdf.Rect):
    """A found place: a rectangle that knows what it is for.

    parts: the smaller rectangles that get black, when no single one can cover
    the letters without touching a neighbor's; else just the rectangle itself.
    letters: the middles of the found letters, or None for a box drawn by hand.
    """

    def __init__(self, parts, letters=None) -> None:
        super().__init__(*_around(parts))
        self.parts = [pymupdf.Rect(part) for part in parts]
        self.letters = letters


def _trimmed(full, must, intruders, sides=(0, 1, 2, 3), at_least=False) -> tuple | None:
    """`full` with its sides moved in until no intruder's ink is in it.

    `must` stays covered. None when that can't be done or, with at_least, as
    much as can be done. sides: which may move (0 left, 1 top, 2 right, 3 bottom).
    """
    box = list(full)
    for ink in intruders:
        if not _meets(ink, box):
            continue
        best = None
        for side in sides:
            edge = ink[(side + 2) % 4]             # the intruder's edge on our side
            way = 1 if side < 2 else -1
            room = (must[side] - edge) * way
            if room < -SLIVER and not at_least:
                continue
            into = max(-room, 0.0)                 # how far it reaches into what must be covered
            if into > SLIVER:
                edge = must[side]
            else:
                edge += way * max(min(KEEP_OFF, room / 2), 2 * LEVEL)
            lost = abs(edge - box[side]) * (box[3 - side % 2] - box[1 - side % 2])
            if best is None or (into, lost) < best[0]:
                best = (into, lost), side, edge
        if best is None:
            return None
        box[best[1]] = best[2]
    return tuple(box)


def _along(box, way) -> tuple:
    """The rectangle around a rectangle, seen along the writing: x runs with it,
    y across it. For level and upright writing it is the same rectangle."""
    (dx, dy), (x0, y0, x1, y1) = way, box
    points = [(x * dx + y * dy, y * dx - x * dy) for x in (x0, x1) for y in (y0, y1)]
    xs, ys = [x for x, _ in points], [y for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def _letter_along(letter: _Letter, way) -> tuple:
    """(cell, ink or None) of a letter, seen along the writing as in _along."""
    if min(abs(way[0]), abs(way[1])) < LEVEL:
        return _along(letter.whole, way), letter.ink and _along(letter.ink, way)
    (dx, dy), (a, b, c, d), (x, y) = way, letter.turn, letter.at
    turn = a * dx + b * dy, b * dx - a * dy, c * dx + d * dy, d * dx - c * dy
    x, y = x * dx + y * dy, y * dx - x * dy
    return tuple(box and (box[0] + x, box[1] + y, box[2] + x, box[3] + y) for box in
                 _letter_shape(letter.font, letter.glyph, turn, letter.downward, letter.swell))


def _on_page(box, way) -> list[tuple]:
    """A rectangle seen along the writing (see _along), back on the page. For
    slanted writing it is cut into slices, narrow enough to follow the slant."""
    dx, dy = way
    if min(abs(dx), abs(dy)) < LEVEL:
        return [_along(box, (dx, -dy))]
    x0, y0, x1, y1 = box
    corners = [(x * dx - y * dy, x * dy + y * dx)
               for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    axis = 0 if abs(dx) > abs(dy) else 1
    low, high = min(c[axis] for c in corners), max(c[axis] for c in corners)
    slant = min(abs(dx), abs(dy)) / max(abs(dx), abs(dy))
    count = max(math.ceil((high - low) * slant / SLICE), 1)
    edges = [low + (high - low) * k / count for k in range(count + 1)]
    slices = []
    for start, end in zip(edges, edges[1:]):
        reach = [c[1 - axis] for c in corners if start <= c[axis] <= end]
        for one, two in zip(corners, corners[1:] + corners[:1]):
            for edge in (start, end):
                if min(one[axis], two[axis]) < edge < max(one[axis], two[axis]):
                    part = (edge - one[axis]) / (two[axis] - one[axis])
                    reach.append(one[1 - axis] + part * (two[1 - axis] - one[1 - axis]))
        if reach:
            near, far = min(reach), max(reach)
            slices.append((start, near, end, far) if axis == 0 else (near, start, far, end))
    return slices


def _fitted(rect, way, own: list[_Letter], near: _Near) -> list:
    """The rectangles that get black for a found place, fitted to the ink around it.

    Usually that is one: around the cells of its `own` letters and all of their
    ink, accents that reach out of the cell included. Where another letter's ink
    reaches in (on single-spaced rows it always does) that side is moved in,
    between the two inks. If one rectangle can't do it, there is one step for
    each letter. way: the direction of the writing.
    """
    seen = [letter.whole if letter.hidden else _grown(letter.ink, SPILL)
            for letter in own if not letter.blank]
    if not seen:
        return [rect]
    full = _around([rect] + seen)
    mine = set(map(id, own))
    others = [letter for letter in near.meeting(full)
              if not letter.hidden and id(letter) not in mine and _meets(letter.ink, full)]
    if not others:
        return [full]
    # From here on everything is seen along the writing.
    intruders = [_letter_along(letter, way)[1] for letter in others]
    boxes = [(_letter_along(letter, way), letter.hidden) for letter in own if not letter.blank]
    must = [cell if hidden else ink for (cell, ink), hidden in boxes]
    inner = _around(must)
    if min(abs(way[0]), abs(way[1])) < LEVEL:
        full = _along(full, way)
    else:
        full = _around([cell for (cell, _), _ in boxes] + [_grown(inner, SPILL)])
    box = _trimmed(full, inner, intruders)
    if box is not None:
        return _on_page(box, way)
    # A step begins where a letter's cell does, or beside it between the two inks.
    edges, order = [full[0]], sorted(zip((cell[0] for (cell, _), _ in boxes), must))
    for (_, before), (start, after) in zip(order, order[1:]):
        if before[2] <= after[0]:
            start = min(max(start, before[2]), after[0])
        if edges[-1] + 0.05 < start < full[2]:
            edges.append(start)
    edges.append(full[2])
    middle, steps = (inner[1] + inner[3]) / 2, []
    for number, (start, end) in enumerate(zip(edges, edges[1:])):
        step = start, full[1], end, full[3]
        inside = [(max(ink[0], start), ink[1], min(ink[2], end), ink[3])
                  for ink in must if _meets(ink, step)] or [(start, middle, end, middle)]
        sides = [1, 3] + [0] * (number == 0) + [2] * (number == len(edges) - 2)
        step = _trimmed(step, _around(inside), intruders, sides, at_least=True)
        if steps and abs(steps[-1][1] - step[1]) < 0.01 and abs(steps[-1][3] - step[3]) < 0.01:
            step = _around([steps.pop(), step])
        steps.append(step)
    return [part for step in steps for part in _on_page(step, way)]


def _letters_at(spots, near: _Near) -> list[_Letter]:
    """The drawn letters that make up these letters of the page's text.

    spots: (direction of the writing, (box, where it stands)). Several may be
    one joined character, so a letter counts when it stands on the same line
    of writing and reaches over the middle of the box.
    """
    found = {}
    for (dx, dy), (box, (stand_x, stand_y)) in spots:
        across = 0.03 * (abs((box[2] - box[0]) * dy) + abs((box[3] - box[1]) * dx))
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        # An accent without a width stands where the letter after it stands.
        c, s, flat = abs(dx), abs(dy), None        # None: can't be told from the box
        if abs(c - s) > 0.1:
            flat = ((box[2] - box[0]) * c - (box[3] - box[1]) * s) / (c * c - s * s) < 0.05
        for letter in near.meeting(_grown(box, 0.01)):
            off_x, off_y = letter.at[0] - stand_x, letter.at[1] - stand_y
            if abs(off_x * dy - off_y * dx) <= across:
                start, _, end, _ = _letter_along(letter, (dx, dy))[0]
                if (abs(off_x * dx + off_y * dy) < 0.02 and flat in (None, end - start < 0.05)
                        or start + 0.01 < x * dx + y * dy < end - 0.01):
                    found[id(letter)] = letter
    return list(found.values())


def _fit_all(page, hits: list) -> list[_Place]:
    """The found places, fitted to the ink around them. hits: (rectangle, spots)."""
    if not hits:
        return []
    near = _Near((letter.reach(), letter)
                 for letter in _read_letters(page, [tuple(rect) for rect, _ in hits]))
    places = []
    for rect, spots in hits:
        own = _letters_at(spots, near)
        way = spots[0][0] if spots else (1.0, 0.0)
        places.append(_Place(_fitted(tuple(rect), way, own, near),
                             [letter.middle() for letter in own]))
    return places


def _write_details(doc, annot, place: _Place) -> None:
    """Keep a found place's parts and letters with its mark, as numbers.

    They are written in the file's own coordinates, worked out from the mark's
    rectangle as the file has it.
    """
    left, top, scale = _file_frame(doc, annot)

    def numbers(points):
        return "[%s]" % " ".join(f"{left + x * scale:.4f} {top - y * scale:.4f}"
                                 for x, y in points)
    doc.xref_set_key(annot.xref, "QuadPoints", numbers(
        (x, y) for part in place.parts for y in (part.y0, part.y1) for x in (part.x0, part.x1)))
    if place.letters:
        doc.xref_set_key(annot.xref, LETTERS_KEY, numbers(place.letters))


def _file_frame(doc, annot) -> tuple[float, float, float]:
    """(left, top, scale) that turn a page point into the file's coordinates."""
    kept = [float(number) for number in doc.xref_get_key(annot.xref, "Rect")[1].strip("[]").split()]
    rect = annot.rect
    scale = (kept[2] - kept[0]) / rect.width if rect.width else 1.0
    return kept[0] - rect.x0 * scale, kept[3] + rect.y0 * scale, scale


def _marked_places(page) -> list[_Place]:
    """The marked boxes of the page, with what find gave them."""
    doc, places = page.parent, []
    for annot in page.annots(types=[pymupdf.PDF_ANNOT_REDACT]):
        left, top, scale = _file_frame(doc, annot)
        points = {}
        for key in ("QuadPoints", LETTERS_KEY):
            kind, value = doc.xref_get_key(annot.xref, key)
            numbers = [float(n) for n in value.strip("[]").split()] if kind == "array" else []
            points[key] = [((x - left) / scale, (top - y) / scale)
                           for x, y in zip(numbers[::2], numbers[1::2])]
        corners = points["QuadPoints"]
        parts = [_around([a + a, b + b, c + c, d + d]) for a, b, c, d in
                 zip(corners[::4], corners[1::4], corners[2::4], corners[3::4])]
        rect = tuple(annot.rect)
        if parts and max(abs(a - b) for a, b in zip(_around(parts), rect)) < 0.1:
            places.append(_Place(parts, points[LETTERS_KEY] or None))
        else:                                      # drawn by hand, or changed since
            places.append(_Place([rect]))
    return places


# ---------------------------------------------------------------- finding

@lru_cache(maxsize=None)
def _folded_sign(sign: str) -> str:
    """One character as find compares it: small, without its accent, in separate
    letters, and one plain sign for all of its kind. An accent by itself is nothing."""
    letters = unicodedata.normalize("NFD", SAME_SIGNS.get(sign) or sign.casefold())
    return "".join(SAME_SIGNS.get(c, c) for c in letters
                   if not "\u0300" <= c <= "\u036f" and unicodedata.category(c) != "Cf")


def _folded(text: str) -> str:
    """Text as find compares it."""
    return (text.lower().replace("`", "'") if text.isascii()
            else "".join(map(_folded_sign, text))).replace("\x00", "-")


def can_look_for(text: str) -> bool:
    """Whether there is anything in the text to look for (spaces and loose accents aren't)."""
    return bool(_folded(text).split())


def _clean_around(prefix: str, suffix: str) -> bool:
    """True when what sticks to the match inside its word has no letter or digit."""
    return not any(c.isalnum() for c in prefix + suffix)


def _whole_in_text(text: str, wanted: str) -> bool:
    """True when `wanted` is in `text` as whole words (both already folded).

    Whole means whatever is stuck to it inside its space-separated word is only
    punctuation, e.g. the comma in "Culvert," or the bracket in "(45)". So
    "45" is not found inside "123-45-6789" or "10+45.00".
    """
    start = text.find(wanted)
    while start != -1:
        before = re.split(r"\s", text[:start])[-1]
        after = re.split(r"\s", text[start + len(wanted):], maxsplit=1)[0]
        if _clean_around(before, after):
            return True
        start = text.find(wanted, start + 1)
    return False


class _Spots:
    """Tells what is drawn again on the same spot. Imitation bold and shadows
    draw the same text twice, a little apart."""

    def __init__(self) -> None:
        self._cells = {}

    def earlier(self, item, look, start, length: float, height: float):
        """What was given before with the same `look` on this spot, or None.

        `start` is the middle of the text's first end. Letters side by side
        are at least a letter apart, so half the length is always too far.
        """
        reach = min(SAME_SPOT * height, length / 2, SPOT_CELL)
        column, row = int(start[0] // SPOT_CELL), int(start[1] // SPOT_CELL)
        for x in (column - 1, column, column + 1):
            for y in (row - 1, row, row + 1):
                for other, spot in self._cells.get((look, x, y), ()):
                    if abs(spot[0] - start[0]) <= reach and abs(spot[1] - start[1]) <= reach:
                        return other
        self._cells.setdefault((look, column, row), []).append((item, start))
        return None


class _Word:
    """One space-separated word of a page, and which way its writing runs.

    `way` is the writing's own direction on the (unrotated) page, as MuPDF
    gives it for the line: (1, 0) is level text, (0, -1) text running up the
    page. `start` and `end` are the middles of the word's two ends along it,
    `length` is how far it goes and `height` the text height across it. `text`
    is the word as the page has it, `small` as find compares it.
    """

    __slots__ = ("text", "small", "letters", "_numbers", "order", "line", "x0", "y0", "x1", "y1",
                 "way", "start", "end", "length", "height")

    def __init__(self, letters: list, way, letter_height: float, order: int, line: int) -> None:
        self.text = "".join(letter["c"] for letter in letters)
        self.small, self._numbers = _folded(self.text), None
        if len(self.small) != len(letters) or not self.text.isascii():
            letters = _with_accents(letters, way)
            parts = [_folded_sign(letter["c"]) for letter in letters]
            self.small = "".join(parts)
            # For each character of `small`, the number of its letter.
            self._numbers = [number for number, part in enumerate(parts) for _ in part]
        # For each letter, where it is drawn: (its box, where it stands), once
        # more for each time it is drawn again on the same spot.
        self.letters = [letter["spots"] for letter in letters]
        self.order = order                         # its place in MuPDF's reading order
        self.line = line                           # which of MuPDF's lines it is in
        boxes = [letter["bbox"] for letter in letters]
        self.x0, self.y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        self.x1, self.y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        self.way = way
        # The word is a length x height box turned to run along `way`; the box
        # around it is known, so work back to its length and height.
        wide, tall = self.x1 - self.x0, self.y1 - self.y0
        c, s = abs(way[0]), abs(way[1])
        if c < s:
            wide, tall, c, s = tall, wide, s, c
        self.length = length = max((wide - letter_height * s) / c, 0.0)
        self.height = max((tall - length * s) / c, 0.0)
        x, y = (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2
        half_x, half_y = way[0] * length / 2, way[1] * length / 2
        self.start, self.end = (x - half_x, y - half_y), (x + half_x, y + half_y)

    def spots(self, start: int, end: int) -> list:
        """Where the letters for small[start:end] are drawn."""
        if self._numbers:
            start, end = self._numbers[start], self._numbers[end - 1] + 1
        return [spot for spots in self.letters[start:end] for spot in spots]

    def cover(self, other: _Word) -> None:
        """Reach over `other` too, the same word drawn a second time."""
        self.x0, self.y0 = min(self.x0, other.x0), min(self.y0, other.y0)
        self.x1, self.y1 = max(self.x1, other.x1), max(self.y1, other.y1)
        self.letters = [mine + theirs for mine, theirs in zip(self.letters, other.letters)]

    def holds(self, point) -> bool:
        """True when the point lies in the word."""
        x, y = point[0] - self.start[0], point[1] - self.start[1]
        return (-0.01 <= x * self.way[0] + y * self.way[1] <= self.length + 0.01
                and abs(x * self.way[1] - y * self.way[0]) <= self.height / 2)


def _letter_twin(letters: list, letter, way, height: float):
    """The one of these letters that `letter` is drawn again over, more than half
    on the same spot, or None: MuPDF reads a digit drawn twice as two digits."""
    for other in letters:
        if other["c"] == letter["c"]:
            x0, y0, x1, y1 = letter["bbox"]
            right, down = abs(way[0]), abs(way[1])
            if min(right, down) < 0.01:
                half = (y1 - y0 if right < down else x1 - x0) / 2
            else:                                  # the box stands round a slanted letter
                half = max((x1 - x0 + y1 - y0) / (right + down) - height, 0.1 * height) / 2
            (x, y), (other_x, other_y) = letter["origin"], other["origin"]
            if abs(x - other_x) < half and abs(y - other_y) < half:
                return other
    return None


def _with_accents(letters: list, way) -> list:
    """The letters of a word, each with the accents that are drawn over it: an
    accent that the file has as a character of its own is not a letter."""

    def ends(letter):
        x0, y0, x1, y1 = letter["bbox"]
        ends = sorted((x0 * way[0] + y0 * way[1], x1 * way[0] + y1 * way[1]))
        return ends[0] + 1e-3, ends[1] - 1e-3

    def over(letter, other):
        (start, end), (first, last) = ends(letter), ends(other)
        return first < (start + end) / 2 < last

    kept, waiting = [], []
    for number, letter in enumerate(letters):
        before, after = kept[-1:], letters[number + 1:number + 2]
        loose = letter["c"] in LOOSE_ACCENTS
        if not loose and _folded_sign(letter["c"]):
            for accent in waiting:
                letter["spots"] = letter["spots"] + accent["spots"]
            waiting = []
            kept.append(letter)
        elif after and _folded_sign(after[0]["c"]) and over(letter, after[0]):
            waiting.append(letter)                 # drawn before its letter
        elif before and (not loose or over(letter, before[0])):
            before[0]["spots"] = before[0]["spots"] + letter["spots"]
        else:                                      # a sign by itself
            kept.append(letter)
    return kept + waiting


def _read_words(page) -> list[_Word]:
    """The page's words in MuPDF's reading order, each once if it is drawn twice.

    Read letter by letter, because get_text("words") doesn't tell the
    direction, and its line numbers can't be looked up in get_text("dict"),
    which leaves some lines (of no height, say) out of the count.
    """
    words, count, spots = [], 0, _Spots()

    def add(letters, way, height):
        word = _Word(letters, way, height, len(words), count)
        look = word.text, round(way[0], 1) + 0.0, round(way[1], 1) + 0.0    # + 0.0: no -0.0
        twin = spots.earlier(word, look, word.start, word.length, word.height)
        if twin is None:
            words.append(word)
        else:
            twin.cover(word)

    for block in page.get_text("rawdict", flags=WORD_FLAGS)["blocks"]:
        for line in block.get("lines", ()):
            count += 1
            way = line["dir"] if any(line["dir"]) else (1.0, 0.0)
            letters, height = [], 0.0
            for span in line["spans"]:
                tall = span["size"] * max(span["ascender"] - span["descender"], 1.0)
                for letter in span["chars"]:
                    if not letter["c"].isspace():
                        letter["spots"] = [(letter["bbox"], letter["origin"])]
                        twin = _letter_twin(letters, letter, way, tall)
                        if twin is None:
                            letters.append(letter)
                        else:
                            twin["spots"] += letter["spots"]
                        height = tall
                    elif letters:
                        add(letters, way, height)
                        letters = []
            if letters:
                add(letters, way, height)
    return words


class PageWords:
    """The words of one page, read once, with a quick way to get those near a rectangle."""

    def __init__(self, page) -> None:
        # In MuPDF's reading order; a lone accent is not a word.
        self.in_order = [word for word in _read_words(page) if word.small]
        self.words = sorted(self.in_order, key=lambda w: w.y0)
        # The few biggest words (a sheet's title) are kept apart and always
        # looked at, or every search would have to reach as far as they do.
        by_size = sorted(self.words, key=lambda w: max(w.y1 - w.y0, w.height))
        self._big = by_size[-BIG_WORDS:]
        big = set(self._big)
        self._others = [w for w in self.words if w not in big]
        self._tops = [w.y0 for w in self._others]
        self._deepest = max((w.y1 - w.y0 for w in self._others), default=0.0)
        self._tallest = max((w.height for w in self._others), default=0.0)

    def _near_others(self, x0: float, y0: float, x1: float, y1: float) -> list[_Word]:
        low = bisect_left(self._tops, y0 - self._deepest)
        high = bisect_right(self._tops, y1)
        return [w for w in self._others[low:high] if w.y1 >= y0 and w.x0 <= x1 and w.x1 >= x0]

    def next_on_line(self, word: _Word, off_line: float, signs: bool = False,
                     most: float = MAX_GAP, back: bool = False) -> _Word | None:
        """The word that follows `word` on its line of writing, however the two
        were drawn; with `back`, the word before it. Words that are only
        punctuation are passed over, unless `signs` is True.

        Everything is measured along the writing, whichever way it runs. The
        two must run the same way (MIN_SAME_WAY), lie no more than `off_line`
        text heights apart across it (so not on neighboring lines), and no
        more than `most` text heights apart along it.
        """
        sign = -1 if back else 1
        dx, dy = sign * word.way[0], sign * word.way[1]
        (x, y), (near_x, near_y) = (word.start, word.end) if back else (word.end, word.start)
        reach = most * max(word.height, self._tallest)
        best, nearest = None, 0.0
        for other in self._near_others(x - reach, y - reach, x + reach, y + reach) + self._big:
            if word.way[0] * other.way[0] + word.way[1] * other.way[1] < MIN_SAME_WAY:
                continue
            other_x, other_y = other.end if back else other.start
            gap_x, gap_y = other_x - x, other_y - y
            gap, across = gap_x * dx + gap_y * dy, abs(gap_x * dy - gap_y * dx)
            height = max(word.height, other.height)
            if gap > most * height or across > off_line * height:
                continue
            further = (other_x - near_x) * dx + (other_y - near_y) * dy
            if further <= 0 or (best is not None and further >= nearest):
                continue                           # before this word, or past a nearer one
            if signs or any(c.isalnum() for c in other.text):
                best, nearest = other, further
        return best

    def _row_up_to(self, word: _Word) -> list[_Word]:
        """The words of this column's line from its first one to `word`."""
        row = [word]
        while True:
            before = self.next_on_line(row[0], OFF_LINE[0], signs=True, most=ROW_GAP, back=True)
            if before is None or before in row:
                return row
            row.insert(0, before)

    def _below(self, word: _Word) -> tuple[float, _Word] | None:
        """The nearest word on a line under `word`, at most MAX_GAP text
        heights down, and how far down it is."""
        (dx, dy), reach = word.way, MAX_GAP * max(word.height, self._tallest)
        corners = [(x - dy * down, y + dx * down)
                   for x, y in (word.start, word.end) for down in (0.0, reach)]
        xs, ys = [x for x, _ in corners], [y for _, y in corners]
        best, nearest = None, None
        for other in self._near_others(min(xs), min(ys), max(xs), max(ys)) + self._big:
            if dx * other.way[0] + dy * other.way[1] < MIN_SAME_WAY:
                continue
            off_x, off_y = other.start[0] - word.start[0], other.start[1] - word.start[1]
            along, down = off_x * dx + off_y * dy, off_y * dx - off_x * dy
            height, slack = max(word.height, other.height), word.height / 2   # about a space
            if (OFF_LINE[0] * height < down <= MAX_GAP * height
                    and along < word.length + slack and along + other.length > -slack
                    and (best is None or (down, along) < nearest)):
                best, nearest = (down, other), (down, along)
        return best

    def next_row(self, word: _Word) -> _Word | None:
        """The first word of the next line of the same column, if `word` ends its line.

        A column's line is words no more than ROW_GAP text heights apart, so
        two columns side by side are not taken for one. The next line is
        the nearest one that lies under any of its words.
        """
        if self.next_on_line(word, OFF_LINE[0], signs=True, most=ROW_GAP) is not None:
            return None
        under = [below for below in map(self._below, self._row_up_to(word)) if below]
        if not under:
            return None
        nearest = min(down for down, _ in under) + OFF_LINE[0] * word.height
        leftmost = next(below for down, below in under if down <= nearest)
        return self._row_up_to(leftmost)[0]


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


# A run is the words (or parts of words) that together read what was typed, as
# (word, start, end): the characters word.small[start:end].

def _plain_runs(page_words: PageWords, wanted: str, whole_words: bool) -> list[list[tuple]]:
    """The runs that read `wanted` in the page's reading order. With whole_words
    the run must be on one of MuPDF's lines, and only punctuation may stick to it."""
    words, starts, at = page_words.in_order, [], 0
    for word in words:
        starts.append(at)
        at += len(word.small) + 1
    text = " ".join(word.small for word in words)
    found, at = [], text.find(wanted)
    while at != -1:
        end = at + len(wanted)
        first, last = bisect_right(starts, at) - 1, bisect_left(starts, end) - 1
        run = [(words[number], max(at - starts[number], 0),
                min(end - starts[number], len(words[number].small)))
               for number in range(first, last + 1)]
        if not whole_words or (words[first].line == words[last].line and _clean_around(
                text[starts[first]:at], words[last].small[end - starts[last]:])):
            found.append(run)
            at = end - 1
        at = text.find(wanted, at + 1)
    return found


def _number_runs(page_words: PageWords, digits: str) -> list[list[tuple]]:
    """The runs of words on one line whose digits add up to `digits`.

    The words are followed along their own writing direction, so the line may
    run any way on the page, and they may have been drawn in any order. A word
    with only punctuation doesn't break a run; a word with letters but no
    digits does, and so does a gap wider than three times the text height. A
    word that carries extra digits is not a match.

    Each line is followed twice: once loosely, for pieces set a little high or
    low, and once strictly, so that on tight rows a word of the next row can't
    come between. A run found both times is listed twice.
    """
    found = []
    for off_line in OFF_LINE:
        for word in page_words.words:
            joined, run = "", []
            while word is not None:
                piece = _digits(word.text)
                joined += piece
                if not piece or not digits.startswith(joined):
                    break
                run.append((word, 0, len(word.small)))
                if joined == digits:
                    found.append(run)
                    break
                word = page_words.next_on_line(word, off_line)
    return found


def _phrase_runs(page_words: PageWords, wanted: str, whole_words: bool) -> list[list[tuple]]:
    """Runs of words that read `wanted` (folded), in whatever order they were drawn.

    The words are followed along their own writing direction, as in
    _number_runs, up to the same gap, and from the end of a column's line to
    the start of its next line. Each must be the whole next word of `wanted`,
    or the next part of one that is broken after a hyphen. Only punctuation
    may stick to the ends of the run or, without whole_words, anything.
    Digits alone are not followed to the next line.
    """
    wraps = any(c.isalpha() for c in wanted)
    found = []
    for first in page_words.words:
        for at, letter in enumerate(first.small):
            if at and whole_words and first.small[at - 1].isalnum():
                break
            if letter != wanted[0]:
                continue
            waiting = [([], first, at, wanted)]
            while waiting:
                run, word, start, rest = waiting.pop()
                text = word.small[start:]
                if text.startswith(rest):
                    if not whole_words or _clean_around("", text[len(rest):]):
                        found.append(run + [(word, start, start + len(rest))])
                    continue
                followers = []
                if rest.startswith(text + " "):
                    rest = rest[len(text) + 1:]
                    followers += [page_words.next_on_line(word, off_line, signs=True)
                                  for off_line in OFF_LINE]
                elif text.endswith("-") and rest.startswith(text):
                    rest = rest[len(text):]                         # the name's own hyphen
                elif text.endswith("-") and text[:-1] and rest.startswith(text[:-1]):
                    rest = rest[len(text) - 1:]
                else:
                    continue
                if wraps:
                    followers.append(page_words.next_row(word))
                run = run + [(word, start, len(word.small))]
                waiting += [(run, follower, 0, rest)
                            for follower in dict.fromkeys(followers) if follower is not None]
    return found


def _pieces(run: list[tuple]) -> list[list[tuple]]:
    """The run cut where it goes from one of MuPDF's lines to another."""
    pieces = [[run[0]]]
    for part in run[1:]:
        if part[0].line == pieces[-1][-1][0].line:
            pieces[-1].append(part)
        else:
            pieces.append([part])
    return pieces


def _annotation_hits(page, wanted: str, whole_words: bool) -> list[pymupdf.Rect]:
    """Rectangles of notes and other markups whose own text holds `wanted`."""
    hits = []
    for annot in page.annots():
        if annot.type[0] == pymupdf.PDF_ANNOT_REDACT:
            continue
        content = " ".join(_folded(annot.info.get("content", "")).split())
        if not content:
            continue
        if (_whole_in_text(content, wanted) if whole_words else wanted in content):
            hits.append(pymupdf.Rect(annot.rect))
    return hits


def find_on_page(page, text: str, whole_words: bool = True,
                 page_words: PageWords | None = None) -> list[pymupdf.Rect]:
    """Every place `text` is on one page, as rectangles.

    Capital letters don't matter, nor do accents, nor which kind of apostrophe,
    quote or dash it is (see SAME_SIGNS). With whole_words (the default) a match
    must not be part of a longer word or number. Invisible text from a
    scan-reading program is found too, and so is text inside notes and
    other markups (the rectangle is the markup's). A number or a phrase is
    also found when it is drawn in pieces (see the top of this file); a
    phrase then gives a rectangle for each piece. Nothing is changed. When
    several texts are looked for on a page, give the PageWords made for it.
    """
    wanted = " ".join(_folded(text).split())
    if not wanted:
        raise ValueError(NO_TEXT_MESSAGE)
    digits = _digits(wanted)
    numeric = not any(c.isalpha() for c in wanted) and len(digits) >= MIN_RUN_DIGITS
    page_words = page_words or PageWords(page)
    pieces = [piece for run in _plain_runs(page_words, wanted, whole_words)
              for piece in _pieces(run)]
    if numeric:                                    # a word with the number in it is done
        done = {word for piece in pieces for word, _, _ in piece}
        pieces += [run for run in _number_runs(page_words, digits)
                   if not done.issuperset(word for word, _, _ in run)]
    else:
        pieces += [piece for run in _phrase_runs(page_words, wanted, whole_words)
                   for piece in _pieces(run)]
    hits, drawn, covered = [], _Spots(), set()
    for piece in pieces:                           # most places are found both ways
        letters = {(word, number) for word, start, end in piece
                   for number in range(start, end)}
        if covered.issuperset(letters):
            continue
        covered |= letters
        spots = [(word.way, spot) for word, start, end in piece
                 for spot in word.spots(start, end)]
        hit = [_around(box for _, (box, _) in spots), spots]
        look = " ".join(word.small[start:end] for word, start, end in piece)
        (x0, y0, x1, y1), height = spots[0][1][0], piece[0][0].height
        twin = drawn.earlier(hit, look, ((x0 + x1) / 2, (y0 + y1) / 2),
                             max(hit[0][2] - hit[0][0], hit[0][3] - hit[0][1]), height)
        if twin is None:
            hits.append(hit)
        else:                                      # the same text again on the same spot
            twin[0], twin[1] = _around([twin[0], hit[0]]), twin[1] + spots
    return _fit_all(page, hits) + _annotation_hits(page, wanted, whole_words)


def find(doc, text: str, whole_words: bool = True) -> list[tuple[int, pymupdf.Rect]]:
    """Every place `text` is on any page, as (0-based page number, rectangle).
    See find_on_page."""
    return [(pno, hit) for pno in range(doc.page_count)
            for hit in find_on_page(doc[pno], text, whole_words)]


def find_and_mark(doc, text: str, whole_words: bool = True) -> int:
    """Mark a box on every place `text` is found. Returns how many were marked.

    A place that already has a box over it is left alone and not counted. A
    phrase that is in pieces (over two lines, say) counts once for each piece.
    """
    marked = 0
    for pno, rect in find(doc, text, whole_words):
        page = doc[pno]
        if any(old.contains(rect) for old in _boxes_on(page)):
            continue
        mark(page, rect)
        marked += 1
    return marked


# ---------------------------------------------------------------- applying

def leftover_words(page, boxes) -> list[str]:
    """Words on the page that sit mostly (over half their area) under a box.

    A word that only touches a box's edge doesn't count.
    """
    left = []
    for x0, y0, x1, y1, word, *_ in page.get_text("words"):
        area = pymupdf.Rect(x0, y0, x1, y1).get_area()
        if area <= 0:
            continue
        for box in boxes:
            inside = pymupdf.Rect(x0, y0, x1, y1) & box
            if not inside.is_empty and inside.get_area() * 2 > area:
                left.append(word)
                break
    return left


def _item_rect(item) -> pymupdf.Rect:
    """The rectangle around one piece (line, curve, rectangle, quad) of a drawing."""
    if item[0] == "re":
        return pymupdf.Rect(item[1])
    if item[0] == "qu":
        return item[1].rect
    points = [p for p in item[1:] if isinstance(p, pymupdf.Point)]
    rect = pymupdf.Rect(points[0], points[0])
    for point in points[1:]:
        rect |= point
    return rect


def drawn_pieces_in(page, boxes) -> int:
    """How many pieces of drawing lie wholly inside the boxes.

    The boxes' own black fill is not counted. A long line that only crosses
    a box is not wholly inside it, so it is not counted either.
    """
    count = 0
    for drawing in page.get_drawings():
        rect = drawing["rect"]
        if drawing["type"] in ("f", "fs") and drawing.get("fill") == BOX_FILL and any(
                abs(rect.x0 - b.x0) < 2 and abs(rect.y0 - b.y0) < 2
                and abs(rect.x1 - b.x1) < 2 and abs(rect.y1 - b.y1) < 2 for b in boxes):
            continue
        pieces = [_item_rect(item) for item in drawing["items"]] or [rect]
        for piece in pieces:
            if any((box + (-0.01, -0.01, 0.01, 0.01)).contains(piece) for box in boxes):
                count += 1
    return count


def _remove_markups_under(page, boxes) -> int:
    """Delete every markup, form field and link that overlaps a box.

    The redaction boxes themselves stay (apply_redactions takes them next).
    """
    removed = 0
    annots = [a for a in page.annots() if a.type[0] != pymupdf.PDF_ANNOT_REDACT
              and any(_overlaps(pymupdf.Rect(a.rect), box) for box in boxes)]
    for annot in annots:
        page.delete_annot(annot)
        removed += 1
    widgets = [w for w in page.widgets()
               if any(_overlaps(pymupdf.Rect(w.rect), box) for box in boxes)]
    for widget in widgets:
        page.delete_widget(widget)
        removed += 1
    links = [k for k in page.get_links()
             if any(_overlaps(pymupdf.Rect(k["from"]), box) for box in boxes)]
    for link in links:
        page.delete_link(link)
        removed += 1
    return removed


def _drop_thumbnail(doc, page) -> None:
    """Forget the page's small preview picture, which shows the old page."""
    if doc.xref_get_key(page.xref, "Thumb")[0] != "null":
        doc.xref_set_key(page.xref, "Thumb", "null")


@contextmanager
def _unturned(page):
    """Work on the page with its turn (/Rotate) set to 0 meanwhile.

    PyMuPDF draws through Page.transformation_matrix, which on a turned page
    leaves out the CropBox's offset from the MediaBox corner: on a turned plan
    sheet with a trimmed CropBox the black landed tens of points away from the
    box, over other content (ruling R29). Unturned, the matrix is MuPDF's own
    and right. The turn is put back as it was, so the page shows the same and it
    stays one undo step.
    """
    turn = page.rotation
    if turn:
        page.set_rotation(0)
    try:
        yield
    finally:
        if turn:
            page.set_rotation(turn)


def _covered(letter: _Letter, box) -> bool:
    """True when the black of `box` takes this letter: it covers some of its
    ink or, for a hidden letter, reaches into its cell."""
    if letter.blank:
        x, y = letter.middle()
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]
    if letter.hidden:
        cell = letter.cell                         # an accent's cell has no width
        return (cell[0] < box[2] and box[0] < cell[2] or box[0] < cell[0] == cell[2] < box[2]
                ) and cell[1] < box[3] and box[1] < cell[3]
    return _ink_in(letter, box)


def _share(letter: _Letter, boxes) -> float:
    """How much of the letter the boxes cover, 0 to 1."""
    x0, y0, x1, y1 = letter.ink if not letter.hidden else letter.whole
    size = (x1 - x0) * (y1 - y0)
    if size <= 0:
        return 1.0
    return sum(max(min(x1, b[2]) - max(x0, b[0]), 0) * max(min(y1, b[3]) - max(y0, b[1]), 0)
               for b in boxes) / size


_TINY = 0.02        # points: half the size of the spot that takes a single letter


def _touched(letter: _Letter, spot) -> bool:
    """True when redacting `spot` would take the letter, or might."""
    cell = letter.cell
    return (cell[0] < spot[2] + 0.01 and spot[0] - 0.01 < cell[2]
            and cell[1] < spot[3] + 0.01 and spot[1] - 0.01 < cell[3])


def _spots_for(going: list[_Letter], staying: list[_Letter]) -> list[tuple]:
    """Rectangles that touch the cell of every letter in `going`, and of none in
    `staying` where that can be done: redaction takes whole cells."""
    if not going:
        return []
    cells = [letter.cell for letter in going]
    box = _around(cells)
    staying = [letter for letter in staying if _touched(letter, box)]
    tries = [box]
    for axis in (0, 1):                            # a thin strip through a row of letters
        low, high = max(c[axis] for c in cells), min(c[axis + 2] for c in cells)
        if low < high:
            middle, strip = (low + high) / 2, list(box)
            half = min(_TINY, (high - low) / 4)
            strip[axis], strip[axis + 2] = middle - half, middle + half
            tries.append(tuple(strip))
    for spot in tries:
        if not any(_touched(letter, spot) for letter in staying):
            x0, y0, x1, y1 = spot
            return [(x0 - (x1 - x0 < _TINY) * _TINY, y0, x1 + (x1 - x0 < _TINY) * _TINY, y1)]
    if len(going) > 1:
        axis = 0 if box[2] - box[0] > box[3] - box[1] else 1
        going = sorted(going, key=lambda letter: letter.middle()[axis])
        half = len(going) // 2
        return _spots_for(going[:half], staying) + _spots_for(going[half:], staying)
    # One letter: its middle, or a spot just beside one of the cells to avoid.
    tries = []
    for axis in (0, 1):
        low, high = box[axis] + _TINY, box[axis + 2] - _TINY
        middle = (box[axis] + box[axis + 2]) / 2
        beside = [edge for letter in staying for edge in
                  (letter.cell[axis] - 2 * _TINY, letter.cell[axis + 2] + 2 * _TINY)]
        tries.append(sorted({middle, *(edge for edge in beside if low <= edge <= high)},
                            key=lambda value: abs(value - middle)))
    best = None
    for x in tries[0]:
        for y in tries[1]:
            spot = x - _TINY, y - _TINY, x + _TINY, y + _TINY
            others = sum(_touched(letter, spot) for letter in staying)
            if best is None or others < best[0]:
                best = others, spot
            if not others:
                return [spot]
    return [best[1]]


_CONTENT = re.compile(rb"""
    (?P<drawing> (?: [\d.+\-\s]* (?: re|rg|RG|cm|[mlcvyhSsfFBbnWwJjMiGgKk]\*? ) (?=[\s/\[(<%]|$) )+ )
  | (?P<space> [\s]+ | %[^\r\n]* )
  | (?P<name> /[^\s()<>\[\]{}/%]* )
  | (?P<string> \( [^()\\]* (?: \\. [^()\\]* )* \) )
  | (?P<open> \( )
  | (?P<hex> <[0-9A-Fa-f\s]*> )
  | (?P<mark> <<|>>|[\[\]{}] )
  | (?P<word> [^\s()<>\[\]{}/%]+ )
""", re.VERBOSE | re.DOTALL)
_ESCAPE = re.compile(rb"\\([0-7]{1,3}|\r\n|.)|\r\n?", re.DOTALL)
_ESCAPED = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f",
            b"\n": b"", b"\r": b"", b"\r\n": b""}


def _string_bytes(token: bytes) -> bytes:
    """The bytes a PDF string stands for."""
    if token[:1] == b"<":
        digits = b"".join(token[1:-1].split())
        return bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode("ascii"))

    def plain(match):
        code = match[1]
        if code is None:
            return b"\n"
        if code[:1].isdigit() and code[:1] < b"8":
            return bytes([int(code, 8) & 255])
        return _ESCAPED.get(code, code)
    return _ESCAPE.sub(plain, token[1:-1])


def _end_of_string(content: bytes, start: int) -> int:
    """Where the string that opens at `start` ends (brackets may be nested)."""
    depth, at = 0, start
    while at < len(content):
        sign = content[at]
        if sign == 0x5C:                           # a backslash: skip what it escapes
            at += 1
        elif sign == 0x28:
            depth += 1
        elif sign == 0x29:
            depth -= 1
            if not depth:
                return at + 1
        at += 1
    raise ValueError("a string without an end")


def _code_length(font) -> int:
    """How many bytes one letter of this font (a PDF object) takes in a string;
    0 when it varies or can't be told."""
    if mupdf.pdf_to_name(mupdf.pdf_dict_gets(font, "Subtype")) != "Type0":
        return 1
    coding = mupdf.pdf_dict_gets(font, "Encoding")
    if mupdf.pdf_is_name(coding):
        name = mupdf.pdf_to_name(coding)
        # (A UTF-16 sign of four bytes is cut wrong; _same_letters then says so.)
        return 2 if name.startswith("Identity") or "-UCS2-" in name or "-UTF16-" in name else 0
    if not mupdf.pdf_is_stream(coding):
        return 0
    table = mupdf.pdf_load_stream(coding).fz_buffer_extract()
    lengths = {len(first.split()[0]) for part in
               re.findall(rb"begincodespacerange(.*?)endcodespacerange", table, re.DOTALL)
               for first in [b"".join(part.split(b"<")[1].split(b">")[:1])]
               for first in [b"".join(first.split())] if first}
    return lengths.pop() // 2 if len(lengths) == 1 and b"usecmap" not in table else 0


class _Respeller:
    """Rewrites how a page's text is put down: one letter at a time.

    MuPDF's redaction loses its place in a line when it cuts letters out of the
    middle of a longer string: the rest of the line moves to the left, often
    under the black box. With every letter put down by itself it stays where it
    was. The page looks and reads the same. put_back undoes it all.
    """

    def __init__(self, page) -> None:
        self._doc, self._page = page.parent, page
        self._old = []             # (object number, its text, its data) of changed forms
        self._contents = None
        self._seen = set()

    def respell(self) -> None:
        page_object = pymupdf._as_pdf_page(self._page).obj()
        resources = mupdf.pdf_dict_gets(page_object, "Resources")
        if not resources.m_internal:
            resources = mupdf.pdf_dict_gets_inheritable(page_object, "Resources")
        content = self._page.read_contents()
        new = self._rewritten(content, resources, 0)
        if new != content:
            self._contents = self._doc.xref_get_key(self._page.xref, "Contents")
            number = self._doc.get_new_xref()
            self._doc.update_object(number, "<<>>")
            self._doc.update_stream(number, new)
            self._page.set_contents(number)

    def put_back(self) -> None:
        if self._contents is not None:
            self._doc.xref_set_key(self._page.xref, "Contents", self._contents[1])
        for number, text, data in self._old:
            self._doc.update_stream(number, data, compress=False)
            self._doc.update_object(number, text)

    def _form(self, resources, name: str, length: int) -> None:
        """Respell the form (a page inside the page) that is drawn by this name."""
        form = mupdf.pdf_dict_gets(mupdf.pdf_dict_gets(resources, "XObject"), name)
        number = mupdf.pdf_to_num(form)
        if (not number or number in self._seen or not mupdf.pdf_is_stream(form)
                or mupdf.pdf_to_name(mupdf.pdf_dict_gets(form, "Subtype")) != "Form"):
            return
        self._seen.add(number)
        own = mupdf.pdf_dict_gets(form, "Resources")
        content = self._doc.xref_stream(number)
        new = self._rewritten(content, own if own.m_internal else resources, length)
        if new != content:
            self._old.append((number, self._doc.xref_object(number, compressed=True),
                              self._doc.xref_stream_raw(number)))
            self._doc.update_stream(number, new)

    def _rewritten(self, content: bytes, resources, length: int) -> bytes:
        """The content with its text put down letter by letter. length: how
        many bytes one letter takes before a font is chosen."""
        fonts = mupdf.pdf_dict_gets(resources, "Font")
        out, copied, at, lengths, kept, waiting = [], 0, 0, {}, [], []
        # waiting: (start, kind, token) of what stands before the next operator
        while at < len(content):
            match = _CONTENT.match(content, at)
            if match is None:
                raise ValueError("unknown content")
            kind, start, at = match.lastgroup, at, match.end()
            if kind == "space":
                continue
            if kind == "drawing":
                waiting = []
                continue
            token = match.group()
            if kind == "open":
                at = _end_of_string(content, start)
                kind, token = "string", content[start:at]
            if kind != "word" or token[:1] in b"0123456789.+-":
                waiting.append((start, kind, token))
                continue
            if token == b"q":
                kept.append(length)
            elif token == b"Q":
                length = kept.pop() if kept else length
            elif token == b"Tf" and len(waiting) > 1:
                name = _plain_name(waiting[-2][2])
                if name not in lengths:
                    font = mupdf.pdf_dict_gets(fonts, name)
                    lengths[name] = _code_length(font) if font.m_internal else 0
                length = lengths[name]
            elif token == b"Do" and waiting:
                self._form(resources, _plain_name(waiting[-1][2]), length)
            elif token == b"ID":
                at = _end_of_picture(content, at)
            elif token in (b"Tj", b"TJ", b"'", b'"') and waiting and length:
                first = waiting[0][0]
                out.append(content[copied:first])
                out.append(_letter_by_letter(token, waiting, length))
                copied = at
            waiting = []
        return b"".join(out) + content[copied:] if out else content


def _plain_name(token: bytes) -> str:
    """The name a /Name token stands for."""
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda match: bytes([int(match[1], 16)]),
                  token[1:]).decode("utf-8", "replace")


def _end_of_picture(content: bytes, start: int) -> int:
    """Where a picture that is written into the content itself ends."""
    for end in re.finditer(rb"\sEI(?=\s|$)", content[start:]):
        after = content[start + end.end():start + end.end() + 12]
        if all(32 <= sign < 127 or sign in b"\t\r\n" for sign in after):
            return start + end.end()
    raise ValueError("a picture without an end")


def _letter_by_letter(operator: bytes, waiting: list, length: int) -> bytes:
    """One text-showing step (its tokens, then its operator) as one step for
    each letter."""
    steps = []
    if operator in (b"'", b'"'):
        numbers = [token for _, kind, token in waiting if kind == "word"]
        if operator == b'"' and len(numbers) == 2:
            steps += [numbers[0] + b" Tw", numbers[1] + b" Tc"]
        steps.append(b"T*")
    for _, kind, token in waiting:
        if kind in ("string", "hex"):
            codes = _string_bytes(token)
            steps += [b"<" + codes[k:k + length].hex().encode("ascii") + b">Tj"
                      for k in range(0, len(codes), length)]
        elif kind == "word" and operator == b"TJ":
            steps.append(b"[" + token + b"]TJ")
    return b"\n".join(steps) + b"\n"


def _same_letters(before: list[_Letter], after: list[_Letter]) -> bool:
    """True when both lists hold the same letters in the same places."""
    return len(before) == len(after) and all(map(_same_letter, before, after))


def _same_letter(one: _Letter, other: _Letter) -> bool:
    return (one.glyph == other.glyph and abs(one.at[0] - other.at[0]) < 0.2
            and abs(one.at[1] - other.at[1]) < 0.2)


def _gone(before: list[_Letter], after: list[_Letter], chosen: set) -> list[_Letter]:
    """The letters of `before` that are not in `after` (both as drawn).
    chosen: the ids of those that were to go."""
    gone, at = [], 0
    for letter in before:
        if at < len(after) and _same_letter(letter, after[at]):
            at += 1
        else:
            gone.append(letter)
    if at == len(after):
        return gone
    gone, at = [], 0                               # some have moved: go by their order
    for letter in before:
        if id(letter) not in chosen and at < len(after) and letter.glyph == after[at].glyph:
            at += 1
        else:
            gone.append(letter)
    return gone


def _redact(page, spots, images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE, text=pymupdf.PDF_REDACT_TEXT_NONE) -> None:
    """Let MuPDF cut what is under these rectangles; nothing is drawn."""
    for spot in spots:
        page.add_redact_annot(pymupdf.Rect(spot), fill=False, cross_out=False)
    page.apply_redactions(images=images, graphics=graphics, text=text)


def _cut_letters(page, places: list[_Place]) -> tuple[list[_Letter], list[_Letter]]:
    """Take the letters the black covers out of the page, and no others.

    MuPDF takes every letter whose cell a redaction touches, so the letters are
    taken with spots that touch no other cell. Returns the letters that are
    still there (under the black!) and the ones that went although they are
    not what a box is for.
    """
    boxes = [tuple(part) for place in places for part in place.parts]
    area = _grown(_around(boxes), 0.01)

    def under(letters):
        near = _Near((x.reach(), x) for x in letters if _meets(x.reach(), area))
        found = {id(x) for box in boxes for x in near.meeting(_grown(box, 0.01))
                 if _covered(x, box)}
        return [x for x in letters if id(x) in found]

    before = _read_letters(page)
    going = under(before)
    if not going:
        return [], []
    speller = _Respeller(page)
    try:
        speller.respell()
        same = _same_letters(before, _read_letters(page))
    except (ValueError, KeyError, IndexError, mupdf.FzErrorBase):
        same = False
    if not same:
        speller.put_back()
    chosen = set(map(id, going))
    _redact(page, _spots_for(going, [x for x in before if id(x) not in chosen]),
            text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    after = _read_letters(page)
    left = under(after)
    if left:                                       # then take whatever touches them
        _redact(page, [letter.whole for letter in left], text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        after = _read_letters(page)
        left = under(after)
    # What a box is for: the letters that were found or, for a box drawn by
    # hand, those it covers by half or more.
    found = {(round(x * 10) + i, round(y * 10) + j) for place in places
             for x, y in place.letters or () for i in (-1, 0, 1) for j in (-1, 0, 1)}
    drawn = [tuple(part) for place in places if place.letters is None for part in place.parts]
    lost = set(map(id, _gone(before, after, chosen)))
    return left, [x for x in before if (id(x) in chosen or id(x) in lost) and not x.blank
                  and tuple(round(value * 10) for value in x.middle()) not in found
                  and _share(x, drawn) < 0.5]


def _words_with(words: list[_Word], letters: list[_Letter]) -> list[str]:
    """The words these letters are part of, each once, in reading order."""
    found = set()
    for letter in letters:
        for word in words:
            if word.holds(letter.middle()):
                found.add(word)
                break
    return [word.text for word in sorted(found, key=lambda word: word.order)]


def _black_out(page, places: list[_Place], graphics) -> tuple[list[str], list[str]]:
    """Cut what is under the marked places out of the (unturned) page and draw
    the black. Returns the words still there and the neighbors that lost letters."""
    words = _read_words(page)
    for annot in list(page.annots(types=[pymupdf.PDF_ANNOT_REDACT])):
        page.delete_annot(annot)
    left, cut = _cut_letters(page, places)
    pixels = pymupdf.PDF_REDACT_IMAGE_PIXELS
    if all(len(place.parts) == 1 for place in places):
        _redact(page, places, images=pixels, graphics=graphics)
    else:
        _redact(page, [part for place in places for part in place.parts], images=pixels)
        _redact(page, places, graphics=graphics)
    shape = page.new_shape()
    for place in places:
        for part in place.parts:
            shape.draw_quad(part.quad)             # draw_rect ignores a page's own scale
        shape.finish(fill=BOX_FILL, color=None)
    shape.commit()
    return (_words_with(_read_words(page), left) if left else [],
            _words_with(words, cut) if cut else [])


def apply(doc, pnos: list[int] | None = None,
          remove_touching_drawings: bool = False) -> RedactReport:
    """Apply the marked boxes: cut what is under them out of the pages.

    pnos is the list of 0-based pages to do; None means every page that has
    a box. Call this inside History.change_pages(..., with_pictures=True).
    remove_touching_drawings=True also removes every drawing that touches a
    box (even a long line that only crosses it); use it when the report's
    drawn_left says lettering drawn as lines was left.
    """
    if pnos is None:
        pnos = [pno for pno in range(doc.page_count) if _boxes_on(doc[pno])]
    for pno in pnos:
        if not 0 <= pno < doc.page_count:
            raise ValueError(f"Page {pno + 1} doesn't exist; this PDF has "
                             f"{doc.page_count} page{'' if doc.page_count == 1 else 's'}.")
    graphics = (pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED if remove_touching_drawings
                else pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
    report = RedactReport(pages=0, boxes=0)
    for pno in sorted(set(pnos)):
        page = doc[pno]
        marks = _marked_places(page)
        if not marks:
            continue
        boxes = [pymupdf.Rect(place) for place in marks]
        report.markups_removed += _remove_markups_under(
            page, [part for place in marks for part in place.parts])
        with _unturned(page):
            left, cut = _black_out(page, marks, graphics)
        _drop_thumbnail(doc, page)
        report.pages += 1
        report.boxes += len(boxes)
        report.leftovers += [(pno, word) for word in left]
        report.neighbors_cut += [(pno, word) for word in cut]
        pieces = drawn_pieces_in(page, boxes)
        if pieces:
            report.drawn_left.append((pno, pieces))
    return report
