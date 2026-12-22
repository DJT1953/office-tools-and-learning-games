"""Taking a piece out of a page for PDF Editor: to copy it, or keep it as a
picture, a small PDF or a stamp of one's own.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

A Piece is taken in one of two ways: everything in the box, cut off at its
edges, or only the things that are all the way inside it (a line that runs on
past the edge is left out whole). On a drawing a thing is a shape or a word; on
a scan, which is one big picture, it is a patch of ink that hangs together.

The small PDF is a sharp picture of the area with its words laid over it unseen,
so it can be searched. A cut-down copy of the page itself would look the same
but carry along everything outside the area, where anybody could dig it out.

Own stamps are PNG files in the "My stamps" settings folder. Their white is
see-through, so a stamp doesn't hide the lines under it.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import os
import re

import cv2
import numpy as np
import pymupdf

import pdf_editor_flat as flat
import pdf_editor_settings as settings
from pdf_editor_scan import page_kind, whiten

DPI = 300
MOST_PIXELS = 40_000_000          # an area of a big sheet is drawn a little less sharply
TOO_SMALL = "Drag a bigger box: there is nothing in that one."
NOTHING_INSIDE = ("Nothing is all the way inside that box. Drag a bigger one, or pick "
                  "\"Everything in the box, cut off at its edges\".")


class Piece:
    """An area of a page (a rectangle in its unrotated space), markups too.
    whole_things: only what is all the way inside."""

    def __init__(self, page, rect, whole_things: bool = False) -> None:
        shown = _as_seen(page, rect) & page.rect
        if shown.width < 1 or shown.height < 1:
            raise ValueError(TOO_SMALL)
        self.width, self.height = shown.width, shown.height        # in points
        if not whole_things:
            self._take(page, shown)
        elif page_kind(page) == "scan":
            self._take(page, shown)
            self.pixels = _without_cut_ink(self.pixels)
        else:
            with pymupdf.open() as copy:
                self._take(_without_cut_shapes(page, pymupdf.Rect(rect).normalize(), copy), shown)
        if whole_things:
            inside = [k for k, (box, _) in enumerate(self.words)
                      if pymupdf.Rect(0, 0, self.width, self.height).contains(_ink_of(box))]
            self.words, self._lines = [self.words[k] for k in inside], [self._lines[k] for k in inside]
            if np.ptp(self.pixels.reshape(-1, 3).astype(np.int16), axis=0).max() < 60:      # all paper
                raise ValueError(NOTHING_INSIDE)

    def _take(self, page, shown) -> None:
        zoom = min(DPI / 72, (MOST_PIXELS / (shown.width * shown.height)) ** 0.5)
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=shown, alpha=False)
        rows = np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.stride)
        self.pixels = rows[:, :pixmap.width * 3].reshape(pixmap.height, pixmap.width, 3)   # RGB
        self.dpi = round(zoom * 72)
        self.words, self._lines = [], []          # (box in the piece, word), and each word's line
        for x0, y0, x1, y1, word, block, line, _ in page.get_text("words"):
            box = _as_seen(page, (x0, y0, x1, y1))
            if shown.contains((box.tl + box.br) / 2):
                self.words.append((box - (shown.x0, shown.y0, shown.x0, shown.y0), word))
                self._lines.append((block, line))

    def png(self) -> bytes:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, self.pixels.shape[1], self.pixels.shape[0],
                                self.pixels.tobytes(), False)
        pixmap.set_dpi(self.dpi, self.dpi)
        return pixmap.tobytes("png")

    def text(self) -> str:
        """The words, in the order the page has them, line by line."""
        lines = {}
        for (_, word), line in zip(self.words, self._lines):
            lines.setdefault(line, []).append(word)
        return "\n".join(" ".join(words) for words in lines.values())

    def save_png(self, path: str) -> None:
        _write(path, self.png())

    def save_pdf(self, path: str) -> None:
        """A new one-page PDF the size of the area."""
        with pymupdf.open() as doc:
            page = doc.new_page(width=self.width, height=self.height)
            page.insert_image(page.rect, stream=self.png())
            for box, word in self.words:
                up = box.height > box.width * 1.5 and len(word) > 1      # it runs up the page
                long, high = (box.height, box.width) if up else (box.width, box.height)
                size = min(high * 0.8, long / max(pymupdf.get_text_length(word, "helv", 1), 0.01))
                start = (box.x1 - high * 0.2, box.y1) if up else (box.x0, box.y1 - high * 0.2)
                page.insert_text(start, word, fontsize=max(size, 1), rotate=90 if up else 0, render_mode=3)
            _write(path, doc.tobytes(garbage=3, deflate=True))

    def save_stamp(self, name: str) -> str:
        """Keep it as a stamp; returns its file. A name that is taken gets a number."""
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
        name = " ".join(name.split()).strip(" .") or "My stamp"
        path, number = os.path.join(stamp_folder(), name + ".png"), 2
        while os.path.exists(path):
            path, number = os.path.join(stamp_folder(), f"{name} ({number}).png"), number + 1
        scanned = np.median(self.pixels) < 250                     # gray or yellowed paper
        _write(path, see_through(whiten(self.pixels) if scanned else self.pixels))
        return path


def _as_seen(page, rect) -> pymupdf.Rect:
    return (pymupdf.Rect(rect) * page.rotation_matrix).normalize()


def _ink_of(box) -> pymupdf.Rect:
    """A word's box reaches above and below its letters: this is nearer to them."""
    slack = min(box.width, box.height) * 0.2
    return pymupdf.Rect(box.x0 + slack, box.y0 + slack, box.x1 - slack, box.y1 - slack)


