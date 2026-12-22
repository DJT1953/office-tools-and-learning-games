"""Sheet size and Crop edges: the paper a page is on.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

* put_on_sheet() puts a page on a sheet of another size, shrunk or enlarged
  to fit, and in the middle. What is drawn on the page isn't rewritten: two
  short drawings are put around it, "from here on everything is smaller and
  over there" and "that was it". What isn't drawn by the page itself has to
  be moved along: the markups, form boxes and links (also those a flattening
  keeps), the patterns, and the places bookmarks and links point at.
  The page remembers where on the sheet it lies: see paper().
* crop() only moves the edges in. What is trimmed off isn't shown or printed
  any more, but stays in the file; uncrop() brings it back. (Not when what is
  left was put on a sheet afterwards: that cuts it off for good.)

Edits remembers the text of every object before it is changed, so that an
undo step can put just those back.
"""
import math
import re
import sys

sys.dont_write_bytecode = True

import pymupdf
from pymupdf import mupdf

import pdf_editor_flat as flat

INCH = 72
SHEETS = (                                                    # words, width and height in inches, upright
    ("Letter", 8.5, 11), ("Legal", 8.5, 14), ("Tabloid (half-size plan sheet)", 11, 17),
    ("Full-size plan sheet, ANSI D", 22, 34), ("ARCH D", 24, 36), ("ARCH E", 36, 48), ("ANSI C", 17, 22),
    ("ARCH C", 18, 24), ("ANSI E", 34, 44), ("Half letter", 5.5, 8.5),
    ("A5", 5.83, 8.27), ("A4", 8.27, 11.69), ("A3", 11.69, 16.54), ("A1", 23.39, 33.11))
SMALLEST, LARGEST = 1, 200                                    # inches; no PDF page can be larger than 200
LEAST = 18                                                    # points that must be left of a trimmed page
SAME = 0.75                                                   # points: closer than this is the same size

_POINTS = ("Rect", "QuadPoints", "L", "Vertices", "CL", "InkList", "Path", "PDFEditorLetters")   # x, y, x, y...
_LENGTHS = ("RD", "Border", "LL", "LLE", "LLO", "CO", "PDFEditorSize")
_PAPER = "PDFEditorPaper"                                     # where on its sheet a page lies: x, y, x, y
_ICONS = ("Text", "FileAttachment", "Sound")                  # small pictures that keep their size
_FONT_SIZE = re.compile(r"(\d*\.?\d+)(\s+Tf\b)")
_POINT_SIZE = re.compile(r"(\d*\.?\d+)(pt\b)")


# ------------------------------------------------------------ words

def inches(points: float) -> str:
    return f"{points / INCH:.2f}".rstrip("0").rstrip(".")


def size_words(width: float, height: float) -> str:
    """"8.5 x 11 in (Letter)", for a page of so many points."""
    short, long = sorted((width, height))
    for name, wide, tall in SHEETS:
        if abs(short - wide * INCH) < 2 and abs(long - tall * INCH) < 2:
            return f"{inches(width)} x {inches(height)} in ({name.partition(' (')[0]})"
    return f"{inches(width)} x {inches(height)} in"


def nearest(width: float, height: float) -> int:
    """The place in SHEETS of the size that a page of so many points nearly is
    (within 6% both ways); the first one, Letter, if it is near none."""
    short, long = sorted((width, height))
    off = [max(abs(short / (wide * INCH) - 1), abs(long / (tall * INCH) - 1)) for _, wide, tall in SHEETS]
    return off.index(min(off)) if min(off) < 0.06 else 0


# ------------------------------------------------------------ remembering what was

class Edits:
    """The objects that are changed, as they were."""

    def __init__(self, doc) -> None:
        self.doc, self.pdf = doc, pymupdf._as_pdf_document(doc)
        self.before: dict[int, str] = {}

    def object(self, number: int):
        """An object that is about to be changed."""
        if number not in self.before:
            self.before[number] = self.doc.xref_object(number, compressed=True)
        return mupdf.pdf_load_object(self.pdf, number)

    def after(self) -> dict[int, str]:
        return {number: self.doc.xref_object(number, compressed=True) for number in self.before}


# ------------------------------------------------------------ small helpers

def _get(where, key: str):
    return mupdf.pdf_dict_gets(where, key)


