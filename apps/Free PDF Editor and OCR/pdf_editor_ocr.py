"""Reading the words on scanned pages (OCR) for PDF Editor.

PDF Editor is licensed AGPL-3.0 (the license of PyMuPDF, which it uses).

"Make searchable" reads the words on a scanned page and lays invisible
text over the picture, each word exactly over where it is seen, so the
page can be searched, its words copied, and search-based
redaction blacks out the right spot. "Save words to Word" and "Save
words as text" write out each page's words in reading order.

Reading. The page is drawn as it is shown (its /Rotate setting and crop
included) at ocr_dpi: 300 DPI, a temporary copy for reading (the PDF is
never changed), whatever the scan's own sharpness, and for pages with no
scan picture (CAD sheets, letters drawn as lines). The reader is
photo_text_reader (RapidOCR, shared with Photos to Word), which runs on
this computer; nothing is uploaded. It
finds each run of words, then reads it with two readers. The more
confident reading is kept, as Reader.read_best does, except where the two
differ in a way readers nearly always get wrong in one direction: only in
spaces (the one with more spaces wins: readers run "Name:" and "Jordan"
together, but hardly ever split a word), or only in a doubled character
(the double wins: they spell a line by merging repeated guesses, so "11"
can come out "1", hardly ever the other way). So this module asks the
Reader for both readings rather than calling read_best. Full-width forms
(the second reader's "：") count as plain ones. RapidOCR can't look at a
big picture at full sharpness (it shrinks anything longer than 2000
pixels), so the page is
read in tiles of 2000 x 2000 pixels that overlap by at least 200. A run
of words within 4 pixels of a tile's inner edge may be cut, so it is
dropped there; the neighboring tile sees it whole. Where two tiles read
the same writing, every word is kept once (_drop_repeats): a run whose
stretch of the line lies wholly inside another's is a piece of it, and
goes (by its corners, not its square box, since on a crooked scan the
boxes of neighboring lines overlap; and by its stretch, not its area,
since 90% of a long run's area can leave out a whole word at its end);
the same run read twice keeps its surer reading; two runs on one line
that each hold part of it (each tile cut the line in a different gap
between words) both stay, the less sure one cut at the gaps between
words to the words the other doesn't hold. A run only goes
for one that is kept, and runs on different lines never drop each
other. A run long enough to be cut by both tiles of an
overlap (a long line of notes on a plan) would be lost, so the spot is
read again whole: it is grown along its row to take in every run in line
with it (the line's first words, kept whole by one tile, are part of the
same run) and read in a window centered on it, a tile each way or
longer where the row is longer. Runs with no letter or digit (a rule
read as dashes) are not placed. Runs read with less than MIN_CONFIDENCE,
and writing found that neither reader could read, are not placed either,
but they are not forgotten: unsure_spots lists where they are, so the
window can say "N spots on page X were too faint to read; check by eye
before redacting". place_words refuses a page that already has a text
layer, so no word is ever placed twice.

Sideways lettering. Station numbers run up the page on plan sheets, in
thin letters set wide apart, and the reader reads them in pieces as the
page stands: "Sta. 212+40.00" comes out as "212+40.00", "to" and "S". It
reads them whole when the page is turned. So after the normal reading the
level runs read for sure are painted out of a copy of the page picture,
and the copy is read once more, turned a quarter to the right
(_read_sideways). What ran up the page is level then, and what ran down
it is upside down, which the reader reads too, so one more reading does
for both. Only the tiles with letters left standing over one another are
read again, so a form with no sideways text costs no second reading. A
run read this way takes the place of the pieces under it when it holds
more letters than any of them and about as many as all together, and is
read as surely (_better_turned). A label already read whole stays as it
was read, and so does every run that is level for sure: the turned
reading alone makes words of level ones.

Where each word is. The reader says where a run is, not where its words
are, and typefaces space their words very differently, so word_places
measures them in the run's straightened picture: the print stands in
columns with blank gaps between, and the widest gaps are the ones between
words. No fixed width tells the two kinds of gap apart. On made-up pages
in 22 typefaces (9 to 11 points, plain, underlined, boxed, tilted, noisy)
and on the score pages, gaps between words were as narrow as 0.17 of the
line's height (Times, Arial Narrow; 0.22 to 0.25 in Helvetica), and gaps
inside words as wide as 0.30 (Courier; 0.25 in Helvetica's "11"). So a
run of n words is split at its n - 1 widest gaps, and the split is
believed only if every word comes out about as wide as its letters;
if not, the widest gaps that do fit the words are looked for. Rules,
underlines and the sides of form boxes are taken out of the picture
first. Where nothing fits (the reader missed a word, ran two together, or
a pencil line fills a gap) the words are spread by Helvetica's letter
widths and the run is marked approximate: approximate_spots lists those
runs, so the window can widen a redaction box there or ask for a check by
eye. Of 849 real runs of two or more words, 841 were split with every
word's ink wholly inside its place, 8 were marked approximate and none
was split wrong. A word's place stays with it when tiles are merged and
runs are cut.

Each word becomes invisible text (render mode 3) in Helvetica, whose
height fills the run's box and which is stretched along the words to
fill the word's place; a stretched space fills each gap, so a run is
still found as one phrase. Sideways and upside-down words use insert_text's
rotate= for the quarter turns, a small tilt (a crooked scan) is turned
to match, and every corner goes through page.derotation_matrix, so the
words land where they are seen on pages stored sideways. Characters
Helvetica has no letter for (a box drawn round a check box, read as one)
are left out of the invisible text.

Running the reader. OcrWorker reads in a separate process (started with
"spawn"), so the window stays responsive and a reader that crashes takes
only its own page down. It keeps one reader loaded for its whole life.
Nothing is done when this module is imported, so the reader process can
import it.

Word accuracy on the made-up samples (score_pdf_editor_ocr.py, 2026-12-10,
checked again 2026-12-18; the share of the true words found on the page,
each copy counted once, capitals and punctuation exact; "at the right
spot" also needs each word to lie on its own true word and cover at least
90% of its ink). Of all the runs on these pages one came out approximate,
an edge note on the drafted sheet:
* A varied page the score script makes (large type in 8 typefaces, wide
  gaps, lines across the tiles' overlaps): 64 of 64 = 100.0%, all at the
  right spot (61 before each word had its own measured place).
* scanned_forms.pdf (6 letter pages, 300 DPI JPEG, tilted 1 to 4 degrees):
  613 of 613 = 100.0%, all at the right spot (587 before), no extra
  words. Started at 96.2%.
* scanned_plan.pdf (34 x 22 in, 200 DPI JPEG): 137 of 145 = 94.5%, all
  137 at the right spot (130 before), 6 extra words, 2 unsure spots (line
  art). Started at 82.1%. Every setting tried misses the same
  8 words, also on 400 and 600 DPI scans of the same sheet: the sample
  draws each station's tick mark through the second digit of its
  sideways 7-point label, which makes 5 and 8 look like 6 (16+00.00 is
  read for 15+00.00 and 18+00.00, 16+50.00 for 15+50.00) and 11 like
  "1/1"; and the "EXAMPLE CREEK" label is drawn across the 12+00.00
  label, so the two are read as one jumble.
* plan_outlined.pdf (letters drawn as lines): 50 of 72 = 69.4%, which is
  every word drawn: the sample never draws its last four labels (11
  words a page that truth.json lists), so 69.4% is the most possible.
  49 at the right spot (46 before); the other is a "2" whose end the
  reader's box cuts off (see Known gaps).
* A plan sheet in thin drafted letters the script makes, with stations and
  notes running up and down the page: 53 of 53 = 100.0%, no extra words,
  52 at the right spot (the other is the lone dash of "PLOT SCALE - 1:24",
  the approximate run).
Tried on the three sample files, and kept: tiles of 2000 with 200 overlap
(1600 with 400: same on the forms, 4 plan words fewer, half again as
slow; 600 overlap: 4 plan words fewer), reading at 300 DPI (the 300
DPI forms read at 400: 1 word fewer; the 200 DPI plan read at 200 or
400: 4 fewer), no sharpening (1 plan word
fewer) or contrast stretching (same words, 9 more extra), MIN_CONFIDENCE
0.6 (0.5 to 0.9 found the same true words here, and 0.7 or more one
extra plan word fewer; every true run was read at 0.958 or more, and a
higher bar would lose faint or handwritten words that search-based
redaction needs, where a missed word matters more than an extra one).
DPI_CAP 300 (fix round 3, ruling R57): 12 made-up scans of part of a
plan sheet made at 200, 300, 400 and 600 DPI, light to very dirty (924
words), read 891 right at 300; read at their own 400 or 600 they found no
more and took 1.4 to 4 times as long. 4 and 5 point print (Helvetica,
Times and Courier, 51 words each) on a 600 DPI scan read whole at 300, as
at 450 and 600, so small lettering is no reason to read sharper.
Time per page through OcrWorker on the PC this was built on: a letter
page at 300 DPI 24 to 36 s, a 34 x 22 in sheet at 300 DPI about 60 s,
one page at a time. The second look for sideways lettering makes a sheet
that has some take about 1.6 times as long (two real plan sheets, 26 s to
43 and 40 to 65, in the same process) and a page scanned sideways twice as
long; a form with no sideways text takes no longer.

Requirements: PyMuPDF, numpy, opencv-python-headless (cv2) and, for
reading, rapidocr with onnxruntime and Pillow (through
photo_text_reader); python-docx for Save words to Word. RapidOCR fetches
its reading files from the internet once, the first time.

Known gaps:
* The words of a run in approximate_spots are only about where they
  belong: off by up to 6 points in Helvetica or Times print and 16 in
  Courier (about 3 letters), which can miss a short word altogether.
* A misread run can, rarely, be split to fit the wrong words without being
  marked approximate: 8 of 2,500 readings damaged on purpose, 6 of them
  with a word added that isn't on the page; and 2 of 1,600 runs read right,
  in two typefaces unlike the ones the widths are from, were split wrong.
* A single sideways letter or digit standing alone (the "A" of a dimension
  line) is not read, since single strokes of a drawing look like letters
  too. A sideways label read whole but wrong as the page stands stays
  wrong.
* A word can be no taller, and its run no longer, than the reader's box,
  which now and then cuts into the print: in 29 of 5,016 words under 90%
  of the ink was inside it, mostly tails below the line (g, p, y and
  commas, up to a third of the line's height, worst in bold Courier), and
  2 of 1,310 runs lost the end of their last letter (an eighth of the
  line's height at most). So a redaction box taken from a search hit on a
  read page needs a little room all round, most of all below.
* Where tiles overlap, a word of a run whose places aren't known can come
  out twice (1 or 2 lines in 1,000), so a count of hits may be one too
  high. Where they are known this didn't happen in 15,000 lines.
* Reading order puts runs in rows, top to bottom and left to right, so
  two columns of text side by side come out row by row, mixed.
* Text that is curved, or turned between about 10 and 80 degrees, is
  read poorly (RapidOCR reads level, sideways and upside-down runs).
"""
import sys

sys.dont_write_bytecode = True

import errno
import importlib.util
import math
import multiprocessing
import os
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

# PyMuPDF and ONNX Runtime need Microsoft's C++ files, which a new PC may not have.
# PySide6 brings a copy, and they find it once PySide6 is loaded. In the window it is;
# the reader process starts with this module and has only this line.
import PySide6.QtCore  # noqa: F401  (must stay above pymupdf)

import cv2
import numpy as np
import pymupdf

# The same hidden-text test that page_kind uses (Task 6, ruling R25), so a
# page counts as already read here exactly when it counts as a hidden
# layer there (ruling R28).
from pdf_editor_scan import _hidden_text, page_picture

TILE = 2000            # pixels; RapidOCR shrinks anything longer than 2000
OVERLAP = 200          # pixels; neighboring tiles share at least this much
EDGE = 4               # pixels; a run this close to a tile's inner edge may be cut
COVERED = 0.9          # a run this much inside one that isn't on its line is a piece of it
PIECE_SLACK = 0.3      # line heights a piece may reach past the run it is part of, along the line
SAME_SPOT = 0.5        # a run read again this much inside a spot is that spot's; writing
                       # nobody could read this much under a read run was read there
LOOK_AGAIN_MARGIN = 50     # pixels of room round a run that is read again
MIN_CONFIDENCE = 0.6   # runs read less surely than this are not placed
DPI_FLOOR = 300        # scans are read at least this sharp ...
DPI_CAP = 300          # ... and at most this sharp (from a copy; ruling R57)
DRAWING_DPI = 300      # pages with no scan picture