def _without_cut_shapes(page, rect, copy):
    """A copy of the page, in the empty PDF `copy`, with only the words, shapes
    and markups that are all the way inside `rect`."""
    copy.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
    page = copy[0]
    for xref in [annot.xref for annot in page.annots() if not rect.contains(annot.rect)]:
        page.delete_annot(next(annot for annot in page.annots() if annot.xref == xref))
    flat.flatten(copy, keep=False)             # markups and form boxes become part of the page
    page = copy[0]
    far = 20_000
    outside = [(-far, -far, far, rect.y0), (-far, rect.y1, far, far),
               (-far, rect.y0, rect.x0, rect.y1), (rect.x1, rect.y0, far, rect.y1)]
    cut = [_ink_of(pymupdf.Rect(word[:4])) for word in page.get_text("words")]
    for box in outside + [box for box in cut if box.intersects(rect) and not rect.contains(box)]:
        page.add_redact_annot(box, fill=False, cross_out=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                          text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    return copy[0]


def _without_cut_ink(pixels):
    """A piece of a scan without the ink that runs on past its edges."""
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = (gray <= level).astype(np.uint8)
    _, labels = cv2.connectedComponents(ink, connectivity=8)
    edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    cut = np.isin(labels, edge[edge > 0]).astype(np.uint8)
    cut = cv2.dilate(cut, np.ones((5, 5), np.uint8)) & ~((ink == 1) & (cut == 0)).astype(np.uint8)
    paper = np.median(pixels[ink == 0], axis=0) if (ink == 0).any() else 255
    cleaned = pixels.copy()
    cleaned[cut == 1] = paper
    return cleaned


def _write(path: str, data: bytes) -> None:
    """Write a file whole or not at all."""
    part = path + ".saving-tmp"
    try:
        with open(part, "wb") as file:
            file.write(data)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


# ---------------------------------------------------------------- stamps of one's own

def stamp_folder() -> str:
    path = os.path.join(settings.folder(), "My stamps")
    os.makedirs(path, exist_ok=True)
    return path


def own_stamps() -> list[tuple[str, str]]:
    """(name, file) of each, by name."""
    names = [name[:-4] for name in os.listdir(stamp_folder()) if name.lower().endswith(".png")]
    return [(name, os.path.join(stamp_folder(), name + ".png")) for name in sorted(names, key=str.lower)]


def see_through(pixels) -> bytes:
    """A PNG that looks the same on white paper, with its white see-through."""
    dark = 255 - pixels
    ink = cv2.max(cv2.max(dark[..., 0], dark[..., 1]), dark[..., 2])     # how much ink covers the paper
    red, green, blue = cv2.split(255 - cv2.divide(dark, cv2.merge([ink] * 3), scale=255))
    return cv2.imencode(".png", cv2.merge([blue, green, red, ink]))[1].tobytes()


def remove_stamp(path: str) -> None:
    os.remove(path)
