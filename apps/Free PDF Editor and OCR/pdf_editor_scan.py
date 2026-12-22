"""Scan cleanup for PDF Editor: straighten, whiten and despeckle scanned pages.

PDF Editor is licensed AGPL-3.0 (the license of PyMuPDF, which it uses).

What counts as a scan. A page is a scan when a picture covers at least
90% of it and it has fewer than 40 visible words of its own (words in
markups such as text boxes don't count, and neither does hidden text: the
invisible words that reading a scan adds to make it searchable, ruling
R25). Pages with 40 or more visible words are "text" pages, and pages
with neither are "drawing" pages (CAD sheets, or letters drawn as lines).
Only scans are cleaned: turning a CAD sheet into a picture would make it
blurry. A scan stored in layers (two pictures covering the page, as
compact PDFs keep a picture of the paper and a black-and-white layer of
the writing, or a picture with see-through parts or one that paints only
its ink) is refused: cleaning one layer would lose the other.

Straighten. The tilt is measured from the lines of text (the bottoms of
the letters line up along each line; the method comes from Clean Up Scans,
clean_scans.py) and checked against long straight lines (rules on a form,
the border of a plan sheet). If the two disagree by more than half a
degree, one of them is being fooled (lines drawn sloping on purpose, a
handwritten note), so the page is left as it is. The tilt is measured in
the page AS SHOWN: plan sheets are often stored sideways and shown turned
by the page's /Rotate setting, and some pictures are placed with a quarter
turn. The picture is turned back with white filling the new corners.
Pages turned more than 10 degrees are left alone, never turned part of
the way (ruling R26). On wide sheets the text search steps finely enough
for a narrow peak, and where side-by-side columns of notes line up one
row off almost as well, the long lines settle it (or, with no long lines,
the page is left alone). Straightening moves the picture under anything
drawn on the page, so (ruling R25) it is refused, with a plain sentence,
when the page has markups or drawings or visible text over the scan;
whitening and despeckling still work there. The page's hidden searchable
text is removed in the same step (it would no longer line up with the
picture; reading the page again puts it back), and the page is marked
as straightened (is_straightened, ruling R27), even when it was level.

Whiten (the paper only, ruling R21). The paper's brightness across the
page is estimated from blocks of the picture (each block's lighter pixels,
then a median over about a quarter of the page, so letters, rules, shading
and big stamps don't count as paper). Pixels at the paper's level become
white (250 or more; usually 255). Anything darker than the paper by more
than the paper's own grain (its pixel-to-pixel noise) is ink, pencil,
shading or a stamp, and keeps exactly the darkness it had in the scan: it
is never made lighter. Whether a pixel is darker than the grain is judged
on a copy smoothed by a filter that averages only look-alike neighbors (a
"bilateral" filter), so a faint pencil line, a few levels under paper
that is noisier than that, still counts as a mark, while the paper next
to a letter is not pulled into the letter. The grain is measured on the
LIGHT side of plain paper (nothing on a page is lighter than its paper,
and noise strays both ways alike). A few blotches of any paper (JPEG
packing makes them strong) still come out darker than that; a blotch
that is faint all through, small (under 30 pixels) and alone (nothing
else within 12 pixels) is paper too, so the white paper isn't left
dotted with gray. The change from white paper to kept marks is a smooth
step a few levels wide, so letter edges get no hard rims or jagged
steps. It never turns the page into pure black and white. Color scans
are done one color at a time, so the paper comes out white rather than
tinted, and no color of a stamp gets lighter. Within 3 pixels of dark
marks, the ripples a JPEG leaves beside every dark edge count as paper
too (ruling R21a): their reach is measured on their light side (lighter
than paper, so only ripples), and dark ripples no deeper than that go
white, so small text gets no gray fringe. Writing is far darker than its
ripples and faint pencil makes none, so both keep their darkness.
clean_page doesn't whiten a picture that is less than 70% paper (a
photo, an aerial, a page of solid color; ruling R26): whitening would
wash it out.

Despeckle (ruling R22, off unless asked for). Removes only lone dark
dots: smaller than the dot of a period in 6-point type at the scan's DPI,
with no other mark within about 0.12 inch. Plan sheets are full of
decimal points ("STA 12+45.67", "0.50%"), periods, i and j dots and
dimension dots; every one of those sits right next to its digits or
letters, so they are always kept. A lost decimal point would change a
number, so when in doubt a dot stays. A removed speck takes the color of
the paper around it (white, after whitening). clean_page despeckles first
and whitens after: on the scan's own paper the faint ripples a JPEG
leaves around a speck are still faint, so they don't count as marks
beside it.

Replacing the picture. clean_page stores the cleaned picture as a NEW
picture object and points the page at it (through private copies of any
resource lists it shares with other pages). The old picture's data is
never rewritten (ruling R2), so the window can run clean_page inside
History.change_pages(..., with_pictures=False): Undo only has to put back
the page's small dictionaries, and the old picture drops out of the file
when a saved copy is cleaned up. The new picture has the same pixel size
and the same placement on the page, so its DPI is unchanged. Gray scans are
stored as JPEG quality 85, color scans as color JPEG quality 85, and
black-and-white pictures stay 1-bit (CCITT Group 4, the lossless packing
black-and-white scanners use; a plain Flate packing if that ever fails).

Known gaps:
* A scan stored as several strips (no single picture covers 90% of the
  page) counts as a drawing, so it isn't cleaned.
* The cleaned picture is stored as plain RGB or gray; a color profile the
  scanner attached is not kept.
* If the same picture is drawn twice on one page, only the first place
  found is changed.
* Whitening follows the paper's lighting over about a quarter of the page.
  A sharp shadow (a book's spine, a fold) is narrower than that, so it is
  taken as a mark and kept as it was, not whitened.
* Despeckle leaves faint dots (less than 24 levels darker than the paper)
  and any dot that has another mark close by, even a speck: by design.
* JPEG ripples more than 3 pixels from a mark, or deeper than the light
  ripples reach, are kept (as anything darker than the grain is).
* A wide sheet of side-by-side columns of notes with no long lines at all,
  whose rows line up one row off nearly as well, is left alone.
* Text drawn under the scan picture (hidden by it, an older way of making
  scans searchable) is treated as hidden text: it doesn't count as visible
  and is removed when straightening. Drawings under the picture stay.
* Links (clickable areas) on a scan don't block straightening. They move with
  the picture (a box keeps its size and stays level). Links on other pages
  that jump to a spot on this one aren't changed.
* A faint pencil dot all by itself (small, never 3 grains dark, nothing
  within 12 pixels) can't be told from a blotch of grain, so it whitens.
"""
import sys

sys.dont_write_bytecode = True

import math
import zlib
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np
import pymupdf
from pymupdf import mupdf

import pdf_editor_sheet as sheet

NOT_A_SCAN = "This page isn't a scan, so it has nothing to straighten."
LAYERED = "This page is stored in layers, so cleaning it would lose part of it."
HAS_MARKUPS = ("This page has markups, so straightening would leave them in the wrong "
               "place. Straighten pages before marking them up. Whiten and Remove specks "
               "still work on it.")
HAS_OVERLAY = ("This page has drawings or text on top of the scan, so straightening would "
               "leave them in the wrong place. Whiten and Remove specks still work on it.")
STRAIGHTENED_KEY = "PDFEditorStraightened"   # in the page's own dictionary (ruling R27)

SCAN_SHARE = 0.90      # a scan's picture covers at least this share of the page
WORD_LIMIT = 40        # this many words of its own text make a page a text page
FAR = 14400            # points; the longest side a PDF page can have
TILT_MARGIN = 1.5      # degrees; the search reaches this far past the limit
TILT_LIMIT = 10.0      # degrees; pages turned further are left alone (ruling R26)
DISAGREE_LIMIT = 0.5   # degrees; text lines and long lines further apart -> leave level
ALIAS_WINDOW = 0.3     # degrees; how near the long lines' angle the text is tried again
ALIAS_SHARE = 0.9      # ... and how well it must line up there, against its best
SMALLEST_TURN = 0.1    # degrees; a smaller tilt counts as level
JPEG_QUALITY = 85

