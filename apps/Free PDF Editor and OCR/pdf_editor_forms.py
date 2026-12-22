"""Filling in the form fields of a PDF, for PDF Editor.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

A field can have several boxes: the round buttons of one question, or a name
that shows on every page. Their shared answer is kept outside the pages, so a
change is undone with state() and put_back(), not with a page snapshot.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass, field

import pymupdf
from pymupdf import mupdf

KINDS = {pymupdf.PDF_WIDGET_TYPE_TEXT: "text", pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "check",
         pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio", pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "choice",
         pymupdf.PDF_WIDGET_TYPE_LISTBOX: "choice", pymupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
         pymupdf.PDF_WIDGET_TYPE_BUTTON: "button"}
FILLED_IN = ("text", "check", "radio", "choice")       # the kinds a person fills in
READ_ONLY, MULTILINE = 1, 1 << 12


@dataclass
class Field:
    """One box of a form. rect is in the page's unrotated space; value is True or
    False for check boxes and round buttons, and text for the rest."""
    xref: int
    name: str
    kind: str                                   # text, check, radio, choice, signature, button
    rect: pymupdf.Rect
    value: str | bool
    choices: list[str] = field(default_factory=list)
    multiline: bool = False
    locked: bool = False
    max_length: int = 0                         # 0: no limit


def fields(page) -> list[Field]:
    """The form boxes on a page, in the order they are tabbed through."""
    found, doc = [], page.parent
    for widget in page.widgets() or []:
        kind = KINDS.get(widget.field_type)
        if kind is None:
            continue
        if kind in ("check", "radio"):
            shown = doc.xref_get_key(widget.xref, "AS")
            value = shown[0] == "name" and shown[1] != "/Off"
        else:
            value = str(widget.field_value or "")
        choices = [item[1] if isinstance(item, (list, tuple)) else item
                   for item in widget.choice_values or []]
        found.append(Field(widget.xref, widget.field_name or "", kind, pymupdf.Rect(widget.rect),
                           value, choices, bool(widget.field_flags & MULTILINE),
                           bool(widget.field_flags & READ_ONLY), widget.text_maxlen or 0))
    return found


def _field(page, xref: int) -> Field:
    for one in fields(page):
        if one.xref == xref:
            return one
    raise ValueError("That form box is no longer on this page.")


def _widget(page, xref: int):
    """(MuPDF's own widget, its page) for one box."""
    inner = page.this if isinstance(page.this, mupdf.PdfPage) else mupdf.pdf_page_from_fz_page(page.this)
    widget = mupdf.pdf_first_widget(inner)
    while widget.m_internal:
        if mupdf.pdf_to_num(mupdf.pdf_annot_obj(widget)) == xref:
            return widget, inner
        widget = mupdf.pdf_next_widget(widget)
    raise ValueError("That form box is no longer on this page.")


def set_value(page, xref: int, value: str | bool) -> None:
    """Fill in one box: text for a text or choice box, True or False for a check
    box or round button. Other boxes of the same field follow."""
    one = _field(page, xref)
    if one.locked:
        raise ValueError("That box is locked by the form's maker, so it can't be changed.")
    widget, inner = _widget(page, xref)
    if one.kind in ("check", "radio"):
        if bool(value) != one.value:
            mupdf.pdf_toggle_widget(widget)
    elif one.kind == "choice":
        mupdf.pdf_set_choice_field_value(widget, str(value))
    elif one.kind == "text":
        mupdf.pdf_set_text_field_value(widget, str(value))
    else:
        raise ValueError("That box isn't one to fill in.")
    mupdf.pdf_update_page(inner)


def _family(doc, xref: int) -> tuple[int, list[int]]:
    """The object that keeps the field's answer, and all the field's boxes."""
    top, seen = xref, set()
    while doc.xref_get_key(top, "T")[0] != "string" and top not in seen:
        seen.add(top)
        kind, parent = doc.xref_get_key(top, "Parent")
        if kind != "xref":
            break
        top = int(parent.split()[0])
    kind, kids = doc.xref_get_key(top, "Kids")
    if kind != "array":
        return top, [top]
    return top, [int(number) for number in kids.strip("[]").split()[::3]]


def pages_showing(doc, xref: int, pno: int) -> list[int]:
    """The pages (0-based) that show the same field as this box on page `pno`."""
    boxes = set(_family(doc, xref)[1])
    if len(boxes) == 1:
        return [pno]
    return [page.number for page in doc
            if page.number == pno or any(widget.xref in boxes for widget in page.widgets() or [])]


def state(page, xref: int):
    """What to give put_back() to undo a change to this box."""
    one = _field(page, xref)
    if one.kind not in ("check", "radio"):
        return one.value
    top, boxes = _family(page.parent, xref)
    return {number: page.parent.xref_object(number, compressed=True) for number in {top, *boxes}}


def put_back(page, xref: int, before) -> None:
    """Undo a change: the field as state() found it."""
    if isinstance(before, dict):                   # ticks: only which one is on had changed
        for number, text in before.items():
            page.parent.update_object(number, text)
    else:
        set_value(page, xref, before)
