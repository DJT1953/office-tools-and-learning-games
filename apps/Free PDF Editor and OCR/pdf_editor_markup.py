"""Markups and measuring for the PDF Editor.

This file draws text boxes, callouts, notes, highlights, lines, boxes, circles,
clouds, pen strokes, stamps, pictures and white-outs on a page, moves, resizes,
restyles and deletes them, and measures lengths and areas from a drawing scale.

PDF Editor is licensed AGPL-3.0 (the license of PyMuPDF, which it uses).

How it is used
--------------
The window calls these functions inside History.change_pages, so each call is
one undo step. The functions only take a page: they never touch the undo list
themselves, and they never renumber, copy or clean up PDF objects (undo names
objects by number).

Every "add" function returns the new markup's PDF object number (its xref).
move_annot, resize_annot, restyle and delete_annot find the markup by that
number.

Coordinates
-----------
All points and rectangles are in UNROTATED page space, the space PyMuPDF uses
for annotations. Road plan sheets are often stored turned (/Rotate 90) with an
offset CropBox, so what the user sees is not that space. The window converts a
point the user picked with page.derotation_matrix before calling in here.
Words, stamps and labels are made to read upright in the SHOWN view, whatever
the page's rotation is.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from datetime import date

import pymupdf

import pdf_editor_fonts as fonts
from pdf_editor_fonts import Lettering

# Name of the extra key that ties a measurement's label to its shape, so the
# two move and delete together.
_LABEL_KEY = "PDFEditorLabel"
_SIZE_KEY = "PDFEditorSize"     # the text size a dimension line was made for: its arrowheads go by it
_MEASURE_KEY = "PDFEditorMeasure"       # on the line or shape of every measurement, with or without a label
_TYPED_KEY = "PDFEditorTyped"           # on words typed on the page: their font, size, width and direction
_COVER_KEY = "PDFEditorCover"           # on words typed over others: the patch that hides those

_FONT = "helv"                    # built into every PDF viewer, so no file is needed
_LINE_HEIGHT = 1.2                # lines of text are this many times the font size apart
_GREEN = (0, 0.5, 0)              # APPROVED, REVIEWED and CHECK
_WHITE = (1, 1, 1)
_HIGHLIGHT_COLOR = (1, 1, 0)

STAMP_KINDS = ("APPROVED", "DRAFT", "REVIEWED", "CHECK", "X", "DATE")

_MONTHS = ("Jan.", "Feb.", "Mar.", "Apr.", "May", "June",
           "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec.")


@dataclass
class Style:
    """How a markup looks. Colors are (red, green, blue) from 0 to 1."""
    color: tuple = (0.85, 0, 0)
    width: float = 1.5
    font_size: float = 11
    fill: tuple | None = None
    opacity: float = 1.0
    font: str = ""                # only words typed on the page have one, see add_typed


# ------------------------------------------------------------------ helpers

def _rect(value) -> pymupdf.Rect:
    """A normal-form rectangle that has some size, or a plain-words error."""
    rect = pymupdf.Rect(value)
    rect.normalize()
    if rect.is_empty or rect.is_infinite:
        raise ValueError("Draw it a little bigger: that box has no size.")
    return rect


def _find(page, xref: int):
    """The markup with this number on this page."""
    for annot in page.annots():
        if annot.xref == xref:
            return annot
    raise ValueError("That markup is no longer on this page.")


def _is_callout(annot) -> bool:
    """True for a FreeText markup that has an arrow line (PyMuPDF's annot.type
    leaves out the callout kind, so the file's own /IT entry is read)."""
    if annot.type[1] != "FreeText":
        return False
    return annot.parent.parent.xref_get_key(annot.xref, "IT")[1] == "/FreeTextCallout"


def _shown_size(page, rect) -> tuple[float, float]:
    """Width and height of an unrotated rectangle as the user sees it."""
    if page.rotation in (90, 270):
        return rect.height, rect.width
    return rect.width, rect.height


def _shown_rect(page, rect) -> pymupdf.Rect:
    """An unrotated rectangle in the shown (rotated) view."""
    shown = pymupdf.Rect(rect) * page.rotation_matrix
    shown.normalize()
    return shown


def _unrotated_rect(page, shown) -> pymupdf.Rect:
    """A rectangle in the shown view, in unrotated page space."""
    rect = pymupdf.Rect(shown) * page.derotation_matrix
    rect.normalize()
    return rect


def _text_fits(text: str, font_size: float, width: float, height: float) -> bool:
    """True if `text` wraps to fit a box. A close guess at how PDF viewers wrap."""
    usable = max(width - 4, 1)
    lines = 0
    for paragraph in text.split("\n"):
        line = ""
        count = 1
        for word in paragraph.split(" "):
            trial = f"{line} {word}" if line else word
            if pymupdf.get_text_length(trial, _FONT, font_size) <= usable:
                line = trial
                continue
            if line:
                count += 1
            line = word
            # A word wider than the box takes extra lines.
            too_wide = pymupdf.get_text_length(word, _FONT, font_size) / usable
            count += max(0, math.ceil(too_wide) - 1)
        lines += count
    return lines * font_size * _LINE_HEIGHT <= height + 0.5


def _finish_shape(annot, style: Style, *, fill: bool = True, border: bool = True) -> None:
    """Apply a Style to a drawn shape and build its picture."""
    annot.set_colors(stroke=style.color,
                     fill=(style.fill if style.fill else None) if fill else None)
    if border:
        annot.set_border(width=style.width)
    annot.set_opacity(style.opacity)
    annot.update()


def _add_free_text(page, rect, text: str, style: Style, *, border: float, fill=None,
                   font_size: float | None = None, color=None, callout=None,
                   align: int = 0):
    """FreeText annotation that reads upright whatever the page rotation is."""
    return page.add_freetext_annot(
        rect, text,
        fontsize=font_size if font_size is not None else style.font_size,
        fontname=_FONT,
        text_color=color if color is not None else style.color,
        fill_color=fill,
        border_width=border,
        callout=callout,
        line_end=pymupdf.PDF_ANNOT_LE_OPEN_ARROW,
        opacity=style.opacity,
        align=align,
        rotate=page.rotation,
    )


# ------------------------------------------------------------------ text

def add_text_box(page, rect, text: str, style: Style) -> int:
    """A box of words. The border is the style's width in the style's color."""
    rect = _rect(rect)
    width, height = _shown_size(page, rect)
    if not _text_fits(text, style.font_size, width, height):
        raise ValueError("The words don't fit in that box. Draw the box bigger "
                         "or use a smaller text size.")
    annot = _add_free_text(page, rect, text, style, border=style.width, fill=style.fill)
    return annot.xref


def add_callout(page, rect, text: str, tip, style: Style) -> int:
    """A text box with an arrow line to `tip` (the spot being pointed at)."""
    rect = _rect(rect)
    tip = pymupdf.Point(tip)
    width, height = _shown_size(page, rect)
    if not _text_fits(text, style.font_size, width, height):
        raise ValueError("The words don't fit in that box. Draw the box bigger "
                         "or use a smaller text size.")
    if rect.contains(tip):
        raise ValueError("Point the arrow at a spot outside the text box.")
    # The line leaves the box at the spot on its edge that is closest to the tip.
    knee = pymupdf.Point(min(max(tip.x, rect.x0), rect.x1), min(max(tip.y, rect.y0), rect.y1))
    annot = _add_free_text(page, rect, text, style, border=style.width, fill=style.fill,
                           callout=(tip, knee))
    # PyMuPDF puts the arrow line in the wrong place on a page with an offset
    # CropBox, so the line is written again here, in the file's own numbers.
    doc = page.parent
    doc.xref_set_key(annot.xref, "CL", _array_text(_raw_numbers(page, [tip, knee])))
    doc.xref_set_key(annot.xref, "RD", "null")
    _write_rect(page, annot.xref, rect)
    _find(page, annot.xref).update()           # works out the room for the arrow again
    return annot.xref


def add_note(page, point, text: str) -> int:
    """A small sticky-note icon holding `text`."""
    annot = page.add_text_annot(pymupdf.Point(point), text, icon="Note")
    return annot.xref


def add_highlight(page, rects) -> int:
    """A yellow highlight over one or more rectangles (one marker, many lines)."""
    boxes = [_rect(r) for r in rects]
    if not boxes:
        raise ValueError("Pick something to highlight first.")
    # Each marker is a quad whose corners run in the order the user sees them
    # (top left, top right, bottom left, bottom right), so it stays a flat band
    # on a turned page.
    quads = []
    for box in boxes:
        shown = _shown_rect(page, box)
        corners = [pymupdf.Point(x, y) * page.derotation_matrix
                   for x, y in (shown.tl, shown.tr, shown.bl, shown.br)]
        quads.append(pymupdf.Quad(*corners))
    annot = page.add_highlight_annot(quads=quads)
    annot.set_colors(stroke=_HIGHLIGHT_COLOR)
    annot.update()
    return annot.xref


# ------------------------------------------------------------------ shapes

def add_line(page, a, b, style: Style, arrow: bool = False) -> int:
    """A straight line from `a` to `b`, with an arrow head at `b` if asked."""
    a, b = pymupdf.Point(a), pymupdf.Point(b)
    if a == b:
        raise ValueError("A line needs two different points.")
    annot = page.add_line_annot(a, b)
    annot.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE,
                        pymupdf.PDF_ANNOT_LE_OPEN_ARROW if arrow else pymupdf.PDF_ANNOT_LE_NONE)
    _finish_shape(annot, style)
    return annot.xref


