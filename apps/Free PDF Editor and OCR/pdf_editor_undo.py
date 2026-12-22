"""Undo history for PDF Editor.

PDF Editor is licensed AGPL-3.0 (the license of PyMuPDF, which it uses).

Two parts:

* PageSnapshot - a copy of everything that makes up some pages of an open
  PDF (the page itself, its text, pictures, notes and so on). Putting the
  copy back returns those pages exactly as they were. MuPDF's own undo
  cannot do this reliably (it fails on added pages and on rotated pages),
  so we keep our own copies instead.

* History - the Undo / Redo list. Every part of the program records its
  changes here, each with a label such as "Rotate page" and two small
  functions: one that undoes the change and one that redoes it.
"""
import re
import sys

sys.dont_write_bytecode = True

from typing import Callable, TypeVar

import pymupdf
from pymupdf import mupdf

T = TypeVar("T")

_WHITESPACE = "\0\t\n\f\r "
_DELIMITERS = "()<>[]{}/%"
_NUMBER = re.compile(r"[+-]?\d+$")
_IS_IMAGE = re.compile(rb"/Subtype\s*/Image\b")
# Objects of these types belong to the document's page tree, not to a page.
# Following them would copy other pages (or the whole document).
_TREE_TYPES = {"/Page", "/Pages", "/Catalog"}


def _references_in(source: str) -> list[tuple[int, str | None]]:
    """Read one object's text and list the objects it points to.

    Returns (object number, name of the key it is the value of, if any).
    Reads names, numbers, "N G R" references, << >> dictionaries and [ ]
    arrays nested to any depth. Text in ( ) and <hex> strings is data, so
    a string such as "(5 0 R)" is never followed.
    """
    tokens: list[tuple[str, str]] = []  # (kind, text)
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        if c in _WHITESPACE:
            i += 1
        elif c == "%":  # comment to end of line
            while i < n and source[i] not in "\r\n":
                i += 1
        elif c == "(":  # string; nested ( ) balance, backslash escapes
            depth = 1
            i += 1
            while i < n and depth:
                if source[i] == "\\":
                    i += 1
                elif source[i] == "(":
                    depth += 1
                elif source[i] == ")":
                    depth -= 1
                i += 1
            tokens.append(("string", ""))
        elif source.startswith("<<", i):
            tokens.append(("open", "<<"))
            i += 2
        elif source.startswith(">>", i):
            tokens.append(("close", ">>"))
            i += 2
        elif c == "<":  # hex string
            end = source.find(">", i)
            i = n if end < 0 else end + 1
            tokens.append(("string", ""))
        elif c in "[]":
            tokens.append(("open" if c == "[" else "close", c))
            i += 1
        elif c in ")>{}":
            i += 1  # stray delimiter; ignore
        else:  # a name (starts with /), a number, or a plain word
            start = i
            i += 1
            while i < n and source[i] not in _WHITESPACE and source[i] not in _DELIMITERS:
                i += 1
            word = source[start:i]
            if c == "/":
                tokens.append(("name", word))
            elif _NUMBER.match(word):
                tokens.append(("int", word))
            else:
                tokens.append(("word", word))
    found: list[tuple[int, str | None]] = []
    for k in range(2, len(tokens)):
        if (tokens[k] == ("word", "R") and tokens[k - 1][0] == "int"
                and tokens[k - 2][0] == "int"):
            before = tokens[k - 3] if k >= 3 else None
            key = before[1] if before and before[0] == "name" else None
            found.append((int(tokens[k - 2][1]), key))
    return found


def _objects_of_pages(doc, page_xrefs: list[int]) -> list[int]:
    """Object numbers of everything that belongs to the given pages.

    Follows every reference, except: the value of /Parent, and any object
    that is another page, a page-tree node or the catalog (those are not
    part of this page, and a link or bookmark may point at them).
    """
    roots = set(page_xrefs)
    seen: set[int] = set()
    todo = list(page_xrefs)
    limit = doc.xref_length()
    while todo:
        xref = todo.pop()
        if xref <= 0 or xref >= limit or xref in seen:
            continue
        if xref not in roots and doc.xref_get_key(xref, "Type")[1] in _TREE_TYPES:
            continue
        seen.add(xref)
        for target, key in _references_in(doc.xref_object(xref, compressed=True)):
            if key != "/Parent":
                todo.append(target)
    return sorted(seen)


