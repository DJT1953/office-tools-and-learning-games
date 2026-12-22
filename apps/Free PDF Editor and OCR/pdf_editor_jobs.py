"""The long jobs of PDF Editor: reading words, cleaning scans, saving, printing.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

A job is a generator that does a small part of the work, yields a Progress, and
at the end returns its result. Job runs it on a thread of its own behind a
window that shows how far it is. PyMuPDF must not be used by two threads at
once, so nothing else may touch the PDF until the job is over: the window that
asks for the job stops its page view first (PageView.hold).

Reading and cleaning leave every page either untouched or fully done, also when
they are stopped partway, and the whole run is one step for Undo.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import pymupdf
from PySide6.QtCore import QRectF, QSizeF, Qt, QTimer
from PySide6.QtGui import QPageLayout, QPageSize, QPainter
from PySide6.QtWidgets import QProgressBar

import pdf_editor_ocr as ocr
import pdf_editor_scan as scan
from pdf_editor_dialogs import Asking, label, pages_words
from pdf_editor_view import picture_of

SAFETY_EVERY = 300               # seconds between two safety copies in a long job
PAPER_SLACK = 6                                # points a page may be larger than the paper
PRINT_DPI = 300


class Stopped(Exception):
    """Thrown into a job when the person presses Stop: it puts things in order,
    and returns what it did until then."""


@dataclass
class Progress:
    done: int
    total: int
    text: str = ""               # what is being done now


def minutes_left(progress: Progress, seconds: float) -> str:
    """About how long it still takes, after `seconds` of work."""
    if not progress.done or seconds < 5:
        return ""
    left = seconds / progress.done * (progress.total - progress.done)
    if left < 60:
        return "less than a minute left"
    minutes = round(left / 60)
    if minutes < 100:
        return f"about {minutes} minute{'s' * (minutes != 1)} left"
    return f"about {left / 3600:.1f} hours left"


class Job(Asking):
    """Runs a generator of Progress. stopped: whether the person pressed Stop;
    result: what the generator returned (None if it doesn't handle Stopped)."""

    def __init__(self, parent, heading: str, steps, stop_words: str = "Stop") -> None:
        super().__init__(parent, heading)
        self.steps, self.result, self.stopped = steps, None, False
        self.error: BaseException | None = None
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.line = label("Getting ready...")
        self.body.addWidget(self.bar)
        self.body.addWidget(self.line)
        self.stop = self.add_button(stop_words, self.ask_to_stop) if stop_words else None
        self._thread = ThreadPoolExecutor(1)
        self._step = None
        self._began = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(15)
        self._timer.timeout.connect(self._look)

    def run(self):
        """Do it all; returns the result, or raises what went wrong."""
        self._step = self._thread.submit(next, self.steps)
        self._timer.start()
        self.exec()
        self._thread.shutdown()
        if self.error is not None:
            raise self.error
        return self.result

    def ask_to_stop(self) -> None:
        self.stopped = True
        self.stop.setEnabled(False)
        self.line.setText("Stopping...")

    def reject(self) -> None:                  # Esc or the X: the same as Stop
        if self.stop is not None:
            self.ask_to_stop()

    def _look(self) -> None:
        if not self._step.done():
            return
        try:
            progress = self._step.result()
        except StopIteration as end:
            self.result = end.value
            return self._over()
        except Stopped:
            return self._over()
        except BaseException as error:
            self.error = error
            return self._over()
        if self.stopped:
            self._step = self._thread.submit(self.steps.throw, Stopped())
            return
        self.bar.setRange(0, progress.total)
        self.bar.setValue(progress.done)
        self.line.setText("\n".join(filter(None, (
            progress.text, minutes_left(progress, time.monotonic() - self._began)))))
        self._step = self._thread.submit(next, self.steps)

    def _over(self) -> None:
        self._timer.stop()
        self.accept()


# ---------------------------------------------------------------- looking first

@dataclass
class Look:
    """What a run over some pages would meet."""
    to_read: list[int] = field(default_factory=list)       # pages whose words aren't there yet
    has_words: int = 0                                     # pages with words of their own
    was_read: int = 0                                      # pages with hidden words already
    dirty_scans: list[int] = field(default_factory=list)   # scans not straightened yet
    scans: list[int] = field(default_factory=list)


def look_over(doc, pnos: list[int]):
    """Job: sort the pages. Returns a Look."""
    found = Look()
    for number, pno in enumerate(pnos):
        yield Progress(number, len(pnos), f"Looking at page {pno + 1}")
        page = doc[pno]
        kind = scan.page_kind(page)
        if kind == "scan":
            found.scans.append(pno)
            if not scan.is_straightened(page):
                found.dirty_scans.append(pno)
        if kind == "text":
            found.has_words += 1
        elif ocr.has_text_layer(page):
            found.was_read += 1
        elif page.get_bboxlog():               # anything at all on it
            found.to_read.append(pno)
    return found


# ---------------------------------------------------------------- safety copies

class _Safety:
    """Keeps a safety copy fresh during a long job. A disk that is full is no
    reason to stop, so a copy that can't be written is only noted."""

    def __init__(self, pdf, copy) -> None:
        self.pdf, self.copy, self.problem, self._last = pdf, copy, "", 0.0

    def refresh(self, always: bool = False) -> None:
        if self.copy is None or not (always or time.monotonic() - self._last > SAFETY_EVERY):
            return
        try:
            self.copy.refresh(self.pdf)
            self.problem = ""
        except Exception as error:
            self.problem = str(error)
        self._last = time.monotonic()


# ---------------------------------------------------------------- cleaning scans

@dataclass
class Cleaned:
    pages: list[int] = field(default_factory=list)         # pages that were changed
    turned: dict[int, float] = field(default_factory=dict) # page: degrees it was turned back
    whitened: int = 0
    specks: int = 0
    words_gone: list[int] = field(default_factory=list)    # their hidden words no longer fitted
    left: dict[int, str] = field(default_factory=dict)     # page: why it couldn't be cleaned

    def forget(self, pno: int) -> None:
        """This page was put back as it was."""
        self.pages.remove(pno)
        self.turned.pop(pno, None)


def _clean(pdf, pno: int, done: Cleaned, **what) -> bool:
    """Clean one page, as one step for Undo. False if it can't be cleaned."""
    try:
        result = pdf.history.change_pages(pdf.doc, "Clean up page", [pno],
                                          lambda: scan.clean_page(pdf.doc[pno], **what))
    except (scan.CantClean, scan.NotAScan) as error:
        done.left[pno] = str(error)
        return False
    if pno not in done.pages:
        done.pages.append(pno)
    if result.angle:
        done.turned[pno] = result.angle
    done.whitened += result.whitened
    done.specks += result.specks_removed
    if result.text_layer_removed:
        done.words_gone.append(pno)
    return True


def clean_up(pdf, pnos: list[int], copy=None, *, straighten: bool, whiten: bool, despeckle: bool):
    """Job: clean these scans. Returns a Cleaned. One undo step, which the
    caller closes (PdfDoc.history.close_group), also after a stop."""
    done, safety = Cleaned(), _Safety(pdf, copy)
    try:
        if len(pnos) > 3:
            yield Progress(0, len(pnos), "Making a safety copy")
            safety.refresh(always=True)
        for number, pno in enumerate(pnos):
            yield Progress(number, len(pnos), f"Cleaning page {pno + 1} ({number + 1} of {len(pnos)})")
            _clean(pdf, pno, done, do_straighten=straighten, do_whiten=whiten, do_despeckle=despeckle)
            if len(pnos) > 3:
                safety.refresh()
    except Stopped:
        pass
    if len(pnos) > 3 and done.pages:
        safety.refresh(always=True)
    return done


# ---------------------------------------------------------------- reading words

@dataclass
class Read:
    pages: list[int] = field(default_factory=list)         # pages whose words were added
    words: int = 0
    empty: list[int] = field(default_factory=list)         # nothing readable on them
    unsure: dict[int, int] = field(default_factory=dict)   # page: spots too faint to read
    failed: dict[int, str] = field(default_factory=dict)
    cleaned: Cleaned = field(default_factory=Cleaned)


def read_words(pdf, pnos: list[int], copy=None, clean_first=(), worker=None):
    """Job: read these pages and lay their words over them, unseen. The scans in
    `clean_first` are straightened before they are read, and whitened and freed
    of specks after (reading is better before whitening). Returns a Read. One
    undo step, which the caller closes."""
    done, safety, total = Read(), _Safety(pdf, copy), len(pnos)
    worker = worker or ocr.OcrWorker()
    left, waiting = list(pnos), {}                 # waiting: page -> the DPI it was drawn at
    turned = None                                  # a page that is straightened but not read yet
    try:
        yield Progress(0, total, "Making a safety copy")
        safety.refresh(always=True)
        while left or waiting:
            number = total - len(left) - len(waiting)
            yield Progress(number, total, f"Reading page {(list(waiting) + left)[0] + 1} "
                                          f"({number + 1} of {total})")
            # While one page is read the next is drawn; but a scan that has to be
            # straightened goes alone, so that stopping can put it back.
            alone = left and left[0] in clean_first
            if left and not waiting or (left and len(waiting) < 2 and not alone
                                        and not any(pno in clean_first for pno in waiting)):
                pno = left.pop(0)
                if alone and _clean(pdf, pno, done.cleaned, do_straighten=True, do_whiten=False,
                                    do_despeckle=False):
                    turned = pno
                png, waiting[pno] = ocr.page_png(pdf.doc[pno])
                worker.submit(pno, png)
                continue
            for pno, words in worker.poll():
                dpi = waiting.pop(pno)
                if isinstance(words, Exception):
                    done.failed[pno] = str(words)
                else:
                    _place(pdf, pno, words, dpi, done)
                turned = None
                if pno in clean_first:
                    _clean(pdf, pno, done.cleaned, do_straighten=False, do_whiten=True, do_despeckle=True)
                safety.refresh()
            time.sleep(0.02)
    except Stopped:
        if turned is not None:
            pdf.history.drop_last()
            done.cleaned.forget(turned)
    finally:
        worker.stop()
    if done.pages:
        safety.refresh(always=True)
    return done


def _place(pdf, pno: int, words, dpi: int, done: Read) -> None:
    page = pdf.doc[pno]
    words = ocr.new_words(page, words, dpi)
    unsure = len(ocr.unsure_spots(page, words, dpi))
    if unsure:
        done.unsure[pno] = unsure
    if pdf.history.change_pages(pdf.doc, "Read page", [pno],
                                lambda: ocr.place_words(pdf.doc[pno], words, dpi)):
        done.pages.append(pno)
        done.words += sum(len(word.text.split()) for word in words)
    else:
        done.empty.append(pno)


# ---------------------------------------------------------------- saving and the rest

def in_one_go(work):
    """Job: something that can't be divided, such as writing a file."""
    yield Progress(0, 0)
    return work()


def page_by_page(pnos: list[int], work, text: str = "Page {}"):
    """Job: work(pno) for each page; returns the list of what it returned."""
    made = []
    for number, pno in enumerate(pnos):
        yield Progress(number, len(pnos), text.format(pno + 1))
        made.append(work(pno))
    return made


# ---------------------------------------------------------------- printing

def too_large(doc, pnos: list[int], printer) -> list[int]:
    """The pages that are larger than the paper in the printer, whichever way it lies."""
    paper = printer.pageLayout().pageSize().sizePoints()
    short, long = sorted((paper.width(), paper.height()))
    return [pno for pno in pnos if min(doc[pno].rect.br) > short + PAPER_SLACK
            or max(doc[pno].rect.br) > long + PAPER_SLACK]


def print_pages(doc, pnos: list[int], printer, real_size: bool = False):
    """Job: print pages, markups too, the paper turned the way the page lies.
    Each is as large as the paper allows; or its real size, in the middle of the
    paper. Returns how many were printed."""
    painter = QPainter()
    printer.setFullPage(real_size)             # else the edges it can't reach count as margins
    try:
        for number, pno in enumerate(pnos):
            yield Progress(number, len(pnos), f"Sending page {pno + 1} to the printer")
            page = doc[pno]
            wide = page.rect.width > page.rect.height
            printer.setPageOrientation(QPageLayout.Orientation.Landscape if wide
                                       else QPageLayout.Orientation.Portrait)
            if number == 0:
                if not painter.begin(printer):
                    raise OSError("The printer didn't answer. See that it is on, and try again.")
            else:
                printer.newPage()
            paper = printer.pageRect(printer.Unit.DevicePixel)
            fit = (printer.resolution() / 72 if real_size else
                   min(paper.width() / page.rect.width, paper.height() / page.rect.height))
            zoom, part = fit * min(1.0, PRINT_DPI / printer.resolution()), page.rect
            if real_size:                      # only what the paper has room for: a sheet may be huge
                middle, across, down = (part.tl + part.br) / 2, paper.width() / fit / 2, paper.height() / fit / 2
                part = part & pymupdf.Rect(middle.x - across, middle.y - down, middle.x + across, middle.y + down)
            image = picture_of(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=part, alpha=False))
            size = QSizeF(part.width * fit, part.height * fit)
            painter.drawImage(QRectF((paper.width() - size.width()) / 2, (paper.height() - size.height()) / 2,
                                     size.width(), size.height()), image)
    finally:
        if painter.isActive():
            painter.end()
    return len(pnos)