WORK_SIDE = 6000       # the tilt is measured on a copy no longer than this (pixels)
LINE_SIDE = 2500       # long lines are found on a copy no longer than this
PAPER_SIDE = 800       # the tilt step's ink threshold uses a copy this size
MIN_MARKS = 25         # letter-sized marks needed before they count as text
TEXT_GAIN = 1.6        # how much better than a typical angle the text lines must line up
LINE_GAP = 20          # pixels (on the LINE_SIDE copy); gaps bridged along a long line
LINE_SUPPORT = 1.0     # long lines at the found angle must add up to this many page lengths

PAPER_BLOCKS = 256     # the paper's brightness is measured in about this many blocks across
MIN_BLOCK = 4          # pixels; the smallest block
PLAIN_SHARE = 15       # percent; the quietest blocks, a guide to which blocks are plain paper
NEIGHBOR_REACH = 1.5   # pixels; how far the smoothing reaches
GRAIN_PEAK = 3.0       # a patch this many noise limits dark at its darkest is a mark
GRAIN_PEAK_MOST = 12.0 # the brightest blotch counts up to this many times the grain
GRAIN_SIZE = 30        # pixels; a faint patch this long (or longer) is a mark
GRAIN_REACH = 12       # pixels; a faint patch this close to a mark is kept with it
STRONG_MARK = 4.0      # marks this many times the noise limit are never smoothed
RIPPLE_REACH = 3       # pixels; a JPEG's ripples are judged this close to dark marks
RIPPLE_SOURCE = 12.0   # a dark mark is this many noise limits dark (and at least
RIPPLE_SOURCE_LEAST = 40   # this many levels): only those make ripples worth judging
RIPPLE_SHARE = 99.5    # percent; the light ripples' reach is measured at this percentile
RIPPLE_MOST = 48.0     # levels; ripples are never taken to reach further than this
PAPER_NEAR = 20        # levels; this close to the paper's level counts as paper
PAPER_LEAST = 0.7      # a picture is whitened only if this much of it is paper
PAPER_SHARE_SIDE = 1600   # pixels; paper is counted on a copy no longer than this
BAND_ROWS = 512        # pictures are worked on this many rows at a time

PERIOD_INK = 66e-6     # square inches of ink in a period of 6-point type (Times, the smallest
                       # measured; Helvetica 74, Courier 123)
SPECK_REACH = 0.12     # inches; a speck has no other mark this close
SPECK_DARKNESS = 24    # levels; a dot must be this much darker than the paper to be a speck
SPECK_GAP = 2          # pixels; marks closer than this to each other count as one mark


class CantClean(Exception):
    """clean_page can't do what was asked on this page; the message says why
    in a plain sentence. The page is left as it was."""


class NotAScan(CantClean):
    """The page isn't a scan, so it can't be straightened or whitened."""


@dataclass
class PagePicture:
    """The one big picture of a scanned page.

    xref: its object number. bbox: where it sits, in unrotated page
    coordinates (like pymupdf's get_image_info). dpi: its sharpness on the
    page (the larger of across and down).
    """
    xref: int
    bbox: pymupdf.Rect
    dpi: int


@dataclass
class CleanResult:
    """What clean_page did: the turn in degrees (0.0 if none; positive means
    the page had been tilted counterclockwise as seen), whether it was
    whitened, how many specks were removed, and whether the page's hidden
    searchable text was removed, all of it (it would no longer have matched
    the turned picture; ruling R25)."""
    angle: float
    whitened: bool
    specks_removed: int = 0
    text_layer_removed: bool = False


# ------------------------------------------------------------ what a page is

def _odd(number: float) -> int:
    return max(3, int(number)) | 1


def _shrink(img: np.ndarray, side: int) -> np.ndarray:
    """A copy no longer than `side` pixels (the picture itself if it fits)."""
    h, w = img.shape[:2]
    scale = side / max(h, w)
    if scale >= 1:
        return img
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def _share_covered(bbox: pymupdf.Rect, page_rect: pymupdf.Rect) -> float:
    width = min(bbox.x1, page_rect.x1) - max(bbox.x0, page_rect.x0)
    height = min(bbox.y1, page_rect.y1) - max(bbox.y0, page_rect.y0)
    page_area = page_rect.width * page_rect.height
    if width <= 0 or height <= 0 or page_area <= 0:
        return 0.0
    return width * height / page_area


def _look(page):
    """Read the page's own contents (markups left out).

    Returns (number of visible words, the pictures covering at least 90% of
    the page, in drawing order; margins that [Sheet size] put around it don't
    count). Words of hidden text (an OCR layer, ruling
    R25) don't count. Each picture's info is in the page's shown
    coordinates: its "transform" maps the picture (columns across, rows
    down, each 0 to 1) onto the page as shown, /Rotate included. Nothing
    on the page is changed.
    """
    contents = page.get_displaylist(annots=False)
    flags = pymupdf.TEXTFLAGS_WORDS | pymupdf.TEXT_PRESERVE_IMAGES
    textpage = pymupdf.TextPage(contents.get_textpage(flags=flags))
    words = textpage.extractWORDS()
    shown, paper = pymupdf.Rect(contents.rect), sheet.paper(page)
    pictures = [info for info in textpage.extractIMGINFO(hashes=True)   # in drawing order
                if _share_covered(pymupdf.Rect(info["bbox"]), paper) >= SCAN_SHARE]
    count = len(words)
    if count >= WORD_LIMIT:
        hidden = [rect * page.rotation_matrix for rect in _hidden_text(page)[0]]
        if hidden:
            count -= _words_inside(words, hidden, shown)
    return count, pictures


def _page_log(page) -> list[tuple[str, pymupdf.Rect]]:
    """What the page's own contents draw, in order: (kind, where), in
    unrotated page coordinates (the same as get_texttrace and get_drawings,
    whose "seqno" is the place in this list)."""
    return [(kind, pymupdf.Rect(rect)) for kind, rect in page.get_bboxlog()]


def _top_picture_entry(page, log) -> int | None:
    """The place in the page log of the last picture covering 90% of the page."""
    whole = sheet.paper(page) * page.derotation_matrix
    found = None
    for number, (kind, rect) in enumerate(log):
        if kind in ("fill-image", "fill-imgmask") and _share_covered(rect, whole) >= SCAN_SHARE:
            found = number
    return found


def _hidden_text(page) -> tuple[list[pymupdf.Rect], bool, bool]:
    """The page's hidden text (an OCR layer: invisible, see-through, or
    drawn under the page picture): (where its letters are, in unrotated page
    coordinates; whether any is invisible text, whether any is drawn but
    hidden)."""
    spans = page.get_texttrace()
    if not spans:
        return [], False, False
    log = None
    picture = None
    rects, invisible, covered = [], False, False
    for span in spans:
        if span["type"] == 3:
            invisible = True
        elif span.get("opacity", 1) == 0:
            covered = True
        else:
            if log is None:
                log = _page_log(page)
                top = _top_picture_entry(page, log)
                picture = (top, log[top][1]) if top is not None else None
            if picture is None or span["seqno"] > picture[0]:
                continue                               # drawn over the picture: visible
            if not pymupdf.Rect(span["bbox"]) in picture[1] + (-1, -1, 1, 1):
                continue
            covered = True
        rects.extend(pymupdf.Rect(char[3]) for char in span["chars"])
    return [rect for rect in rects if not rect.is_empty], invisible, covered


def _words_inside(words, rects, shown: pymupdf.Rect) -> int:
    """How many of the words have their middles inside one of the rects
    (all in the page's shown coordinates; marked on a half-point grid)."""
    scale = 2.0
    grid = np.zeros((int(shown.height * scale) + 2, int(shown.width * scale) + 2), np.uint8)
    for rect in rects:
        x0, y0 = int(max(0, (rect.x0 - shown.x0) * scale)), int(max(0, (rect.y0 - shown.y0) * scale))
        x1, y1 = int((rect.x1 - shown.x0) * scale) + 1, int((rect.y1 - shown.y0) * scale) + 1
        grid[y0:y1, x0:x1] = 1
    count = 0
    for word in words:
        x = int(((word[0] + word[2]) / 2 - shown.x0) * scale)
        y = int(((word[1] + word[3]) / 2 - shown.y0) * scale)
        if 0 <= y < grid.shape[0] and 0 <= x < grid.shape[1] and grid[y, x]:
            count += 1
    return count


def _drawn_over(page) -> bool:
    """Whether the page's own contents draw anything visible (lines, shapes,
    visible text, other pictures) over the page picture."""
    log = _page_log(page)
    top = _top_picture_entry(page, log)
    if top is None:
        return False
    picture = log[top][1]
    for kind, rect in log[top + 1:]:
        if kind.startswith(("fill-", "stroke-")):          # not hidden text or clipping
            overlap = rect & picture
            if not overlap.is_empty and overlap.width * overlap.height > 0.25:
                return True
    return False


