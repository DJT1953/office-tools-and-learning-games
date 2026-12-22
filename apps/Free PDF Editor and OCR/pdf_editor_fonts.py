"""PDF Editor: the lettering of a page, for typing on it in a matching font.

Part of PDF Editor, free software under the GNU Affero General Public License,
version 3 (AGPL-3.0); see licenses\\AGPL-3.0.txt.

* runs(page) reads the words a page has, as runs of one font, size and color.
* Where a PDF names its font, that font is looked up on this PC (face_named).
* Where it doesn't (a scan that was made searchable has only hidden words, and
  some fonts have no name that means anything), the printed letters themselves
  are compared with the usual fonts (_Look.by_picture).
* drawing_of(...) draws words in a font as a small PDF of their own, with only
  the letters that are used, for pdf_editor_markup to put on the page.

Places are in the page's own (unrotated) space. A run's `way` is the direction
its line runs in (length 1, y counted downward). No window code in here.
"""

from __future__ import annotations

import functools
import math
import os
import re
import struct
from collections import Counter
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf
from pymupdf import mupdf

from pdf_editor_scan import _hidden_text

LEADING = 1.2                     # lines of typed words are this many times the text size apart
_DRAWN = 16 | 32                  # char_flags of letters that are filled or outlined; hidden ones have neither
_BOLD, _ITALIC, _SERIF, _MONO = 16, 2, 4, 8          # bits of a span's flags
_LOOK_DPI = 300                   # how finely printed letters are looked at
_BLURS = 0, 0.3                    # points: how much a scanner blurs letters
_SHORT = 16                        # letters: fewer don't show surely which font they are
_BONUS = 0.04                      # ... so the font of the page's long lines wins a close call
_PLAIN = {"\xa0": " ", "\xad": "-"}   # what many PDFs have for a space and a hyphen
_HAIR = 1.5                       # points: words that were read slant by no more than this from end to end
_NARROWEST, _WIDEST = 0.6, 1.6    # letters squeezed or stretched more than this are another font

# The fonts every PDF program has of its own: our names for (regular, bold, italic, bold italic),
# and the Windows font that looks the same.
_BUILT_IN = {"helvetica": (("helv", "hebo", "heit", "hebi"), "Arial"),
             "times": (("tiro", "tibo", "tiit", "tibi"), "Times New Roman"),
             "courier": (("cour", "cobo", "coit", "cobi"), "Courier New")}
_SAME_AS = {"arialnarrow": "arialnarrow", "helveticanarrow": "arialnarrow", "helveticacondensed": "arialnarrow",
            "nimbussans": "arial", "liberationsans": "arial", "nimbusserif": "timesnew", "nimbusnol": "timesnew",
            "liberationserif": "timesnew", "nimbusmono": "couriernew", "liberationmono": "couriernew",
            "centuryschlbk": "centuryschoolbook", "newcenturyschlbk": "centuryschoolbook"}

# What printed letters are compared with, the most usual first.
USUAL = ("Arial", "Times New Roman", "Courier New", "Calibri", "Arial Narrow", "Cambria", "Verdana", "Tahoma",
         "Georgia", "Century Gothic", "Century Schoolbook", "Garamond")


# ------------------------------------------------------------ the fonts on this PC

@dataclass(frozen=True)
class Face:
    """One font: `name` is what PDFs call it, `family` what Windows calls it."""
    name: str
    family: str
    bold: bool = False
    italic: bool = False
    file: str = ""                # empty: one of the fonts every PDF program has
    code: str = ""                # our name for such a one

    @property
    def title(self) -> str:
        """For people: "Arial, bold"."""
        return self.family + ", bold" * self.bold + ", italic" * self.italic

    @property
    def font(self) -> pymupdf.Font:
        return _font(self.file, self.code)


@functools.lru_cache(maxsize=32)
def _font(file: str, code: str) -> pymupdf.Font:
    return pymupdf.Font(fontfile=file) if file else pymupdf.Font(code)