def _numbers(pdf, values) -> "mupdf.PdfObj":
    made = mupdf.pdf_new_array(pdf, max(len(values), 1))
    for value in values:
        mupdf.pdf_array_push_real(made, round(value, 4))
    return made


def _shape(page) -> tuple:
    """(what turns the file's own numbers into the page as shown, the part of
    the page that shows, in the file's own numbers)."""
    to_shown = mupdf.FzMatrix()
    mupdf.pdf_page_transform(pymupdf._as_pdf_page(page), mupdf.FzRect(), to_shown)
    to_shown = pymupdf.Matrix(to_shown)
    return to_shown, (page.rect * ~to_shown).normalize()


def _box(pdf, page, key: str):
    """MediaBox or CropBox, the page's own or the one it inherits; None if there is none."""
    found = mupdf.pdf_dict_get_inheritable(page, mupdf.pdf_new_name(key))
    if not mupdf.pdf_is_array(found):
        return None
    box = pymupdf.Rect(mupdf.pdf_to_rect(found)).normalize()
    return None if box.is_empty else box


def _set_boxes(edits: Edits, page, media, crop) -> None:
    """New edges for a page. The marks for a print shop go: they were for the old ones."""
    for key, box in (("MediaBox", media), ("CropBox", crop)):
        mupdf.pdf_dict_puts(page, key, _numbers(edits.pdf, list(box)))
    for key in ("TrimBox", "BleedBox", "ArtBox", "Thumb"):
        mupdf.pdf_dict_dels(page, key)


# ------------------------------------------------------------ crop

def left_over(doc, pno: int, trims) -> pymupdf.Rect:
    """What shows of a page after so many points are trimmed off its left, top,
    right and bottom, as it is shown. ValueError when that is next to nothing."""
    page = doc[pno]
    left, top, right, bottom = trims
    kept = pymupdf.Rect(left, top, page.rect.width - right, page.rect.height - bottom)
    if min(trims) < 0 or kept.width < LEAST or kept.height < LEAST:
        raise ValueError(f"Page {pno + 1} is only {inches(page.rect.width)} x {inches(page.rect.height)} inches. "
                         "Trim less, or leave that page out.")
    return kept


def crop(edits: Edits, pno: int, trims) -> None:
    """Trim so many points off the left, top, right and bottom of a page, as it is shown."""
    page, kept = edits.doc[pno], left_over(edits.doc, pno, trims)
    to_shown, _ = _shape(page)
    obj = edits.object(page.xref)
    crop_box = (kept * ~to_shown).normalize()
    _set_boxes(edits, obj, _box(edits.pdf, obj, "MediaBox") or pymupdf.Rect(0, 0, 612, 792), crop_box)


def is_trimmed(doc, pno: int) -> bool:
    """Has the page edges that don't show? (Trimmed here or by another program.)"""
    pdf = pymupdf._as_pdf_document(doc)
    page = mupdf.pdf_lookup_page_obj(pdf, pno)
    media, crop_box = _box(pdf, page, "MediaBox"), _box(pdf, page, "CropBox")
    if media is None or crop_box is None:
        return False
    return any(abs(one - other) > SAME for one, other in zip(crop_box & media, media))


def uncrop(edits: Edits, pno: int) -> None:
    obj = edits.object(edits.doc.page_xref(pno))
    media = _box(edits.pdf, obj, "MediaBox")
    _set_boxes(edits, obj, media, media)


# ------------------------------------------------------------ sheet size

def paper(page) -> pymupdf.Rect:
    """The part of a page, as shown, that is the page it was before it was put on
    a sheet; the rest is margin. The whole page if that was never done."""
    kind, text = page.parent.xref_get_key(page.xref, _PAPER)
    if kind != "array":
        return page.rect
    to_shown, _ = _shape(page)
    lies = (pymupdf.Rect([float(one) for one in text.strip("[]").split()]) * to_shown).normalize() & page.rect
    return page.rect if lies.is_empty else lies


def sheet_for(page, wide: float, tall: float, way: str) -> tuple[float, float]:
    """The sheet as it will lie, in points. way: "upright", "sideways", or "page": as the page lies."""
    short, long = sorted((wide, tall))
    if way == "sideways" or (way == "page" and page.rect.width > page.rect.height):
        return long, short
    return short, long