def _remove_hidden_text(page, invisible: bool, rects: list[pymupdf.Rect]) -> None:
    """Take the hidden text off the page (the picture and any drawings stay).

    `rects` are where drawn but hidden letters are, in unrotated page
    coordinates, as _hidden_text gives them. add_redact_annot wants them that
    way too: it undoes the page's turn (/Rotate) itself.

    MuPDF deletes every link under a redaction box. Nobody asked for that
    here, so the page's links are set aside first and put back after. (They
    are all its /Annots holds: clean_page refuses to turn a page that has
    markups or form fields.)
    """
    doc = page.parent
    links = doc.xref_get_key(page.xref, "Annots")[1]
    doc.xref_set_key(page.xref, "Annots", "null")
    keep = dict(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    if invisible:
        # Past the page's edges too: words in a part that the CropBox trims
        # off don't show, but they are still in the file.
        everywhere = page.rect * page.derotation_matrix + (-FAR, -FAR, FAR, FAR)
        page.add_redact_annot(everywhere)
        page.apply_redactions(text=pymupdf.PDF_REDACT_TEXT_REMOVE_INVISIBLE, **keep)
    if rects:
        for rect in rects:
            page.add_redact_annot(rect)
        page.apply_redactions(text=pymupdf.PDF_REDACT_TEXT_REMOVE, **keep)
    doc.xref_set_key(page.xref, "Annots", links)


def _turn_links(page, middle: pymupdf.Point, angle: float) -> None:
    """Move the page's links along with its picture, which was turned `angle`
    degrees clockwise about `middle` (a point of the page as shown).

    A link's box keeps its size and stays level; only its place changes. A
    Page object that is already open goes on giving the old places.
    """
    to_shown = mupdf.FzMatrix()   # from the file's own coordinates, which links are in
    mupdf.pdf_page_transform(pymupdf._as_pdf_page(page), mupdf.FzRect(), to_shown)
    middle = middle * ~pymupdf.Matrix(to_shown)
    turn = pymupdf.Matrix(-angle)                          # y runs up there, so clockwise is minus
    pdf = pymupdf._as_pdf_document(page.parent)
    annots = mupdf.pdf_dict_gets(mupdf.pdf_load_object(pdf, page.xref), "Annots")
    for index in range(mupdf.pdf_array_len(annots)):
        link = mupdf.pdf_array_get(annots, index)
        if mupdf.pdf_to_name(mupdf.pdf_dict_gets(link, "Subtype")) != "Link":
            continue
        box = pymupdf.Rect(mupdf.pdf_to_rect(mupdf.pdf_dict_gets(link, "Rect")))
        center = (box.tl + box.br) / 2
        shift = (center - middle) * turn + middle - center
        for key in ("Rect", "QuadPoints"):                 # both are x, y, x, y, ...
            numbers = mupdf.pdf_dict_gets(link, key)
            for at in range(mupdf.pdf_array_len(numbers)):
                moved = mupdf.pdf_array_get_real(numbers, at) + shift[at % 2]
                mupdf.pdf_array_put_real(numbers, at, moved)


def _picture_xref(page, info) -> int:
    """The object number of the picture described by `info` (0 if not found)."""
    found = []
    for item in page.get_images(full=True):
        if item[2] == info["width"] and item[3] == info["height"] and item[0] not in found:
            found.append(item[0])
    if len(found) == 1:
        return found[0]
    for xref in found:   # several of the same size: compare their pixels
        if pymupdf.Pixmap(page.parent, xref).digest == info["digest"]:
            return xref
    return 0


def _as_page_picture(page, info, xref: int) -> PagePicture:
    a, b, c, d = info["transform"][:4]
    across = info["width"] * 72 / max(math.hypot(a, b), 1e-6)
    down = info["height"] * 72 / max(math.hypot(c, d), 1e-6)
    bbox = pymupdf.Rect(info["bbox"]) * page.derotation_matrix
    return PagePicture(xref=xref, bbox=bbox, dpi=round(max(across, down)))


def page_picture(page) -> PagePicture | None:
    """The picture covering at least 90% of the page (the one on top, if
    the page is stored in layers), or None."""
    _, pictures = _look(page)
    if not pictures:
        return None
    xref = _picture_xref(page, pictures[-1])
    return _as_page_picture(page, pictures[-1], xref) if xref else None


def page_kind(page) -> Literal["scan", "text", "drawing"]:
    """"text": 40 or more visible words of its own. "scan": a page picture
    and fewer visible words (hidden OCR text doesn't count). "drawing":
    neither."""
    words, pictures = _look(page)
    if words >= WORD_LIMIT:
        return "text"
    if pictures and _picture_xref(page, pictures[-1]):
        return "scan"
    return "drawing"


def is_straightened(page) -> bool:
    """Whether clean_page's straighten step has run on this page (even if
    the page was level and nothing turned; ruling R27). Kept in the page's
    own dictionary, so Undo takes it away and saved copies keep it."""
    return page.parent.xref_get_key(page.xref, STRAIGHTENED_KEY) == ("bool", "true")


def _is_layered_picture(doc, xref: int) -> bool:
    """A stencil (it paints only where it has ink) or a picture with
    see-through parts: either way, other layers show through it."""
    if doc.xref_get_key(xref, "ImageMask") == ("bool", "true"):
        return True
    return any(doc.xref_get_key(xref, key)[0] != "null" for key in ("SMask", "Mask"))


# --------------------------------------------------------- measuring the tilt

def _gray(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)


def _paper_level(gray: np.ndarray) -> float:
    """The paper's usual brightness (the ink is blurred away first)."""
    small = _shrink(gray, PAPER_SIDE)
    blurred = cv2.medianBlur(small, _odd(min(small.shape) / 4))
    return float(np.percentile(blurred, 75))


def _best_skew(points: np.ndarray, limit: float, mark_size: float,
               around: float | None = None) -> tuple[float, float, float]:
    """The turn in degrees that lines the marks' bottoms up best, how much
    better that is than a typical angle (1 means no sign of lines), and
    how its score compares with the best anywhere else: with `around`,
    the best anywhere; without, the best well away from the answer (a
    rival nearly as good means the marks can't tell).

    Copied from best_skew in Clean Up Scans (clean_scans.py), a
    separate program; it isn't imported, because that program installs
    its own packages when it starts (ruling R16). The answer is the turn
    that levels the marks: positive when they slope down to the right as
    seen (so it is minus the tilt as measure_tilt reports it).

    Changed from the original for wide sheets. The first search steps
    finely enough not to step over the right angle: across a wide sheet
    its peak is narrow (about one row step across the width of the
    marks). With `around`, only turns within ALIAS_WINDOW of it are
    tried, and the third number is that best score over the best score
    anywhere: side-by-side columns of notes line up almost as well one
    row off from column to column, at a turn that can beat the right one
    by a hair. The search also reaches a little past `limit`, so a page
    turned further than that shows up as such (the caller then leaves it
    alone) instead of as the nearest angle within reach.
    """
    if len(points) < MIN_MARKS:
        return 0.0, 1.0, 1.0
    x, y = points[:, 0], points[:, 1]
    step = max(mark_size / 2, 1.5)

    def score(degrees):
        # Rows counted in half steps and spread over their neighbors, so the
        # score doesn't jump when a row of marks straddles two bins.
        t = np.radians(degrees)
        rows = ((y * np.cos(t) - x * np.sin(t)) / (step / 2))
        rows = (rows - rows.min()).astype(np.int64)
        counts = np.convolve(np.bincount(rows), (1.0, 2.0, 1.0))
        return float((counts ** 2).sum()) / 16

    span = max(float(x.max() - x.min()), 1.0)
    first = float(np.clip(math.degrees(step / span) / 3, 0.01, 0.5))   # 3 looks per peak
    reach = limit + TILT_MARGIN
    coarse = np.arange(-reach, reach + first / 2, first)
    scores = np.array([score(a) for a in coarse])
    typical = max(float(np.median(scores)), 1.0)

    def refine(best):
        fine = np.arange(best - first, best + first, first / 10)
        fine_scores = np.array([score(a) for a in fine])
        best = float(fine[fine_scores >= 0.995 * fine_scores.max()].mean())   # middle of any tie
        return best, max(score(best), float(fine_scores.max()))

    overall, top = refine(float(coarse[scores.argmax()]))
    if around is None:
        away = np.abs(coarse - overall) > max(ALIAS_WINDOW, 3 * first * 3)   # 3 peak widths
        rival = float(scores[away].max()) if away.any() else 0.0
        return overall, score(overall) / typical, rival / max(top, 1.0)
    window = np.abs(coarse - around) <= ALIAS_WINDOW
    if not window.any():
        return around, 0.0, 0.0
    near, near_top = refine(float(coarse[window][scores[window].argmax()]))
    return near, score(near) / typical, near_top / max(top, near_top, 1.0)


def _text_marks(gray: np.ndarray) -> tuple[np.ndarray, float] | None:
    """The bottom middles of letter-sized marks and their usual height, or
    None if there are too few of them."""
    long_side = max(gray.shape)
    ink = (gray < 0.72 * _paper_level(gray)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    stats = stats[1:]
    tall, wide = stats[:, cv2.CC_STAT_HEIGHT], stats[:, cv2.CC_STAT_WIDTH]
    letters = stats[(tall >= 3) & (tall <= 0.06 * long_side) & (wide <= 0.12 * long_side)
                    & (stats[:, cv2.CC_STAT_AREA] >= 4)]
    if len(letters) < MIN_MARKS:
        return None
    points = np.column_stack((letters[:, cv2.CC_STAT_LEFT] + letters[:, cv2.CC_STAT_WIDTH] / 2,
                              letters[:, cv2.CC_STAT_TOP] + letters[:, cv2.CC_STAT_HEIGHT]))
    return points.astype(np.float64), float(np.median(letters[:, cv2.CC_STAT_HEIGHT]))


def _text_tilt(gray: np.ndarray) -> float | None:
    """The tilt of the lines of text, or None if no clear lines of text."""
    marks = _text_marks(gray)
    if marks is None:
        return None
    turn, gain, _ = _best_skew(marks[0], TILT_LIMIT, marks[1])
    return -turn if gain >= TEXT_GAIN else None


def _fitted_tilt(edges: np.ndarray, x1: float, y1: float, x2: float, y2: float) -> float:
    """The tilt of a found line segment, fitted to the edge pixels along it
    (the segment's own ends are only good to a pixel or so). Counterclockwise
    as seen is positive; rows count down the picture, so a line across that
    rises to the right has a negative slope in rows."""
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    across = abs(dx) >= abs(dy)
    if length == 0:
        return float("nan")
    rough = math.degrees(math.atan(-dy / dx)) if across else math.degrees(math.atan(dx / dy))
    height, width = edges.shape
    left, right = int(max(0, min(x1, x2) - 3)), int(min(width, max(x1, x2) + 4))
    top, bottom = int(max(0, min(y1, y2) - 3)), int(min(height, max(y1, y2) + 4))
    ys, xs = np.nonzero(edges[top:bottom, left:right])
    xs, ys = xs + left - x1, ys + top - y1
    off = (ys * dx - xs * dy) / length               # distance from the segment
    along = (xs * dx + ys * dy) / length
    near = (np.abs(off) <= 2) & (along >= 0) & (along <= length)
    if near.sum() < 20:
        return rough
    xs, ys = xs[near].astype(np.float64), ys[near].astype(np.float64)
    if across:
        return math.degrees(math.atan(-np.polyfit(xs, ys, 1)[0]))
    return math.degrees(math.atan(np.polyfit(ys, xs, 1)[0]))


def _line_tilt(gray: np.ndarray) -> float | None:
    """The tilt of the long straight lines that run nearly across or down the
    page (most of their length agreeing), or None if there aren't enough."""
    small = _shrink(gray, LINE_SIDE)
    long_side = max(small.shape)
    shortest = int(0.15 * long_side)
    # A slight blur first, so noise doesn't make an edge hop between two rows
    # (that breaks a long line into short pieces).
    edges = cv2.Canny(cv2.GaussianBlur(small, (5, 5), 1.0), 50, 150)
    # The edge of a slightly tilted line is a staircase; thickened a pixel
    # and with gaps of up to LINE_GAP bridged, it is found as one line.
    found = cv2.HoughLinesP(cv2.dilate(edges, np.ones((3, 3), np.uint8)), 1, np.pi / 1440,
                            threshold=max(30, shortest // 2), minLineLength=shortest,
                            maxLineGap=LINE_GAP)
    if found is None:
        return None
    segments = found.reshape(-1, 4).astype(np.float64)
    tilt = np.array([_fitted_tilt(edges, *segment) for segment in segments])
    length = np.hypot(segments[:, 2] - segments[:, 0], segments[:, 3] - segments[:, 1])
    near = np.isfinite(tilt) & (np.abs(tilt) <= TILT_LIMIT)
    tilt, length = tilt[near], length[near]
    if length.sum() < LINE_SUPPORT * long_side:
        return None
    # The angle most of the length agrees on: lines drawn sloping on purpose
    # (a road on a plan) are outweighed by the sheet's border and rules.
    counts, edges_of_bins = np.histogram(tilt, bins=201, range=(-10.05, 10.05), weights=length)
    counts = np.convolve(counts, [1, 2, 1], mode="same")
    peak = float(edges_of_bins[counts.argmax()] + 0.05)
    agree = np.abs(tilt - peak) <= 0.3
    if length[agree].sum() < LINE_SUPPORT * long_side:
        return None
    return float(np.average(tilt[agree], weights=length[agree]))


def measure_tilt(gray: np.ndarray) -> float:
    """How far a scan's lines of text are turned, in degrees, within ±10.

    Positive means turned counterclockwise as seen (lines rise to the right);
    straighten(picture, measure_tilt(picture)) levels it. Returns 0.0 when
    there are no clear lines of text, when the tilt is under 0.1 degrees,
    when the text lines and the long straight lines disagree by more than
    0.5 degrees, or when the page is turned more than 10 degrees (ruling
    R26: such a page is left alone rather than turned part of the way).
    Color pictures are measured in gray.
    """
    gray = _gray(np.asarray(gray, dtype=np.uint8))
    work = _shrink(gray, WORK_SIDE)
    marks = _text_marks(work)
    if marks is None:
        return 0.0
    turn, gain, rival = _best_skew(marks[0], TILT_LIMIT, marks[1])
    if gain < TEXT_GAIN:
        return 0.0
    text = -turn
    lines = _line_tilt(work)
    if lines is None and rival >= ALIAS_SHARE:
        return 0.0          # another angle lines the text up nearly as well
    if lines is not None and abs(text - lines) > DISAGREE_LIMIT:
        # Columns of notes side by side can line up one row off almost as
        # well; if the text lines up nearly as well at the long lines'
        # angle, that is the answer. Otherwise one of them is fooled.
        turn, _, share = _best_skew(marks[0], TILT_LIMIT, marks[1], around=-lines)
        if share < ALIAS_SHARE or abs(-turn - lines) > DISAGREE_LIMIT:
            return 0.0
        text = -turn
    angle = text if lines is None else (text + lines) / 2
    if abs(angle) < SMALLEST_TURN or abs(angle) > TILT_LIMIT:
        return 0.0
    return round(float(angle), 2)


# ------------------------------------------------- straightening and whitening

def _turn(img: np.ndarray, angle: float, how: int) -> np.ndarray:
    """Turn the picture `angle` degrees clockwise about its middle, same size,
    with white filling the corners that come in from outside."""
    img = np.asarray(img)
    if not angle:
        return img.copy()
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
    white = 255 if img.ndim == 2 else (255,) * img.shape[2]
    return cv2.warpAffine(img, matrix, (w, h), flags=how,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=white)


def straighten(img: np.ndarray, angle: float) -> np.ndarray:
    """Undo a tilt of `angle` degrees (as measure_tilt reports it). Same size,
    white fill in the corners."""
    return _turn(img, angle, cv2.INTER_CUBIC)


def _bands(height: int):
    """Row ranges (top, bottom) of at most BAND_ROWS rows, to keep memory low."""
    for top in range(0, height, BAND_ROWS):
        yield top, min(height, top + BAND_ROWS)


def _block_stats(layer: np.ndarray, block: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each block x block square: its middle (median), its 75th
    percentile (still paper in a block with some letters in it) and the
    spread of its middle half, scaled to match the usual noise measure (1
    for a noise of 1 level)."""
    height, width = layer.shape
    rows, cols = height // block, width // block
    count = block * block
    low, middle, high = (count - 1) // 4, (count - 1) // 2, (3 * (count - 1)) // 4
    middles = np.empty((rows, cols), np.float32)
    light = np.empty((rows, cols), np.float32)
    spread = np.empty((rows, cols), np.float32)
    step = max(1, 4_000_000 // max(1, cols * count))      # block rows per pass
    for first in range(0, rows, step):
        last = min(rows, first + step)
        cells = layer[first * block:last * block, :cols * block]
        cells = cells.reshape(last - first, block, cols, block).swapaxes(1, 2)
        cells = np.partition(cells.reshape(last - first, cols, count), (low, middle, high), axis=2)
        middles[first:last] = cells[:, :, middle]
        light[first:last] = cells[:, :, high]
        spread[first:last] = (cells[:, :, high].astype(np.float32) - cells[:, :, low]) / 1.349
    return middles, light, spread


def _smooth(layer: np.ndarray, grain: float) -> np.ndarray:
    """The layer with its grain smoothed away, for judging what is paper.

    Two smoothings, and each pixel takes the lighter of the two: a plain
    blur, which averages a lone noisy pixel away, and a filter that
    averages each pixel only with neighbors of a similar shade (bilateral),
    which keeps the paper right next to a letter from being darkened by the
    letter. A pencil line is darker than the paper in both, so it stays a
    mark; a grainy pixel or the paper beside a letter is paper in one of
    them, so it is paper.
    """
    height = layer.shape[0]
    alike = max(2.5 * grain, 2.0)
    out = np.empty(layer.shape, np.float32)
    for top, bottom in _bands(height):
        first, last = max(0, top - 6), min(height, bottom + 6)
        part = layer[first:last].astype(np.float32)
        alike_only = cv2.bilateralFilter(part, 7, alike, NEIGHBOR_REACH)
        blurred = cv2.GaussianBlur(part, (0, 0), NEIGHBOR_REACH)
        out[top:bottom] = np.maximum(alike_only, blurred)[top - first:bottom - first]
    return out


class _Paper:
    """The paper of one picture layer (gray, or one color): its brightness
    across the page, and its grain (pixel-to-pixel noise) after smoothing.

    smooth: the layer smoothed (see _smooth). rows(): the paper's
    brightness for some rows. limits(): how much darker than the paper a
    pixel must be to start counting as a mark, and to count fully.
    lone_grain(): faint patches that are only the paper's grain.

    The paper's own noise is measured on its LIGHT side: nothing on a page
    is lighter than its paper except more paper, while pencil, ink and
    shading all sit on the dark side. Plain noise is as likely to be
    lighter as darker, so its light side shows how far it goes.
    """

    def __init__(self, layer: np.ndarray):
        layer = np.ascontiguousarray(layer, dtype=np.uint8)
        self.layer = layer
        self._limits = None
        height, width = layer.shape
        block = max(MIN_BLOCK, round(min(height, width) / PAPER_BLOCKS))
        self.block = max(1, min(block, height, width))
        self.width = width
        _, _, spread = _block_stats(layer, self.block)
        self.smooth = _smooth(layer, float(np.percentile(spread, PLAIN_SHARE)))
        middles, light, spread = _block_stats(self.smooth, self.block)
        # Blocks as even as plain paper (not just the quietest). Solid ink is
        # as even, so these are narrowed to the paper's level further down.
        quiet = float(np.percentile(spread, PLAIN_SHARE))
        even = spread <= 1.5 * quiet + 0.05
        # In plain paper a block's 75th percentile sits this far above its middle.
        light -= float(np.median((light - middles)[even]))
        # A median over about a quarter of the page leaves out letters, rules,
        # shading boxes and stamps, and follows the lighting. The edges are
        # padded by mirroring the slope (so lighting that brightens across
        # the page stays straight to the edge). OpenCV's median takes 0..255
        # only, so the levels are spread over most of that range first,
        # keeping a fraction of a level of precision.
        size = _odd(min(light.shape) / 4)
        lowest, highest = np.percentile(light, (1, 99))
        scale = float(np.clip(215.0 / max(float(highest - lowest), 1e-3), 1.0, 8.0))

        def median(values: np.ndarray, slope: bool) -> np.ndarray:
            # Padded by mirroring: the values themselves, or (slope) their
            # slope, so lighting that brightens across the page stays straight.
            half = size // 2
            if half:
                values = (np.pad(values, half, mode="reflect", reflect_type="odd") if slope
                          else np.pad(values, half, mode="symmetric"))
            coded = np.clip((values - lowest) * scale + 20.5, 0, 255).astype(np.uint8)
            coded = cv2.medianBlur(coded, size)
            if half:
                coded = coded[half:-half, half:-half]
            return (coded.astype(np.float32) - 20.0) / scale + np.float32(lowest)

        # First a rough median, to find blocks that aren't paper at all (a
        # scanner's lighter border, a big dark area); those are set to it,
        # so mirroring the slope at the edges can't spread them.
        # (Paper can't be lighter than paper, so a small step lighter is
        # enough; lighting can make paper a good deal darker, so only a
        # big step darker counts.)
        rough = median(light, slope=False)
        off = light - rough
        odd = (off > max(4.0 * quiet, 2.0)) | (off < -max(8.0 * quiet, 24.0))
        light = np.where(odd, rough, light)
        self.grid = median(light, slope=True)
        plain = even & (np.abs(middles - self.grid) <= max(4.0 * quiet, 1.5))
        # Not next to anything that isn't plain (such as a lighter border).
        plain = cv2.erode(plain.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        self.plain_share = float(plain.mean()) if plain.size else 0.0
        self.grain = self._grain(plain)

    def _level_at(self, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """The paper's brightness at single pixels (the same values rows() gives)."""
        last_row, last_col = self.grid.shape[0] - 1, self.grid.shape[1] - 1
        gy = np.clip((ys + 0.5) / self.block - 0.5, 0, last_row)
        gx = np.clip((xs + 0.5) / self.block - 0.5, 0, last_col)
        y0, x0 = np.floor(gy).astype(np.int64), np.floor(gx).astype(np.int64)
        y1, x1 = np.minimum(y0 + 1, last_row), np.minimum(x0 + 1, last_col)
        fy, fx = gy - y0, gx - x0
        g = self.grid
        return ((g[y0, x0] * (1 - fx) + g[y0, x1] * fx) * (1 - fy)
                + (g[y1, x0] * (1 - fx) + g[y1, x1] * fx) * fy)

    def _grain(self, plain: np.ndarray) -> float:
        """The paper's own noise: how far a blurred copy of plain paper
        strays to the light side of the paper level (99.9th percentile).
        First the level is moved to the middle of plain paper: where most
        blocks of a JPEG are flat, a block's 75th percentile can sit a
        level above its paper's middle, which would make the whole page
        look a little darker than its paper."""
        rows, cols = np.nonzero(plain)
        if rows.size == 0:
            return 0.0
        pick = np.linspace(0, rows.size - 1, min(rows.size, 1500)).astype(np.int64)
        margin, block = 6, self.block
        padded = cv2.copyMakeBorder(self.layer, margin, margin, margin, margin,
                                    cv2.BORDER_REFLECT_101)
        offsets = np.arange(block)
        strays = []
        for row, col in zip(rows[pick], cols[pick]):
            y, x = row * block, col * block
            patch = padded[y:y + block + 2 * margin, x:x + block + 2 * margin].astype(np.float32)
            level = self._level_at(np.repeat(y + offsets, block), np.tile(x + offsets, block))
            blurred = cv2.GaussianBlur(patch, (0, 0), NEIGHBOR_REACH)
            strays.append(blurred[margin:margin + block, margin:margin + block].ravel() - level)
        strays = np.concatenate(strays)
        middle = float(np.median(strays))
        self.grid += np.float32(middle)
        return max(0.0, float(np.percentile(strays - middle, 99.9)))

    def lone_grain(self, start: float) -> np.ndarray | None:
        """Where the layer is the paper's grain, not a mark (True), or None
        if nowhere. Grain is a patch darker than the paper by more than
        `start` (a few noise blotches are, on any page) that is faint all
        through (never GRAIN_PEAK times `start` dark), small (shorter than
        GRAIN_SIZE pixels) and alone (no other mark within GRAIN_REACH
        pixels). Any other patch is a mark: letters and their edges, lines,
        pencil, shading, stamps, specks, and faint bits right next to them."""
        height, width = self.layer.shape
        faint = np.empty((height, width), np.uint8)
        strong = np.empty((height, width), bool)
        for top, bottom in _bands(height):
            darker = self.rows(top, bottom) - self.smooth[top:bottom]
            faint[top:bottom] = darker > start
            strong[top:bottom] = darker >= GRAIN_PEAK * start
        count, labels, stats, _ = cv2.connectedComponentsWithStats(faint, connectivity=8)
        if count <= 1:
            return None
        small = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) < GRAIN_SIZE
        lone = small & (np.bincount(labels[strong], minlength=count) == 0)
        lone[0] = False
        if not lone.any():
            return None
        marks = (labels > 0) & ~lone[labels]
        reach = cv2.dilate(marks.view(np.uint8), np.ones((2 * GRAIN_REACH + 1,) * 2, np.uint8))
        lone &= np.bincount(labels[reach > 0], minlength=count) == 0
        lone[0] = False
        return lone[labels] if lone.any() else None

    def _blotch_peak(self, start: float) -> float:
        """How light the brightest lone blotch of the paper is (a blurred
        copy, against the paper level; at most GRAIN_PEAK_MOST times
        `start`). Noise makes blotches as often lighter as darker, and
        nothing on a page is lighter than its paper, so the darkest blotch
        of plain grain is about this dark. JPEG packing, color JPEGs above
        all, makes a page's blotches far stronger than its pixel-to-pixel
        grain suggests. Blotches next to marks don't count: a JPEG's
        ripples beside a dark edge are lighter than the paper too."""
        height, width = self.layer.shape
        lighter = np.zeros((height, width), np.float32)
        marks = np.zeros((height, width), np.uint8)
        for top, bottom in _bands(height):
            first, last = max(0, top - 8), min(height, bottom + 8)
            blurred = cv2.GaussianBlur(self.layer[first:last].astype(np.float32), (0, 0),
                                       NEIGHBOR_REACH)[top - first:bottom - first]
            level = self.rows(top, bottom)
            lighter[top:bottom] = blurred - level
            marks[top:bottom] = (level - self.smooth[top:bottom]) > GRAIN_PEAK_MOST * start
        light = (lighter > start).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=8)
        brightest = 0.0
        if count > 1:
            small = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) < GRAIN_SIZE
            near = cv2.dilate(marks, np.ones((2 * GRAIN_REACH + 1,) * 2, np.uint8)) > 0
            small &= np.bincount(labels[near], minlength=count) == 0
            small[0] = False
            where = small[labels]
            if where.any():
                brightest = float(lighter[where].max())
        return min(brightest, GRAIN_PEAK_MOST * start)

    def ripples(self, whole: float) -> tuple[np.ndarray, float]:
        """Where a JPEG's ripples can be (True within RIPPLE_REACH pixels of
        a dark mark), and how far they reach from the paper level there.

        A JPEG packs a picture in 8 x 8 squares and smooths each one, so
        beside every dark edge the paper ripples lighter and darker. The
        light side shows how far: nothing is lighter than paper but
        ripples. Dark ripples about as deep as that (ruling R21a) are
        packing noise, not writing; dark writing is far darker, and faint
        pencil makes no ripples of its own.
        """
        height, width = self.layer.shape
        dark = np.empty((height, width), np.uint8)
        for top, bottom in _bands(height):
            darker = self.rows(top, bottom) - self.smooth[top:bottom]
            dark[top:bottom] = darker >= max(RIPPLE_SOURCE * whole, RIPPLE_SOURCE_LEAST)
        if not dark.any():
            return np.zeros((height, width), bool), 0.0
        side = 2 * RIPPLE_REACH + 1
        near = (cv2.dilate(dark, np.ones((side, side), np.uint8)) > 0) & (dark == 0)
        lighter = []
        for top, bottom in _bands(height):
            band = near[top:bottom]
            if band.any():
                lighter.append((self.smooth[top:bottom] - self.rows(top, bottom))[band])
        lighter = np.concatenate(lighter)
        reach = float(np.percentile(lighter, RIPPLE_SHARE)) if lighter.size else 0.0
        return near, float(np.clip(reach, 0.0, RIPPLE_MOST))

    def rows(self, top: int, bottom: int) -> np.ndarray:
        """The paper's brightness for rows top..bottom, smoothly between blocks."""
        step = 1.0 / self.block
        out = np.empty((bottom - top, self.width), np.float32)
        for left in range(0, self.width, 16384):     # OpenCV's widest is 32767
            right = min(self.width, left + 16384)
            matrix = np.array([[step, 0.0, (left + 0.5) * step - 0.5],
                               [0.0, step, (top + 0.5) * step - 0.5]], np.float64)
            out[:, left:right] = cv2.warpAffine(
                self.grid, matrix, (right - left, bottom - top),
                flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        return out

    def limits(self) -> tuple[float, float]:
        """Levels darker than the paper where a mark starts, and where it is
        whole (kept exactly as dark as it was). The start is the grain (at
        least 1 level), raised when the paper's blotches are strong: then
        it is a GRAIN_PEAK-th of the brightest blotch, so that a lone patch
        as dark as the darkest blotch is grain (see lone_grain)."""
        if self._limits is None:
            start = max(self.grain, 1.0)
            start = max(start, self._blotch_peak(start) / GRAIN_PEAK)
            self._limits = (start, start + max(0.5 * start, 1.0))
        return self._limits


def _whiten_layer(layer: np.ndarray) -> np.ndarray:
    """Whiten one gray (or one color) layer. See whiten."""
    paper = _Paper(layer)
    start, whole = paper.limits()
    grain = paper.lone_grain(start)
    ripples, ripple = paper.ripples(whole)
    height = layer.shape[0]
    out = np.empty_like(layer)
    for top, bottom in _bands(height):
        first, last = max(0, top - 1), min(height, bottom + 1)    # one row more each side
        level = paper.rows(first, last)
        darker = level - paper.smooth[first:last]
        # Next to dark marks, a JPEG's ripples (ruling R21a) count as paper.
        begins = np.where(ripples[first:last], max(start, ripple), start).astype(np.float32)
        # How much of a mark each pixel is: 0 for paper, 1 from `whole` on.
        mark = np.clip((darker - begins) / (whole - start), 0.0, 1.0)
        mark = mark * mark * (3 - 2 * mark)      # a smooth step: no rims or jagged edges
        if grain is not None:
            mark[grain[first:last]] = 0.0
        # Where marks are faint (shading, pencil), noise can make their edge
        # ragged against the new white paper; a 3 x 3 median of the weights
        # straightens it and clears lone grain. Strong marks such as letters
        # and thin dark lines are left exactly as they are.
        faint = darker < STRONG_MARK * whole
        mark = np.where(faint, cv2.medianBlur(mark, 3), mark)
        rows = slice(top - first, top - first + bottom - top)
        level, smooth, mark = level[rows], paper.smooth[top:bottom], mark[rows]
        begins = begins[rows]
        own = layer[top:bottom].astype(np.float32)
        # The paper stretched to white (from the smoothed copy, so its grain goes too).
        white = np.minimum(smooth / np.maximum(level - begins, 1.0), 1.0) * 255
        white = np.maximum(white, own)
        out[top:bottom] = np.clip(white - mark * (white - own) + 0.5, 0, 255).astype(np.uint8)
    return out


def whiten(img: np.ndarray) -> np.ndarray:
    """The paper to white (250 or more); every mark kept as dark as it was.

    Pixels at the paper's own level (which may vary across the page) become
    white. Pixels darker than the paper by more than its grain keep exactly
    the darkness they had, so writing, pencil, shading and stamps are never
    made lighter; in between there is a smooth step a few levels wide.
    Never thresholds to pure black and white. Color pictures (rows x columns
    x 3) are done one color at a time, so the paper comes out white, not
    tinted, and no color of a mark gets lighter.
    """
    img = np.asarray(img, dtype=np.uint8)
    if img.ndim == 2:
        return _whiten_layer(img)
    out = np.empty_like(img)
    for layer in range(img.shape[2]):
        out[:, :, layer] = _whiten_layer(np.ascontiguousarray(img[:, :, layer]))
    return out


# ------------------------------------------------------------------ specks

def _fill_speck(out: np.ndarray, speck: np.ndarray, box) -> None:
    """Paint over a speck (True in `speck`, a window at `box` of the
    picture) and the pixel around it with the paper color around it."""
    x, y, w, h = box
    height, width = out.shape[:2]
    top, bottom = max(0, y - 4), min(height, y + h + 4)
    left, right = max(0, x - 4), min(width, x + w + 4)
    mask = np.zeros((bottom - top, right - left), np.uint8)
    mask[y - top:y - top + h, x - left:x - left + w] = speck
    cover = cv2.dilate(mask, np.ones((3, 3), np.uint8)) > 0
    ring = ((cv2.dilate(mask, np.ones((9, 9), np.uint8)) > 0)
            & ~(cv2.dilate(mask, np.ones((5, 5), np.uint8)) > 0))
    patch = out[top:bottom, left:right]
    paper = np.median(patch[ring], axis=0) if ring.any() else 255
    patch[cover] = np.round(paper).astype(np.uint8)


def despeckle(img: np.ndarray, dpi: int) -> tuple[np.ndarray, int]:
    """Remove lone dark specks; returns (the cleaned copy, how many were removed).

    A speck is removed only when (1) it holds less ink than the dot of a
    period in 6-point type at `dpi` (Times, the smallest of the standard
    fonts), (2) it is dark (24 or more levels under the paper) and (3) no
    other mark is within about 0.12 inch of it. Decimal points, periods,
    i and j dots and dimension dots always have their digits, letters or
    lines that close, so they stay. Marks less than SPECK_GAP pixels apart
    count as one (a speck and the ripples a JPEG leaves around it; a
    period and the digit it touches). A removed speck takes the color of
    the paper around it.

    Works best on the scan as it came (clean_page despeckles before it
    whitens): on whitened paper, a JPEG's faint ripples are as dark as
    they were on the old paper, so they look like other marks.
    """
    if not dpi or dpi <= 0:
        raise ValueError("The scan's DPI must be more than 0.")
    img = np.asarray(img, dtype=np.uint8)
    gray = np.ascontiguousarray(_gray(img))
    height, width = gray.shape
    paper = _Paper(gray)
    _, whole = paper.limits()
    marks = np.empty((height, width), np.uint8)
    darkness = np.empty((height, width), np.uint8)
    for top, bottom in _bands(height):
        level = paper.rows(top, bottom)
        marks[top:bottom] = (level - paper.smooth[top:bottom]) > whole
        darkness[top:bottom] = np.clip(level - gray[top:bottom] + 0.5, 0, 255)
    if not marks.any():
        return img.copy(), 0
    # Group marks that nearly touch (each grows by half the gap first).
    grown = cv2.dilate(marks, np.ones((SPECK_GAP + 1, SPECK_GAP + 1), np.uint8))
    count, groups, stats, _ = cv2.connectedComponentsWithStats(grown, connectivity=8)
    groups[marks == 0] = 0                       # a group is its marks only
    areas = np.bincount(groups.ravel(), minlength=count)
    # How dark solid ink is on this page, to turn darkness into amounts of ink.
    solid = float(np.clip(np.percentile(darkness[marks > 0], 90), 64, 255))
    period = PERIOD_INK * dpi * dpi              # in pixels of solid ink
    side = 2 * math.sqrt(period) + 6 + SPECK_GAP
    small = np.flatnonzero((areas <= 4 * period + 25)
                           & (stats[:, cv2.CC_STAT_WIDTH] <= side)
                           & (stats[:, cv2.CC_STAT_HEIGHT] <= side))
    faint, candidates = [], []
    for index in small[small > 0]:
        x, y, w, h = stats[index, :4]
        dark = darkness[y:y + h, x:x + w][groups[y:y + h, x:x + w] == index]
        if dark.size == 0:
            continue
        if dark.max() < SPECK_DARKNESS:
            faint.append(index)          # grain or a JPEG ripple: not a mark that protects
        elif dark.sum(dtype=np.float64) / solid < period:
            candidates.append(index)
    if not candidates:
        return img.copy(), 0
    counted = np.ones(count, np.uint8)
    counted[0] = 0
    counted[faint] = 0
    total = cv2.integral(counted[groups])
    reach = max(1, round(SPECK_REACH * dpi))
    out = img.copy()
    removed = 0
    for index in candidates:
        x, y, w, h = (int(v) for v in stats[index, :4])
        left, top = max(0, x - reach), max(0, y - reach)
        right, bottom = min(width, x + w + reach), min(height, y + h + reach)
        near = total[bottom, right] - total[top, right] - total[bottom, left] + total[top, left]
        if near != areas[index]:
            continue                     # another mark close by: keep it
        _fill_speck(out, groups[y:y + h, x:x + w] == index, (x, y, w, h))
        removed += 1
    return out, removed


# ------------------------------------------------------------ cleaning a page

def _paper_share(gray: np.ndarray) -> float:
    """How much of a picture is at its paper's level (within PAPER_NEAR
    levels, judged on a copy at most PAPER_SHARE_SIDE pixels long). A scan of
    a page of writing is mostly paper; a photo, an aerial or a page mostly
    of solid color is not, and whitening would wash it out (ruling R26)."""
    small = np.ascontiguousarray(_shrink(gray, PAPER_SHARE_SIDE))
    paper = _Paper(small)
    near = 0
    for top, bottom in _bands(small.shape[0]):
        near += int(np.count_nonzero(np.abs(paper.smooth[top:bottom] - paper.rows(top, bottom))
                                     <= PAPER_NEAR))
    return near / max(small.size, 1)


def _read_picture(doc, xref: int) -> tuple[np.ndarray, str]:
    """The stored picture's pixels and its kind: "gray", "color" or
    "bilevel" (only pure black and pure white)."""
    pix = pymupdf.Pixmap(doc, xref)
    if pix.colorspace is None:
        # A stencil (/ImageMask): MuPDF gives where it paints as coverage.
        covered = np.frombuffer(pix.samples_mv, np.uint8).reshape(pix.height, pix.width)
        return (255 - covered).astype(np.uint8), "bilevel"
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    pixels = np.frombuffer(pix.samples_mv, np.uint8).reshape(pix.height, pix.width, pix.n).copy()
    if pix.n == 3 and (np.array_equal(pixels[:, :, 0], pixels[:, :, 1])
                       and np.array_equal(pixels[:, :, 1], pixels[:, :, 2])):
        pixels = pixels[:, :, :1]       # color in name only
    if pixels.shape[2] == 3:
        return pixels, "color"
    pixels = np.ascontiguousarray(pixels[:, :, 0])
    in_between = np.count_nonzero((pixels != 0) & (pixels != 255))
    return pixels, ("gray" if in_between else "bilevel")


def _to_shown(pixels: np.ndarray, placement: pymupdf.Matrix) -> np.ndarray:
    """Turn or flip stored pixels the way the page shows them (quarter turns
    only; `placement` maps columns/rows, each 0 to 1, onto the shown page)."""
    a, b, c, d = placement.a, placement.b, placement.c, placement.d
    if abs(a) + abs(d) >= abs(b) + abs(c):   # columns run across as shown
        shown = pixels
        if a < 0:
            shown = shown[:, ::-1]
        if d < 0:
            shown = shown[::-1]
    else:                                    # columns run up or down as shown
        shown = np.swapaxes(pixels, 0, 1)
        if c < 0:
            shown = shown[:, ::-1]
        if b < 0:
            shown = shown[::-1]
    return np.ascontiguousarray(shown)


def _from_shown(shown: np.ndarray, placement: pymupdf.Matrix) -> np.ndarray:
    """The opposite of _to_shown: back to how the picture is stored."""
    a, b, c, d = placement.a, placement.b, placement.c, placement.d
    if abs(a) + abs(d) >= abs(b) + abs(c):
        return _to_shown(shown, placement)   # flips undo themselves
    pixels = shown
    if c < 0:
        pixels = pixels[:, ::-1]
    if b < 0:
        pixels = pixels[::-1]
    return np.ascontiguousarray(np.swapaxes(pixels, 0, 1))


def _group4(packed: np.ndarray, width: int, height: int) -> bytes:
    """CCITT Group 4 packing (MuPDF's), for rows of bits where 1 is white."""
    raw = packed.tobytes()
    buffer = mupdf.fz_compress_ccitt_fax_g4(mupdf.python_buffer_data(raw), width, height,
                                            packed.shape[1])
    return buffer.fz_buffer_extract()


def _put_picture(doc, xref: int, data: bytes, width: int, height: int, colorspace: str,
                 bits: int, packing: str) -> None:
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, data, compress=False)   # the data is packed already
    doc.update_object(xref, f"<</Type/XObject/Subtype/Image/Width {width}/Height {height}"
                            f"/ColorSpace/{colorspace}/BitsPerComponent {bits}"
                            f"{packing}/Length {len(data)}>>")


def _new_picture(doc, pixels: np.ndarray, kind: str) -> int:
    """Store `pixels` as a new picture object; returns its object number.

    kind "bilevel": 1 bit per pixel (CCITT Group 4, checked by unpacking it
    again; Flate if that check ever fails). Otherwise JPEG quality 85, gray
    or color by the pixels' shape.
    """
    height, width = pixels.shape[:2]
    xref = doc.get_new_xref()
    if kind == "bilevel":
        white = pixels >= 128
        packed = np.packbits(white, axis=1)            # 1 = white, as PDF gray expects
        try:
            data = _group4(packed, width, height)
            _put_picture(doc, xref, data, width, height, "DeviceGray", 1,
                         f"/Filter/CCITTFaxDecode/DecodeParms<</K -1/Columns {width}"
                         f"/Rows {height}>>")
            back, _ = _read_picture(doc, xref)
            if np.array_equal(back >= 128, white):
                return xref
        except Exception:
            pass                                       # fall back to Flate below
        data = zlib.compress(packed.tobytes(), 9)
        _put_picture(doc, xref, data, width, height, "DeviceGray", 1, "/Filter/FlateDecode")
        return xref
    if pixels.ndim == 2:
        colorspace, encoded = "DeviceGray", pixels
    else:
        colorspace, encoded = "DeviceRGB", cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR)
    ok, data = cv2.imencode(".jpg", encoded, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY,
                                              cv2.IMWRITE_JPEG_OPTIMIZE, 1])
    if not ok:
        raise RuntimeError("The cleaned picture couldn't be stored.")
    _put_picture(doc, xref, data.tobytes(), width, height, colorspace, 8, "/Filter/DCTDecode")
    return xref