class PageSnapshot:
    """A saved copy of some pages that can be put back later.

    Important: a snapshot names objects by their number. Anything that
    renumbers or frees objects of the open document breaks it, including
    doc.save() or doc.tobytes() with garbage > 0 on the live document.
    Saving must go through a copy. A restore that hits a missing object
    raises an error.
    """

    def __init__(self) -> None:
        # object number -> (object text, stream bytes or None, picture data left out)
        self._objects: dict[int, tuple[str, bytes | None, bool]] = {}
        self.size_bytes = 0

    @classmethod
    def take(cls, doc, pnos: list[int], with_pictures: bool = False) -> "PageSnapshot":
        """Copy pages `pnos` (0-based numbers).

        With with_pictures=False the picture data is not copied (a markup
        never changes it), which keeps the copy small. Use True for changes
        that rewrite pictures, such as redaction or scan cleanup.
        """
        snap = cls()
        page_xrefs = [doc[pno].xref for pno in pnos]
        for xref in _objects_of_pages(doc, page_xrefs):
            text = doc.xref_object(xref, compressed=True)
            data = None
            left_out = False
            if doc.xref_is_stream(xref):
                is_picture = _IS_IMAGE.search(text.encode("latin-1", "replace")) is not None
                if is_picture and not with_pictures:
                    left_out = True
                else:
                    data = doc.xref_stream_raw(xref)
            snap._objects[xref] = (text, data, left_out)
            snap.size_bytes += len(text) + (len(data) if data is not None else 0)
        return snap

    def restore(self, doc) -> None:
        """Put every copied object back the way it was."""
        for xref, (text, data, left_out) in self._objects.items():
            if left_out:
                self._restore_picture_description(doc, xref, text)
            else:
                doc.update_object(xref, text)
                if data is not None:
                    doc.update_stream(xref, data, compress=False)
                    # Writing the stream changes Filter/Length; set them back.
                    doc.update_object(xref, text)
        # A page that something still holds would go on with its old list of markups.
        mupdf.pdf_sync_open_pages(pymupdf._as_pdf_document(doc))

    @staticmethod
    def _restore_picture_description(doc, xref: int, text: str) -> None:
        """Restore a picture's description while keeping its current data."""
        if doc.xref_object(xref, compressed=True) == text:
            return  # nothing changed, so leave it alone
        current_data = doc.xref_stream_raw(xref)
        doc.update_object(xref, text)
        doc.update_stream(xref, current_data, compress=False)
        doc.update_object(xref, text)


class _Step:
    """One recorded change."""

    __slots__ = ("number", "label", "undo", "redo", "pnos")

    def __init__(self, number: int, label: str, undo: Callable[[], None],
                 redo: Callable[[], None], pnos: list[int] | None = None) -> None:
        self.pnos = pnos          # the pages it changed; None if pages came, went or moved
        self.number = number
        self.label = label
        self.undo = undo
        self.redo = redo


_NEVER = -1  # "saved" marker that no step can ever match