def add_box(page, rect, style: Style) -> int:
    annot = page.add_rect_annot(_rect(rect))
    _finish_shape(annot, style)
    return annot.xref


def add_circle(page, rect, style: Style) -> int:
    """A circle or ellipse that fits inside `rect`."""
    annot = page.add_circle_annot(_rect(rect))
    _finish_shape(annot, style)
    return annot.xref


def add_cloud(page, points, style: Style) -> int:
    """A revision cloud (scalloped outline) through the points, 3 or more."""
    points = [pymupdf.Point(p) for p in points]
    if len(points) < 3:
        raise ValueError("A cloud needs at least 3 corner points.")
    annot = page.add_polygon_annot(points)
    annot.set_border(width=style.width, clouds=2)
    _finish_shape(annot, style)
    return annot.xref


def add_pen(page, strokes, style: Style) -> int:
    """Freehand pen strokes: a list of strokes, each a list of points."""
    strokes = [[tuple(pymupdf.Point(p)) for p in stroke] for stroke in strokes]
    strokes = [stroke for stroke in strokes if len(stroke) >= 2]
    if not strokes:
        raise ValueError("Draw a line with the pen first.")
    annot = page.add_ink_annot(strokes)
    _finish_shape(annot, style, fill=False)
    return annot.xref


def add_whiteout(page, rect, color: tuple = _WHITE) -> int:
    """A white box with no border, to hide what is under it until flattened.
    rect: or the four corners of a slanting one. color: for paper that isn't white."""
    annot = page.add_polygon_annot(rect) if isinstance(rect, list) else page.add_rect_annot(_rect(rect))
    annot.set_colors(stroke=color, fill=color)
    annot.set_border(width=0)
    annot.update()
    return annot.xref


# ------------------------------------------------------------------ words typed on the page

def add_typed(page, start, words: str, look: Lettering, way=None, cover=None, paper: tuple = _WHITE) -> int:
    """Words with no box round them, in any font. `start` is where the first
    letter stands on its line, `way` the direction the line runs in (level as
    the page is seen, if not given). Words typed over others bring a patch: it
    hides `cover` (see add_whiteout) in the color `paper`, and is deleted with them."""
    if not words.strip():
        raise ValueError("Type some words first.")
    patch = add_whiteout(page, cover, paper) if cover is not None else 0
    way = level_way(page) if way is None else pymupdf.Point(way)
    annot = page.add_freetext_annot(pymupdf.Rect(0, 0, 100, 100), words, fontsize=look.size, fontname=_FONT,
                                    text_color=look.color, border_width=0)
    if patch:
        page.parent.xref_set_key(annot.xref, _COVER_KEY, f"{patch} 0 R")
    _draw_typed(page, annot.xref, pymupdf.Point(start), words, look, way)
    return annot.xref


def level_way(page) -> pymupdf.Point:
    """The direction in which lines run that are level as the page is seen."""
    turned = page.derotation_matrix
    return pymupdf.Point(round(turned.a), round(turned.b))


def upright_angle(page, way) -> int:
    """The rotation of the page at which lines that run in this direction are level."""
    def level(angle: int) -> float:
        return way.x * math.cos(math.radians(angle)) - way.y * math.sin(math.radians(angle))

    best = max((0, 90, 180, 270), key=level)
    return best if level(best) > level(page.rotation) + 0.1 else page.rotation