def _is_form(obj) -> bool:
    subtype = mupdf.pdf_dict_gets(obj, "Subtype")
    return bool(mupdf.pdf_is_name(subtype)) and mupdf.pdf_to_name(subtype) == "Form"


def _resources(holder):
    """A page's (perhaps inherited) or a drawing group's resource list."""
    return mupdf.pdf_dict_get_inheritable(holder, mupdf.pdf_new_name("Resources"))


def _route_to(holder, picture: int, depth: int = 0):
    """How `holder` (a page, or a drawing group inside it) reaches the
    picture: a list of (holder, name), or None."""
    pictures = mupdf.pdf_dict_gets(_resources(holder), "XObject")
    count = mupdf.pdf_dict_len(pictures)
    for index in range(count):
        value = mupdf.pdf_dict_get_val(pictures, index)
        if mupdf.pdf_is_indirect(value) and mupdf.pdf_to_num(value) == picture:
            return [(holder, mupdf.pdf_dict_get_key(pictures, index))]
    if depth < 8:
        for index in range(count):
            value = mupdf.pdf_dict_get_val(pictures, index)
            if mupdf.pdf_is_indirect(value) and _is_form(value):
                deeper = _route_to(value, picture, depth + 1)
                if deeper:
                    return [(holder, mupdf.pdf_dict_get_key(pictures, index))] + deeper
    return None


