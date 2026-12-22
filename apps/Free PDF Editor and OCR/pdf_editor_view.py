"""The scrolling view of the pages in PDF Editor.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

The pages lie one under another. Only what is in view is drawn, in squares of
at most TILE pixels, one square each time the window has nothing else to do,
so that a big plan sheet never freezes it. Until a page's squares are ready, a
smaller picture of the page stands in for them, stretched.

Three spaces:
* page space: PyMuPDF's unrotated page space, where markups and words are;
* shown space: the page as it is seen (turned, cropped), in points;
* view space: pixels in the window.
view_to_page and page_to_view go between the first and the last.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import math
from bisect import bisect_right
from collections import Counter, OrderedDict

import pymupdf
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractScrollArea, QSizePolicy

GAP = 8                        # pixels between two pages
MARGIN = 8                     # pixels round the pages
TILE = 800                     # pixels; a square that is drawn at one go
TILES_KEPT = 140               # about 270 MB of pictures at most
PREVIEW = 900                  # pixels; the longer side of the stand-in picture
PREVIEWS_KEPT = 60
LISTS_KEPT = 30                # pages whose drawing steps are kept ready
ZOOM_LEAST, ZOOM_MOST = 0.05, 8.0
FULL_SIZE = 96 / 72            # pixels for a point at 100%
BACKDROP = QColor("#8a8f94")


class _Kept(OrderedDict):
    """The newest `limit` things; the one not used for longest goes first."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def get(self, key, default=None):
        if key not in self:
            return default
        self.move_to_end(key)
        return self[key]

    def put(self, key, value) -> None:
        self[key] = value
        self.move_to_end(key)
        while len(self) > self.limit:
            self.popitem(last=False)


def picture_of(pixmap) -> QImage:
    """A PyMuPDF picture (RGB, not see-through) as one Qt can draw."""
    return QImage(pixmap.samples, pixmap.width, pixmap.height, pixmap.stride,
                  QImage.Format.Format_RGB888).copy()