def _draw_typed(page, xref: int, start, words: str, look: Lettering, way) -> None:
    """Write the words (again). The PDF keeps a drawing of them with the font in
    it, so every program shows them alike."""
    doc = page.parent
    wide, tall, line = fonts.size_of(words, look)
    middle = (start + way * (wide / 2 - 1) + pymupdf.Point(-way.y, way.x) * (tall / 2 - line))
    cos, sin = way.x, -way.y                                   # the file counts upward
    _write_rect(page, xref, _box_round(middle, abs(cos) * wide + abs(sin) * tall, abs(sin) * wide + abs(cos) * tall))
    color = " ".join(f"{part:.4g}" for part in look.color)
    doc.xref_set_key(xref, "DA", pymupdf.get_pdf_str(f"{color} rg /Helv {look.size:g} Tf"))
    doc.xref_set_key(xref, "Contents", pymupdf.get_pdf_str(words))
    doc.xref_set_key(xref, _TYPED_KEY, f"<</Font{pymupdf.get_pdf_str(look.font)}/Size {look.size:g}/Wide {look.wide:.4f}"
                                       f"/Way[{way.x:.6f} {way.y:.6f}]>>")
    drawing = int(doc.xref_get_key(xref, "AP/N")[1].split()[0])
    with fonts.drawing_of(words, look) as made:
        sheet = made[0]
        doc.update_object(drawing, f"<</Type/XObject/Subtype/Form/BBox[0 0 {wide / look.wide:.4f} {tall:.4f}]/Matrix"
                          + _array_text([cos * look.wide, sin * look.wide, -sin, cos, 0, 0]) + ">>")
        doc.update_stream(drawing, sheet.read_contents())
        # The fonts come along with the list of what the sheet uses.
        here, there = (pymupdf.mupdf.pdf_document_from_fz_document(one) for one in (doc, made))
        uses = pymupdf.mupdf.pdf_dict_get(pymupdf.mupdf.pdf_load_object(there, sheet.xref), pymupdf.PDF_NAME("Resources"))
        pymupdf.mupdf.pdf_dict_put(pymupdf.mupdf.pdf_load_object(here, drawing), pymupdf.PDF_NAME("Resources"),
                                   pymupdf.mupdf.pdf_graft_object(here, uses))


def typed_look(page, xref: int) -> Lettering | None:
    """How words typed on the page are printed; None for any other markup."""
    doc = page.parent
    if doc.xref_get_key(xref, _TYPED_KEY)[0] != "dict":
        return None
    font, size, wide = (doc.xref_get_key(xref, f"{_TYPED_KEY}/{key}")[1] for key in ("Font", "Size", "Wide"))
    color = re.search(r"([\d.]+) ([\d.]+) ([\d.]+) rg", doc.xref_get_key(xref, "DA")[1])
    return Lettering(font, float(size), tuple(float(n) for n in color.groups()) if color else (0, 0, 0), float(wide))


def typed_line(page, xref: int) -> tuple[pymupdf.Point, pymupdf.Point]:
    """(where the first letter of typed words stands, the direction of their line)."""
    way = pymupdf.Point(*(float(n) for n in page.parent.xref_get_key(xref, _TYPED_KEY + "/Way")[1].strip("[]").split()))
    wide, tall, line = fonts.size_of(words_of(page, xref), typed_look(page, xref))
    box = pymupdf.Rect(_find(page, xref).rect)
    return (box.tl + box.br) / 2 - way * (wide / 2 - 1) - pymupdf.Point(-way.y, way.x) * (tall / 2 - line), way


def paper_under(page, xref: int) -> tuple:
    """The color of the patch under typed words; white when they have none."""
    patch = _cover_of(page, xref)
    return tuple(patch.colors.get("fill") or _WHITE) if patch is not None else _WHITE


def _cover_of(page, xref: int):
    """The patch under words that were typed over others, or None."""
    return _tied(page, xref, _COVER_KEY)


# ------------------------------------------------------------------ stamps

def _date_words(day: date) -> str:
    """American style: Dec. 9, 2026."""
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"


def add_stamp(page, rect, kind: str, today: date | None = None) -> int:
    """A stamp: APPROVED, DRAFT, REVIEWED, DATE (words in a bordered box) or
    CHECK, X (drawn as ink). `today` is only used by DATE (default: today)."""
    if kind not in STAMP_KINDS:
        raise ValueError("Pick a stamp: " + ", ".join(STAMP_KINDS) + ".")
    rect = _rect(rect)
    if kind in ("CHECK", "X"):
        return _add_ink_stamp(page, rect, kind)

    words = _date_words(today or date.today()) if kind == "DATE" else kind
    color = {"APPROVED": _GREEN, "REVIEWED": _GREEN, "DRAFT": Style().color,
             "DATE": (0, 0, 0.6)}[kind]
    border = max(1.0, min(_shown_size(page, rect)) * 0.06)
    size = _stamp_size(page, rect, words)
    if size < 4:
        raise ValueError("That stamp box is too small for the words. Draw it bigger.")
    annot = _add_free_text(page, rect, words, Style(), border=border, font_size=size,
                           color=color, align=1)
    return annot.xref


def _stamp_size(page, rect, words: str) -> float:
    """The text size that fills a stamp of this size."""
    width, height = _shown_size(page, rect)
    return min(height * 0.55, (width - 8) / pymupdf.get_text_length(words, _FONT, 1))


def _add_ink_stamp(page, rect: pymupdf.Rect, kind: str) -> int:
    """A check mark or an X, drawn in the SHOWN view so it stands upright."""
    shown = _shown_rect(page, rect)
    w, h = shown.width, shown.height

    def at(fx: float, fy: float) -> tuple:
        point = pymupdf.Point(shown.x0 + fx * w, shown.y0 + fy * h) * page.derotation_matrix
        return (point.x, point.y)

    if kind == "CHECK":
        strokes = [[at(0.12, 0.55), at(0.38, 0.88), at(0.88, 0.12)]]
        color = _GREEN
    else:
        strokes = [[at(0.15, 0.15), at(0.85, 0.85)], [at(0.85, 0.15), at(0.15, 0.85)]]
        color = Style().color
    annot = page.add_ink_annot(strokes)
    annot.set_colors(stroke=color)
    annot.set_border(width=max(2.0, min(w, h) * 0.12))
    annot.update()
    return annot.xref


def _turned_picture(image_bytes: bytes, width: int, height: int, page_turn: int) -> bytes:
    """The picture turned the opposite way to the page, so it looks upright
    when the page is shown turned. Transparent areas stay transparent."""
    sideways = page_turn in (90, 270)
    out_w, out_h = (height, width) if sideways else (width, height)
    scratch = pymupdf.open()
    try:
        sheet = scratch.new_page(width=out_w, height=out_h)
        sheet.insert_image(sheet.rect, stream=image_bytes, rotate=page_turn)
        return sheet.get_pixmap(alpha=True).tobytes("png")
    finally:
        scratch.close()