def factor_for(page, wide: float, tall: float, enlarge: bool) -> float:
    """How much smaller (or larger) everything gets."""
    fit = min(wide / page.rect.width, tall / page.rect.height)
    if abs(fit - 1) < 0.001:
        return 1.0
    return fit if enlarge else min(fit, 1.0)


def is_same(page, wide: float, tall: float) -> bool:
    return abs(page.rect.width - wide) < SAME and abs(page.rect.height - tall) < SAME


def put_on_sheets(edits: Edits, sheets: dict[int, tuple[float, float]], enlarge: bool) -> dict[int, float]:
    """Put pages on sheets of so many points: {page number: (width, height)}, as
    they are shown. Returns how much larger each page object was made, by number."""
    factors, moves = {}, {}
    done: set[int] = set()                                    # markups that are moved already
    for pno, (wide, tall) in sheets.items():
        page = edits.doc[pno]
        by = factor_for(page, wide, tall, enlarge)
        factors[page.xref] = by
        moves[page.xref] = _put_on_sheet(edits, page, wide, tall, by, done)
    _move_aims(edits, moves)
    return factors


def _put_on_sheet(edits: Edits, page, wide: float, tall: float, by: float, done: set[int]) -> pymupdf.Matrix:
    doc, pdf = edits.doc, edits.pdf
    to_shown, shown = _shape(page)
    if abs(to_shown.a) < abs(to_shown.b):                     # the page lies on its side
        wide, tall = tall, wide
    by *= math.sqrt(abs(to_shown.a * to_shown.d - to_shown.b * to_shown.c))       # the page may have a unit of its own
    middle = (shown.tl + shown.br) / 2
    move = pymupdf.Matrix(by, 0, 0, by, wide / 2 - by * middle.x, tall / 2 - by * middle.y)
    push, pop = page._count_q_balance()
    lies = (paper(page) * ~to_shown).normalize() * move

    obj = edits.object(page.xref)
    drawings = flat._contents(obj)
    if drawings:
        # The edges cut off what was outside the page: there may be room for it now.
        first = (f"q\n{by:.6f} 0 0 {by:.6f} {move.e:.4f} {move.f:.4f} cm\n"
                 f"{shown.x0:.4f} {shown.y0:.4f} {shown.width:.4f} {shown.height:.4f} re W n\n" + "q\n" * push)
        flat._put(obj, "Contents", [_drawing(doc, pdf, first), *drawings,
                                    _drawing(doc, pdf, "\nQ" * (pop + 1) + "\n")], pdf)
        _move_patterns(edits, obj, move)
    sheet = pymupdf.Rect(0, 0, wide, tall)
    _set_boxes(edits, obj, sheet, sheet)
    mupdf.pdf_dict_puts(obj, _PAPER, _numbers(pdf, list(lies)))
    for key in ("UserUnit", "VP"):                            # VP: another program's measuring scale
        mupdf.pdf_dict_dels(obj, key)

    annots = flat._annots(obj)
    if any(not flat._number(one) for one in annots):          # written inside the page's list
        annots = [one if flat._number(one) else mupdf.pdf_add_object(pdf, one) for one in annots]
        flat._put(obj, "Annots", annots, pdf)
    for one in (*annots, *flat.kept_annots(obj)):
        number = flat._number(one)
        if number and number not in done:
            done.add(number)
            _move_annot(edits, edits.object(number), move, shown)
    return move


def _drawing(doc, pdf, text: str):
    number = doc.get_new_xref()
    doc.update_object(number, "<<>>")
    doc.update_stream(number, text.encode(), new=True)
    return mupdf.pdf_new_indirect(pdf, number, 0)