# Dashes of drawn lines read as words (fix round 3, finding F): on a drawing the
# reader reads each dash of a dashed line, and each stroke of hatching, on its
# own, as "1", "l", "/", "-" or the Chinese "一".
STROKES = frozenset("1lI|!/\\-‐‑‒–—―_~.,·•:;'\"`")
BARS = 2               # a stroke with this many more bars carrying on from it is a drawn line's
BAR_PLAIN = 1.2        # a bar's widest place over its usual width, at most (the flag of a "1" is more)
BAR_FULL = 0.8         # the share of a bar's length times its width that is ink, at least
BAR_GAP = 1.5          # lengths; the bars of a dashed line are no farther apart, end to end
BAR_BEND = 0.8         # the cosine of the most a dashed curve turns from one dash to the next
BAR_LONGEST = 4        # times; a long dash among short ones may be this much longer
BAR_BESIDE = 2.0       # lengths; the strokes of hatching are no farther apart, side by side
ROW_FIT = 0.2          # lengths; a bar whose top and foot meet a letter's this closely is writing
ROW_REACH = 60         # line heights; how far along the row that letter may be
STROKE_ROW = 6         # line heights; a sideways stroke with writing this near along its line is writing

# Sideways lettering, read again turned level (fix round 3, finding D; _read_sideways)
LEVEL_SURE = 0.9       # a level run read this surely is painted out before the page is turned
LEVEL_WIDTH = 0.4      # line heights a character; a narrower run isn't level writing
SIDEWAYS_SURE = 0.9    # how surely a turned run must be read, or as surely as what it replaces
LETTER_SIZES = (12, 120)   # pixels; how tall the letters of a sideways label may be
LETTERS_APART = 0.8    # letter heights; letters of one label are no farther apart than this
INK_STEP = 25          # gray levels; ink is this much darker than the paper round it
FEW_LETTERS = 3        # a run this short must also look like letters lying on their side
SPARSE = 2.5           # line heights a character; a run with fewer letters than this isn't a word

# Finding where each word of a run is (word_places). Sizes are in line heights
# (the strip's height) or in ems (the type size). Measured on made-up pages in
# 22 typefaces and on the score pages; see the module docstring.
INK_SHARE = 0.4        # ink is at least this far from the paper's shade toward the print's
RULE_LENGTH = 1.2      # line heights; a level stroke this long is a rule, not a letter
WORD_MARGIN = 0.1      # line heights of room given to each side of a word
WIDTH_FONTS = ("helv", "hebo", "tiro", "tibo", "cour")   # whose letter widths are tried ...
TYPE_SIZES = np.geomspace(0.5, 1.35, 27)                 # ... at these sizes, in line heights
WIDTH_SLACK = (0.12, 0.14)  # a word may be off its width by this many ems, plus this share of it
WIDEST_FIT = 0.45      # how far off the words may be together (root mean square, as a share of
SEARCHED_FIT = 0.35    # that slack): split at the widest gaps; split at other gaps
LETTER_GAP = 0.4       # ems; a wider gap than this inside a word means the words are wrong ...
CLEAR_GAP = (1.75, 0.5)    # ... or than this many ems (the second figure) when the gaps between
                       # words are this many times as wide: the "11" of thin drafted letters
GAP_RATIO = 0.5        # the narrowest gap between words over the widest inside one, at least
WORD_GAP = 2.0         # the narrowest gap between words over the middle gap inside them, at least
SWALLOWED = (0.8, 1.2) # a gap inside a word this share of the narrowest one between words or
                       # wider is at most this many times the widest its letters leave
MARK_SIZE = 0.5        # stroke widths squared; a smaller piece of ink is a speck unless big
                       # enough anyway, a larger one as dark as the print is a mark (" . ,)
SIDE = 0.15            # line heights; a stroke this thin at a strip's end may be a box's side
SLIVER = 0.25          # line heights; a piece this narrow cut by a strip's end may be a sliver
                       # of the next word (a wider one only if a gap between words parts it)

PAGE_BREAK_LINE = "-" * 40
NO_WORDS = "No words on this page."
ALREADY_SEARCHABLE = "This page already has searchable text, so its words weren't added again."

# RapidOCR's reading files that photo_text_reader.Reader uses: the PP-OCRv5
# finder and English reader, and the PP-OCRv6 second reader (rapidocr 3.10).
MODEL_FILES = ("ch_PP-OCRv5_det_mobile.onnx", "en_PP-OCRv5_rec_mobile.onnx",
               "PP-OCRv6_rec_small.onnx")

UNREADABLE = "This page couldn't be read."
NO_MEMORY = ("This page couldn't be read, because the computer ran out of memory. "
             "Close other programs and try again.")
CRASHED = ("The text reader stopped while reading this page, so it was skipped. "
           "Click Make searchable again to read it.")
NO_READER = ("The text reader couldn't start. It needs RapidOCR and its reading files, "
             "which are downloaded from the internet the first time. Check the internet "
             "connection, then start this program again.")


@dataclass
class Word:
    """One run of words the reader read (often a whole line, sometimes one word).

    text: what was read. quad: its four corners in page pixels (the page
    drawn as shown, at the DPI it was read at), in the order the reader
    gives them: top-left, top-right, bottom-right, bottom-left of the box
    as it sits on the page (not as the words run). confidence: 0 to 1.
    turn: how the words lie: 0 level, 90 running up the page, 270 running
    down, 180 upside down. places: where each word of text.split() is, as
    (start, end) shares of the run's length as the words run, measured in
    the picture (word_places); None when that couldn't be told, and () for
    words cut out of such a run (_cut), whose box is itself only about right.
    """
    text: str
    quad: tuple
    confidence: float
    turn: int
    places: tuple | None = None

    @property
    def placed_exactly(self) -> bool:
        """Whether it is known where each of the run's words is (a single
        word has the whole run, unless it was cut out by guess)."""
        count = len(self.text.split())
        return len(self.places) == count if self.places is not None else count < 2


class OcrError(Exception):
    """A page couldn't be read; the message says why in a plain sentence."""


class SaveWordsError(Exception):
    """The words couldn't be saved; the message says why in a plain sentence."""


# ------------------------------------------------------------ setup

def models_present() -> bool:
    """Whether RapidOCR and its reading files are on this PC (so reading
    won't need to download anything)."""
    try:
        spec = importlib.util.find_spec("rapidocr")
    except (ImportError, ValueError):
        return False
    if spec is None or not spec.origin:
        return False
    folder = Path(spec.origin).parent / "models"
    return all((folder / name).is_file() for name in MODEL_FILES)


def make_reader():
    """A loaded photo_text_reader.Reader (Tesseract not used: read_best
    doesn't use it, and it may not be installed)."""
    from photo_text_reader import Reader
    reader = Reader(use_tesseract=False)
    reader.warm_up()
    return reader


def ocr_dpi(page) -> int:
    """How sharp to draw the page for reading: the scan picture's own DPI,
    at least DPI_FLOOR and at most DPI_CAP (both 300: every scan is read
    from a 300 DPI copy); DRAWING_DPI with no scan picture."""
    picture = page_picture(page)
    if picture is None:
        return DRAWING_DPI
    return int(min(DPI_CAP, max(DPI_FLOOR, picture.dpi)))