def add_picture(page, rect, image_bytes: bytes) -> int:
    """A picture (PNG, JPEG ...) as a Stamp markup, so it can still be moved.

    The picture keeps its own shape and is centered inside `rect`.
    """
    rect = _rect(rect)
    try:
        pix = pymupdf.Pixmap(image_bytes)
    except Exception as error:
        raise ValueError("That is not a picture the editor can read. "
                         "Use a PNG or JPEG picture.") from error
    if pix.width <= 0 or pix.height <= 0:
        raise ValueError("That picture is empty. Use a PNG or JPEG picture.")
    shown = _shown_rect(page, rect)
    scale = min(shown.width / pix.width, shown.height / pix.height)
    w, h = pix.width * scale, pix.height * scale
    x = shown.x0 + (shown.width - w) / 2
    y = shown.y0 + (shown.height - h) / 2
    fitted = pymupdf.Rect(x, y, x + w, y + h)
    if page.rotation:
        image_bytes = _turned_picture(image_bytes, pix.width, pix.height, page.rotation)
    annot = page.add_stamp_annot(_unrotated_rect(page, fitted), stamp=image_bytes)
    return annot.xref


# ------------------------------------------------------------------ move, resize, restyle, delete

_POINT_KEYS = {"Line": "L", "Polygon": "Vertices", "PolyLine": "Vertices",
               "Highlight": "QuadPoints"}


def _to_file(page) -> pymupdf.Matrix:
    """Unrotated page space -> the numbers the PDF file itself stores.

    (PyMuPDF's page.transformation_matrix is not right for a turned page, so
    this is built from the page's CropBox and MediaBox.)
    """
    box, media = page.cropbox, page.mediabox
    return pymupdf.Matrix(1, 0, 0, -1, box.x0, media.y1 - box.y0)


def _raw_numbers(page, points) -> list[float]:
    """Unrotated page points as the flat list of numbers the PDF file stores."""
    to_file = _to_file(page)
    numbers = []
    for point in points:
        raw = pymupdf.Point(point) * to_file
        numbers += [raw.x, raw.y]
    return numbers


def _array_text(numbers) -> str:
    return "[" + " ".join(f"{n:.4f}".rstrip("0").rstrip(".") for n in numbers) + "]"


def _write_rect(page, xref: int, rect) -> None:
    """Store the markup's outline (unrotated space) the way the file keeps it."""
    raw = pymupdf.Rect(rect) * _to_file(page)
    raw.normalize()
    page.parent.xref_set_key(xref, "Rect", _array_text([raw.x0, raw.y0, raw.x1, raw.y1]))


def _write_points(page, annot, mapped) -> bool:
    """Store the markup's own corner points after `mapped` moved each one.

    Returns True when the markup has such points (line, polygon, pen stroke,
    highlight, callout arrow).
    """
    doc = page.parent
    xref = annot.xref
    name = annot.type[1]
    if name == "Ink":
        strokes = [[mapped(p) for p in stroke] for stroke in annot.vertices]
        text = "[" + "".join(_array_text(_raw_numbers(page, s)) for s in strokes) + "]"
        doc.xref_set_key(xref, "InkList", text)
    elif name in _POINT_KEYS:
        points = [mapped(p) for p in annot.vertices]
        doc.xref_set_key(xref, _POINT_KEYS[name], _array_text(_raw_numbers(page, points)))
    elif _is_callout(annot):
        points = [mapped(p) for p in annot.vertices]
        doc.xref_set_key(xref, "CL", _array_text(_raw_numbers(page, points)))
    else:
        return False
    return True


def _callout_box(page, annot) -> pymupdf.Rect:
    """The text box of a callout (its outline minus the room the arrow takes)."""
    kind, inset = page.parent.xref_get_key(annot.xref, "RD")
    if kind != "array":
        return pymupdf.Rect(annot.rect)
    left, bottom, right, top = (float(n) for n in inset.strip("[]").split())
    outline = pymupdf.Rect(annot.rect)
    # The numbers are measured in the file's own up-is-positive space.
    return pymupdf.Rect(outline.x0 + left, outline.y0 + top, outline.x1 - right,
                        outline.y1 - bottom)


def move_annot(page, xref: int, dx: float, dy: float) -> None:
    """Slide a markup by (dx, dy) in unrotated page space. A measurement's
    label goes with it.

    The markup's drawing is not rebuilt, only carried: its outline and its
    own points all shift by the same amount.
    """
    for target in (_find(page, xref), _label_of(page, xref)):
        if target is None:
            continue
        outline = pymupdf.Rect(target.rect)
        _write_points(page, target, lambda p: pymupdf.Point(p[0] + dx, p[1] + dy))
        wanted = outline + (dx, dy, dx, dy)
        _write_rect(page, target.xref, wanted)
        if target.type[1] == "Text":         # on a turned page its icon is shown beside its outline
            _write_rect(page, target.xref, wanted + (wanted - _find(page, target.xref).rect))


def move_end(page, xref: int, end: int, point) -> None:
    """Put one end of a line (0 or 1) somewhere else. A measurement keeps its length."""
    annot = _find(page, xref)
    if _is_measurement(page, xref) or _label_of(page, xref) is not None:
        raise ValueError("A measurement can't be stretched. Delete it and measure again.")
    ends = list(annot.vertices)
    ends[end] = point
    page.parent.xref_set_key(xref, _POINT_KEYS["Line"], _array_text(_raw_numbers(page, ends)))
    _find(page, xref).update()


def _points_of(annot) -> list:
    """Every corner point of a markup, in one flat list."""
    points = annot.vertices
    if annot.type[1] == "Ink":
        points = [p for stroke in points for p in stroke]
    return points


def _span(low: float, high: float, new_low: float, new_high: float):
    """Map [low, high] onto [new_low, new_high]. A flat span lands in the middle."""
    if high - low < 1e-6:
        middle = (new_low + new_high) / 2
        return lambda value: middle
    scale = (new_high - new_low) / (high - low)
    return lambda value: new_low + (value - low) * scale