class PageView(QAbstractScrollArea):
    page_changed = Signal(int)         # the page in the middle of the view (0-based)
    zoom_changed = Signal(float)       # 1.0 is full size
    page_turned = Signal(int)          # a page is shown turned for a while, or as it was again

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.pdf = None
        self.tool = None
        self.zoom = 1.0
        self.hits: list[tuple[int, pymupdf.Rect]] = []
        self.hit_at = -1
        self._fit = "width"            # "width", "page" or "" (a zoom picked by hand)
        self._room = None              # the room there was for the pages when they were laid out
        self._turned = None            # a page shown turned: (page, spot, rotation, fit, zoom, the bars) before
        self._sizes: list[tuple[float, float]] = []
        self._tops: list[float] = []   # of each page, in pixels, in the long strip of pages
        self._page = 0
        self._moving = False           # while the bars are being set for a new layout
        self._tiles = _Kept(TILES_KEPT)
        self._previews = _Kept(PREVIEWS_KEPT)
        self._lists = _Kept(LISTS_KEPT)
        self._age = Counter()          # how often each page changed; an older picture stays in
                                       # view until the new one is ready
        self._held = False             # while a long job works on the PDF, nothing is drawn
        self._pan = None               # (where the mouse went down, where the bars were)
        self._bad: set[int] = set()    # pages that can't be drawn
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._draw_next)
        self._mouse = QPointF()        # where a drag is now
        self._puller = QTimer(self)    # runs while a drag is outside the view
        self._puller.setInterval(40)
        self._puller.timeout.connect(self._pull)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(200, 200)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.viewport().setMouseTracking(True)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)

    # -- the document ----------------------------------------------------------

    def set_document(self, pdf, page: int = 0) -> None:
        """Show an open PdfDoc (or None for nothing)."""
        self.pdf = pdf
        self.hits, self.hit_at = [], -1
        self._fit = self._fit or "width"
        self._forget_pictures()
        self._measure()
        self._page = 0
        self._use_fit()
        self.go_to(page)
        self._wake()

    def refresh(self, pnos: list[int] | None = None) -> None:
        """Draw these pages again (None: all, after pages came, went or moved)."""
        if self.pdf is None:
            return
        if self.tool is not None:
            self.tool.pages_changed(pnos)
        page = self.current_page()
        if pnos is None or self.pdf.page_count != len(self._sizes):
            sizes = self._sizes
            self._forget_pictures()
            self._measure()
            if self._sizes != sizes:
                self._use_fit()
                self.go_to(page)
            self._wake()
            return
        resized = False
        for pno in pnos:
            self._lists.pop(pno, None)
            self._age[pno] += 1
            self._bad.discard(pno)
            size = self._size_of(pno)
            resized = resized or size != self._sizes[pno]
            self._sizes[pno] = size
        if resized:
            self._use_fit()
            self.go_to(page)
        self._wake()

    def turn_page(self, pno: int, angle: int, spot) -> None:
        """Show a page turned to `angle`, until turn_back(). The zoom stays as it is,
        and the spot (on the page) where it is on the screen."""
        self.turn_back()
        self._turned = (pno, spot, self.pdf.doc[pno].rotation, self._fit, self.zoom,
                        self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        self._fit = ""
        self._set_angle(pno, angle, spot)

    @property
    def is_turned(self) -> bool:
        return self._turned is not None

    def turn_back(self) -> None:
        """Show the page as it was before turn_page(), if there is one."""
        if self._turned is None:
            return
        (pno, spot, angle, fit, zoom, across, down), self._turned = self._turned, None
        same = abs(self.zoom - zoom) < 1e-6
        self._fit = fit if same else ""
        self._set_angle(pno, angle, spot)
        if same:
            self.horizontalScrollBar().setValue(across)
            self.verticalScrollBar().setValue(down)

    def _set_angle(self, pno: int, angle: int, spot) -> None:
        room = QRectF(self.viewport().rect())
        before = self.page_to_view(pno, spot)
        self.pdf.doc[pno].set_rotation(angle)
        self.refresh([pno])
        now = self.page_to_view(pno, spot)
        across, down = self.horizontalScrollBar(), self.verticalScrollBar()
        across.setValue(round(across.value() + now.x() - min(max(before.x(), 40), room.width() * 0.6)))
        down.setValue(round(down.value() + now.y() - min(max(before.y(), 60), room.height() - 90)))
        self.page_turned.emit(pno)

    def _forget_pictures(self) -> None:
        for kept in (self._tiles, self._previews, self._lists):
            kept.clear()
        self._bad.clear()

    def _size_of(self, pno: int) -> tuple[float, float]:
        try:
            rect = self.pdf.doc[pno].rect
            return max(rect.width, 1.0), max(rect.height, 1.0)
        except Exception:                      # a damaged page: a letter page stands in
            return 612.0, 792.0

    def size_of(self, pno: int) -> tuple[float, float]:
        """Width and height of a page in points, as it is shown."""
        return self._sizes[pno] if pno < len(self._sizes) else (0.0, 0.0)

    def _measure(self) -> None:
        self._sizes = [self._size_of(pno) for pno in range(self.pdf.page_count)] if self.pdf else []

    def _lay_out(self) -> None:
        """Work out where each page is, and how far the bars go."""
        scale, top, self._tops = self.scale, MARGIN, []
        for _, height in self._sizes:
            self._tops.append(top)
            top += height * scale + GAP
        area = self.viewport().size()
        widest = max((width for width, _ in self._sizes), default=0) * scale + 2 * MARGIN
        down, across = self.verticalScrollBar(), self.horizontalScrollBar()
        self._moving = True                    # a shorter strip moves the bar: that isn't scrolling
        down.setRange(0, max(0, round(top - GAP + MARGIN - area.height())))
        across.setRange(0, max(0, round(widest - area.width())))
        down.setPageStep(area.height())
        across.setPageStep(area.width())
        down.setSingleStep(60)
        across.setSingleStep(60)
        self._moving = False
        self._wake()

    # -- zoom ------------------------------------------------------------------

    @property
    def scale(self) -> float:
        """Pixels for a point."""
        return self.zoom * FULL_SIZE

    def fit_width(self) -> None:
        self._fit = "width"
        self._keep_place(self._use_fit)

    def fit_page(self) -> None:
        self._fit = "page"
        self.go_to(self.current_page())

    def _use_fit(self) -> None:
        """Set the zoom that fits the page that is in view, and lay the pages out.
        Never go by the size of the viewport here: the bar at the bottom, which a
        wider page brings, changes it, and the two would chase each other forever."""
        self._room = self.maximumViewportSize()
        if self._fit and self._sizes:
            width, height = self._sizes[min(self._page, len(self._sizes) - 1)]
            wide, tall = self._room.width() - 2 * MARGIN, self._room.height() - 2 * MARGIN
            zoom = wide / (width * FULL_SIZE)
            if self._fit == "page":
                zoom = min(zoom, tall / (height * FULL_SIZE))
                if max(size[0] for size in self._sizes) * zoom * FULL_SIZE > wide + 0.5:
                    tall -= self.horizontalScrollBar().sizeHint().height()
                    zoom = min(zoom, tall / (height * FULL_SIZE))
            self._set_zoom(zoom)
        self._lay_out()
        if self._fit:                          # every page lies in the middle of the strip
            across = self.horizontalScrollBar()
            across.setValue(round(across.maximum() / 2))

    def _set_zoom(self, zoom: float) -> None:
        zoom = min(max(zoom, ZOOM_LEAST), ZOOM_MOST)
        if abs(zoom - self.zoom) > 1e-6:
            self.zoom = zoom
            self._tiles.clear()
            self.zoom_changed.emit(zoom)

    def zoom_by(self, factor: float, about: QPointF | None = None) -> None:
        """Zoom in or out; the spot `about` (the middle of the view) stays put."""
        if not self._sizes:
            return
        self._fit = ""
        about = about or QPointF(self.viewport().rect().center())
        down, across = self.verticalScrollBar(), self.horizontalScrollBar()
        pno = self._page_at(about.y() + down.value())
        corner, scale = self._corner(pno), self.scale
        x, y = (about.x() - corner.x()) / scale, (about.y() - corner.y()) / scale
        self._set_zoom(self.zoom * factor)
        self._lay_out()
        corner = self._corner(pno)
        across.setValue(round(across.value() + corner.x() + x * self.scale - about.x()))
        down.setValue(round(down.value() + corner.y() + y * self.scale - about.y()))
        self._scrolled()

    def _keep_place(self, change) -> None:
        """Change the layout, and keep the same part of the page at the top."""
        if not self._sizes:
            return
        down = self.verticalScrollBar()
        pno = self._page_at(down.value() + MARGIN) if self._tops else 0
        share = (down.value() - self._tops[pno]) / (self._sizes[pno][1] * self._laid) if self._tops else 0
        change()
        down.setValue(round(self._tops[pno] + share * self._sizes[pno][1] * self.scale))
        self._scrolled()

    @property
    def _laid(self) -> float:
        """The scale the pages are laid out at now."""
        if len(self._tops) > 1:
            return (self._tops[1] - self._tops[0] - GAP) / self._sizes[0][1]
        return self.scale

    # -- where things are ------------------------------------------------------

    def _page_at(self, y: float) -> int:
        """The page at this height of the strip of pages (the nearest one)."""
        return max(0, min(len(self._tops) - 1, bisect_right(self._tops, y) - 1))

    def _corner(self, pno: int) -> QPointF:
        """The top left corner of a page in the view."""
        widest = max(width for width, _ in self._sizes) * self.scale
        strip = max(widest + 2 * MARGIN, self.viewport().width())
        left = (strip - self._sizes[pno][0] * self.scale) / 2 - self.horizontalScrollBar().value()
        return QPointF(left, self._tops[pno] - self.verticalScrollBar().value())

    def area_of(self, pno: int) -> QRectF:
        """Where a page is in the view."""
        width, height = self._sizes[pno]
        corner = self._corner(pno)
        return QRectF(corner.x(), corner.y(), width * self.scale, height * self.scale)

    def pages_in_view(self) -> range:
        if not self._sizes:
            return range(0)
        top = self.verticalScrollBar().value()
        return range(self._page_at(top), self._page_at(top + self.viewport().height()) + 1)

    def current_page(self) -> int:
        """The page in the middle of the view (0-based)."""
        return self._page

    def view_to_page(self, pos: QPointF) -> tuple[int, pymupdf.Point] | None:
        """(page number, point in page space) under a spot in the view, or None
        when it is beside the pages."""
        for pno in self.pages_in_view():
            if self.area_of(pno).contains(QPointF(pos)):
                return pno, self.point_on(pno, pos)
        return None

    def point_on(self, pno: int, pos: QPointF) -> pymupdf.Point:
        """The point in this page's space under a spot in the view, kept on the
        page when the spot is off its edge (a drag that went too far)."""
        corner, (width, height) = self._corner(pno), self._sizes[pno]
        shown = pymupdf.Point(min(max((pos.x() - corner.x()) / self.scale, 0), width),
                              min(max((pos.y() - corner.y()) / self.scale, 0), height))
        return shown * self.pdf.doc[pno].derotation_matrix

    def page_to_view(self, pno: int, point) -> QPointF:
        shown = pymupdf.Point(point) * self.pdf.doc[pno].rotation_matrix
        corner = self._corner(pno)
        return QPointF(corner.x() + shown.x * self.scale, corner.y() + shown.y * self.scale)

    def rect_to_view(self, pno: int, rect) -> QRectF:
        rect = pymupdf.Rect(rect)
        return QRectF(self.page_to_view(pno, rect.tl), self.page_to_view(pno, rect.br)).normalized()

    def outline(self, pno: int, points) -> QPolygonF:
        """Page-space points in the view."""
        return QPolygonF([self.page_to_view(pno, point) for point in points])

    # -- going places ----------------------------------------------------------

    def go_to(self, pno: int) -> None:
        """Bring the top of a page to the top of the view."""
        if not self._sizes:
            return
        pno = max(0, min(pno, len(self._sizes) - 1))
        self._page = pno
        if self._fit:                          # pages of a set may differ in size
            self._use_fit()
        self._moving = True
        self.verticalScrollBar().setValue(round(self._tops[pno] - MARGIN))
        self._show_across(pno)
        self._moving = False
        self.page_changed.emit(pno)
        self._wake()

    def _show_across(self, pno: int) -> None:
        """No gray beside a page while part of it is out of sight: a page may be
        narrower than the one that was in view."""
        area, room, across = self.area_of(pno), self.viewport().width(), self.horizontalScrollBar()
        if area.width() + 2 * MARGIN <= room:
            across.setValue(round(across.maximum() / 2))
        elif area.left() > MARGIN:
            across.setValue(round(across.value() + area.left() - MARGIN))
        elif area.right() < room - MARGIN:
            across.setValue(round(across.value() + area.right() - room + MARGIN))

    def show_place(self, pno: int, rect) -> None:
        """Scroll so that a place on a page is in view, if it isn't yet."""
        if pno not in self.pages_in_view():
            self.go_to(pno)
        place, area = self.rect_to_view(pno, rect), self.viewport().rect()
        if not QRectF(area.adjusted(20, 20, -20, -20)).contains(place):
            across, down = self.horizontalScrollBar(), self.verticalScrollBar()
            across.setValue(round(across.value() + place.center().x() - area.center().x()))
            down.setValue(round(down.value() + place.center().y() - area.center().y()))
        self._page = pno
        self.page_changed.emit(pno)

    def _scrolled(self) -> None:
        if self._sizes and not self._moving:
            middle = self.verticalScrollBar().value() + self.viewport().height() / 2
            pno = self._page_at(middle)
            if pno != self._page:
                self._page = pno
                self.page_changed.emit(pno)
        self._wake()

    def show_hits(self, hits: list[tuple[int, pymupdf.Rect]], at: int = -1) -> None:
        """Mark the places a search found; number `at` in another color and in view."""
        self.hits, self.hit_at = hits, at
        if 0 <= at < len(hits):
            self.show_place(*hits[at])
        self.viewport().update()

    # -- drawing ---------------------------------------------------------------

    def _wake(self) -> None:
        self.viewport().update()
        if self.pdf is not None and not self._held and not self._timer.isActive():
            self._timer.start()

    def _drawing(self, pno: int):
        """The page's drawing steps, kept ready."""
        steps = self._lists.get(pno)
        if steps is None:
            steps = self.pdf.doc[pno].get_displaylist()
            self._lists.put(pno, steps)
        return steps

    def _sharpness(self) -> float:
        """Screen pixels for a point (more than `scale` when Windows enlarges)."""
        return self.scale * self.devicePixelRatioF()

    def _wanted_tiles(self, pno: int) -> list[tuple]:
        """The squares of a page that are in view: (page, column, row)."""
        seen = self.area_of(pno) & QRectF(self.viewport().rect())
        if seen.isEmpty():
            return []
        corner, size = self._corner(pno), TILE / self.devicePixelRatioF()
        first = int((seen.left() - corner.x()) // size), int((seen.top() - corner.y()) // size)
        last = (int((seen.right() - corner.x() - 0.01) // size),
                int((seen.bottom() - corner.y() - 0.01) // size))
        return [(pno, column, row) for row in range(first[1], last[1] + 1)
                for column in range(first[0], last[0] + 1)]

    def _draw_next(self) -> None:
        """Draw one picture that is missing: first a stand-in for each page in
        view, then their squares. Stops the timer when nothing is missing."""
        pages = [pno for pno in self.pages_in_view() if pno not in self._bad] if self.pdf else []
        self._previews.limit = max(PREVIEWS_KEPT, len(pages))     # tiny pages: many are in view
        for pno in pages:
            if not self._fresh(self._previews, pno, pno):
                return self._draw(pno, None)
        sharp = self._sharpness()
        for pno in pages:
            for key in self._wanted_tiles(pno):
                if not self._fresh(self._tiles, key, pno) and self._previews[pno][1] < sharp:
                    return self._draw(pno, key)
        self._timer.stop()

    def _fresh(self, kept: _Kept, key, pno: int) -> bool:
        """Whether a kept picture shows the page as it is now."""
        return key in kept and kept[key][-1] == self._age[pno]

    def hold(self, held: bool) -> None:
        """Stop drawing while a long job has the PDF, or go on again."""
        self._held = held
        self._timer.stop() if held else self._wake()

    def _draw(self, pno: int, tile) -> None:
        try:
            if tile is None:
                scale = min(PREVIEW / max(self._sizes[pno]), 4.0)
                pixmap = self._drawing(pno).get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=0)
                self._previews.put(pno, (picture_of(pixmap), scale, self._age[pno]))
            else:
                _, column, row = tile
                sharp = self._sharpness()
                clip = pymupdf.Rect(column, row, column + 1, row + 1) * (TILE / sharp)
                pixmap = self._drawing(pno).get_pixmap(matrix=pymupdf.Matrix(sharp, sharp),
                                                       alpha=0, clip=clip)
                self._tiles.put(tile, (picture_of(pixmap), pixmap.x, pixmap.y, self._age[pno]))
        except Exception:                      # a page MuPDF can't draw: say so, go on
            self._bad.add(pno)
        self.viewport().update()

    def is_sharp(self) -> bool:
        """Whether everything in view has been drawn."""
        return not self._timer.isActive() and not self._held

    def preview(self, pno: int) -> QImage | None:
        """The small picture of a page, if it has been drawn."""
        kept = self._previews.get(pno)
        return kept[0] if kept else None

    def paintEvent(self, event) -> None:
        painter = QPainter(self.viewport())
        painter.fillRect(event.rect(), BACKDROP)
        if self.pdf is None:
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        ratio = self.devicePixelRatioF()
        for pno in self.pages_in_view():
            area = self.area_of(pno)
            painter.fillRect(area, Qt.GlobalColor.white)
            if pno in self._bad:
                painter.setPen(Qt.GlobalColor.black)
                painter.drawText(area, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                                 f"Page {pno + 1} is damaged and can't be shown.")
                continue
            preview = self.preview(pno)
            if preview is not None:
                painter.drawImage(area, preview)
            corner = area.topLeft()
            for key in self._wanted_tiles(pno):
                tile = self._tiles.get(key)
                if tile:
                    image, x, y, _ = tile
                    painter.drawImage(QRectF(corner.x() + x / ratio, corner.y() + y / ratio,
                                             image.width() / ratio, image.height() / ratio), image)
            painter.setPen(QPen(QColor("#4a4e52"), 1))
            painter.drawRect(area)
        if self._held:
            return
        self._paint_hits(painter)
        if self.tool is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.tool.paint(painter)

    def _paint_hits(self, painter) -> None:
        pages = self.pages_in_view()
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
        for number, (pno, rect) in enumerate(self.hits):
            if pno in pages:
                spot = self.rect_to_view(pno, rect).adjusted(-1, -1, 1, 1)
                painter.fillRect(spot, QColor("#ffa640" if number == self.hit_at else "#ffef70"))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        if 0 <= self.hit_at < len(self.hits) and self.hits[self.hit_at][0] in pages:
            painter.setPen(QPen(QColor("#c04000"), 2))
            painter.drawRect(self.rect_to_view(*self.hits[self.hit_at]).adjusted(-3, -3, 3, 3))

    # -- the mouse and the keys ------------------------------------------------

    def set_tool(self, tool) -> None:
        """The tool that gets the mouse (see pdf_editor_tools.Tool), or None."""
        self._puller.stop()
        if self.tool is not None and self.tool is not tool:
            self.tool.leave()
        self.tool = tool
        self._show_cursor()
        self.viewport().update()

    def _show_cursor(self) -> None:
        self.viewport().setCursor(self.tool.cursor if self.tool else Qt.CursorShape.ArrowCursor)

    def start_pan(self, pos: QPoint) -> None:
        """Move the pages with the mouse until its button comes up."""
        self._pan = QPoint(pos), self.horizontalScrollBar().value(), self.verticalScrollBar().value()
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        if self.pdf is None:
            return
        pos = event.position()
        if event.button() == Qt.MouseButton.MiddleButton:
            return self.start_pan(pos.toPoint())
        if event.button() != Qt.MouseButton.LeftButton:
            return
        spot = self.view_to_page(pos)
        taken = self.tool is not None and spot is not None and self.tool.press(*spot, event.modifiers())
        if not taken and (self.tool is None or self.tool.pans):
            self.start_pan(pos.toPoint())
        self.viewport().update()

    def mouseMoveEvent(self, event) -> None:
        if self._pan:
            start, across, down = self._pan
            moved = event.position().toPoint() - start
            self.horizontalScrollBar().setValue(across - moved.x())
            self.verticalScrollBar().setValue(down - moved.y())
        elif self.tool is not None and self.pdf is not None:
            self._mouse = event.position()
            if event.buttons() & Qt.MouseButton.LeftButton and not self.viewport().rect().contains(self._mouse.toPoint()):
                self._puller.start()
            self.tool.mouse_at(self._mouse)
            self.viewport().update()

    def _pull(self) -> None:
        """A drag has left the view: bring in more of its page, until the mouse is back or there is no more."""
        seen = QRectF(self.viewport().rect())
        page = self.area_of(self.tool.pno) if self.tool is not None and self.tool.pno >= 0 else seen
        moved = False
        for bar, at, low, high, first, last in (
                (self.horizontalScrollBar(), self._mouse.x(), seen.left(), seen.right(), page.left(), page.right()),
                (self.verticalScrollBar(), self._mouse.y(), seen.top(), seen.bottom(), page.top(), page.bottom())):
            far = min(at - low, 0) if first < low and at < low else max(at - high, 0) if last > high and at > high else 0
            if far:
                before = bar.value()
                bar.setValue(round(before + math.copysign(min(max(abs(far) / 2, 4), 40), far)))
                moved = moved or bar.value() != before
        if not moved:
            return self._puller.stop()
        self.tool.mouse_at(self._mouse)
        self.viewport().update()

    def mouseReleaseEvent(self, event) -> None:
        self._puller.stop()
        if self._pan:
            self._pan = None
            self._show_cursor()
        elif (self.tool is not None and self.pdf is not None
              and event.button() == Qt.MouseButton.LeftButton):
            self.tool.mouse_up(event.position())
            self.viewport().update()

    def mouseDoubleClickEvent(self, event) -> None:
        spot = self.view_to_page(event.position()) if self.pdf is not None else None
        if self.tool is not None and spot is not None and event.button() == Qt.MouseButton.LeftButton:
            self.tool.double_click(*spot)
            self.viewport().update()

    def keyPressEvent(self, event) -> None:
        if self.pdf is not None and self.tool is not None and self.tool.key(event):
            self.viewport().update()
            return
        down, across, keys = self.verticalScrollBar(), self.horizontalScrollBar(), Qt.Key
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        far = round(down.pageStep() * 0.9)
        steps = {keys.Key_Space: far, keys.Key_PageDown: far, keys.Key_PageUp: -far,
                 keys.Key_Down: down.singleStep(), keys.Key_Up: -down.singleStep(),
                 keys.Key_Home: -down.maximum(), keys.Key_End: down.maximum()}
        key = event.key()
        if ctrl and key in (keys.Key_PageDown, keys.Key_PageUp):
            self.go_to(self.current_page() + (1 if key == keys.Key_PageDown else -1))
        elif key in steps:
            down.setValue(down.value() + steps[key])
        elif key in (keys.Key_Left, keys.Key_Right):
            across.setValue(across.value() + (60 if key == keys.Key_Right else -60))
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            turns = event.angleDelta().y() / 120
            if turns:
                self.zoom_by(1.2 ** turns, event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._sizes and self.maximumViewportSize() != self._room:
            self._keep_place(self._use_fit)
        elif self._sizes:                      # only the bar at the bottom came or went
            self._lay_out()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        if self.tool is not None:
            self.tool.scrolled()
        self._wake()