def _move_patterns(edits: Edits, page, move: pymupdf.Matrix) -> None:
    """Hatching and color runs are laid out from the corner of the page, whatever
    is drawn with them. The page gets copies of its own, moved along."""
    doc, pdf = edits.doc, edits.pdf
    resources = mupdf.pdf_dict_get_inheritable(page, mupdf.pdf_new_name("Resources"))
    patterns = _get(resources, "Pattern")
    if not mupdf.pdf_is_dict(patterns) or not mupdf.pdf_dict_len(patterns):
        return
    made = mupdf.pdf_new_dict(pdf, mupdf.pdf_dict_len(patterns))
    for name, one in flat._by_name(patterns).items():
        if flat._number(one):
            number = doc.get_new_xref()
            doc.update_object(number, "<<>>")
            doc.xref_copy(flat._number(one), number)
            one = mupdf.pdf_new_indirect(pdf, number, 0)
        elif mupdf.pdf_is_dict(one):
            one = mupdf.pdf_add_object(pdf, mupdf.pdf_copy_dict(one))
        else:
            continue
        old = _get(one, "Matrix")
        old = pymupdf.Matrix(mupdf.pdf_to_matrix(old)) if mupdf.pdf_is_array(old) else pymupdf.Matrix(1, 1)
        new = mupdf.pdf_new_array(pdf, 6)
        for value in old * move:
            mupdf.pdf_array_push_real(new, value)
        mupdf.pdf_dict_puts(one, "Matrix", new)
        mupdf.pdf_dict_puts(made, name, one)
    resources = mupdf.pdf_copy_dict(resources)
    mupdf.pdf_dict_puts(resources, "Pattern", made)
    mupdf.pdf_dict_puts(page, "Resources", resources)


# ------------------------------------------------------------ markups, form boxes, links

def _moved(pdf, array, move: pymupdf.Matrix):
    """x, y, x, y... moved along; lists in the list too."""
    made = mupdf.pdf_new_array(pdf, max(mupdf.pdf_array_len(array), 1))
    for index, one in enumerate(flat._items(array)):
        if mupdf.pdf_is_array(one):
            mupdf.pdf_array_push(made, _moved(pdf, one, move))
        else:
            value = mupdf.pdf_to_real(one)
            mupdf.pdf_array_push_real(made, round(value * move.a + (move.f if index % 2 else move.e), 4))
    return made


def _sized(pdf, one, by: float):
    """A length, or a list of them."""
    if not mupdf.pdf_is_array(one):
        return mupdf.pdf_new_real(round(mupdf.pdf_to_real(one) * by, 4))
    made = mupdf.pdf_new_array(pdf, max(mupdf.pdf_array_len(one), 1))
    for each in flat._items(one):
        mupdf.pdf_array_push(made, _sized(pdf, each, by))
    return made


def _move_annot(edits: Edits, annot, move: pymupdf.Matrix, shown: pymupdf.Rect) -> None:
    pdf, by, kind = edits.pdf, move.a, flat._kind(annot)
    place = pymupdf.Rect(mupdf.pdf_dict_get_rect(annot, mupdf.pdf_new_name("Rect"))).normalize()
    if kind not in ("Popup", "Link") and not _touch(place, shown):
        # It was past the edges and didn't show. There may be room for it now.
        flags = mupdf.pdf_to_int(_get(annot, "F")) | mupdf.PDF_ANNOT_IS_HIDDEN
        mupdf.pdf_dict_puts(annot, "F", mupdf.pdf_new_int(flags))
    if kind in _ICONS:
        corner = pymupdf.Point(place.x0, place.y1) * move     # top left, whatever its size
        mupdf.pdf_dict_puts(annot, "Rect", _numbers(pdf, (
            corner.x, corner.y - place.height, corner.x + place.width, corner.y)))
        return
    for key in _POINTS:
        if mupdf.pdf_is_array(found := _get(annot, key)):
            mupdf.pdf_dict_puts(annot, key, _moved(pdf, found, move))
    for key in _LENGTHS:
        found = _get(annot, key)
        if mupdf.pdf_is_array(found) or mupdf.pdf_is_number(found):
            mupdf.pdf_dict_puts(annot, key, _sized(pdf, found, by))
    for key, inside in (("BS", ("W", "D")), ("PDFEditorTyped", ("Size",))):
        if mupdf.pdf_is_dict(found := _get(annot, key)):
            found = mupdf.pdf_copy_dict(found)
            for one in inside:
                if not mupdf.pdf_is_null(value := _get(found, one)):
                    mupdf.pdf_dict_puts(found, one, _sized(pdf, value, by))
            mupdf.pdf_dict_puts(annot, key, found)
    for key, size in (("DA", _FONT_SIZE), ("DS", _POINT_SIZE), ("RC", _POINT_SIZE)):
        found = _get(annot, key)
        if key == "DA" and kind == "Widget" and mupdf.pdf_is_null(found):         # its field's, or the form's
            found = mupdf.pdf_dict_get_inheritable(annot, mupdf.pdf_new_name(key))
            if mupdf.pdf_is_null(found):
                found = _get(_get(flat._root(pdf), "AcroForm"), key)
        if mupdf.pdf_is_string(found):
            old = mupdf.pdf_to_text_string(found)
            new = size.sub(lambda part: f"{float(part[1]) * by:g}{part[2]}", old)
            if new != old:
                mupdf.pdf_dict_puts(annot, key, mupdf.pdf_new_text_string(new))