def resize_annot(page, xref: int, rect) -> None:
    """Stretch a markup to fill `rect`: what is drawn reaches its edges. For a
    callout the whole thing (text box and arrow) fits in it. A stamp's words
    grow with it; a text box stays big enough for its words."""
    new = _rect(rect)
    annot = _find(page, xref)
    if _is_measurement_part(page, xref):
        raise ValueError("A measurement can't be stretched. Delete it and measure again.")
    name = annot.type[1]
    old = pymupdf.Rect(annot.rect)
    if old.width <= 0 or old.height <= 0:
        raise ValueError("That markup is too thin to resize.")

    if name == "Text":                       # a note icon keeps its size
        _write_rect(page, xref, pymupdf.Rect(new.x0, new.y0, new.x0 + old.width,
                                             new.y0 + old.height))
    elif name == "Stamp":                    # its picture stretches to fit
        _write_rect(page, xref, new)
    elif _is_callout(annot):
        along_x = _span(old.x0, old.x1, new.x0, new.x1)
        along_y = _span(old.y0, old.y1, new.y0, new.y1)
        mapped = lambda p: pymupdf.Point(along_x(p[0]), along_y(p[1]))
        box = _callout_box(page, annot)
        corner1, corner2 = mapped(box.tl), mapped(box.br)
        _write_points(page, annot, mapped)
        page.parent.xref_set_key(xref, "RD", "null")
        _write_rect(page, xref, pymupdf.Rect(corner1, corner2))
        _find(page, xref).update()           # the room for the arrow is worked out again
    elif name == "FreeText":
        centered = page.parent.xref_get_key(xref, "Q")[1] == "1"      # a stamp with words
        look, words = style_of(page, xref), words_of(page, xref)
        annot.set_rect(new)
        if centered and words.strip():
            _find(page, xref).update(text_color=look.color, opacity=look.opacity,
                                     fontsize=max(_stamp_size(page, new, words), 4))
        else:
            _find(page, xref).update()
        _make_room(page, xref)
    else:
        # The drawing reaches past its own points or box (thick lines, arrowheads,
        # the bumps of a cloud): see by how much, and aim again.
        goal = new
        for _ in range(3):
            _stretch(page, xref, goal)
            got = _find(page, xref).rect
            if max(abs(miss) for miss in new - got) < 0.3:
                break
            goal = goal + (new - got)
            middle = (goal.tl + goal.br) / 2
            goal = pymupdf.Rect(min(goal.x0, middle.x - 0.5), min(goal.y0, middle.y - 0.5),
                                max(goal.x1, middle.x + 0.5), max(goal.y1, middle.y + 0.5))


def _stretch(page, xref: int, rect) -> None:
    """Make the markup's own points, or its box, fill `rect`."""
    annot = _find(page, xref)
    if annot.type[1] in ("Ink", *_POINT_KEYS):
        points = _points_of(annot)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        along_x = _span(min(xs), max(xs), rect.x0, rect.x1)
        along_y = _span(min(ys), max(ys), rect.y0, rect.y1)
        _write_points(page, annot, lambda p: pymupdf.Point(along_x(p[0]), along_y(p[1])))
    else:
        annot.set_rect(rect)
    _find(page, xref).update()


def _make_room(page, xref: int) -> None:
    """Make a text box big enough for its words: wider for a long word, longer
    downward for more lines (as the page is seen)."""
    text, size = words_of(page, xref), style_of(page, xref).font_size
    shown = _shown_rect(page, box_of(page, xref))
    longest = max((pymupdf.get_text_length(word, _FONT, size) for word in text.split()), default=0)
    wide = max(shown.width, longest + 8)
    tall = height_for(text, size, wide, shown.height)
    if wide > shown.width or tall > shown.height:
        page.parent.xref_set_key(xref, "RD", "null")
        _write_rect(page, xref, _unrotated_rect(page, shown + (0, 0, wide - shown.width, tall - shown.height)))
        _find(page, xref).update()


def _label_of(page, xref: int):
    """The label that goes with a measurement, or None."""
    return _tied(page, xref, _LABEL_KEY)


def _tied(page, xref: int, key: str):
    """The markup that goes with another one, or None."""
    kind, value = page.parent.xref_get_key(xref, key)
    if kind != "xref":
        return None
    try:
        return _find(page, int(value.split()[0]))
    except ValueError:
        return None


def _is_measurement(page, xref: int) -> bool:
    return page.parent.xref_get_key(xref, _MEASURE_KEY)[1] == "true"


def _is_measurement_part(page, xref: int) -> bool:
    """True for a measurement's shape or its label."""
    if _is_measurement(page, xref):
        return True
    for other in page.annots():
        label = _label_of(page, other.xref)
        if label is not None and xref in (other.xref, label.xref):
            return True
    return False


def special_parts(page) -> dict[int, str]:
    """The markups on this page that aren't like the others: number -> "shape" or
    "label" of a measurement, "typed" for words typed on the page, "cover" for
    the patch under such words."""
    parts = {}
    for annot in page.annots():
        label = _label_of(page, annot.xref)
        if label is not None:
            parts[label.xref] = "label"
        if label is not None or _is_measurement(page, annot.xref):
            parts[annot.xref] = "shape"
        if typed_look(page, annot.xref) is not None:
            parts[annot.xref] = "typed"
            patch = _cover_of(page, annot.xref)
            if patch is not None:
                parts[patch.xref] = "cover"
    return parts


def _restyle_label(page, label, style: Style, line=None) -> None:
    """New look for a measurement's label; the box is re-sized around its middle.
    line: the dimension line the label runs along, and stays clear of."""
    width, height = _label_size(label.info["content"], style)
    middle = pymupdf.Rect(label.rect)
    middle = pymupdf.Point((middle.x0 + middle.x1) / 2, (middle.y0 + middle.y1) / 2)
    if line is not None:
        old = Style(width=style_of(page, line.xref).width, font_size=style_of(page, label.xref).font_size)
        middle += _label_spot(page, *line.vertices, style) - _label_spot(page, *line.vertices, old)
    elif page.rotation in (90, 270):
        width, height = height, width
    _write_rect(page, label.xref, _box_round(middle, width, height))
    restyle(page, label.xref, Style(color=style.color, width=0, font_size=style.font_size,
                                    fill=_WHITE, opacity=style.opacity), _label=True)
    if line is not None:
        _turn_label(page, label.xref, middle, width, height, _reading_way(page, *line.vertices))