def _point_page_at(doc, page, old: int, new: int) -> None:
    """Make the page draw picture `new` where it drew picture `old`.

    Every resource list and drawing group on the way is copied first and
    the copy is changed, so another page that shares them (common after a
    save that merges duplicates) keeps showing the old picture. Only the
    page dictionary itself and brand-new objects are written to.
    """
    pdf = pymupdf._as_pdf_document(doc)
    page_object = mupdf.pdf_load_object(pdf, page.xref)
    route = _route_to(page_object, old)
    if route is None:
        raise RuntimeError("The page's picture couldn't be replaced.")
    target = mupdf.pdf_new_indirect(pdf, new, 0)
    for depth in range(len(route) - 1, -1, -1):
        holder, name = route[depth]
        resources = mupdf.pdf_deep_copy_obj(mupdf.pdf_resolve_indirect(_resources(holder)))
        pictures = mupdf.pdf_dict_gets(resources, "XObject")
        if mupdf.pdf_is_indirect(pictures):
            pictures = mupdf.pdf_deep_copy_obj(mupdf.pdf_resolve_indirect(pictures))
            mupdf.pdf_dict_puts(resources, "XObject", pictures)
        mupdf.pdf_dict_put(pictures, name, target)
        resources = mupdf.pdf_add_object(pdf, resources)
        if depth == 0:
            mupdf.pdf_dict_puts(page_object, "Resources", resources)
        else:   # a drawing group: a copy of it, with the new resources
            group = mupdf.pdf_deep_copy_obj(mupdf.pdf_resolve_indirect(holder))
            mupdf.pdf_dict_puts(group, "Resources", resources)
            target = mupdf.pdf_add_stream(pdf, mupdf.pdf_load_raw_stream(holder), group, 1)
    if hasattr(page, "_image_info"):
        page._image_info = None   # pymupdf's remembered picture list is now out of date