# ---------------------------------------------------------------- what is told afterward

def pages_listed(pnos) -> str:
    """"page 4" or "pages 1-3, 8"."""
    pnos, runs = sorted(pnos), []
    for pno in pnos:
        if runs and runs[-1][1] == pno - 1:
            runs[-1][1] = pno
        else:
            runs.append([pno, pno])
    words = ", ".join(f"{a + 1}" if a == b else f"{a + 1}-{b + 1}" for a, b in runs[:12])
    return ("page " if len(pnos) == 1 else "pages ") + words + (" and more" if len(runs) > 12 else "")


def _reasons(left: dict[int, str]) -> list[str]:
    """One line for each reason, with its pages."""
    by_reason: dict[str, list[int]] = {}
    for pno, reason in left.items():
        by_reason.setdefault(reason, []).append(pno)
    return [f"Not cleaned, {pages_listed(pnos)}: {reason}" for reason, pnos in by_reason.items()]


def cleaned_words(done: Cleaned) -> str:
    """What cleaning did, in plain sentences."""
    lines = []
    if len(done.pages) == 1 and done.turned:
        [(pno, angle)] = done.turned.items()
        lines.append(f"Straightened page {pno + 1} by {abs(angle):.1f} degrees.")
    elif done.turned:
        lines.append(f"Straightened {pages_words(len(done.turned))}.")
    if done.whitened:
        lines.append(f"Whitened {pages_words(done.whitened)}.")
    if done.specks:
        lines.append(f"Removed {done.specks:,} speck{'s' * (done.specks != 1)}.")
    if not lines and done.pages:
        lines.append("Nothing needed doing: " + ("that page is" if len(done.pages) == 1 else "those pages are")
                     + " already level and clean.")
    if done.words_gone:
        lines.append(f"The hidden words of {pages_listed(done.words_gone)} no longer fitted, so they were taken "
                     "off. Press [Make searchable] to read them again.")
    return "\n".join(lines + _reasons(done.left))


def read_summary(done: Read) -> str:
    """What reading did, in plain sentences."""
    lines = [f"Read {done.words:,} words on {pages_words(len(done.pages))}. [Find words] finds them now."
             if done.pages else "No words were added."]
    if done.empty:
        lines.append(f"Nothing to read on {pages_listed(done.empty)}.")
    if done.unsure:
        spots = sum(done.unsure.values())
        lines.append(f"{spots} spot{'s were' if spots != 1 else ' was'} too faint to read, on "
                     f"{pages_listed(done.unsure)}. A search won't find them, so check those by eye.")
    for reason in dict.fromkeys(done.failed.values()):
        pages = [pno for pno, words in done.failed.items() if words == reason]
        lines.append(f"Not read, {pages_listed(pages)}: {reason}")
    cleaned = cleaned_words(done.cleaned)
    return "\n".join(lines + ([cleaned] if cleaned else []))