def restyle(page, xref: int, style: Style, _label: bool = False) -> None:
    """Give a markup a new color, line width, fill, text size and see-through.
    A measurement's label gets the new color, text size and see-through too."""
    annot = _find(page, xref)
    typed = typed_look(page, xref)
    if typed is not None:
        start, way = typed_line(page, xref)
        wide = typed.wide if style.font == typed.font else 1.0
        return _draw_typed(page, xref, start, words_of(page, xref),
                           Lettering(style.font, style.font_size, tuple(style.color), wide), way)
    label = None if _label else _label_of(page, xref)
    name = annot.type[1]
    doc = page.parent
    if name == "FreeText" and not _label:
        for shape in page.annots():          # a measurement's label, picked by itself
            owned = _label_of(page, shape.xref)
            if owned is not None and owned.xref == xref:
                line = shape if shape.type[1] == "Line" else None
                return _restyle_label(page, annot, replace(style, width=style_of(page, shape.xref).width), line)
    if label is not None:
        _restyle_label(page, label, style, annot if name == "Line" else None)
    if name == "Line" and (label is not None or _is_measurement(page, xref)):
        return _finish_dimension(page, annot, style)
    if name == "FreeText":
        annot.set_border(width=style.width)
        doc.xref_set_key(xref, "C", _array_text(style.fill) if style.fill else "[]")
        annot.update(text_color=style.color, fontsize=style.font_size, opacity=style.opacity)
        if not _label:
            _make_room(page, xref)
    elif name in ("Square", "Circle", "Line", "Polygon", "PolyLine"):
        _finish_shape(annot, style)
    elif name == "Ink":
        _finish_shape(annot, style, fill=False)
    elif name in ("Highlight", "Text"):
        annot.set_colors(stroke=style.color)
        annot.set_opacity(style.opacity)
        annot.update()
    else:                                   # a picture stamp: only see-through applies
        annot.set_opacity(style.opacity)


def style_of(page, xref: int) -> Style:
    """How a markup looks now, so that one thing about it can be changed."""
    annot = _find(page, xref)
    typed = typed_look(page, xref)
    if typed is not None:
        return Style(color=typed.color, width=0, font_size=typed.size, font=typed.font)
    doc, look = page.parent, Style(width=max(annot.border.get("width") or 0, 0))
    look.opacity = annot.opacity if 0 < annot.opacity <= 1 else 1.0
    if annot.type[1] == "FreeText":
        words = doc.xref_get_key(xref, "DA")[1]
        color = re.search(r"([\d.]+) ([\d.]+) ([\d.]+) rg", words)
        size = re.search(r"([\d.]+) Tf", words)
        look.color = tuple(float(n) for n in color.groups()) if color else (0, 0, 0)
        look.font_size = float(size[1]) if size and float(size[1]) > 0 else 11
        kind, paper = doc.xref_get_key(xref, "C")
        fill = [float(n) for n in paper.strip("[]").split()] if kind == "array" else []
    else:
        stroke = annot.colors.get("stroke") or ()
        look.color = tuple(stroke) if len(stroke) == 3 else (0, 0, 0)
        fill = annot.colors.get("fill") or ()
        label, (kind, size) = _label_of(page, xref), doc.xref_get_key(xref, _SIZE_KEY)
        if label is not None:                # a measurement: as big as its label
            look.font_size = style_of(page, label.xref).font_size
        elif kind in ("int", "float", "real") and float(size) > 0:
            look.font_size = float(size)
    look.fill = tuple(fill) if len(fill) == 3 else None
    return look


def words_of(page, xref: int) -> str:
    """What a text box, callout or note says."""
    return (_find(page, xref).info["content"] or "").replace("\r\n", "\n").replace("\r", "\n")


def box_of(page, xref: int) -> pymupdf.Rect:
    """Where a text box, callout (without its arrow) or note is."""
    annot = _find(page, xref)
    return _callout_box(page, annot) if _is_callout(annot) else pymupdf.Rect(annot.rect)


def set_words(page, xref: int, text: str) -> None:
    """Change what a text box, callout or note says. A box that is too small
    for the new words grows (see _make_room)."""
    annot = _find(page, xref)
    if annot.type[1] != "FreeText":
        annot.set_info(content=text)
        return
    typed = typed_look(page, xref)
    if typed is not None:
        start, way = typed_line(page, xref)
        return _draw_typed(page, xref, start, text, typed, way)
    for key in ("RC", "DS"):                 # another program's fancy copy of the old words
        page.parent.xref_set_key(xref, key, "null")
    annot.set_info(content=text)
    _find(page, xref).update()
    _make_room(page, xref)


def height_for(text: str, font_size: float, width: float, height: float = 0) -> float:
    """How tall a box this wide must be for the words: `height` if that is enough."""
    tall = max(height, font_size * _LINE_HEIGHT + 2)
    while not _text_fits(text, font_size, width, tall):
        tall += font_size * _LINE_HEIGHT
    return tall


def delete_annot(page, xref: int) -> None:
    """Remove a markup from the page, with the label of a measurement or the
    patch under typed words."""
    annot = _find(page, xref)
    others = [other.xref for other in (_label_of(page, xref), _cover_of(page, xref)) if other is not None]
    page.delete_annot(annot)
    for other in others:
        page.delete_annot(_find(page, other))


# ------------------------------------------------------------------ measuring

# The units lengths can be in: (its name, feet in one, sign behind a number, decimals shown).
UNITS = {
    "ft": ("Feet", 1.0, "'", 1),
    "ft-in": ("Feet and inches", 1.0, "", 0),
    "in": ("Inches", 1 / 12, "\"", 1),
    "yd": ("Yards", 3.0, " yd", 2),
    "mi": ("Miles", 5280.0, " mi", 3),
    "m": ("Meters", 1 / 0.3048, " m", 2),
    "cm": ("Centimeters", 0.01 / 0.3048, " cm", 1),
    "mm": ("Millimeters", 0.001 / 0.3048, " mm", 0),
}


@dataclass
class Scale:
    """A drawing scale: `paper_inches` on the page stand for `real_feet`."""
    paper_inches: float
    real_feet: float
    unit: str = "ft-in"            # what lengths are shown in, see UNITS


_EXAMPLE = "Type a scale like 1\" = 20' or 1:240."
_NUMBER = r"\d+\s+\d+/\d+|\d+/\d+|\d*\.?\d+"
_PAPER = re.compile(rf"^({_NUMBER})\s*(?:\"|in|inch|inches)$")
_REAL = re.compile(rf"^(?:({_NUMBER})\s*(?:'|ft|feet|foot))?[\s-]*"
                   rf"(?:({_NUMBER})\s*(?:\"|in|inch|inches))?$")
_OTHER = re.compile(rf"^({_NUMBER})\s*(?:(yd|yds|yards?)|(mi|miles?)|(m|meters?|metres?)|(cm|centimeters?|centimetres?)|"
                    rf"(mm|millimeters?|millimetres?))\.?$")
_RATIO = re.compile(r"^(\d*\.?\d+)\s*:\s*(\d*\.?\d+)$")