class History:
    """The Undo / Redo list.

    Page changes recorded with change_pages use PageSnapshot, so the same
    warning applies: never save the live document with garbage collection,
    or undo/redo will fail (the failed step then stays in the list).
    """

    def __init__(self, limit: int = 100) -> None:
        self._limit = limit
        self._undo_steps: list[_Step] = []
        self._redo_steps: list[_Step] = []
        self._next_number = 1
        # Number of the newest step when the file was last saved
        # (0 = nothing recorded yet, _NEVER = that state is out of reach).
        self._saved_number = 0
        self._group: list[_Step] | None = None
        # The pages that the last undo or redo changed (None: any, or their order).
        self.last_pnos: list[int] | None = None

    # -- recording ----------------------------------------------------

    def open_group(self) -> None:
        """From here on, changes are gathered into one step, until close_group."""
        if self._group is not None:
            raise RuntimeError("a group of changes is already open")
        self._group = []

    def drop_last(self) -> None:
        """Undo the newest change of the open group, and forget it."""
        self._group.pop().undo()

    def close_group(self, label: str) -> bool:
        """Make the gathered changes one step. False if there were none."""
        steps, self._group = self._group or [], None
        if not steps:
            return False

        def undo() -> None:
            for step in reversed(steps):
                step.undo()

        def redo() -> None:
            for step in steps:
                step.redo()

        pnos = None if any(step.pnos is None for step in steps) else (
            sorted({pno for step in steps for pno in step.pnos}))
        self.record(label, undo, redo, pnos)
        return True

    def record(self, label: str, undo: Callable[[], None], redo: Callable[[], None],
               pnos: list[int] | None = None) -> None:
        """Remember a change that has already been made. `pnos`: the pages it
        changed, or None if pages came, went or moved."""
        if self._group is not None:
            self._group.append(_Step(0, label, undo, redo, pnos))
            return
        if self._redo_steps:
            # A new change ends the redo chain; the saved state may be in it.
            if self._saved_number in {step.number for step in self._redo_steps}:
                self._saved_number = _NEVER
            self._redo_steps.clear()
        self._undo_steps.append(_Step(self._next_number, label, undo, redo, pnos))
        self._next_number += 1
        while len(self._undo_steps) > self._limit:
            dropped = self._undo_steps.pop(0)
            # If the saved state was this step, or the empty start, it can
            # no longer be reached by undoing.
            if self._saved_number in (dropped.number, 0):
                self._saved_number = _NEVER

    def change_pages(self, doc, label: str, pnos: list[int], fn: Callable[[], T],
                     with_pictures: bool = False) -> T:
        """Copy pages, run `fn` (which changes them), copy again, and record it.

        If `fn` fails halfway, the pages are put back and the error passes on.
        """
        before = PageSnapshot.take(doc, pnos, with_pictures)
        try:
            result = fn()
        except BaseException:
            before.restore(doc)
            raise
        after = PageSnapshot.take(doc, pnos, with_pictures)
        self.record(label, lambda: before.restore(doc), lambda: after.restore(doc), list(pnos))
        return result

    # -- undo and redo ------------------------------------------------

    def undo(self) -> str | None:
        """Undo the newest change. Returns its label, or None if none left."""
        if not self._undo_steps:
            return None
        step = self._undo_steps[-1]
        step.undo()  # if this fails, the step stays where it is
        self._undo_steps.pop()
        self._redo_steps.append(step)
        self.last_pnos = step.pnos
        return step.label

    def redo(self) -> str | None:
        """Redo the change that was undone last. Returns its label."""
        if not self._redo_steps:
            return None
        step = self._redo_steps[-1]
        step.redo()
        self._redo_steps.pop()
        self._undo_steps.append(step)
        self.last_pnos = step.pnos
        return step.label

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_steps)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_steps)

    @property
    def undo_label(self) -> str | None:
        return self._undo_steps[-1].label if self._undo_steps else None

    @property
    def redo_label(self) -> str | None:
        return self._redo_steps[-1].label if self._redo_steps else None

    # -- saved or not -------------------------------------------------

    def clear(self) -> None:
        """Forget all steps (for example after a change that cannot be undone)."""
        was_changed = self.changed
        self._undo_steps.clear()
        self._redo_steps.clear()
        self._saved_number = _NEVER if was_changed else 0

    def mark_saved(self) -> None:
        """Call this right after the file is saved."""
        self._saved_number = self._current_number()

    def mark_never_saved(self) -> None:
        """Call this for a new PDF that has no file yet (for example one made
        from pictures). It then counts as changed, even after every change is
        undone, until mark_saved is called."""
        self._saved_number = _NEVER

    @property
    def changed(self) -> bool:
        """True if the document differs from the last saved state."""
        return self._current_number() != self._saved_number

    @property
    def state(self) -> int:
        """A number for the document as it is now: the same one whenever Undo or
        Redo brings it back to this."""
        return self._current_number()

    def _current_number(self) -> int:
        return self._undo_steps[-1].number if self._undo_steps else 0