def _plain(name: str) -> str:
    """The family in a font's name, without the words for its weight and slant:
    "BCDEEE+Arial-BoldMT" and "Arial,Bold" both give "arial"."""
    name = re.sub(r"^[A-Z]{6}\+", "", name)
    name = re.sub(r"(PS)?(MT)?$", "", re.sub(r"(PS)?-", "-", name.replace(",", "-")))
    name = re.sub(r"bold|italic|oblique|regular|roman|normal|PSMT|MT$|PS$", "", name, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _read_names(path: str) -> Face | None:
    """What a font file says about itself; None if it may not be put in a PDF."""
    with open(path, "rb") as file:
        start = 0
        if file.read(4) == b"ttcf":                     # several fonts in one file: the first
            file.seek(12)
            start = struct.unpack(">I", file.read(4))[0]
        file.seek(start + 4)
        count = struct.unpack(">H", file.read(2))[0]
        file.seek(start + 12)
        tables = {}
        for _ in range(count):
            tag, _, offset, length = struct.unpack(">4sIII", file.read(16))
            tables[tag] = offset, length
        file.seek(tables[b"name"][0])
        data = file.read(tables[b"name"][1])
        file.seek(tables[b"OS/2"][0])
        about = file.read(64)
    if struct.unpack(">H", about[8:10])[0] & 0xF == 2:  # its maker doesn't allow it in a PDF
        return None
    selection = struct.unpack(">H", about[62:64])[0]
    entries, strings = struct.unpack(">HH", data[2:6])
    found = {}
    for k in range(entries):
        platform, _, language, kind, length, offset = struct.unpack(">6H", data[6 + 12 * k:18 + 12 * k])
        if platform == 3 and kind in (1, 6) and (language == 0x409 or kind not in found):
            found[kind] = data[strings + offset:strings + offset + length].decode("utf-16-be")
    return Face(found[6], found[1], bool(selection & 32), bool(selection & 1), path)


@functools.lru_cache(maxsize=1)
def _installed() -> dict:
    """The fonts on this PC, by (plain name, bold, italic)."""
    faces = {}
    for folder in (os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
                   os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")):
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            if not name.lower().endswith((".ttf", ".otf", ".ttc")):
                continue
            try:
                face = _read_names(os.path.join(folder, name))
            except (OSError, struct.error, KeyError, UnicodeDecodeError):
                continue                                # a damaged or very old font file
            if face is not None:
                for plain in (_plain(face.name), _plain(face.family)):
                    faces.setdefault((plain, face.bold, face.italic), face)
    return faces


def _built_in(family: str, bold: bool, italic: bool) -> Face:
    codes, looks_like = _BUILT_IN[family]
    code = codes[bold + 2 * italic]
    return Face(pymupdf.Font(code).name.replace(" ", "-"), looks_like, bold, italic, "", code)


def face_named(name: str, flags: int = 0) -> Face | None:
    """The font with this name (a PDF's or a family's); None when this PC has no such font."""
    bold = bool(flags & _BOLD or re.search(r"bold|black|heavy", name, re.IGNORECASE))
    italic = bool(flags & _ITALIC or re.search(r"italic|oblique", name, re.IGNORECASE))
    plain = _plain(name)
    if plain in _BUILT_IN:
        return _built_in(plain, bold, italic)
    faces = _installed()
    for key in (plain, _SAME_AS.get(plain)):
        for look in ((bold, italic), (False, italic), (False, False)) if key else ():
            if (key, *look) in faces:
                return faces[key, *look]
    return None


def face_like(name: str, flags: int = 0) -> Face:
    """The font with this name, or else one of the same kind that every PDF program has."""
    found = face_named(name, flags)
    if found is not None:
        return found
    kind = ("courier" if flags & _MONO or re.search(r"mono|cour|typewriter", name, re.IGNORECASE) else
            "times" if flags & _SERIF or re.search(r"times|serif|roman|garamond|georgia|cambria|century", name,
                                                   re.IGNORECASE) else "helvetica")
    return _built_in(kind, bool(flags & _BOLD or "bold" in name.lower()), bool(flags & _ITALIC))


def usual_faces() -> list[Face]:
    """The usual fonts that this PC has, regular and bold, for a list to pick from."""
    faces = [_installed().get((_plain(family), bold, False)) for family in USUAL for bold in (False, True)]
    return [face for face in faces if face is not None] or [
        _built_in(family, bold, False) for family in _BUILT_IN for bold in (False, True)]


# ------------------------------------------------------------ the words of a page

@dataclass
class Lettering:
    """How words are printed."""
    font: str = "Helvetica"
    size: float = 11
    color: tuple = (0, 0, 0)
    wide: float = 1.0             # how wide its letters are, against the font's own width

    @property
    def face(self) -> Face:
        return face_like(self.font)


@dataclass
class Run:
    """Words in one line that look alike, side by side."""
    text: str
    origin: pymupdf.Point         # where its first letter stands on the line
    way: pymupdf.Point            # the direction the line runs in
    font: str
    flags: int
    size: float
    color: tuple
    hidden: bool                  # the words of a scan: what is seen is a picture
    letters: list = field(default_factory=list)          # (letter, start, end): how far along the line
    ink: list = field(default_factory=list)              # the box of each letter

    def along(self, point) -> float:
        off = pymupdf.Point(point) - self.origin
        return off.x * self.way.x + off.y * self.way.y

    def above(self, point) -> float:
        """How far above the line a spot is (below it: less than 0)."""
        off = pymupdf.Point(point) - self.origin
        return off.x * self.way.y - off.y * self.way.x

    def spot(self, along: float, above: float = 0) -> pymupdf.Point:
        """The place that is so far along the line, and so far above it."""
        return self.origin + self.way * along + pymupdf.Point(self.way.y, -self.way.x) * above

    @property
    def length(self) -> float:
        return self.letters[-1][2]

    def distance(self, point) -> float:
        """How far a spot is from the run; 0 on it."""
        x, y = self.along(point), self.above(point)
        return math.hypot(max(-x, 0, x - self.length), max(-0.25 * self.size - y, 0, y - 0.85 * self.size))

    @property
    def box(self) -> pymupdf.Rect:
        """Round its ink."""
        boxes = [box for (letter, *_), box in zip(self.letters, self.ink) if not letter.isspace()]
        whole = pymupdf.Rect(boxes[0])
        for box in boxes[1:]:
            whole |= box
        return whole

    def part(self, first: int, last: int) -> Run:
        """Only the letters from one to another."""
        start = self.letters[first][1]
        return Run(self.text[first:last + 1], self.origin + self.way * start, self.way, self.font, self.flags, self.size,
                   self.color, self.hidden, [(c, a - start, b - start) for c, a, b in self.letters[first:last + 1]],
                   self.ink[first:last + 1])

    def words_between(self, a: float, b: float) -> Run:
        """The whole words between two distances along the line (or the one at that spot)."""
        low, high = sorted((a, b))
        first = last = None
        for word in re.finditer(r"\S+", self.text):
            start, end = self.letters[word.start()][1], self.letters[word.end() - 1][2]
            if first is None and end >= low or start <= low:
                first = word.start()
            if last is None or start <= high:
                last = word.end() - 1
        return self.part(min(first, last), max(first, last))


def _own_words(page, flags: int) -> pymupdf.TextPage:
    """The words of a page without its markups. Not by way of page.get_displaylist():
    that leaves out hidden spaces, and a scan that was read has those between its words."""
    read = mupdf.FzStextPage(mupdf.FzRect(*page.rect))
    reader = mupdf.fz_new_stext_device(read, mupdf.FzStextOptions(flags))
    source = page.this if isinstance(page.this, mupdf.FzPage) else page.this.super()
    mupdf.fz_run_page_contents(source, reader, mupdf.FzMatrix(), mupdf.FzCookie())
    mupdf.fz_close_device(reader)
    return pymupdf.TextPage(read)


def runs(page) -> list[Run]:
    """The runs of words on a page. Markups aren't part of them."""
    flags = (pymupdf.TEXTFLAGS_RAWDICT & ~(pymupdf.TEXT_PRESERVE_IMAGES | pymupdf.TEXT_PRESERVE_LIGATURES)
             | pymupdf.TEXT_ACCURATE_BBOXES)
    back = page.derotation_matrix                        # this way of reading gives places on the page as seen
    way_back = pymupdf.Matrix(back.a, back.b, back.c, back.d, 0, 0)
    covered = _hidden_text(page)
    covered = covered[0] if covered[2] else []           # words drawn under the picture of a scan
    found = []
    for block in _own_words(page, flags).extractRAWDICT()["blocks"]:
        for line in block.get("lines", ()):
            run, way = None, pymupdf.Point(line["dir"]) * way_back
            for span in line["spans"]:
                hidden = not span["char_flags"] & _DRAWN or span["alpha"] == 0
                if not hidden and covered:
                    middle = (pymupdf.Rect(span["bbox"]).tl + pymupdf.Rect(span["bbox"]).br) / 2 * back
                    hidden = any(box.contains(middle) for box in covered)
                color = tuple((span["color"] >> shift & 255) / 255 for shift in (16, 8, 0))
                about = span["font"], span["flags"] & 30, span["size"], color, hidden
                for char in span["chars"]:
                    run = _add_letter(found, run, char, about, way, back)
    for run in found:
        while run.letters and run.letters[-1][0].isspace():
            run.letters.pop()
            run.ink.pop()
        run.text = "".join(letter for letter, *_ in run.letters)
        if run.hidden and run.letters:
            _level(run)
    return [run for run in found if run.text.strip() and run.length > 0]


def _level(run: Run) -> None:
    """Lines that were read on a scan may seem to slant by a hair. Make those level."""
    level = pymupdf.Point(round(run.way.x), round(run.way.y))
    if abs(level) == 1 and abs(run.way - level) * run.length < _HAIR:
        middle = run.origin + run.way * (run.length / 2)
        run.way, run.origin = level, middle - level * (run.length / 2)


def main_way(found: list[Run], level) -> pymupdf.Point:
    """The direction that most words of a page run in; `level` when there are none."""
    letters = Counter()
    for run in found:
        letters[round(run.way.x), round(run.way.y)] += len(run.text)
    way, many = letters.most_common(1)[0] if letters else (level, 0)
    return pymupdf.Point(way) if many > 0.5 * letters.total() and abs(pymupdf.Point(way)) == 1 else level


def _add_letter(found: list[Run], run: Run | None, char: dict, about: tuple, way, back) -> Run | None:
    """Add a letter to the run before it, or start another run. Returns the run it is in."""
    font, flags, size, color, hidden = about
    letter = _PLAIN.get(char["c"], char["c"])
    origin, box = pymupdf.Point(char["origin"]) * back, pymupdf.Rect(char["bbox"]) * back
    ends = [(pymupdf.Point(corner) - origin) for corner in (box.tl, box.tr, box.bl, box.br)]
    end = max(corner.x * way.x + corner.y * way.y for corner in ends)
    if run is not None and run.hidden == hidden:
        start, off = run.along(origin), abs(run.above(origin))
        alike = hidden or (run.font, run.flags, run.color) == (font, flags, color) and abs(run.size - size) < 0.1
        if alike and off < 0.3 * size and -size < start - run.length < (1.5 if letter.isspace() else 2.5) * size:
            run.letters.append((letter, start, max(start + end, start)))
            run.ink.append(box)
            return run
    if letter.isspace():
        return None
    run = Run("", origin, way, font, flags, size, color, hidden, [(letter, 0.0, max(end, 0.01))], [box])
    found.append(run)
    return run


def nearest(found: list[Run], point) -> tuple[Run | None, float]:
    """(the run closest to a spot, how far it is)."""
    far = [run.distance(point) for run in found]
    return (found[far.index(min(far))], min(far)) if far else (None, math.inf)


# ------------------------------------------------------------ what a run is printed in

def lettering(page, run: Run, whole: Run | None = None, found: list[Run] = ()
              ) -> tuple[Lettering, pymupdf.Point, pymupdf.Rect, tuple]:
    """How a run is printed: (its lettering, where its first letter stands on the
    line, the box round its ink, the color of the paper there).
    whole: the run this one is a part of, found: all runs of the page; a few
    letters say little about their font."""
    whole = whole or run
    face = None if run.hidden else face_named(run.font, run.flags)
    look = _Look(page, run)
    if face is not None:
        return Lettering(face.name, run.size, run.color, _wide(face, whole)), run.origin, run.box, look.paper
    likely = ""                                  # the font family of the nearest long line
    if len(whole.text) < _SHORT:
        long, _ = nearest([one for one in found if one.hidden and len(one.text) >= _SHORT], run.origin)
        seen = _Look(page, long).by_picture() if long is not None else None
        likely = seen[0].face.family if seen is not None else ""
    seen = look.by_picture(likely)
    line = _Look(page, whole).by_picture(likely) if seen is not None and whole.text != run.text else None
    if line is not None:                         # the font, size and line of all of it; this part's ink
        made, start, ink = line[0], line[1], seen[2]
        before = min((corner.x - start.x) * run.way.x + (corner.y - start.y) * run.way.y
                     for corner in (ink.tl, ink.tr, ink.bl, ink.br))
        sample = _sample(made.face, run.text)
        first = sample[2] * made.size / 100 * made.wide if sample else 0
        return made, start + run.way * (before - first), ink, look.paper
    if seen is not None:
        return (*seen, look.paper)
    face = face_like(run.font, run.flags)
    color = run.color if not run.hidden else (0, 0, 0)
    return Lettering(face.name, run.size, color, _wide(face, run)), run.origin, run.box, look.paper


def paper_at(page, area) -> tuple:
    """The color that most of an area (in the page's own space) has."""
    clip = (pymupdf.Rect(area) * page.rotation_matrix).normalize()
    picture = page.get_pixmap(dpi=100, clip=clip, annots=False, alpha=False)
    seen = np.frombuffer(picture.samples, np.uint8).reshape(-1, picture.n)[:, :3]
    return tuple(float(part) / 255 for part in np.median(seen, axis=0)) if len(seen) else (1, 1, 1)


def _wide(face: Face, run: Run) -> float:
    """How wide the letters are, against the font's own: judged word by word, as
    the gaps between words are wider in lines that reach both margins."""
    parts = []
    for word in re.finditer(r"\S{3,}", run.text):
        last = run.letters[word.end() - 1]
        own = face.font.text_length(word[0][:-1], run.size)       # up to the last letter: where that one starts
        if own > 0:
            parts.append((last[1] - run.letters[word.start()][1]) / own)
    wide = float(np.median(parts)) if parts else 1.0
    return min(max(wide, _NARROWEST), _WIDEST) if abs(wide - 1) > 0.015 else 1.0


class _Look:
    """The printed letters of a run, cut from a picture of the page and level."""

    def __init__(self, page, run: Run) -> None:
        self.run = run
        size, self.scale = run.size, min(_LOOK_DPI, 4000 / max(run.length, 1) * 72) / 72
        wide, self.up = run.length + 0.6 * size, 1.1 * size          # from 0.3 left of it, and above its line
        high = self.up + 0.45 * size
        corner = run.origin - run.way * (0.3 * size) + pymupdf.Point(run.way.y, -run.way.x) * self.up
        across = pymupdf.Point(-run.way.y, run.way.x)
        corners = [corner, corner + run.way * wide, corner + across * high, corner + run.way * wide + across * high]
        turned = [pymupdf.Point(one) * page.rotation_matrix for one in corners]
        clip = pymupdf.Rect(min(p.x for p in turned), min(p.y for p in turned), max(p.x for p in turned),
                            max(p.y for p in turned)) & page.rect
        self.rgb = np.full((max(1, round(high * self.scale)), max(1, round(wide * self.scale)), 3), 255, np.uint8)
        if not clip.is_empty:
            picture = page.get_pixmap(matrix=pymupdf.Matrix(self.scale, self.scale), clip=clip, annots=False, alpha=False)
            seen = np.frombuffer(picture.samples, np.uint8).reshape(picture.height, picture.width, -1)[..., :3]
            start = np.float32([[p.x * self.scale - picture.x, p.y * self.scale - picture.y] for p in turned[:3]])
            height, width = self.rgb.shape[:2]
            turn = cv2.getAffineTransform(start, np.float32([[0, 0], [width, 0], [0, height]]))
            self.rgb = cv2.warpAffine(seen, turn, (width, height), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        self.corner, self.across = corner, across
        self.paper = tuple(float(np.median(self.rgb[..., k])) / 255 for k in range(3))

    def _ink(self):
        """(how dark each spot is against the paper, 0 to 1; the letters' own ink
        only, without rules, specks and the lines above and below)."""
        away = np.abs(self.rgb.astype(np.float32) - np.float32(self.paper) * 255).max(axis=2)
        strong = np.percentile(away, 99.5)
        if strong < 40:
            return None
        ink = np.clip(away / strong, 0, 1)
        count, names, about, _ = cv2.connectedComponentsWithStats((ink > 0.4).astype(np.uint8), connectivity=8)
        line, size = self.up * self.scale, self.run.size * self.scale
        keep = np.zeros(count, bool)
        for k in range(1, count):
            x, y, wide, high, many = about[k]
            rule = wide > 2.5 * size and high < 0.25 * size or high > 1.35 * size
            inside = line - 0.95 * size < y + high / 2 < line + 0.2 * size
            keep[k] = not rule and inside and many >= 0.004 * size * size
        spread = cv2.dilate(keep[names].astype(np.uint8), np.ones((3, 3), np.uint8))
        return ink * spread if keep.any() else None

    def by_picture(self, likely: str = "") -> tuple[Lettering, pymupdf.Point, pymupdf.Rect] | None:
        """The usual font that looks most like the printed letters; None when
        there are none to be seen. likely: a font family that wins a close call."""
        ink = self._ink()
        if ink is None:
            return None
        rows, columns = np.flatnonzero(ink.max(axis=1) > 0.4), np.flatnonzero(ink.max(axis=0) > 0.4)
        top, bottom, left, right = rows[0], rows[-1] + 1, columns[0], columns[-1] + 1
        seen = ink[top:bottom, left:right]
        best = None
        for place, face in enumerate(usual_faces()):
            made = _sample(face, self.run.text)
            if made is None:
                continue
            sample, rise, before = made                # letters of size 100, cut to their ink
            grow = (bottom - top) / sample.shape[0]
            wide = (right - left) / sample.shape[1] / grow
            fitted = cv2.resize(sample, (right - left, bottom - top), interpolation=cv2.INTER_AREA)
            score = (max(_alike(seen, _scanned(fitted, blur * self.scale)) for blur in _BLURS)
                     - 0.35 * abs(math.log(wide)) - 0.0005 * place + _BONUS * (face.family == likely))
            if best is None or score > best[0]:
                best = score, face, grow * 100 / self.scale, wide, top + rise * grow, left - before * grow * wide
        if best is None:
            return None
        score, face, size, wide, line, start = best
        if 0.8 < wide < 1.25:
            # Thin tops and tails get lost in a scan. See whether the letters fit as wide as they were made.
            sample, rise, before = _sample(face, self.run.text)
            grow = (right - left) / sample.shape[1]
            whole = cv2.resize(sample, (right - left, max(1, round(sample.shape[0] * grow))), interpolation=cv2.INTER_AREA)
            room = whole.shape[0] // 4 + 2
            tall = np.pad(ink[:, left:right], ((room, room), (0, 0)))
            if whole.shape[0] < tall.shape[0]:
                fits = [_alike(tall[y:y + whole.shape[0]], whole)
                        for y in range(max(0, top - room), min(top + 2 * room, tall.shape[0] - whole.shape[0]))]
                if fits and max(fits) > score - 0.04:
                    place = max(0, top - room) + fits.index(max(fits)) - room
                    size, wide, line, start = grow * 100 / self.scale, 1.0, place + rise * grow, left - before * grow
        wide = min(max(wide, _NARROWEST), _WIDEST) if abs(wide - 1) > 0.03 else 1.0
        strong = self.rgb[top:bottom, left:right][seen > 0.85]
        color = tuple(float(np.median(strong[:, k])) / 255 for k in range(3)) if len(strong) else (0, 0, 0)
        if max(color) < 0.55 and max(color) - min(color) < 0.12:
            color = (0, 0, 0)                              # black ink that the scanner saw as dark gray
        corners = [self._on_page(x, y) for x in (left, right) for y in (top, bottom)]
        box = pymupdf.Rect(min(p.x for p in corners), min(p.y for p in corners), max(p.x for p in corners),
                           max(p.y for p in corners))
        return Lettering(face.name, round(size * 2) / 2 if size > 5 else size, color, wide), self._on_page(start, line), box

    def _on_page(self, x: float, y: float) -> pymupdf.Point:
        return self.corner + self.run.way * (x / self.scale) + self.across * (y / self.scale)


def _scanned(letters, blur: float):
    """Sharp letters as a scanner sees them: a little blurred, so that thin ones look
    bolder than they are. blur: in picture dots."""
    if not blur:
        return letters
    soft = cv2.GaussianBlur(letters.astype(np.float32), (0, 0), blur)
    return np.clip(soft / max(float(np.percentile(soft, 99.5)), 0.01), 0, 1)


def _alike(one, two) -> float:
    """How alike two pictures of letters are: 1 is the same. Blurred a little, as
    a scan's letters never lie exactly over a font's."""
    blur = max(1, round(one.shape[0] / 20)) * 2 + 1
    one, two = (cv2.GaussianBlur(each.astype(np.float32), (blur, blur), 0) for each in (one, two))
    return float((one * two).sum() / math.sqrt(float((one * one).sum()) * float((two * two).sum()) or 1))


def _sample(face: Face, text: str):
    """(words drawn in a font at size 100, cut to their ink; how far their line
    is below its top; how far the ink starts after the first letter's place)."""
    font = face.font
    if not all(letter.isspace() or font.has_glyph(ord(letter)) for letter in text):
        return None
    with pymupdf.open() as doc:
        page = doc.new_page(width=font.text_length(text, 100) + 80, height=200)
        writer = pymupdf.TextWriter(page.rect)
        writer.append((40, 130), text, font=font, fontsize=100)
        writer.write_text(page)
        zoom = min(1.0, 6000 / page.rect.width)
        picture = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
        ink = 1 - np.frombuffer(picture.samples, np.uint8).reshape(picture.height, picture.width) / 255
    rows, columns = np.flatnonzero(ink.max(axis=1) > 0.4), np.flatnonzero(ink.max(axis=0) > 0.4)
    if not len(rows):
        return None
    ink = ink[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]
    if zoom < 1:
        ink = cv2.resize(ink, None, fx=1 / zoom, fy=1 / zoom)
    return ink, 130 - rows[0] / zoom, columns[0] / zoom - 40


# ------------------------------------------------------------ words to put on a page

def length_of(text: str, look: Lettering) -> float:
    return look.face.font.text_length(text, look.size) * look.wide


def wrapped(text: str, look: Lettering, room: float) -> str:
    """The words with line breaks where a line would be longer than `room`."""
    lines = []
    for line in text.split("\n"):
        while length_of(line, look) > room and " " in line.strip():
            cut = len(line)
            while length_of(line[:cut], look) > room and " " in line[:cut].strip():
                cut = line[:cut].rstrip().rfind(" ")
            lines.append(line[:cut].rstrip())
            line = line[cut:].lstrip()
        lines.append(line)
    return "\n".join(lines)


def size_of(text: str, look: Lettering) -> tuple[float, float, float]:
    """(how wide the words are, how tall, how far their first line is below the top)."""
    font, lines = look.face.font, text.split("\n")
    rise, drop = max(font.ascender, 0.75) * look.size, max(-font.descender, 0.22) * look.size
    wide = max(length_of(line, look) for line in lines)
    return max(wide, 1) + 2, rise + drop + (len(lines) - 1) * LEADING * look.size + 2, rise + 1


def drawing_of(text: str, look: Lettering) -> pymupdf.Document:
    """A PDF of one page, as big as the words, with nothing but the words on it."""
    wide, tall, line = size_of(text, look)
    doc = pymupdf.open()
    page = doc.new_page(width=wide / look.wide, height=tall)         # squeezed when it is put on the page
    writer = pymupdf.TextWriter(page.rect, color=look.color)
    for k, words in enumerate(text.split("\n")):
        if words.strip():
            writer.append((1 / look.wide, line + k * LEADING * look.size), words.replace("\t", "    "),
                          font=look.face.font, fontsize=look.size)
    writer.write_text(page)
    doc.subset_fonts()
    with doc:
        return pymupdf.open("pdf", doc.tobytes(garbage=3, deflate=True))