def _number(text: str) -> float:
    """3, 0.25, 1/4 or 1 1/2."""
    total = 0.0
    for part in text.split():
        if "/" in part:
            top, bottom = part.split("/")
            total += int(top) / int(bottom)
        else:
            total += float(part)
    return total


def parse_scale(text: str) -> Scale:
    """Read a scale such as 1" = 20', 1 in = 20 ft, 1:240 or 1/4" = 1'-0"."""
    cleaned = (str(text).strip().lower()
               .replace("”", '"').replace("“", '"').replace("″", '"')
               .replace("’", "'").replace("‘", "'").replace("′", "'"))
    try:
        ratio = _RATIO.match(cleaned)
        if ratio:
            paper_units, real_units = float(ratio.group(1)), float(ratio.group(2))
            paper, real, unit = 1.0, real_units / paper_units / 12, "ft"
        else:
            left, equals, right = cleaned.partition("=")
            paper_match = _PAPER.match(left.strip())
            real_match, other = _REAL.match(right.strip()), _OTHER.match(right.strip())
            if not (equals and paper_match
                    and (other or real_match and (real_match.group(1) or real_match.group(2)))):
                raise ValueError(_EXAMPLE)
            paper = _number(paper_match.group(1))
            if other:
                unit = ("yd", "mi", "m", "cm", "mm")[other.lastindex - 2]
                real = _number(other.group(1)) * UNITS[unit][1]
            else:
                feet = _number(real_match.group(1)) if real_match.group(1) else 0.0
                inches = _number(real_match.group(2)) if real_match.group(2) else 0.0
                real = feet + inches / 12
                unit = ("in" if not real_match.group(1) else
                        "ft-in" if real_match.group(2) or paper < 1 else "ft")      # 1/4" = 1' is for buildings
    except (ValueError, ZeroDivisionError):
        raise ValueError(_EXAMPLE) from None
    if paper <= 0 or real <= 0:
        raise ValueError(_EXAMPLE)
    return Scale(paper_inches=paper, real_feet=real, unit=unit)


def _short(number: float, decimals: int) -> str:
    return f"{number:.{decimals}f}".rstrip("0").rstrip(".")


def exact_words(feet: float, unit: str, decimals: int = 4) -> str:
    """A length with the decimals it was typed with."""
    if unit != "ft-in":
        return _short(feet / UNITS[unit][1], decimals) + UNITS[unit][2]
    whole, inches = divmod(round(feet * 12, decimals), 12)
    return f"{whole:.0f}' {_short(inches, decimals)}\""


def scale_text(scale: Scale) -> str:
    """The scale as parse_scale reads it: 1" = 20' or 1" = 4' 6" or 1" = 10 m."""
    return f"1\" = {exact_words(scale.real_feet / scale.paper_inches, scale.unit, 10)}"


def short_scale(text: str) -> str:
    """A scale to show: 1" = 25.8823529412' as 1" = 25.88'."""
    def shorter(number) -> str:
        value = float(number[0])
        places = max(0, 3 - math.floor(math.log10(value))) if value > 0 else 0
        return f"{value:.{places}f}".rstrip("0").rstrip(".") if places else f"{value:.0f}"
    return re.sub(r"\d*\.\d{4,}", shorter, text)


def scale_when_resized(text: str, by: float) -> str:
    """The scale of a drawing that was made `by` times as large: at half its
    size, 1" = 20' is 1" = 40'."""
    scale = parse_scale(text)
    unit = 1 / 12 if scale.unit == "ft-in" else UNITS[scale.unit][1]
    size = scale.real_feet / scale.paper_inches / by / unit
    if abs(round(size, 3) - size) < 1e-6 * size:              # there and back again is the same scale
        size = round(size, 3)
    return scale_text(Scale(1.0, size * unit, scale.unit))


def calibrate(a, b, real_feet: float, unit: str = "ft-in") -> Scale:
    """The scale that makes the distance a to b on the page equal `real_feet`."""
    distance = math.dist(a, b) / 72
    if distance <= 0 or real_feet <= 0:
        raise ValueError("Pick two different points, and type a length bigger than zero.")
    return Scale(paper_inches=distance, real_feet=float(real_feet), unit=unit)


def length_feet(a, b, scale: Scale) -> float:
    """Real length in feet between two page points."""
    return math.dist(a, b) / 72 * scale.real_feet / scale.paper_inches


def area_sqft(points, scale: Scale) -> float:
    """Real area in square feet inside the points (shoelace formula)."""
    twice = 0.0
    for (x1, y1), (x2, y2) in zip(points, list(points[1:]) + [points[0]]):
        twice += x1 * y2 - x2 * y1
    paper_sq_inches = abs(twice) / 2 / (72 * 72)
    return paper_sq_inches * (scale.real_feet / scale.paper_inches) ** 2


def feet_inches(feet: float) -> str:
    """12.5 -> 12' 6". Rounded to the nearest inch."""
    total = math.floor(abs(feet) * 12 + 0.5)
    whole, inches = divmod(total, 12)
    sign = "-" if feet < 0 and total else ""
    return f"{sign}{whole}' {inches}\""


def length_words(feet: float, scale: Scale) -> str:
    """A measured length in the unit of the scale: 25.3' or 25' 4" or 7.72 m."""
    _, size, sign, decimals = UNITS[scale.unit]
    return feet_inches(feet) if scale.unit == "ft-in" else f"{feet / size:.{decimals}f}{sign}"


def area_words(sqft: float, scale: Scale) -> str:
    """A measured area in the unit of the scale: 400 sq ft, 44.4 sq yd."""
    unit = "ft" if scale.unit == "ft-in" else scale.unit
    amount = sqft / UNITS[unit][1] ** 2
    if unit == "ft" or amount >= 1000:
        return f"{math.floor(amount + 0.5):,} sq {unit}"
    return f"{amount:.{3 if unit == 'mi' else 1}f} sq {unit}"


def _label_size(words: str, style: Style) -> tuple[float, float]:
    return (pymupdf.get_text_length(words, _FONT, style.font_size) + 8, style.font_size * _LINE_HEIGHT + 4)


def _box_round(middle, width: float, height: float) -> pymupdf.Rect:
    return pymupdf.Rect(middle.x - width / 2, middle.y - height / 2, middle.x + width / 2, middle.y + height / 2)


def _reading_way(page, a, b) -> pymupdf.Point:
    """Which way words along the line a-b run, as on a drawing: they can be read
    from the bottom of the sheet, or from its right side. (A direction of
    length 1 in the shown view.)"""
    way = _shown(page, b) - _shown(page, a)
    way = way / (abs(way) or 1)
    turn = math.degrees(math.atan2(-way.y, way.x))             # 0 to the right, 90 upward
    return way if -80 < turn <= 100 else -way