def _touch(one: pymupdf.Rect, other: pymupdf.Rect) -> bool:
    """Do two boxes have a spot in common? (A level line has a box without any height.)"""
    return one.x0 <= other.x1 and other.x0 <= one.x1 and one.y0 <= other.y1 and other.y0 <= one.y1


# ------------------------------------------------------------ where bookmarks and links point at

def _move_aims(edits: Edits, moves: dict[int, pymupdf.Matrix]) -> None:
    """Bookmarks and links can point at a spot of a page: move that along."""
    pdf, catalog = edits.pdf, edits.doc.pdf_catalog()
    root, seen = mupdf.pdf_load_object(pdf, catalog), set()

    def aim(owner: int, where, key, path: str = "") -> None:
        """where[key] is a spot [page /XYZ left top zoom], or has one as its /D.
        owner: the object it is written in; path: where in there. More than one
        bookmark may point at the same one, and it must move only once."""
        listed = isinstance(key, int)
        found = mupdf.pdf_array_get(where, key) if listed else _get(where, key)
        path += f"/{key}"
        if mupdf.pdf_is_dict(found):
            return aim(flat._number(found), found, "D") if flat._number(found) else aim(owner, found, "D", path)
        if not mupdf.pdf_is_array(found) or (owner, path) in seen:
            return
        seen.add((owner, path))
        move = moves.get(flat._number(mupdf.pdf_array_get(found, 0)))
        if move is None:
            return
        edits.object(owner)
        new = _moved_aim(pdf, found, move)
        if listed:
            mupdf.pdf_array_put(where, key, new)
        else:
            mupdf.pdf_dict_puts(where, key, new)

    def names(owner: int, node, depth: int = 0) -> None:
        owner = flat._number(node) or owner
        if depth > 50 or not mupdf.pdf_is_dict(node) or (owner, "names") in seen:
            return
        seen.add((owner, "names"))
        listed = _get(node, "Names")
        for index in range(1, mupdf.pdf_array_len(listed), 2):
            aim(flat._number(listed) or owner, listed, index)
        for kid in flat._items(_get(node, "Kids")):
            names(owner, kid, depth + 1)

    for number in edits.doc.get_outline_xrefs():
        row = mupdf.pdf_load_object(pdf, number)
        aim(number, row, "Dest")
        aim(number, row, "A")
    for pno in range(edits.doc.page_count):
        page = edits.doc.page_xref(pno)
        for index, one in enumerate(flat._annots(mupdf.pdf_load_object(pdf, page))):
            if flat._kind(one) in ("Link", "Widget"):
                owner, path = flat._number(one) or page, "" if flat._number(one) else f"/{index}"
                aim(owner, one, "Dest", path)
                aim(owner, one, "A", path)
    aim(catalog, root, "OpenAction")
    names(catalog, _get(_get(root, "Names"), "Dests"))
    old = _get(root, "Dests")
    if mupdf.pdf_is_dict(old):
        for key in flat._by_name(old):
            aim(flat._number(old) or catalog, old, key)


def _moved_aim(pdf, aim, move: pymupdf.Matrix):
    parts = flat._items(aim)
    name = mupdf.pdf_to_name(parts[1]) if len(parts) > 1 and mupdf.pdf_is_name(parts[1]) else ""
    ways = {"XYZ": "xy", "FitH": "y", "FitBH": "y", "FitV": "x", "FitBV": "x", "FitR": "xyxy"}.get(name, "")
    for index, way in enumerate(ways, start=2):
        if index < len(parts) and mupdf.pdf_is_number(parts[index]):
            value = mupdf.pdf_to_real(parts[index]) * move.a + (move.e if way == "x" else move.f)
            parts[index] = mupdf.pdf_new_real(round(value, 4))
    return flat._array(pdf, parts)