def clean_page(page, do_straighten: bool = True, do_whiten: bool = True,
               do_despeckle: bool = False) -> CleanResult:
    """Straighten, whiten and/or despeckle a scanned page.

    Raises NotAScan on "text" and "drawing" pages, and CantClean (with a
    plain sentence) on a page stored in layers, or when straightening
    would leave markups, drawings or text on top of the scan in the wrong
    place (whitening and despeckling still work there). The cleaned
    picture is a new picture with the same pixel size and placement; the
    old one is no longer drawn (and its data is not touched). When the
    picture turns, the page's hidden searchable text (an OCR layer) is
    removed, as it would no longer match. Links are kept, and move with the
    picture. A photo-like page, with too
    little plain paper, is not whitened. After the straighten step the
    page is marked as straightened (see is_straightened). If there is
    nothing to do, the picture is left exactly as it was and
    CleanResult(0.0, False) comes back.
    """
    words, pictures = _look(page)
    if not pictures or words >= WORD_LIMIT:
        raise NotAScan(NOT_A_SCAN)
    info = pictures[-1]
    xref = _picture_xref(page, info)
    if not xref:
        raise NotAScan(NOT_A_SCAN)
    doc = page.parent
    if len(pictures) > 1 or _is_layered_picture(doc, xref):
        raise CantClean(LAYERED)
    placement = pymupdf.Matrix(info["transform"])
    stored, kind = _read_picture(doc, xref)
    shown = _to_shown(stored, placement)
    angle = measure_tilt(_gray(shown)) if do_straighten else 0.0
    if angle:
        if page.first_annot is not None or page.first_widget is not None:
            raise CantClean(HAS_MARKUPS)
        if _drawn_over(page):
            raise CantClean(HAS_OVERLAY)
    specks = 0
    if do_despeckle:
        # First, while each speck is exactly as scanned and on the scan's
        # own paper: there the faint ripples a JPEG leaves around a speck
        # are still faint, so they don't count as marks close by.
        # (Whitening keeps them as dark as they were on paper that is now
        # white, so afterwards they would stand out.)
        despeckled, specks = despeckle(shown, _as_page_picture(page, info, xref).dpi)
        if specks:
            shown = despeckled
    whitened = do_whiten and kind != "bilevel" and _paper_share(_gray(shown)) >= PAPER_LEAST
    if whitened:
        shown = whiten(shown)
    removed = False
    if angle or whitened or specks:
        if angle:
            # Black and white stays black and white: no in-between grays.
            how = cv2.INTER_NEAREST if kind == "bilevel" else cv2.INTER_CUBIC
            shown = _turn(shown, angle, how)
        cleaned = _from_shown(shown, placement)
        new = _new_picture(doc, cleaned, kind)
        _point_page_at(doc, page, xref, new)
        if angle:
            rects, invisible, covered = _hidden_text(page)
            if invisible or covered:
                _remove_hidden_text(page, invisible, rects if covered else [])
                _, invisible, covered = _hidden_text(page)
                removed = not (invisible or covered)       # said only when it is so
            _turn_links(page, pymupdf.Point(0.5, 0.5) * placement, angle)
    if do_straighten:
        doc.xref_set_key(page.xref, STRAIGHTENED_KEY, "true")
    if not (angle or whitened or specks):
        return CleanResult(0.0, False)
    return CleanResult(angle, whitened, specks, removed)