def _turn_label(page, xref: int, middle, width: float, height: float, way) -> None:
    """Turn a label that was made level on the unturned page, so that its words
    run that way. (PDF text boxes know only quarter turns, so its drawing is turned.)"""
    along = way * pymupdf.Matrix(page.derotation_matrix.a, page.derotation_matrix.b,
                                 page.derotation_matrix.c, page.derotation_matrix.d, 0, 0)
    cos, sin = along.x, -along.y                               # the file counts upward
    _write_rect(page, xref, _box_round(middle, abs(cos) * width + abs(sin) * height,
                                       abs(sin) * width + abs(cos) * height))
    drawing = int(page.parent.xref_get_key(xref, "AP/N")[1].split()[0])
    page.parent.xref_set_key(drawing, "Matrix", _array_text([cos, sin, -sin, cos, 0, 0]))


def _add_label(page, shape_xref: int, words: str, middle, style: Style, rotate: int) -> int:
    """Write the answer on white paper round `middle`, and tie it to its shape."""
    width, height = _label_size(words, style)
    if rotate in (90, 270):
        width, height = height, width
    label = page.add_freetext_annot(
        _box_round(middle, width, height), words, fontsize=style.font_size, fontname=_FONT,
        text_color=style.color, fill_color=_WHITE, border_width=0, align=1, rotate=rotate)
    page.parent.xref_set_key(shape_xref, _LABEL_KEY, f"{label.xref} 0 R")
    return label.xref


def _label_spot(page, a, b, style: Style) -> pymupdf.Point:
    """The middle of a dimension line's label: above the line, clear of it."""
    way = _reading_way(page, a, b)
    off = _label_size("", style)[1] / 2 + style.width / 2 + 1
    return ((_shown(page, a) + _shown(page, b)) / 2 + pymupdf.Point(way.y, -way.x) * off) * page.derotation_matrix


def _finish_dimension(page, annot, style: Style) -> None:
    """A dimension line as drafters draw it: slim filled arrowheads at both ends,
    as long as the lettering is high; ticks where it is too short for them."""
    ends = [pymupdf.Point(p) for p in annot.vertices]
    head = max(0.8 * style.font_size, 4 * style.width)
    short = abs(ends[1] - ends[0]) < 3 * head
    end = pymupdf.PDF_ANNOT_LE_BUTT if short else pymupdf.PDF_ANNOT_LE_CLOSED_ARROW
    annot.set_line_ends(end, end)                              # for programs that draw it again
    page.parent.xref_set_key(annot.xref, _SIZE_KEY, f"{style.font_size:g}")
    _finish_shape(annot, replace(style, fill=style.color))

    doc, side = page.parent, head / 2 if short else head / 6
    drawing = int(doc.xref_get_key(annot.xref, "AP/N")[1].split()[0])
    see_through = re.search(rb"/\w+ gs", doc.xref_stream(drawing))
    raw = _raw_numbers(page, ends)
    a, b = pymupdf.Point(raw[:2]), pymupdf.Point(raw[2:])
    along = (b - a) / abs(b - a)
    across, back = pymupdf.Point(-along.y, along.x) * side, along * (0 if short else head)

    def at(point) -> str:
        return f"{point.x:.3f} {point.y:.3f}"

    color = " ".join(f"{part:.4g}" for part in style.color)
    meet = 0.9 if style.opacity >= 1 else 1                    # no darker spot where see-through parts overlap
    lines = [see_through[0].decode() if see_through else "", f"{style.width:g} w {color} RG {color} rg",
             f"{at(a + back * meet)} m {at(b - back * meet)} l S"]
    for tip, inward in ((a, back), (b, back * -1)):
        low, high = tip + inward - across, tip + inward + across
        lines.append(f"{at(low)} m {at(high)} l S" if short else f"{at(tip)} m {at(low)} l {at(high)} l f")
    doc.update_stream(drawing, "\n".join(lines).encode())
    room = side + style.width
    box = pymupdf.Rect(min(a.x, b.x) - room, min(a.y, b.y) - room, max(a.x, b.x) + room, max(a.y, b.y) + room)
    for xref, key in ((drawing, "BBox"), (annot.xref, "Rect")):
        doc.xref_set_key(xref, key, _array_text(box))


def _shown(page, point) -> pymupdf.Point:
    return pymupdf.Point(point) * page.rotation_matrix


def add_measure_length(page, a, b, scale: Scale, style: Style, words: str = "", label: bool = True) -> int:
    """Draw a dimension line from a to b, with its real length (or these words)
    above it, along it (unless label is False). Returns the line's xref."""
    words = words or length_words(length_feet(a, b, scale), scale)
    xref = add_line(page, a, b, style)
    line = page.load_annot(xref)
    line.set_info(content=words)
    page.parent.xref_set_key(xref, _MEASURE_KEY, "true")
    _finish_dimension(page, line, style)
    if label:
        middle = _label_spot(page, a, b, style)
        _turn_label(page, _add_label(page, xref, words, middle, style, 0), middle, *_label_size(words, style),
                    _reading_way(page, a, b))
    return xref


def add_measure_area(page, points, scale: Scale, style: Style, label: bool = True) -> int:
    """Draw a shape through the points, write its real area in the markup's
    contents and in a label in the middle (unless label is False).
    Returns the shape's xref."""
    points = [pymupdf.Point(p) for p in points]
    if len(points) < 3:
        raise ValueError("An area needs at least 3 corner points.")
    words = area_words(area_sqft(points, scale), scale)
    annot = page.add_polygon_annot(points)
    _finish_shape(annot, style)
    annot.set_info(content=words)
    page.parent.xref_set_key(annot.xref, _MEASURE_KEY, "true")
    if label:
        _add_label(page, annot.xref, words, pymupdf.Point(_centroid(points)), style, page.rotation)
    return annot.xref


def _centroid(points) -> tuple[float, float]:
    """Middle of a shape (average of the area); the corners' average if it is flat."""
    twice = cx = cy = 0.0
    for p, q in zip(points, points[1:] + points[:1]):
        cross = p.x * q.y - q.x * p.y
        twice += cross
        cx += (p.x + q.x) * cross
        cy += (p.y + q.y) * cross
    if abs(twice) < 1e-9:
        return (sum(p.x for p in points) / len(points), sum(p.y for p in points) / len(points))
    return (cx / (3 * twice), cy / (3 * twice))