def page_png(page, dpi: int | None = None) -> tuple[bytes, int]:
    """The page as shown (markups left out), as a gray PNG for the reader,
    and the DPI it was drawn at (ocr_dpi unless given). The PNG is packed
    lightly (OpenCV's level 1): 4 to 5 times faster than PyMuPDF's own
    PNG, about the same size. A 34 x 22 in sheet still takes about 1.5 s
    at 300 DPI and 6 s at 600 (a 90 MB PNG), so call this away from the
    window's thread."""
    dpi = dpi or ocr_dpi(page)
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False, annots=False)
    pixels = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    ok, data = cv2.imencode(".png", pixels, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise OcrError(UNREADABLE)
    return data.tobytes(), dpi


# ------------------------------------------------------------ tiles

def _spans(length: int, tile: int, overlap: int) -> list[tuple[int, int]]:
    """Start and end of each tile along one side, spread evenly."""
    if length <= tile:
        return [(0, length)]
    count = math.ceil((length - overlap) / (tile - overlap))
    room = length - tile
    return [(k * room // (count - 1), k * room // (count - 1) + tile) for k in range(count)]


def tile_rects(width_px: int, height_px: int, tile: int = TILE,
               overlap: int = OVERLAP) -> list[pymupdf.IRect]:
    """Tiles no bigger than tile x tile that cover the picture, neighbors
    sharing at least `overlap` pixels; row by row, left to right."""
    if tile <= 0 or not 0 <= overlap < tile:
        raise ValueError("the overlap must be smaller than the tile")
    columns = _spans(int(width_px), tile, overlap)
    rows = _spans(int(height_px), tile, overlap)
    return [pymupdf.IRect(x0, y0, x1, y1) for y0, y1 in rows for x0, x1 in columns]


def _box(word: Word) -> pymupdf.Rect:
    xs = [point[0] for point in word.quad]
    ys = [point[1] for point in word.quad]
    return pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))


def _area(rect: pymupdf.Rect) -> float:
    return max(rect.width, 0.0) * max(rect.height, 0.0)


# Which of a Word's corners (top-left, top-right, bottom-right, bottom-left of
# the box as it sits) are, as the words run, its start-top, end-top,
# end-bottom and start-bottom corners.
_READING_CORNERS = {0: (0, 1, 2, 3), 90: (3, 0, 1, 2), 180: (2, 3, 0, 1), 270: (1, 2, 3, 0)}


class _Run:
    """A Word's shape for comparing: its box, its four corners as a polygon
    (on a crooked scan the boxes of neighboring lines overlap, their
    corners don't), its area, its length along the words and height, and
    the way the words run (`along`, a unit vector in page pixels) and the
    way down the letters (`down`)."""

    def __init__(self, word: Word):
        self.word = word
        self.box = _box(word)
        corners = np.array(word.quad, np.float64).reshape(-1, 2)
        self.polygon = cv2.convexHull(corners.astype(np.float32))
        self.area = max(float(cv2.contourArea(self.polygon)), 1e-6)
        if len(corners) != 4:
            corners = np.array([self.box.tl, self.box.tr, self.box.br, self.box.bl], np.float64)
        order = _READING_CORNERS.get(word.turn % 360, _READING_CORNERS[0])
        self.corners = tuple(corners[index] for index in order)   # start-top, end-top, ...
        start_top, end_top, end_bottom, start_bottom = self.corners
        along = ((end_top - start_top) + (end_bottom - start_bottom)) / 2
        down = ((start_bottom - start_top) + (end_bottom - end_top)) / 2
        self.length = max(float(np.linalg.norm(along)), 1e-6)
        self.height = max(float(np.linalg.norm(down)), 1e-6)
        self.along = along / self.length
        self.down = down / self.height
        self.middle = corners.mean(axis=0)
        self.sure = word.confidence >= MIN_CONFIDENCE
        self.read = bool(word.text.strip())        # False: writing found but not read

    def common(self, other: "_Run") -> float:
        """The area the two runs' corners share."""
        if not self.box.intersects(other.box):
            return 0.0
        area, _ = cv2.intersectConvexConvex(self.polygon, other.polygon)
        return max(float(area), 0.0)

    def span(self, axis) -> tuple[float, float]:
        """Where the run starts and ends, measured along `axis`."""
        start_top, end_top, end_bottom, start_bottom = self.corners
        start = float(np.dot((start_top + start_bottom) / 2, axis))
        end = float(np.dot((end_top + end_bottom) / 2, axis))
        return (start, end) if start <= end else (end, start)


def _split_edges(found, page: pymupdf.IRect | None = None):
    """(runs clear of every tile's inner edges, runs within EDGE pixels of
    one). An inner edge is one not on the page's own edge (the page is the
    tiles' outline unless given)."""
    if not found:
        return [], []
    if page is None:
        page = pymupdf.IRect(found[0][0])
        for rect, _ in found[1:]:
            page |= pymupdf.IRect(rect)
    clear, cut = [], []
    for rect, words in found:
        rect = pymupdf.IRect(rect)
        for word in words:
            box = _box(word)
            near = ((rect.x0 > page.x0 and box.x0 <= rect.x0 + EDGE) or
                    (rect.x1 < page.x1 and box.x1 >= rect.x1 - EDGE) or
                    (rect.y0 > page.y0 and box.y0 <= rect.y0 + EDGE) or
                    (rect.y1 < page.y1 and box.y1 >= rect.y1 - EDGE))
            (cut if near else clear).append(word)
    return clear, cut


class _Grid:
    """Runs filed by where they are, to find the ones near a run quickly."""

    CELL = 256.0

    def __init__(self, runs=()):
        self.cells: dict[tuple[int, int], list] = {}
        for run in runs:
            self.add(run)

    def _cells(self, box):
        cell = self.CELL
        for gx in range(int(box.x0 // cell), int(box.x1 // cell) + 1):
            for gy in range(int(box.y0 // cell), int(box.y1 // cell) + 1):
                yield gx, gy

    def add(self, run) -> None:
        for key in self._cells(run.box):
            self.cells.setdefault(key, []).append(run)

    def near(self, run) -> list:
        """The filed runs whose boxes touch this run's box (itself left out)."""
        found, seen = [], {id(run)}
        grown = run.box + (-1, -1, 1, 1)
        for key in self._cells(run.box):
            for other in self.cells.get(key, ()):
                if id(other) not in seen and grown.intersects(other.box):
                    seen.add(id(other))
                    found.append(other)
        return found


def _same_way(one: _Run, two: _Run) -> bool:
    """Whether the words of two runs run the same way."""
    return one.word.turn % 360 == two.word.turn % 360 and float(np.dot(one.along, two.along)) >= 0.9


def _same_line(one: _Run, two: _Run) -> bool:
    """Whether two runs lie on one line of writing: running the same way, of
    about the same height, their middles less than half a line apart across it."""
    if not _same_way(one, two):
        return False
    if not 0.5 <= one.height / two.height <= 2.0:
        return False
    across = abs(float(np.dot(two.middle - one.middle, one.down)))
    return across <= 0.5 * max(one.height, two.height)


def _inside(small: _Run, big: _Run) -> bool:
    """Whether `small` lies (almost) wholly inside `big`. Where both run the
    same way, small's stretch of the line must be within big's, give or take
    PIECE_SLACK line heights at each end: 90% of a long run's area can be
    inside big and the other 10% still be a word big doesn't hold ("of" at
    the end of a line of notes). Runs that aren't on one line must share
    COVERED of small's corners' area too. (Writing nobody could read has no
    words to lose: SAME_SPOT of its area is enough.)"""
    if not small.read:
        return small.common(big) >= SAME_SPOT * small.area
    if _same_way(small, big):
        start, end = small.span(big.along)
        big_start, big_end = big.span(big.along)
        slack = PIECE_SLACK * max(small.height, big.height)
        if start < big_start - slack or end > big_end + slack:
            return False
        if _same_line(small, big):
            return True
    return small.common(big) >= COVERED * small.area


def _stands_for(big: _Run, small: _Run, rank: dict) -> bool:
    """Whether keeping `big` keeps every word of `small`, so small can go: it
    is a piece of big, or the same run read again less surely. A run read
    less surely than MIN_CONFIDENCE never stands for a surer one (it isn't
    placed), and writing found but not read never stands for words."""
    if (small.sure and not big.sure) or (small.read and not big.read):
        return False
    if not _inside(small, big):
        return False
    if _inside(big, small):              # the same run read twice: the surer stays
        return (big.word.confidence, -rank[id(big)]) > (small.word.confidence, -rank[id(small)])
    return True


def _word_layout(run: _Run) -> list[tuple[str, float, float]]:
    """[(word, start, end)]: where each word of the run lies along its line,
    measured along run.along: its measured place (Word.places), or where
    Helvetica's letter widths put it when that isn't known."""
    text = run.word.text
    if not text.strip():
        return []
    if run.word.places and run.word.placed_exactly:
        start, end = run.span(run.along)
        return [(word, start + a * (end - start), start + b * (end - start))
                for word, (a, b) in zip(text.split(), run.word.places)]
    widths = list(_helvetica().char_lengths(text, 1.0))
    if sum(widths) <= 0:
        widths = [1.0] * len(text)
    edges = [0.0]
    for width in widths:
        edges.append(edges[-1] + width)
    start, end = run.span(run.along)
    scale = (end - start) / edges[-1]
    layout, k = [], 0
    for word in text.split(" "):
        if word:
            layout.append((word, start + edges[k] * scale, start + edges[k + len(word)] * scale))
        k += len(word) + 1
    return layout


def _plain(words) -> tuple[str, ...]:
    return tuple("".join(char for char in word.casefold() if char.isalnum()) for word in words)


def _cut(run: _Run, layout, start: float, end: float) -> _Run:
    """A new run of the given words, its corners cut from run's at the given
    points along its line, and its words' places with them."""
    run_start, run_end = run.span(run.along)
    share0 = (start - run_start) / (run_end - run_start)
    share1 = (end - run_start) / (run_end - run_start)
    start_top, end_top, end_bottom, start_bottom = run.corners
    reading = (start_top + share0 * (end_top - start_top),
               start_top + share1 * (end_top - start_top),
               start_bottom + share1 * (end_bottom - start_bottom),
               start_bottom + share0 * (end_bottom - start_bottom))
    quad = [None] * 4
    for slot, point in zip(_READING_CORNERS.get(run.word.turn % 360, _READING_CORNERS[0]), reading):
        quad[slot] = (float(point[0]), float(point[1]))
    word = run.word
    places = ()
    if word.places and word.placed_exactly:
        places = tuple(tuple(min(1.0, max(0.0, (at - start) / (end - start))) for at in (a, b))
                       for _, a, b in layout)
    return _Run(Word(" ".join(text for text, _, _ in layout), tuple(quad), word.confidence, word.turn,
                     places))


def _trim(piece: _Run, kept: _Run) -> list[_Run]:
    """What of `piece` isn't read already by `kept`, a run on the same line
    that shares part of it (a neighboring tile cut the line in a different
    gap between words): the words of piece whose middles lie outside kept's
    stretch of the line, as up to two runs (before kept, after it), cut at
    the gaps between words. Where the words' places are only guessed and the
    words at the edge of kept's stretch are the same in both readings, the
    cut follows the words. Returns [piece] when they share no words, [] when
    kept holds them all."""
    if not piece.box.intersects(kept.box) or not _same_line(piece, kept):
        return [piece]
    start, end = piece.span(piece.along)
    kept_start, kept_end = kept.span(piece.along)
    if kept_end <= start or kept_start >= end:
        return [piece]
    layout = _word_layout(piece)
    if not layout:                       # writing nobody could read: drop it where kept is
        shared = min(kept_end, end) - max(kept_start, start)
        return [] if shared >= SAME_SPOT * (end - start) else [piece]
    within = [kept_start <= (a + b) / 2 <= kept_end for _, a, b in layout]
    if not any(within):
        return [piece]
    first = within.index(True)
    last = len(within) - 1 - within[::-1].index(True)
    words, kept_words = [text for text, _, _ in layout], kept.word.text.split()
    measured = bool(piece.word.places) and piece.word.placed_exactly
    if measured:
        pass                                          # where the words are settles it
    elif first == 0 and last < len(words) - 1:        # kept holds the start of piece
        for count in (last + 1, last, last + 2):
            if 1 <= count <= min(len(words), len(kept_words)) and \
                    _plain(words[:count]) == _plain(kept_words[-count:]):
                last = count - 1
                break
    elif first > 0 and last == len(words) - 1:        # kept holds the end of piece
        for count in (len(words) - first, len(words) - first - 1, len(words) - first + 1):
            if 1 <= count <= min(len(words), len(kept_words)) and \
                    _plain(words[-count:]) == _plain(kept_words[:count]):
                first = len(words) - count
                break
    parts = []
    if first > 0:
        cut = min((layout[first - 1][2] + layout[first][1]) / 2, kept_start)
        if measured:                                  # never through the word before it
            cut = max(cut, layout[first - 1][2])
        elif cut - start < 1:
            cut = (layout[first - 1][2] + layout[first][1]) / 2
        parts.append(_cut(piece, layout[:first], start, cut))
    if last < len(layout) - 1:
        cut = max((layout[last][2] + layout[last + 1][1]) / 2, kept_end)
        if measured:
            cut = min(cut, layout[last + 1][1])
        elif end - cut < 1:
            cut = (layout[last][2] + layout[last + 1][1]) / 2
        parts.append(_cut(piece, layout[last + 1:], cut, end))
    return parts


def _drop_repeats(words: list[Word]) -> list[Word]:
    """Each word once, where tiles overlap and read the same writing.

    1. A run that lies (almost) wholly inside another (its stretch of the
       line within the other's, see _inside) is a piece of it: a tile
       that saw the line cut in a gap between words. It goes, the whole run
       stays. Two runs each inside the other are one run read twice: the
       surer reading stays. A run only goes for one that is kept (a run
       that goes never takes another with it), and never for an unsure run
       (below MIN_CONFIDENCE, so not placed) unless it is unsure too.
    2. Runs on the same line that share only part of it (each tile cut the
       line in a different gap) both stay, the surer one whole and the
       other cut at the gaps between words to the words the surer one
       doesn't hold. Runs that overlap but lie on different lines (a
       sideways label across a level one, neighboring lines of a crooked
       scan) both stay whole."""
    runs = [_Run(word) for word in words]
    order = sorted(runs, key=lambda run: (not run.sure, not run.read, -run.area,
                                          -run.word.confidence))
    rank = {id(run): k for k, run in enumerate(order)}
    grid = _Grid(runs)
    kept: set[int] = set()
    for run in order:
        if not any(id(other) in kept and _stands_for(other, run, rank) for other in grid.near(run)):
            kept.add(id(run))
    for run in reversed(order):          # a kept run that a later-kept run stands for
        if id(run) in kept and any(id(other) in kept and _stands_for(other, run, rank)
                                   for other in grid.near(run)):
            kept.discard(id(run))
    for run in order:                    # nothing goes unless a kept run stands for it
        if id(run) not in kept and not any(id(other) in kept and _stands_for(other, run, rank)
                                           for other in grid.near(run)):
            kept.add(id(run))
    final: list[_Run] = []
    placed = _Grid()
    for run in sorted((run for run in order if id(run) in kept),
                      key=lambda run: (not run.sure, not run.read, -run.word.confidence,
                                       -run.length, rank[id(run)])):
        parts = [run]
        for other in placed.near(run):
            parts = [part for piece in parts for part in _trim(piece, other)]
            if not parts:
                break
        for part in parts:
            final.append(part)
            placed.add(part)
    final.sort(key=lambda run: (run.box.y0, run.box.x0))
    return [run.word for run in final]


def merge_tiles(found: list[tuple[pymupdf.IRect, list[Word]]]) -> list[Word]:
    """The runs read in all the tiles (each in page pixels), each once:
    runs within EDGE pixels of a tile's inner edge are dropped (the
    neighbor sees them whole), then repeats are dropped (see _drop_repeats)."""
    clear, _ = _split_edges(found)
    return _drop_repeats(clear)


def _covered(piece: _Run, kept: list[_Run]) -> bool:
    """Whether runs kept from other tiles hold all of a cut piece (one of
    them, or several between them), so nothing in it needs reading again."""
    if not piece.read:
        return any(piece.common(run) >= COVERED * piece.area for run in kept)
    if any(_inside(piece, run) for run in kept):
        return True
    spans = [run.span(piece.along) for run in kept if _same_line(piece, run)]
    return all(any(start <= (a + b) / 2 <= end for start, end in spans)
               for _, a, b in _word_layout(piece))


def _along_the_row(spot: pymupdf.Rect, kept: list[_Run]) -> pymupdf.Rect:
    """The spot grown along its row (its column, for sideways words) by the
    kept runs within a line height of it: the reader joins words that close
    into one run, so a window holding only part of the row would see the run
    cut again at its edge.

    Each run is taken in once and then never looked at again: PyMuPDF keeps
    a Rect's corners as 4-byte floats, so `spot | box` can fall short of
    containing box by a hair, and waiting for spot.contains(box) could go on
    for ever. Every pass takes in at least one new run or is the last."""
    taken: set[int] = set()
    grown = True
    while grown:
        grown = False
        for number, run in enumerate(kept):
            if number in taken:
                continue
            box = run.box
            if spot.contains(box):
                taken.add(number)
                continue
            reach = run.height
            if run.word.turn % 180 == 90:          # sideways: a column
                shared = min(box.x1, spot.x1) - max(box.x0, spot.x0)
                near = box.y0 <= spot.y1 + reach and box.y1 >= spot.y0 - reach
                same = shared >= 0.5 * box.width
            else:
                shared = min(box.y1, spot.y1) - max(box.y0, spot.y0)
                near = box.x0 <= spot.x1 + reach and box.x1 >= spot.x0 - reach
                same = shared >= 0.5 * box.height
            if near and same:
                spot = spot | box
                taken.add(number)
                grown = True
    return spot


def _look_again_windows(lost: list[_Run], kept: list[_Run], page: pymupdf.IRect, tile: int):
    """[(window, [spots])]: windows centered on runs that no tile saw whole.
    A spot is the cut pieces of one run (they overlap in the strip two
    tiles share) plus the kept runs next to it along its row (the rest of
    the line, read in pieces elsewhere), so the window reaches the whole
    run. Windows are at least tile-sized, so the reader sees the words at
    their usual scale; a run longer than a tile gets a longer window."""
    boxes = [run.box for run in lost]
    group = list(range(len(boxes)))

    def root(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if boxes[i].intersects(boxes[j] + (-1, -1, 1, 1)):
                group[root(i)] = root(j)
    spots: dict[int, pymupdf.Rect] = {}
    for i, box in enumerate(boxes):
        spots[root(i)] = spots[root(i)] | box if root(i) in spots else pymupdf.Rect(box)
    for key, spot in spots.items():
        spots[key] = _along_the_row(spot, kept)
    windows = []
    margin = LOOK_AGAIN_MARGIN
    for spot in sorted(spots.values(), key=lambda rect: (rect.y0, rect.x0)):
        need = (spot + (-margin, -margin, margin, margin)) & pymupdf.Rect(page)
        for window, members in windows:
            if pymupdf.Rect(window).contains(need):
                members.append(spot)
                break
        else:
            width = min(page.width, max(tile, math.ceil(need.width)))
            height = min(page.height, max(tile, math.ceil(need.height)))
            middle = spot.tl + (spot.br - spot.tl) / 2
            x0 = int(min(max(page.x0, round(middle.x - width / 2)), page.x1 - width))
            y0 = int(min(max(page.y0, round(middle.y - height / 2)), page.y1 - height))
            windows.append((pymupdf.IRect(x0, y0, x0 + width, y0 + height), [spot]))
    return windows


def read_regions(read_region, width_px: int, height_px: int, tile: int = TILE,
                 overlap: int = OVERLAP) -> list[Word]:
    """Read a page tile by tile. read_region(IRect) reads that part of the
    page and returns its runs in page pixels. Runs cut in every tile that
    holds them are read again in a window centered on them."""
    page = pymupdf.IRect(0, 0, int(width_px), int(height_px))
    found = [(rect, list(read_region(rect)))
             for rect in tile_rects(width_px, height_px, tile, overlap)]
    clear, cut = _split_edges(found, page)
    kept = _drop_repeats(clear)
    kept_runs = [_Run(word) for word in kept]
    lost = [run for run in map(_Run, cut) if not _covered(run, kept_runs)]
    if not lost:
        return kept
    for window, spots in _look_again_windows(lost, kept_runs, page, tile):
        again, _ = _split_edges([(window, list(read_region(window)))], page)
        for word in again:
            box = _box(word)
            if any(_area(box & spot) >= SAME_SPOT * max(_area(box), 1e-6) for spot in spots):
                kept.append(word)
        kept = _drop_repeats(kept)
    return kept


def _word_from_piece(piece, dx: int, dy: int) -> Word:
    quad = piece.quad
    if not quad:                   # only Tesseract's pieces lack corners
        left, top, right, bottom = piece.box
        quad = ((left, top), (right, top), (right, bottom), (left, bottom))
    return Word(" ".join(str(piece.text).split()),
                tuple((float(x) + dx, float(y) + dy) for x, y in quad),
                float(piece.confidence), int(piece.turn) % 360, getattr(piece, "places", None))


def _unread(quad, strip, scale: float):
    """A patch of writing neither reader read (photo_text_reader leaves out
    readings below its own 0.5): no text, confidence 0, so it is never
    placed but unsure_spots reports it."""
    corners = tuple((float(x) / scale, float(y) / scale) for x, y in np.asarray(quad, float))
    xs, ys = [x for x, _ in corners], [y for _, y in corners]
    height, width = np.asarray(strip).shape[:2]
    return SimpleNamespace(text="", confidence=0.0, box=(min(xs), min(ys), max(xs), max(ys)),
                           turn=90 if height > 1.5 * width else 0, quad=corners)


def _tile_readings(reader, picture, longest: int, level_only: bool = False) -> tuple[dict, dict]:
    """Both readers' readings of each patch of writing in one tile:
    ({patch number: Piece} from the English reader, the same from the
    second reader), as Reader.read_best gets them before it keeps the more
    confident. Each Piece also gets `places`, where its words are in the
    patch (word_places). A patch neither reader read is in the first, with
    no text (see _unread). level_only leaves out patches standing on end.
    A Reader without those parts gives read_best's choice alone, its words'
    places not known."""
    from photo_text_reader import shrunk, upright
    try:
        engines = reader._engines()
        find, read = reader.find_patches, reader.read_patches
    except AttributeError:
        return dict(enumerate(reader.read_best(picture, longest))), {}
    picture = upright(picture)
    small, scale = shrunk(picture, longest)
    patches = find(small)
    if level_only:
        patches = [(quad, strip) for quad, strip in patches if strip.shape[0] <= 1.5 * strip.shape[1]]
    _, english, second = engines
    first = read(patches, english, scale, "rapid", by_patch=True)
    other = read(patches, second, scale, "rapid6", by_patch=True)
    for index, (quad, strip) in enumerate(patches):
        for piece in (first.get(index), other.get(index)):
            if piece is not None:
                piece.places = word_places(strip, str(piece.text), int(piece.turn))
        if index not in first and index not in other:
            first[index] = _unread(quad, strip, scale)
    return first, other


def _letters(text: str) -> str:
    """The text's letters without spaces, full-width forms folded ("：" as ":")."""
    return "".join(unicodedata.normalize("NFKC", text).split())


def _undoubled(text: str) -> str:
    """The text with each run of one repeated character cut to one ("11" to "1")."""
    return "".join(char for k, char in enumerate(text) if k == 0 or char != text[k - 1])


def _choose(first: dict, other: dict) -> list:
    """One reading per patch: the more confident (as read_best keeps), except
    where the two readings differ in a way a reader nearly always gets wrong
    in one direction only:
    * only in spaces: the one with more spaces wins. Readers often run two
      words together ("Name:Jordan") but hardly ever split a word.
    * only in a doubled character: the one with the double wins. These
      readers spell out a line by merging repeated guesses, so "11" can come
      out as "1", but a lone "1" hardly ever comes out as "11".
    Full-width forms count as their plain forms when comparing."""
    chosen = []
    for index in sorted(set(first) | set(other)):
        one, two = first.get(index), other.get(index)
        if one is None or two is None:
            chosen.append(one or two)
            continue
        letters_one, letters_two = _letters(one.text), _letters(two.text)
        if letters_one == letters_two and len(one.text.split()) != len(two.text.split()):
            chosen.append(one if len(one.text.split()) > len(two.text.split()) else two)
        elif (len(letters_one) != len(letters_two)
              and _undoubled(letters_one) == _undoubled(letters_two)):
            chosen.append(one if len(letters_one) > len(letters_two) else two)
        else:
            chosen.append(max((one, two), key=lambda piece: piece.confidence))
    return chosen


def _foreign(char: str) -> bool:
    """A letter no English plan has (Chinese, Japanese, Korean, Arabic, ...)."""
    code = ord(char)
    return (code >= 0x2E80 and not 0xFF00 <= code <= 0xFFEF) or 0x0530 <= code < 0x1E00


def _strokes_only(word: Word) -> bool:
    """Whether a run is made of nothing but strokes, dots and foreign letters."""
    letters = _letters(word.text)
    return bool(letters) and all(char in STROKES or _foreign(char) for char in letters)


def _ink_bars(ink) -> SimpleNamespace:
    """Each connected piece of ink as the bar that fits it: `middle` (x, y),
    `way` (a unit vector along its long side), `length`, `width`, how `full`
    of ink that bar is (a straight stroke: near 1), its `area` in pixels, and
    the `labels` picture that numbers the pieces from 1."""
    count, labels = cv2.connectedComponents(ink.astype(np.uint8), connectivity=8)
    ys, xs = np.nonzero(labels)
    of = labels[ys, xs]
    area = np.bincount(of, minlength=count)[1:].astype(float)
    x = np.bincount(of, xs, count)[1:] / area
    y = np.bincount(of, ys, count)[1:] / area
    dx, dy = xs - x[of - 1], ys - y[of - 1]
    # A bar of length n has a spread (variance) of n * n / 12 along itself.
    xx = np.bincount(of, dx * dx, count)[1:] / area + 1 / 12
    yy = np.bincount(of, dy * dy, count)[1:] / area + 1 / 12
    xy = np.bincount(of, dx * dy, count)[1:] / area
    half, turn = (xx + yy) / 2, np.sqrt(((xx - yy) / 2) ** 2 + xy ** 2)
    angle = 0.5 * np.arctan2(2 * xy, xx - yy)
    length = np.sqrt(12 * (half + turn))
    width = np.sqrt(12 * np.maximum(half - turn, 1 / 12))
    return SimpleNamespace(labels=labels, area=area, middle=np.stack([x, y], axis=1),
                           way=np.stack([np.cos(angle), np.sin(angle)], axis=1),
                           length=length, width=width, full=area / (length * width))


def _cut_out(gray, x0, y0, x1, y1):
    """(the part of a gray picture inside these corners, its top-left corner)."""
    high, wide = gray.shape[:2]
    left, top = min(max(0, math.floor(x0)), wide), min(max(0, math.floor(y0)), high)
    right, bottom = max(left, min(wide, math.ceil(x1))), max(top, min(high, math.ceil(y1)))
    return gray[top:bottom, left:right], np.array([left, top], float)


def _widest_place(dark, piece, middle, way, peak) -> float:
    """How wide a piece of ink is at its widest place, over its usual width:
    near 1 for a dash, more for a "1" with a flag or a foot."""
    ys, xs = np.nonzero(cv2.dilate(piece.astype(np.uint8), np.ones((3, 3), np.uint8)))
    share = np.clip(dark[ys, xs] / peak, 0, 1)            # half-dark edges count half
    along = (xs - middle[0]) * way[0] + (ys - middle[1]) * way[1]
    along -= along.min()
    place = along.astype(int)
    part, count = along - place, int(place.max()) + 2
    widths = (np.bincount(place, share * (1 - part), count)
              + np.bincount(place + 1, share * part, count))
    widths = np.convolve(widths, [0.25, 0.5, 0.25], "same")
    widths = widths[widths >= 0.5 * np.median(widths[widths > 0.3 * widths.max()])]
    return float(widths.max() / np.median(widths))


def _plain_bar(gray, run: _Run) -> SimpleNamespace | None:
    """The longest stroke of a run, measured on the page picture, when every
    stroke of the run is a plain bar, as the dashes of a drawn line are. None
    when one isn't (a "1" with a flag or a foot) or no ink is there."""
    room = 6                                              # pixels round the run's box
    box = run.box
    patch, corner = _cut_out(gray, box.x0 - room, box.y0 - room, box.x1 + room, box.y1 + room)
    x0, y0 = np.maximum(0, (np.array([box.x0, box.y0]) - corner).astype(int))
    x1, y1 = (np.array([box.x1, box.y1]) - corner).astype(int)
    if min(patch.shape) < 3 or x1 < x0 or y1 < y0:
        return None
    paper = float(np.median(patch))
    dark = paper - patch.astype(np.float32)
    inner = dark[y0:y1 + 1, x0:x1 + 1]
    peak = float(np.percentile(inner, 99.5)) if inner.size else 0.0
    if peak < INK_STEP:
        return None
    ink = dark > peak / 2
    dark[ink.mean(axis=1) >= 0.95] = 0                    # a table's line through the patch
    dark[:, ink.mean(axis=0) >= 0.95] = 0
    ink = dark > peak / 2
    if not ink.any():
        return None
    bars = _ink_bars(ink)
    x, y = bars.middle.T
    own = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    if not own.any():
        return None
    own &= bars.area >= max(4, 0.15 * bars.area[own].max())        # not the specks
    own = np.nonzero(own)[0]
    if not len(own) or any(_widest_place(dark, bars.labels == k + 1, bars.middle[k], bars.way[k], peak)
                           > BAR_PLAIN for k in own):
        return None
    k = own[np.argmax(bars.length[own])]
    return SimpleNamespace(middle=bars.middle[k] + corner, way=bars.way[k], length=bars.length[k],
                           width=bars.width[k], paper=paper, level=peak / 2)


def _in_a_drawn_line(gray, bar, box) -> bool:
    """Whether BARS more bars of ink outside `box` carry on from this one: end
    to end (a dashed line, straight or curved) or side by side (hatching),
    with nothing but paper between one and the next."""
    reach = (BARS * (1 + BAR_GAP) + 1) * bar.length
    patch, corner = _cut_out(gray, *(bar.middle - reach), *(bar.middle + reach))
    ink = (bar.paper - patch.astype(np.float32)) > bar.level
    if not ink.any():
        return False
    bars = _ink_bars(ink)
    middle = bars.middle + corner
    elsewhere = ~((middle[:, 0] >= box.x0) & (middle[:, 0] <= box.x1)
                  & (middle[:, 1] >= box.y0) & (middle[:, 1] <= box.y1))
    alike = (elsewhere & (bars.full >= BAR_FULL)
             & (bars.width <= 2 * bar.width) & (bars.width >= 0.5 * bar.width))
    dot = bars.length < 1.8 * bars.width                  # a dot has no direction of its own

    def clear(start, end) -> bool:
        count = int(np.abs(end - start).max()) + 1
        spots = np.round(start + (end - start) * np.linspace(0, 1, count)[:, None] - corner).astype(int)
        inside = (spots >= 0).all(axis=1) & (spots[:, 0] < ink.shape[1]) & (spots[:, 1] < ink.shape[0])
        return not ink[spots[inside, 1], spots[inside, 0]].any()

    for beside in (False, True):
        found = 0
        for sign in (1, -1):
            at, way, length = bar.middle, bar.way if beside else bar.way * sign, bar.length
            while found < BARS:
                off = middle - at
                along, across = off @ way, off[:, 0] * way[1] - off[:, 1] * way[0]
                level, longer = np.abs(bars.way @ way), np.maximum(length, bars.length)
                if beside:
                    fits = (alike & (bars.length >= 0.5 * bar.length) & (bars.length <= 2 * bar.length)
                            & (np.abs(along) <= 0.5 * length) & (level >= 0.97)
                            & (sign * across > 1.5 * bar.width) & (sign * across <= BAR_BESIDE * longer))
                else:
                    fits = (alike & (bars.length <= BAR_LONGEST * bar.length) & (along > 0.5 * length)
                            & (along - (length + bars.length) / 2 <= BAR_GAP * longer)
                            & (np.abs(across) <= 0.45 * along) & ((level >= BAR_BEND) | dot))
                fits = np.nonzero(fits)[0]
                if not len(fits):
                    break
                k = fits[np.argmin(np.hypot(*off[fits].T))]
                if beside:
                    toward = sign * np.array([way[1], -way[0]])
                    ends = bar.width / 2 + 2, bars.width[k] / 2 + 2
                else:
                    toward = off[k] / np.hypot(*off[k])
                    ends = length / 2 + 2, bars.length[k] / 2 + 2
                start, end = at + toward * ends[0], middle[k] - toward * ends[1]
                if (end - start) @ toward > 0 and not clear(start, end):
                    break
                found += 1
                at, length = middle[k], float(bars.length[k])
                if beside or not dot[k]:
                    way = bars.way[k] if bars.way[k] @ way > 0 else -bars.way[k]
        if found >= BARS:
            return True
    return False


class _Writing:
    """The runs of real writing on a page, and how tall their letters stand."""

    def __init__(self, gray, runs):
        self.gray, self.runs, self.letters = gray, list(runs), {}
        self.middle = np.array([run.middle for run in self.runs]).reshape(-1, 2)
        self.down = np.array([run.down for run in self.runs]).reshape(-1, 2)
        self.along = np.array([run.along for run in self.runs]).reshape(-1, 2)
        self.height = np.array([run.height for run in self.runs])
        self.length = np.array([run.length for run in self.runs])

    def _corners(self, k):
        """(x0, y0, x1, y1) of each piece of ink of run k."""
        if k not in self.letters:
            box = self.runs[k].box
            patch, corner = _cut_out(self.gray, box.x0 - 2, box.y0 - 2, box.x1 + 2, box.y1 + 2)
            boxes = np.zeros((0, 4))
            if min(patch.shape) >= 3:
                dark = float(np.median(patch)) - patch.astype(np.float32)
                peak = float(np.percentile(dark, 99))
                if peak >= INK_STEP:
                    _, _, stats, _ = cv2.connectedComponentsWithStats((dark > peak / 2).astype(np.uint8),
                                                                      connectivity=8)
                    x, y, wide, high = stats[1:, :4].T
                    boxes = np.stack([x, y, x + wide, y + high], axis=1) + np.tile(corner, 2)
            self.letters[k] = boxes
        return self.letters[k]

    def has_a_letter_like(self, bar) -> bool:
        """Whether a letter on the bar's own row stands as tall as the bar, its
        top and foot at the same heights (on a crooked scan: along the row)."""
        off = bar.middle - self.middle
        near = ((np.abs((off * self.down).sum(axis=1)) <= 0.5 * self.height)
                & (np.abs((off * self.along).sum(axis=1)) - self.length / 2 <= ROW_REACH * self.height))
        for k in np.nonzero(near)[0]:
            boxes = self._corners(k)
            if not len(boxes):
                continue
            run = self.runs[k]
            up = int(abs(run.down[1]) >= abs(run.down[0]))         # the picture's axis letters stand on
            half = (abs(bar.way[up]) * bar.length + abs(bar.way[1 - up]) * bar.width) / 2
            away = (boxes[:, 1 - up] + boxes[:, 3 - up]) / 2 - bar.middle[1 - up]
            for lean in (0.0, run.along[up] / run.along[1 - up]):
                top = np.abs(boxes[:, up] - lean * away - (bar.middle[up] - half))
                foot = np.abs(boxes[:, up + 2] - lean * away - (bar.middle[up] + half))
                if np.maximum(top, foot).min() <= ROW_FIT * 2 * half:
                    return True
        return False


def _without_drawn_lines(words: list[Word], pixels) -> list[Word]:
    """The runs that are writing. Left out are runs made only of foreign
    letters and strokes (the second reader reads a dash as "一"), and runs of
    strokes alone ("1", "l", "/", "1 1") that are the dashes of a dashed line
    or the strokes of hatching. The page picture tells those from writing made
    of the same strokes, such as the "1" in each cell of a table:
    * a dash is a plain bar (_plain_bar); a "1" with a flag or a foot isn't;
    * more bars carry on from it (_in_a_drawn_line); a lone "1." or '1"' stands
      alone, and so does a "1" in a wide column;
    * no letter on its row stands as tall as it does (_Writing), as letters in
      the row of a table do beside a "1" or an "I" in plain lettering.
    What can't be told is kept: a junk dash does less harm than a lost quantity."""
    runs = [_Run(word) for word in words]
    strokes = [run for run in runs if _strokes_only(run.word)]
    if not strokes or not np.size(pixels):
        return list(words)
    gray = np.asarray(pixels)
    if gray.ndim == 3:
        gray = cv2.cvtColor(np.ascontiguousarray(gray), cv2.COLOR_RGB2GRAY)
    writing = _Writing(gray, (run for run in runs if run.read and not _strokes_only(run.word)))
    gone = set()
    for run in strokes:
        if any(_foreign(char) for char in _letters(run.word.text)):
            gone.add(id(run))
            continue
        bar = _plain_bar(gray, run)
        if bar is not None and _in_a_drawn_line(gray, bar, run.box) and not writing.has_a_letter_like(bar):
            gone.add(id(run))
    return [run.word for run in runs if id(run) not in gone]


# ------------------------------------------------------------ sideways lettering

def _count(text: str) -> int:
    """How many letters and digits the text has."""
    return sum(char.isalnum() for char in _letters(text))


def _sideways(word: Word) -> bool:
    return word.turn % 180 == 90


def _level_for_sure(runs: list[_Run]) -> list[_Run]:
    """The level (or upside-down) runs that are level writing beyond doubt:
    read with LEVEL_SURE, at least two letters, and as wide as level letters
    are (a piece of a sideways label, read level, is as tall as it is wide).
    A single letter or digit counts when other such writing is beside it on
    its row (the "8" of a table, the number of a list item), unless a run
    that has none touches it above or below, as the letters of a sideways
    label do."""
    sure, single = [], []
    for run in runs:
        if _sideways(run.word) or run.word.confidence < LEVEL_SURE:
            continue
        count = _count(run.word.text)
        if count >= 2 and run.length >= LEVEL_WIDTH * min(len(run.word.text), 4) * run.height:
            sure.append(run)
        elif count == 1:
            single.append(run)
    grid, in_rows = _Grid(sure), []
    for run in single:
        reach = STROKE_ROW * run.height
        row = SimpleNamespace(box=run.box + (-reach, 0, reach, 0))
        if any(_same_line(run, other) for other in grid.near(row)):
            in_rows.append(run)
    level = {id(run) for run in sure + in_rows}
    loose = _Grid(run for run in runs if run.read and id(run) not in level)
    for run in in_rows:
        column = SimpleNamespace(box=run.box + (0, -0.35 * run.height, 0, 0.35 * run.height))
        if not any(min(other.box.x1, run.box.x1) - max(other.box.x0, run.box.x0)
                   >= 0.5 * min(other.box.width, run.box.width) for other in loose.near(column)):
            sure.append(run)
    return sure


def _painted_out(pixels, runs: list[_Run]):
    """A copy of the page picture with the runs painted over in the shade of
    the paper they are on."""
    left = np.array(pixels)
    height, width = left.shape[:2]
    for run in runs:
        x0, y0 = max(0, math.floor(run.box.x0)), max(0, math.floor(run.box.y0))
        x1, y1 = min(width, math.ceil(run.box.x1) + 1), min(height, math.ceil(run.box.y1) + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        inside = np.zeros((y1 - y0, x1 - x0), np.uint8)
        corners = np.round(np.array(run.word.quad, float) - (x0, y0)).astype(np.int32)
        cv2.fillPoly(inside, [corners], 1)
        patch = left[y0:y1, x0:x1]
        patch[inside > 0] = np.median(pixels[y0:y1, x0:x1][inside > 0], axis=0)
    return left


def _ink_pieces(pixels):
    """(x0, y0, x1, y1) of each connected piece of ink in a picture, and how
    many of its pixels are ink."""
    gray = np.ascontiguousarray(pixels)
    if not gray.size:
        return np.zeros((0, 4), int), np.zeros(0, int)
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_RGB2GRAY)
    ink = (cv2.subtract(cv2.blur(gray, (61, 61)), gray) > INK_STEP).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    x, y, wide, high, area = stats[1:].T
    return np.stack([x, y, x + wide, y + high], axis=1), area


def _letters_in_a_column(pixels) -> bool:
    """Whether a picture has ink that may be a sideways label: two pieces of
    it, each the size of a letter lying on its side, one right above the
    other, or one piece the shape of a whole label (its letters touching)."""
    boxes, area = _ink_pieces(pixels)
    wide, high = boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]
    sized = (wide >= LETTER_SIZES[0]) & (wide <= LETTER_SIZES[1])
    filled = area / np.maximum(wide * high, 1)
    if (sized & (high >= 1.6 * wide) & (high <= 40 * wide) & (filled >= 0.15) & (filled <= 0.75)).any():
        return True
    boxes = boxes[sized & (high <= 1.6 * wide)]
    if len(boxes) > 3000:                          # a busy drawing: look at all of it
        return True
    x0, y0, x1, y1 = boxes.T
    wide = x1 - x0
    for k in range(len(boxes)):                    # the pieces below piece k
        widest, narrowest = np.maximum(wide, wide[k]), np.minimum(wide, wide[k])
        shared = np.minimum(x1, x1[k]) - np.maximum(x0, x0[k])
        gap = y0 - y1[k]
        if ((narrowest >= 0.6 * widest) & (shared >= 0.6 * narrowest) & (gap >= -0.1 * widest)
                & (gap <= LETTERS_APART * widest) & (y0 > y0[k])).any():
            return True
    return False


@lru_cache(maxsize=None)
def _letter_shape(char: str) -> float:
    """How many times as tall as it is wide a letter's ink is, in Helvetica."""
    font = _width_font("helv")
    ink = font.glyph_bbox(ord(char if font.has_glyph(ord(char)) else "n"))
    return max(ink.height, 0.05) / max(ink.width, 0.05)


def _lying_down(run: _Run, pixels) -> float:
    """How much better the ink of a sideways run fits its letters lying on
    their side than standing upright one over the other (a "4" over a "W" in
    a circle is read as "4W" too). Above 0: lying on their side; 0 when it
    can't be told."""
    x0, y0 = max(0, math.floor(run.box.x0) - 2), max(0, math.floor(run.box.y0) - 2)
    crop = pixels[y0:math.ceil(run.box.y1) + 3, x0:math.ceil(run.box.x1) + 3]
    if min(crop.shape[:2]) < 4:
        return 0.0
    boxes, _ = _ink_pieces(crop)
    wide, high = boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]
    whole = ((np.maximum(wide, high) >= LETTER_SIZES[0]) & (boxes[:, 0] > 0) & (boxes[:, 1] > 0)
             & (boxes[:, 2] < crop.shape[1]) & (boxes[:, 3] < crop.shape[0]))
    shapes = np.log(wide[whole] / high[whole])[np.argsort(boxes[whole, 1])]
    letters = np.log([_letter_shape(char) for char in _letters(run.word.text) if char.isalnum()])
    if not len(shapes) or not len(letters):
        return 0.0
    if run.word.turn % 360 == 90:                  # read from the bottom up
        shapes = shapes[::-1]
    if len(shapes) != len(letters):
        shapes, letters = np.median(shapes), np.median(letters)
    return float(np.mean(np.abs(-shapes - letters)) - np.mean(np.abs(shapes - letters)))


def _letter_weight(run: _Run) -> float:
    """How much a run reads: its letters and digits, times how surely."""
    return _count(run.word.text) * run.word.confidence


def _better_turned(run: _Run, under: list[_Run], pixels) -> bool:
    """Whether a run read in the turned page is a better reading than the runs
    under it (which the first reading found in the same spot; maybe none).

    It must read more letters than any of them, and about as many as they do
    together (a dash read as an "I" makes theirs a few too many): a label
    that was read whole stays as it was read. It must be read with
    SIDEWAYS_SURE, or as surely as they were, and where nothing was read
    sideways it needs two letters. With level letters under it, it must hold
    at least half of them (a name in upright letters, one over the other,
    comes out as another word when turned) and look like letters lying on
    their side, as must a label of few letters with nothing read sideways
    under it."""
    letters = _letters(run.word.text)
    count = _count(letters)
    parts = [other for other in under if other.sure and _letter_weight(other)]
    if parts:
        most = max(parts, key=_letter_weight)
        if count <= _count(most.word.text):
            return False                           # that was the whole label
        if len(parts) == 1 and run.length <= most.length + PIECE_SLACK * run.height:
            return False                           # so was that, less a tick line read as a letter
        if _letter_weight(run) < (0.8 if len(parts) > 1 else 1.0) * sum(map(_letter_weight, parts)):
            return False
    surest = max((other.word.confidence for other in parts), default=1.0)
    if run.word.confidence < min(SIDEWAYS_SURE, surest):
        return False
    read_sideways = any(_sideways(other.word) for other in parts)
    if not read_sideways and count < 2:
        return False
    level = [other for other in under if not _sideways(other.word)
             and max(other.box.width, other.box.height) >= run.height / 2]    # (a period can read "D")
    upright = Counter(char for other in level
                      for char in _letters(other.word.text).lower() if char.isalnum())
    if (upright & Counter(letters.lower())).total() < upright.total() / 2:
        return False
    if upright or (not read_sideways and count <= FEW_LETTERS):
        return _lying_down(run, pixels) > 0
    return True


def _put_in_place(words: list[Word], turned: list[Word], pixels) -> list[Word]:
    """The page's runs with the sideways ones read turned level (`turned`) in
    place of the pieces the first reading made of them, where they are the
    better reading (_better_turned). A turned run never takes the place of
    writing that is level for sure, nor of part of a longer level run. Level
    runs that stay are not touched. pixels: the page picture the turned runs
    were read in (the level writing painted out), not turned."""
    runs = [_Run(word) for word in words]
    level = {id(run) for run in _level_for_sure(runs)}
    grid, gone, found = _Grid(runs), set(), []
    for run in sorted(map(_Run, turned), key=_letter_weight, reverse=True):
        letters = _letters(run.word.text)
        count = _count(letters)
        if (not count or not run.sure or any(_foreign(char) for char in letters)
                or (count >= 3 and len(set(letters)) == 1)
                or run.length > SPARSE * len(run.word.text) * run.height):
            continue                               # strokes of a drawing
        near = [(other, run.common(other)) for other in grid.near(run) if id(other) not in gone]
        under = [other for other, common in near if common >= SAME_SPOT * other.area]
        if any(id(other) in level for other in under) or any(
                common >= SAME_SPOT * run.area and other.read and not _sideways(other.word)
                and other not in under for other, common in near):
            continue
        if _better_turned(run, under, pixels):
            found.append(run)
            gone.update(id(other) for other in under)
    if not found:
        return words
    across = [run.word for run in runs if _sideways(run.word) and id(run) not in gone]
    across = _drop_repeats(across + [run.word for run in found])
    labels = [label for label in map(_Run, across) if label.sure]

    def a_jumble(run):                             # two labels side by side, read as one level run
        over = [label for label in labels if run.common(label) > 0.1 * run.area]
        return (id(run) not in level and run.read
                and sum(map(run.common, over)) >= SAME_SPOT * run.area
                and all(label.word.confidence > run.word.confidence for label in over))

    stay = [run.word for run in runs
            if not _sideways(run.word) and id(run) not in gone and not a_jumble(run)]
    return sorted(stay + across, key=lambda word: (_box(word).y0, _box(word).x0))


def _read_sideways(read_level, pixels, words: list[Word], tile: int, overlap: int) -> list[Word]:
    """The page's runs with its sideways lettering read whole. The reader
    reads a station number running up the page in pieces, some of them as
    level letters, and reads it well when the page is turned (fix round 3,
    finding D; ruling R41). So the level writing read for sure is painted out
    of a copy, which keeps it from being read again as something else, and
    the copy is turned a quarter to the right and read again. Lettering
    running up the page comes level then, and lettering running down comes
    upside down, which the reader reads as well, so one turn does for both.
    Only the tiles with something left that may be sideways lettering are
    read (ruling R43): a page without any costs no second reading.

    read_level(picture, IRect) reads the level and upside-down runs of part
    of a picture."""
    height, width = pixels.shape[:2]
    left = _painted_out(pixels, _level_for_sure([_Run(word) for word in words]))
    pieces = []                                    # what was read sideways, if there is ink there
    for word in words:
        box = _box(word)
        spot = left[max(0, math.floor(box.y0)):math.ceil(box.y1),
                    max(0, math.floor(box.x0)):math.ceil(box.x1)]
        if _sideways(word) and not _strokes_only(word) and spot.size and np.ptp(spot) > INK_STEP:
            pieces.append(box)
    turned = np.ascontiguousarray(np.rot90(left, -1))

    def read_region(rect):                         # the page's (x, y) is (height - y, x) turned
        spot = pymupdf.IRect(rect.y0, height - rect.x1, rect.y1, height - rect.x0)
        if not (any(box.intersects(spot) for box in pieces)
                or _letters_in_a_column(left[spot.y0:spot.y1, spot.x0:spot.x1])):
            return []
        return [word for word in read_level(turned, rect) if not _sideways(word)]

    found = []
    for word in read_regions(read_region, height, width, tile, overlap):
        corners = [(y, height - x) for x, y in word.quad]
        found.append(Word(word.text, tuple(corners[1:] + corners[:1]), word.confidence,
                          (word.turn + 90) % 360, word.places))
    return _put_in_place(words, found, left)


def read_picture(reader, pixels, tile: int = TILE, overlap: int = OVERLAP) -> list[Word]:
    """Read a page picture (a numpy array, gray or RGB, the page as shown)
    with a photo_text_reader.Reader, tile by tile, then once more turned
    where sideways lettering is left (_read_sideways). Returns its runs in
    the picture's pixels; the dashes of drawn lines read as words are left
    out (_without_drawn_lines)."""
    from PIL import Image
    pixels = np.asarray(pixels)
    height, width = pixels.shape[:2]

    def read_region(picture, rect, level_only=False):
        crop = np.ascontiguousarray(picture[rect.y0:rect.y1, rect.x0:rect.x1])
        longest = max(tile, rect.width, rect.height)      # never shrunk by the reader
        pieces = _choose(*_tile_readings(reader, Image.fromarray(crop), longest, level_only))
        return [_word_from_piece(piece, rect.x0, rect.y0) for piece in pieces]

    words = read_regions(lambda rect: read_region(pixels, rect), width, height, tile, overlap)
    words = _read_sideways(lambda picture, rect: read_region(picture, rect, level_only=True),
                           pixels, words, tile, overlap)
    return _without_drawn_lines(words, pixels)


# ------------------------------------------------------------ where each word of a run is

def _ink(strip):
    """Which pixels of a level strip are print (True), with rules, the sides
    of form boxes and specks taken out. None when there is no print to see.

    The paper is the lighter side, unless the darker covers most of the
    strip and its edges too (light print on dark paper): heavy print can
    cover most of a strip cut close around it, but not its edges. A small
    piece of ink is a speck, unless it is as dark as the print and at least
    MARK_SIZE of a stroke's width squared: a quote mark or period of thin
    print (fix round 3, finding B)."""
    gray = np.ascontiguousarray(strip)
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    print_side = gray <= level
    edges = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
    if print_side.mean() > 0.5 and (edges <= level).mean() > 0.5:      # light print on dark paper
        print_side = ~print_side
    if not print_side.any():
        return None
    paper, print_ = float(np.median(gray[~print_side])), float(np.median(gray[print_side]))
    if abs(paper - print_) < 20:
        return None
    darkness = (paper - gray.astype(np.float32)) / (paper - print_)     # paper 0, print 1
    ink = (darkness > INK_SHARE).astype(np.uint8)
    length = int(RULE_LENGTH * height)
    if 1 < length < width:                      # rules: long level strokes (give or take a pixel)
        thick = cv2.dilate(ink, np.ones((3, 1), np.uint8))
        ink[cv2.morphologyEx(thick, cv2.MORPH_OPEN, np.ones((1, length), np.uint8)) > 0] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    top, tall = stats[:, cv2.CC_STAT_TOP], stats[:, cv2.CC_STAT_HEIGHT]
    at_top, at_bottom = top == 0, top + tall == height
    area = stats[:, cv2.CC_STAT_AREA]
    keep = area >= max(2.0, (0.06 * height) ** 2)                                     # specks ...
    rows = np.diff(np.pad(ink.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    strokes = np.nonzero(rows == -1)[1] - np.nonzero(rows == 1)[1]
    stroke = float(np.median(strokes)) if len(strokes) else 1.0
    marks = ~keep & (area >= max(2.0, MARK_SIZE * stroke * stroke))
    if marks.any():                                                 # ... but marks as dark as print
        darkest = np.full(count, -np.inf, np.float32)
        np.maximum.at(darkest, labels.ravel(), darkness.ravel())
        keep |= marks & (darkest >= 1)
    keep &= ~(at_top & at_bottom & (stats[:, cv2.CC_STAT_WIDTH] < SIDE * height))     # box sides
    keep &= ~((at_top | at_bottom) & (tall <= 0.12 * height))       # the edge of a rule just outside
    keep[0] = False                                                 # the paper
    return keep[labels]


@lru_cache(maxsize=None)
def _letter(font: str, char: str) -> tuple[float, float, float]:
    """(width, where its ink starts, where it ends) of a letter, in ems."""
    letters = _width_font(font)
    if not letters.has_glyph(ord(char)):
        char = "n"
    ink = letters.glyph_bbox(ord(char))
    return letters.glyph_advance(ord(char)), ink.x0, ink.x1


@lru_cache(maxsize=None)
def _width_font(font: str) -> pymupdf.Font:
    return pymupdf.Font(font)


@lru_cache(maxsize=4096)
def _ink_width(font: str, word: str) -> float:
    """How wide the word's ink is in the font, in ems."""
    at, starts, ends = 0.0, [], []
    for char in word:
        width, start, end = _letter(font, char)
        if end > start:
            starts.append(at + start)
            ends.append(at + end)
        at += width
    return max(max(ends) - min(starts), 0.05) if ends else max(at, 0.05)


def _split_fit(split, starts, ends, wanted, height):
    """How well the words fit between the gaps numbered in `split`:
    (the worst word's misfit, all the words' misfit together, the type size
    in pixels), at the typeface and size that fit best; a misfit of 1 is
    all of WIDTH_SLACK; and ((typeface's place in WIDTH_FONTS, type size in
    pixels), ...) for every typeface in which each word fits. wanted: the
    words' widths in ems, one row per typeface."""
    split = np.asarray(split, int)
    found = ends[np.append(split, len(ends) - 1)] - starts[np.insert(split + 1, 0, 0)]
    sizes = height * TYPE_SIZES
    slack = WIDTH_SLACK[0] + WIDTH_SLACK[1] * wanted
    off = np.abs(found / sizes[:, None, None] - wanted) / slack     # size, typeface, word
    worst = off.max(axis=2)
    size, _ = np.unravel_index(worst.argmin(), worst.shape)
    best = worst.argmin(axis=0)                                     # each typeface's best size
    fitting = tuple((font, float(sizes[best[font]])) for font in range(worst.shape[1])
                    if worst[best[font], font] <= 1)
    return (float(worst.min()), float(np.sqrt((off * off).mean(axis=2)).min()), float(sizes[size]),
            fitting)


@lru_cache(maxsize=4096)
def _letters_gap(word: str, font: int) -> float:
    """The widest gap the word's letters leave between their inks, in ems,
    in WIDTH_FONTS[font]."""
    widest = 0.0
    for first, second in zip(word, word[1:]):
        width, start, end = _letter(WIDTH_FONTS[font], first)
        _, next_start, next_end = _letter(WIDTH_FONTS[font], second)
        if end > start and next_end > next_start:
            widest = max(widest, width - end + next_start)
    return widest


def _split_at_gaps(starts, ends, words, height):
    """The numbers of the gaps between words, in a strip whose ink stands in
    columns from starts[k] to ends[k] (gap k is between ends[k] and
    starts[k + 1]), or None when no split fits the words.

    The widest gaps are right nearly always, but not always: "11" can hold
    a wider gap than the one after it. So the words' widths are checked, in
    the letter widths of WIDTH_FONTS at any size; if they don't fit, the
    widest gaps that do leave every word about as wide as its letters are
    looked for (one word at a time, the best split so far kept for each
    place it can end).

    Widths alone let a word the reader added or missed fit now and then
    (fix round 3, finding C), so two more checks: the gaps between words
    are at least WORD_GAP times the middle gap inside them (when there are
    enough gaps inside to tell), and a gap inside a word nearly as wide as
    those between words is one its letters leave ("11", in a typeface in
    which the words fit), not a gap between two words. Not checked: the gap
    after a stroke as thin as a box's side at either end, and gaps inside a
    word with . , : or ; in it (the reader leaves out the space in "Rev. 2"
    and "2. Verify")."""
    last, count = len(starts) - 1, len(words)
    if last < count - 1:
        return None
    gaps = (starts[1:] - ends[:-1]).astype(float)
    wanted = np.array([[_ink_width(font, word) for word in words] for font in WIDTH_FONTS])
    side_first = ends[0] - starts[0] <= SIDE * height
    side_last = ends[-1] - starts[-1] <= SIDE * height

    def swallowed(split, narrowest, fitting):
        bounds = np.concatenate(([0], np.asarray(split) + 1, [len(starts)]))
        for k, word in enumerate(words):
            first = bounds[k] + int(k == 0 and side_first)
            end = bounds[k + 1] - 1 - int(k == count - 1 and side_last)
            own = gaps[first:end]
            if (len(own) and own.max() >= SWALLOWED[0] * narrowest
                    and not any(char in ".,:;" for char in word[1:-1])
                    and all(own.max() > SWALLOWED[1] * _letters_gap(word, font) * size
                            for font, size in fitting)):
                return True
        return False

    def fits(split, most, ratio):
        worst, together, size, fitting = _split_fit(split, starts, ends, wanted, height)
        inside = np.delete(gaps, split)
        widest_inside = float(inside.max()) if len(inside) else 0.0
        narrowest = float(gaps[split].min())
        most_inside = CLEAR_GAP[1] if narrowest >= CLEAR_GAP[0] * widest_inside else LETTER_GAP
        good = (worst <= 1 and together <= most and widest_inside <= most_inside * size
                and narrowest >= ratio * widest_inside)
        if good and len(inside) >= count - 1:           # enough gaps inside to tell the middle one
            good = narrowest >= WORD_GAP * float(np.median(inside))
        if good and len(inside):
            good = not swallowed(split, narrowest, fitting)
        return good, together

    widest = sorted(np.argsort(-gaps, kind="stable")[:count - 1].tolist())
    if fits(widest, WIDEST_FIT, 0.0)[0]:
        return widest
    sizes = height * TYPE_SIZES[:, None, None]
    slack = WIDTH_SLACK[0] + WIDTH_SLACK[1] * wanted
    length = (ends[None, :] - starts[:, None]).astype(float)        # ink columns i to j as one word
    best = np.where(np.abs(length[0] / sizes - wanted[:, :1]) <= slack[:, :1], 0.0, -np.inf)
    steps = []
    for k in range(1, count):
        reached, came_from = np.full_like(best, -np.inf), np.zeros(best.shape, int)
        for j in range(1, last + 1):                                # word k ends at column j ...
            fit = np.abs(length[1:j + 1, j] / sizes - wanted[:, k:k + 1]) <= slack[:, k:k + 1]
            total = np.where(fit, best[:, :, :j] + gaps[:j], -np.inf)       # ... after gap i
            came_from[:, :, j] = total.argmax(axis=2)
            reached[:, :, j] = total.max(axis=2)
        steps.append(came_from)
        best = reached
    splits = set()
    for size, font in zip(*np.nonzero(np.isfinite(best[:, :, last]))):
        split, j = [], last
        for came_from in reversed(steps):
            j = int(came_from[size, font, j])
            split.append(j)
        splits.add(tuple(reversed(split)))
    chosen = []
    for split in splits:
        good, together = fits(list(split), SEARCHED_FIT, GAP_RATIO)
        if good:
            chosen.append((-float(gaps[list(split)].sum()), together, split))
    return list(min(chosen)[2]) if chosen else None


def word_places(strip, text: str, turn: int = 0):
    """Where each word of a run is, measured in its picture: ((start, end),
    ...), one pair for each word of text.split(), as shares of the run's
    length (0 where it starts and 1 where it ends, as the words run), or
    None when it can't be told.

    strip: the run's patch of the page, straightened (as Reader.find_patches
    gives it; gray or BGR). turn: how the words lie in it, as for Word.

    The print stands in columns with blank gaps between them; the gaps
    between words are told from the gaps between letters by their widths
    and by the words themselves (_split_at_gaps), since no one width does:
    typewriter print has wider gaps inside its words than some print has
    between them. Rules, underlines and the sides of form boxes are taken
    out first (_ink). A sliver of a neighboring word at the strip's end is
    left out when the words fit without it, and it is narrow (SLIVER) or a
    gap as wide as those between the words parts it from them: a whole
    letter cut close is the word's own. The first word starts where the
    run starts and the last ends where it ends, so faint ink at the ends
    isn't left out; the others get WORD_MARGIN of room, or a third of the
    gap if that is less."""
    words = text.split()
    if len(words) < 2:
        return ((0.0, 1.0),) if words else None
    strip = None if strip is None else np.asarray(strip)
    if strip is None or strip.ndim not in (2, 3) or min(strip.shape[:2]) < 4:
        return None
    strip = np.rot90(strip, {90: -1, 180: 2, 270: 1}.get(turn % 360, 0))
    height, width = strip.shape[:2]
    ink = _ink(strip)
    columns = np.nonzero(ink.any(axis=0))[0] if ink is not None else []
    if len(columns) == 0:
        return None
    breaks = np.nonzero(np.diff(columns) > 1)[0]
    starts = np.append(columns[0], columns[breaks + 1])
    ends = np.append(columns[breaks], columns[-1]) + 1
    cut_start, cut_end = int(starts[0] <= 1), int(ends[-1] >= width - 1)

    def a_sliver(piece, gap, split):        # narrow, or parted by a gap between words
        return (ends[piece] - starts[piece] <= SLIVER * height
                or gap >= (starts[inner][1:] - ends[inner][:-1])[split].min())

    for skip_start, skip_end in dict.fromkeys(((0, 0), (0, cut_end), (cut_start, 0),
                                               (cut_start, cut_end))):
        inner = slice(skip_start, len(starts) - skip_end)
        split = _split_at_gaps(starts[inner], ends[inner], words, height)
        if split is not None and skip_start and not a_sliver(0, starts[1] - ends[0], split):
            split = None
        if split is not None and skip_end and not a_sliver(-1, starts[-1] - ends[-2], split):
            split = None
        if split is not None:
            break
    else:
        return None
    splits = [k + skip_start for k in split]
    places, start = [], 0.0
    if skip_start:
        start = starts[1] - min(WORD_MARGIN * height, (starts[1] - ends[0]) / 3)
    for k in splits:
        margin = min(WORD_MARGIN * height, (starts[k + 1] - ends[k]) / 3)
        places.append((float(start) / width, float(ends[k] + margin) / width))
        start = starts[k + 1] - margin
    end = float(width)
    if skip_end:
        end = ends[-2] + min(WORD_MARGIN * height, (starts[-1] - ends[-2]) / 3)
    places.append((float(start) / width, float(end) / width))
    return tuple(places)


# ------------------------------------------------------------ placing words

APPROXIMATE_FONT = "heit"                  # marks the runs approximate_spots reports
APPROXIMATE_FONT_NAME = "Helvetica-Oblique"
DRAWN_LETTERS = 16 | 32                    # a span's char_flags: filled, outlined (so visible)


@lru_cache(maxsize=1)
def _helvetica() -> pymupdf.Font:
    return pymupdf.Font("helv")


def _for_helvetica(text: str) -> tuple[str, str]:
    """(the text as Helvetica's WinAnsi codes, for insert_text; the same text
    in Unicode, for measuring). Characters Helvetica has no letter for are
    left out (their plain form is used when it has one: "ﬁ" as "fi")."""
    kept = []
    for char in unicodedata.normalize("NFC", text):
        if unicodedata.category(char).startswith("C"):
            kept.append(" " if char in "\t\r\n" else "")
            continue
        for choice in (char, unicodedata.normalize("NFKC", char)):
            try:
                choice.encode("cp1252")
            except UnicodeEncodeError:
                continue
            kept.append(choice)
            break
    shown = " ".join("".join(kept).split())
    return shown.encode("cp1252").decode("latin-1"), shown


def _to_page(page, dpi: int) -> pymupdf.Matrix:
    """From page pixels at `dpi`, as shown, to the page's own (unrotated) space."""
    return (pymupdf.Matrix(72 / dpi, 72 / dpi)
            * pymupdf.Matrix(1, 0, 0, 1, page.rect.x0, page.rect.y0)
            * page.derotation_matrix)


def _unsure(word: Word) -> bool:
    return word.confidence < MIN_CONFIDENCE


def unsure_spots(page, words, dpi: int) -> list[pymupdf.Rect]:
    """Where the runs are that place_words leaves out as unsure (read less
    surely than MIN_CONFIDENCE, or writing found that neither reader could
    read): one rectangle per run, in the page's own (unrotated) space, the
    space of search_for's hits and of redaction boxes. Their words are not
    in the searchable text, so search-based redaction can't find them: the
    window tells the user ("N spots on page X were too faint to read; check
    by eye before redacting")."""
    to_page = _to_page(page, dpi)
    whole = page.rect * page.derotation_matrix
    spots = []
    for word in words:
        if not _unsure(word) or len(word.quad) != 4:
            continue
        points = [pymupdf.Point(point) * to_page for point in word.quad]
        spot = pymupdf.Rect(points[0], points[0])
        for point in points[1:]:
            spot |= point
        spot &= whole
        if not spot.is_empty:
            spots.append(spot)
    return spots


def new_words(page, words, dpi: int) -> list[Word]:
    """The runs read that the page doesn't have yet as words of its own (a sheet
    can have a typed title block beside lettering that is drawn)."""
    typed = [pymupdf.Rect(word[:4]) for word in page.get_text("words")]
    if not typed:
        return list(words)
    to_page, new = _to_page(page, dpi), []
    for word in words:
        corners = [pymupdf.Point(point) * to_page for point in word.quad]
        box = pymupdf.Rect(min(p.x for p in corners), min(p.y for p in corners),
                           max(p.x for p in corners), max(p.y for p in corners))
        covered = sum((box & other).get_area() for other in typed if box.intersects(other))
        if covered < 0.4 * box.get_area():
            new.append(word)
    return new


def place_words(page, words, dpi: int) -> int:
    """Lay each run of words read from this page (in page pixels at `dpi`,
    as shown) over the page as invisible Helvetica text. Returns how many
    runs were placed.

    Each word is stretched over its own place in the run (Word.places), and
    the spaces over the gaps between them, so a run is still found as one
    phrase. A run whose words' places aren't known is stretched over its box
    as one string, so its words are only about where they belong: it is laid
    in slanted Helvetica (the same letter widths), by which
    approximate_spots(page) finds it again, even after a save.

    Runs read less surely than MIN_CONFIDENCE (and writing neither reader
    could read) are left out: unsure_spots(page, words, dpi) lists where
    they are, so the window can warn about them.

    A page that already has a text layer (has_text_layer) is refused with
    ValueError(ALREADY_SEARCHABLE): placing words again would put every word
    on it twice. Skip such pages (ruling R28)."""
    if has_text_layer(page):
        raise ValueError(ALREADY_SEARCHABLE)
    font = _helvetica()
    rise, drop = font.ascender, font.descender        # drop is below the baseline (negative)
    to_page = _to_page(page, dpi)
    shape = None
    placed = 0
    for word in words:
        if _unsure(word) or len(word.quad) != 4:
            continue
        codes, shown = _for_helvetica(word.text)
        if not any(char.isalnum() for char in shown):     # a rule or line read as dashes
            continue
        q0, q1, q2, q3 = (pymupdf.Point(point) * to_page for point in word.quad)
        across = ((q1 - q0) + (q2 - q3)) / 2           # along the box's top, as it sits
        downward = ((q3 - q0) + (q2 - q1)) / 2         # along its left side
        middle = (q0 + q1 + q2 + q3) / 4
        along, down = {0: (across, downward), 180: (-across, -downward),
                       90: (-downward, across), 270: (downward, -across)}.get(
                           word.turn % 360, (across, downward))
        length, height = abs(along), abs(down)
        if length < 0.05 or height < 0.05:
            continue
        fontsize = height / (rise - drop)
        baseline = middle - along / 2 - down / 2 + down * (rise * fontsize / height)
        angle = -math.degrees(math.atan2(along.y, along.x))   # counterclockwise as seen
        quarter = int(round(angle / 90.0)) * 90
        tilt = angle - quarter
        if not word.placed_exactly:
            pieces, name = [(codes, shown, 0.0, 1.0)], APPROXIMATE_FONT
        else:
            pieces, name = [], "helv"
            for part, (start, end) in zip(word.text.split(), word.places or ((0.0, 1.0),)):
                codes, shown = _for_helvetica(part)
                if not shown:
                    continue
                if pieces:                                   # the gap before it, as a space
                    pieces.append((" ", " ", pieces[-1][3], start))
                pieces.append((codes, shown, start, end))
        if shape is None:
            shape = page.new_shape()
        for k, (codes, shown, start, end) in enumerate(pieces):
            natural = font.text_length(shown, fontsize)
            wide = (end - start) * length
            if natural <= 0 or wide <= 0:
                continue
            point = baseline + along * start
            stretch = (pymupdf.Matrix(-quarter) * pymupdf.Matrix(wide / natural, 1)
                       * pymupdf.Matrix(quarter) * pymupdf.Matrix(tilt))
            # A space after each run (past the end of its box), so two runs whose
            # boxes touch are never joined into one word.
            ending = " " if k == len(pieces) - 1 else ""
            shape.insert_text(point, codes + ending, fontsize=fontsize, fontname=name, render_mode=3,
                              rotate=quarter % 360, morph=(point, stretch))
        placed += 1
    if shape is not None:
        shape.commit()
    return placed


def approximate_spots(page) -> list[pymupdf.Rect]:
    """Where the runs are that place_words laid without knowing where each of
    their words is (the gaps in the picture didn't fit the words, or the
    reader gave no picture of the run): one rectangle per run, in the page's
    own (unrotated) space, as unsure_spots and search_for's hits are. The
    words in them are found by a search, but a hit's box may lie off the word
    by a few letters, so the window should widen a redaction box there (to
    the whole rectangle to be sure) or ask the user to check it by eye.

    It is read from the page itself, so it also works on a file made
    searchable earlier, and a run taken out by a redaction is gone from it.
    Two such runs that touch end to end may share one rectangle."""
    spots = []
    for block in page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_WORDS)["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                if span["font"] != APPROXIMATE_FONT_NAME or span["char_flags"] & DRAWN_LETTERS:
                    continue
                spot = None
                for char in span["chars"]:
                    if not char["c"].isspace():
                        box = pymupdf.Rect(char["bbox"])
                        spot = box if spot is None else spot | box
                if spot is not None:
                    spots.append(spot)
    return spots


def has_text_layer(page) -> bool:
    """Whether the page already has hidden text (an OCR layer: invisible
    text, or text hidden under the scan picture), as page_kind judges it
    (ruling R25). place_words' own text counts. Ruling R28."""
    _, invisible, covered = _hidden_text(page)
    return invisible or covered


# ------------------------------------------------------------ the words in order

def page_text_in_order(page) -> str:
    """All the page's text (seen or invisible; markups left out) in reading
    order as the page is shown: rows top to bottom, left to right along each
    row, one row per line. A wide gap within a row becomes a tab. Rows are
    measured across the slant of the page's level text, so a crooked scan's
    rows (one end higher than the other) still come out whole."""
    turn = page.rotation_matrix
    spin = pymupdf.Matrix(turn.a, turn.b, turn.c, turn.d, 0, 0)
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    lines = []
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            text = " ".join("".join(span["text"] for span in line["spans"]).split())
            if not text:
                continue
            box = pymupdf.Rect(line["bbox"]) * turn
            way = pymupdf.Point(line["dir"]) * spin
            lines.append((box, text, math.atan2(way.y, way.x)))
    level = sorted(angle for _, _, angle in lines if abs(angle) < math.radians(20))
    slant = level[len(level) // 2] if level else 0.0
    cos, sin = math.cos(slant), math.sin(slant)
    items = []
    for box, text, angle in lines:
        middle = box.tl + (box.br - box.tl) / 2
        x, y = middle.x * cos + middle.y * sin, middle.y * cos - middle.x * sin   # across the slant
        if abs(math.sin(angle)) <= abs(math.cos(angle)):        # level or upside down
            size = max(box.height - box.width * abs(math.sin(angle)), 0.3 * box.height)
            half = box.width / 2
        else:                                                    # sideways
            size = max(box.width - box.height * abs(math.cos(angle)), 0.3 * box.width)
            half = box.width / 2
        items.append((x, y, half, text, max(size, 0.1)))
    rows = []
    for item in sorted(items, key=lambda item: item[1]):
        _, y, _, _, size = item
        for row in rows:
            if (row["top"] <= y <= row["bottom"]
                    or abs(y - row["middle"]) < 0.5 * max(size, row["size"])):
                row["items"].append(item)
                break
        else:
            rows.append({"top": y - size / 2, "bottom": y + size / 2,
                         "middle": y, "size": size, "items": [item]})
    out = []
    for row in sorted(rows, key=lambda row: row["top"]):
        line, last_right = "", None
        for x, _, half, text, _ in sorted(row["items"], key=lambda item: item[0] - item[2]):
            if last_right is not None:
                line += "\t" if x - half - last_right > 3 * row["size"] else " "
            line += text
            last_right = x + half
        out.append(line)
    return "\n".join(out)


def _pages_of(doc, pnos: list[int] | None) -> list[tuple[int, object]]:
    """(page number from 1, page) of these pages (None: all) of a PdfDoc or a
    pymupdf.Document."""
    doc = doc.doc if hasattr(doc, "history") else doc
    return [(pno + 1, doc[pno]) for pno in (range(doc.page_count) if pnos is None else pnos)]


def _page_lines(page) -> list[str]:
    lines = []
    for line in page_text_in_order(page).splitlines():
        line = "".join(char for char in line
                       if char == "\t" or not unicodedata.category(char).startswith("C"))
        lines.append(line)
    return lines or [NO_WORDS]


def _why_not_saved(error: OSError, name: str) -> str:
    if isinstance(error, PermissionError):
        return (f"Couldn't save {name}. It may be open in another program, such as Word, "
                "or the folder may not allow saving. Close it there, or choose another "
                "folder, and try again.")
    if isinstance(error, FileNotFoundError):
        return f"Couldn't save {name}, because its folder isn't there."
    if getattr(error, "errno", None) == errno.ENOSPC:
        return f"Couldn't save {name}, because the disk is full."
    return f"Couldn't save {name}. Try saving it in a different folder."


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _save_through_temp(path: str, write) -> None:
    """write(temp path), then put the file in place, so a failed save leaves
    neither half a file nor a stray temporary one."""
    name = os.path.basename(path)
    folder = os.path.dirname(os.path.abspath(path))
    try:
        handle, temp = tempfile.mkstemp(prefix="~saving-", suffix=os.path.splitext(path)[1],
                                        dir=folder)
        os.close(handle)
    except OSError as error:
        raise SaveWordsError(_why_not_saved(error, name)) from None
    try:
        write(temp)
        os.replace(temp, path)
    except OSError as error:
        _remove_quietly(temp)
        raise SaveWordsError(_why_not_saved(error, name)) from None
    except BaseException:
        _remove_quietly(temp)
        raise


def words_to_docx(doc, path: str, pnos: list[int] | None = None) -> None:
    """Save the words of these pages (None: all) to a Word file: one section per page, each
    starting with "Page N", then the page's rows in reading order.
    Raises SaveWordsError with a plain sentence if it can't be saved."""
    pages = _pages_of(doc, pnos)
    try:
        import docx
        from docx.enum.section import WD_SECTION
    except ImportError:
        raise SaveWordsError("Saving words to Word needs python-docx, which isn't installed. "
                             "Start this program again to install it.") from None
    document = docx.Document()
    for at, (number, page) in enumerate(pages, start=1):
        document.add_heading(f"Page {number}", level=1)
        for line in _page_lines(page):
            last = document.add_paragraph(line)
        if at < len(pages):
            # End the section on the page's own last paragraph, as Word does.
            # (document.add_section adds an empty paragraph to hold the break,
            # which can spill onto a blank page of its own.) The next section
            # starts on a new page, the default.
            sentinel = document.element.body.get_or_add_sectPr()
            last._p.set_sectPr(sentinel.clone())
    document.sections[-1].start_type = WD_SECTION.NEW_PAGE
    _save_through_temp(path, document.save)


def words_to_txt(doc, path: str, pnos: list[int] | None = None) -> None:
    """Save the words of these pages (None: all) as UTF-8 text: "Page N", the page's rows in
    reading order, and a page-break line between pages. Raises
    SaveWordsError with a plain sentence if it can't be saved."""
    pages = _pages_of(doc, pnos)
    parts = []
    for number, page in pages:
        if parts:
            parts.append("\n" + PAGE_BREAK_LINE + "\n")
        parts.append(f"Page {number}\n" + "\n".join(_page_lines(page)) + "\n")
    text = "".join(parts)

    def write(temp):
        with open(temp, "w", encoding="utf-8", newline="\r\n") as file:
            file.write(text)

    _save_through_temp(path, write)


# ------------------------------------------------------------ the reader process

def _quiet_output() -> None:
    """The reader process has no console of its own (under pythonw there is
    nowhere to print), so anything a library prints goes nowhere."""
    try:
        sink = open(os.devnull, "w", encoding="utf-8")
    except OSError:
        return
    sys.stdout = sys.stderr = sink
    for number in (1, 2):
        try:
            os.dup2(sink.fileno(), number)
        except OSError:
            pass


def _decode(data: bytes) -> np.ndarray:
    pixels = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if pixels is None:
        raise ValueError("not a picture")
    if pixels.dtype != np.uint8:
        pixels = (pixels // 257).astype(np.uint8)
    if pixels.ndim == 3 and pixels.shape[2] == 4:
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGRA2RGB)
    elif pixels.ndim == 3:
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB)
    return pixels


def _reader_process(conn, tile: int, overlap: int) -> None:
    """The reader process: load the reader once, then read each PNG sent
    and send back ("done", words) or ("failed", plain message)."""
    _quiet_output()
    try:
        reader = make_reader()
    except Exception:
        reader = None
    try:
        conn.send(("ready",))
        while True:
            data = conn.recv()
            if data is None:
                return
            if reader is None:
                conn.send(("failed", NO_READER))
                continue
            try:
                words = read_picture(reader, _decode(data), tile, overlap)
            except MemoryError:
                conn.send(("failed", NO_MEMORY))
            except Exception as error:
                conn.send(("failed", NO_MEMORY if "memory" in str(error).lower() else UNREADABLE))
            else:
                conn.send(("done", words))
    except (EOFError, OSError):          # the window has gone
        return


class OcrWorker:
    """Reads page pictures in a separate process, one page at a time.

        worker = OcrWorker()
        worker.submit(key, png_bytes)       # e.g. key = page number; from page_png()
        for key, words in worker.poll():    # call often (a timer); never waits
            ...                             # words: list[Word], or an OcrError
        worker.stop()                       # ends the process, even mid-page

    The process starts with the first page and keeps one reader loaded for
    its whole life. A page that can't be read, or a reader that crashes
    partway, gives that page's key an OcrError (a plain message) instead of
    words, and the next pages go on (a fresh reader process takes over after
    a crash). Keys can be anything but None.
    """

    def __init__(self, tile: int = TILE, overlap: int = OVERLAP) -> None:
        self._tile = tile
        self._overlap = overlap
        self._process = None
        self._conn = None
        self._ready = False
        self._starts_unready = 0      # reader processes that ended before they were ready
        self._waiting: list[tuple[object, bytes]] = []
        self._busy = None             # the key being read, or None
        self._done: list[tuple[object, object]] = []

    @property
    def pending(self) -> int:
        """Pages submitted whose results poll() hasn't returned yet."""
        return len(self._waiting) + (self._busy is not None) + len(self._done)

    def submit(self, key, png_bytes: bytes) -> None:
        if key is None:
            raise ValueError("the key can't be None")
        self._waiting.append((key, bytes(png_bytes)))
        self._step()

    def poll(self) -> list[tuple[object, object]]:
        """The pages finished since the last call: [(key, list[Word] or OcrError)]."""
        self._step()
        done, self._done = self._done, []
        return done

    def stop(self) -> None:
        """End the reader process now (even mid-page) and forget the pages not
        yet read. Results already finished stay for the next poll()."""
        self._waiting.clear()
        self._busy = None
        self._end_process()

    def __enter__(self) -> "OcrWorker":
        return self

    def __exit__(self, *_exc) -> None:
        self.stop()

    # -- inside ---------------------------------------------------------

    def _step(self) -> None:
        self._collect()
        self._feed()

    def _start(self) -> None:
        context = multiprocessing.get_context("spawn")
        mine, theirs = context.Pipe()
        process = context.Process(target=_reader_process,
                                  args=(theirs, self._tile, self._overlap),
                                  name="PDF Editor text reader", daemon=True)
        process.start()
        theirs.close()
        self._process, self._conn, self._ready = process, mine, False
        self._starts_unready += 1

    def _end_process(self) -> None:
        process, conn = self._process, self._conn
        self._process, self._conn, self._ready = None, None, False
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        if process is not None:
            if process.is_alive():
                process.terminate()
                process.join(5)
            if process.is_alive():
                process.kill()
                process.join(5)

    def _collect(self) -> None:
        conn = self._conn
        if conn is None:
            return
        try:
            while conn.poll():
                message = conn.recv()
                if message[0] == "ready":
                    self._ready = True
                    self._starts_unready = 0
                elif self._busy is not None:
                    key, self._busy = self._busy, None
                    self._done.append((key, message[1] if message[0] == "done"
                                       else OcrError(message[1])))
        except (EOFError, OSError):
            self._reader_died()
            return
        if not self._process.is_alive():
            self._reader_died()

    def _reader_died(self) -> None:
        if self._busy is not None:
            self._done.append((self._busy, OcrError(CRASHED)))
            self._busy = None
        unready = not self._ready
        self._end_process()
        if unready and self._starts_unready >= 2:     # it can't even start
            self._done += [(key, OcrError(NO_READER)) for key, _ in self._waiting]
            self._waiting.clear()
            self._starts_unready = 0

    def _feed(self) -> None:
        if self._busy is not None or not self._waiting:
            return
        if self._process is None:
            self._start()              # pages are sent once it says it's ready
            return
        if not self._ready:
            return
        key, data = self._waiting[0]
        try:
            self._conn.send(data)
        except (EOFError, OSError):
            self._reader_died()
            return
        self._waiting.pop(0)
        self._busy = key
