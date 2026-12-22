"""Flatten and Unflatten: markups and form answers become part of the page.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

MuPDF does the flattening itself (Document.bake): it writes one more drawing
at the end of the page, which shows every markup and form box where it was,
and takes them out of the page's list. Two things are added here:

* A flattening that can be undone later, also after saving and opening again.
  The page keeps its old list of markups, and the number of the drawings that
  were added, under a key of our own (KEY). Other programs pay no attention
  to it. The form's list of boxes is kept the same way in the catalog.
  Unflatten puts the lists back and takes the added drawings out, so what was
  done to the page in between stays.
* A flattening for good drops everything that is kept that way.

All changes stay inside the page objects and the catalog, so an undo step
only has to remember those.
"""
import math
import re
import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass, field

import pymupdf
from pymupdf import mupdf

KEY = "PDFEditorFlat"    # on a page: [<</Annots[...]/Added[...]>> ...]; in the catalog: <</Forms[...]>>
_UNSEEN = mupdf.PDF_ANNOT_IS_HIDDEN | mupdf.PDF_ANNOT_IS_INVISIBLE | mupdf.PDF_ANNOT_IS_NO_VIEW
_DRAWN = re.compile(rb"/(\S+) Do\b")


@dataclass
class Flat:
    """What there is to flatten, or what was flattened or brought back."""
    markups: int = 0
    boxes: int = 0                                       # form boxes
    notes: int = 0                                       # sticky notes with words in them
    pages: list[int] = field(default_factory=list)       # 0-based
    stuck: list[int] = field(default_factory=list)       # pages that can't be brought back

    def __bool__(self) -> bool:
        return bool(self.markups or self.boxes)


# ------------------------------------------------------------ small helpers

def _root(pdf):
    return mupdf.pdf_dict_gets(mupdf.pdf_trailer(pdf), "Root")


def _items(array) -> list:
    return [mupdf.pdf_array_get(array, index) for index in range(mupdf.pdf_array_len(array))]


def _number(obj) -> int:
    return mupdf.pdf_to_num(obj) if mupdf.pdf_is_indirect(obj) else 0


def _kind(annot) -> str:
    name = mupdf.pdf_dict_gets(annot, "Subtype")
    return mupdf.pdf_to_name(name) if mupdf.pdf_is_name(name) else ""


def _array(pdf, items) -> "mupdf.PdfObj":
    made = mupdf.pdf_new_array(pdf, max(len(items), 1))
    for item in items:
        mupdf.pdf_array_push(made, item)
    return made


def _put(where, key: str, items, pdf) -> None:
    """Set a list, or take the key away when the list is empty."""
    if items:
        mupdf.pdf_dict_puts(where, key, _array(pdf, items))
    else:
        mupdf.pdf_dict_dels(where, key)


def _contents(page) -> list:
    """The page's drawings, in order."""
    found = mupdf.pdf_dict_gets(page, "Contents")
    if mupdf.pdf_is_array(found):
        return _items(found)
    return [found] if mupdf.pdf_is_stream(found) else []


def _annots(where) -> list:
    """The markups, form boxes and links in a page's (or a kept) list. Damaged entries are left out."""
    return [one for one in _items(mupdf.pdf_dict_gets(where, "Annots")) if mupdf.pdf_is_dict(one)]


def _shown(pdf, annot) -> bool:
    """Can it be seen on the screen? MuPDF would also draw markups that are set
    to be hidden there, or that are on a layer that is off. And a blackout box
    from another program that was never applied isn't drawn either: what is
    under it is still there."""
    if _kind(annot) == "Redact" or mupdf.pdf_to_int(mupdf.pdf_dict_gets(annot, "F")) & _UNSEEN:
        return False
    layer = mupdf.pdf_dict_gets(annot, "OC")
    return not (mupdf.pdf_is_dict(layer) and mupdf.ll_pdf_is_ocg_hidden(
        pdf.m_internal, None, "View", layer.m_internal))


def _pages(doc, pdf):
    for pno in range(doc.page_count):
        yield pno, mupdf.pdf_lookup_page_obj(pdf, pno)


def _count(found: Flat, annots) -> None:
    for one in annots:
        kind = _kind(one)
        if kind == "Widget":
            found.boxes += 1
        elif kind not in ("Link", "Popup", "Redact"):
            found.markups += 1
            if kind == "Text" and mupdf.pdf_to_text_string(mupdf.pdf_dict_gets(one, "Contents")).strip():
                found.notes += 1


# ------------------------------------------------------------ what there is

def to_flatten(doc) -> Flat:
    """The markups and form boxes that are on the pages now."""
    found = Flat()
    for pno, page in _pages(doc, pymupdf._as_pdf_document(doc)):
        annots = _annots(page)
        if any(_kind(one) != "Link" for one in annots):
            _count(found, annots)
            found.pages.append(pno)
    return found


def can_unflatten(doc) -> bool:
    """Was this PDF flattened by this program, in the way that can be undone?"""
    return bool(mupdf.pdf_is_dict(mupdf.pdf_dict_gets(_root(pymupdf._as_pdf_document(doc)), KEY)))


def kept_annots(page) -> list:
    """The markups and form boxes a flattened page still has inside (page: its object)."""
    return [one for layer in _items(mupdf.pdf_dict_gets(page, KEY))
            for one in _annots(layer)]


def kept_forms(pdf) -> list:
    """The form lists that Unflatten puts back."""
    return _items(mupdf.pdf_dict_gets(mupdf.pdf_dict_gets(_root(pdf), KEY), "Forms"))


# ------------------------------------------------------------ flatten

def flatten(doc, keep: bool) -> Flat:
    """Make every markup and form answer part of its page.
    keep: they stay inside the file too, so that unflatten() can bring them
    back. Without it, what an earlier flattening kept is dropped as well."""
    pdf = pymupdf._as_pdf_document(doc)
    found = to_flatten(doc)
    root = _root(pdf)
    form = mupdf.pdf_dict_gets(root, "AcroForm")
    form = mupdf.pdf_copy_dict(form) if mupdf.pdf_is_dict(form) else None

    before = {}
    for pno in found.pages:
        page = mupdf.pdf_lookup_page_obj(pdf, pno)
        # MuPDF names each drawing after its markup's number, so each needs one: some
        # programs write markups inside the page's list, without a number.
        annots = [one if _number(one) or _kind(one) == "Link" else mupdf.pdf_add_object(pdf, one)
                  for one in _annots(page)]
        drawings = _contents(page)
        before[pno] = annots, drawings, _own_names(pdf, page)
        # Lists of the page's own: another page may share the ones it has.
        _put(page, "Contents", drawings, pdf)
        # On the screen the form boxes are on top of the markups, whatever their order in the list.
        shown = sorted((one for one in annots if _shown(pdf, one)), key=lambda one: _kind(one) == "Widget")
        _put(page, "Annots", shown, pdf)
    doc.bake(annots=True, widgets=True)

    for pno, (annots, drawings, names) in before.items():
        page = mupdf.pdf_lookup_page_obj(pdf, pno)
        old = {_number(one) for one in drawings}
        added = [one for one in _contents(page) if _number(one) not in old]
        _stand_up(doc, page, [one for one in annots if _shown(pdf, one)], added)
        _part_names(doc, page, names, added)
        if keep:
            layers = mupdf.pdf_dict_gets(page, KEY)
            if not mupdf.pdf_is_array(layers):
                layers = mupdf.pdf_new_array(pdf, 1)
                mupdf.pdf_dict_puts(page, KEY, layers)
            layer = mupdf.pdf_new_dict(pdf, 2)
            mupdf.pdf_dict_puts(layer, "Annots", _array(pdf, annots))
            mupdf.pdf_dict_puts(layer, "Added", _array(pdf, added))
            mupdf.pdf_array_push(layers, layer)
    if keep and found.pages:
        forms = kept_forms(pdf)
        if form is not None:
            mupdf.pdf_dict_dels(form, "XFA")              # the form's second copy of its answers; no save keeps it
            forms.append(form)
        ours = mupdf.pdf_new_dict(pdf, 1)
        mupdf.pdf_dict_puts(ours, "Forms", _array(pdf, forms))
        mupdf.pdf_dict_puts(root, KEY, ours)
    elif not keep:
        forget(doc)
    _reload(doc, pdf)
    return found


def _stand_up(doc, page, annots: list, added: list) -> None:
    """On a turned page a sticky note's picture stands upright all the same,
    turned around its own top left corner. MuPDF flattens it lying down."""
    turn = mupdf.pdf_to_int(mupdf.pdf_dict_get_inheritable(page, mupdf.pdf_new_name("Rotate"))) % 360
    upright = [one for one in annots
               if mupdf.pdf_to_int(mupdf.pdf_dict_gets(one, "F")) & mupdf.PDF_ANNOT_IS_NO_ROTATE]
    if not turn or not upright or not added:
        return
    number = _number(added[-1])
    text = doc.xref_stream(number)
    for one in upright:
        box = mupdf.pdf_dict_get_rect(one, mupdf.pdf_new_name("Rect"))
        x, y = min(box.x0, box.x1), max(box.y0, box.y1)
        cos, sin = round(math.cos(math.radians(turn))), round(math.sin(math.radians(turn)))
        around = f"{cos} {sin} {-sin} {cos} {x - x * cos + y * sin:g} {y - x * sin - y * cos:g} cm"
        drawn = re.compile(rb"^([^\n]* cm\n/Annot%d Do)$" % _number(one), re.MULTILINE)
        text = drawn.sub(lambda found, around=around: around.encode() + b"\n" + found[1], text)
    doc.update_stream(number, text)


def _own_names(pdf, page) -> dict:
    """Give the page a list of resources of its own (another page may share the
    one it has). Returns the drawings named in it, by name."""
    resources = mupdf.pdf_dict_get_inheritable(page, mupdf.pdf_new_name("Resources"))
    resources = mupdf.pdf_copy_dict(resources) if mupdf.pdf_is_dict(resources) else mupdf.pdf_new_dict(pdf, 1)
    named = mupdf.pdf_dict_gets(resources, "XObject")
    named = mupdf.pdf_copy_dict(named) if mupdf.pdf_is_dict(named) else mupdf.pdf_new_dict(pdf, 1)
    mupdf.pdf_dict_puts(resources, "XObject", named)
    mupdf.pdf_dict_puts(page, "Resources", resources)
    return _by_name(named)


def _by_name(named) -> dict:
    return {mupdf.pdf_to_name(mupdf.pdf_dict_get_key(named, index)): mupdf.pdf_dict_get_val(named, index)
            for index in range(mupdf.pdf_dict_len(named))}


def _part_names(doc, page, names: dict, added: list) -> None:
    """MuPDF calls a flattened markup /Annot12 after its number, and a page that
    was flattened before may already use that name for something else. Give it
    back to that, and the markup another one."""
    named = mupdf.pdf_dict_gets(mupdf.pdf_dict_gets(page, "Resources"), "XObject")
    now = _by_name(named)
    renamed = {}
    for name, drawing in names.items():
        if _number(now[name]) != _number(drawing):
            number = 2
            while f"{name}x{number}" in now:
                number += 1
            renamed[name] = f"{name}x{number}"
            mupdf.pdf_dict_puts(named, renamed[name], now[name])
            mupdf.pdf_dict_puts(named, name, drawing)
    if not renamed:
        return
    for one in added:
        old = doc.xref_stream(_number(one))
        text = _DRAWN.sub(lambda found: b"/%s Do" % renamed.get(
            found[1].decode("latin-1"), found[1].decode("latin-1")).encode("latin-1"), old)
        if text != old:
            doc.update_stream(_number(one), text)


def forget(doc) -> None:
    """From here on, what was flattened is flat for good."""
    pdf = pymupdf._as_pdf_document(doc)
    for _, page in _pages(doc, pdf):
        mupdf.pdf_dict_dels(page, KEY)
    mupdf.pdf_dict_dels(_root(pdf), KEY)


# ------------------------------------------------------------ unflatten

def unflatten(doc) -> Flat:
    """Bring back what flatten(keep=True) kept, also from more than one time."""
    pdf = pymupdf._as_pdf_document(doc)
    found = Flat()
    for pno, page in _pages(doc, pdf):
        layers = _items(mupdf.pdf_dict_gets(page, KEY))
        if not layers:
            continue
        numbers = {_number(one) for one in _contents(page)}
        if any(_number(one) not in numbers for layer in layers for one in _items(mupdf.pdf_dict_gets(layer, "Added"))):
            found.stuck.append(pno)                       # another program wrote the page anew
            mupdf.pdf_dict_dels(page, KEY)                # no use any more, and nobody could see it is there
            continue
        for layer in reversed(layers):
            _count(found, _annots(layer))
            _lift(doc, pdf, page, layer)
        mupdf.pdf_dict_dels(page, KEY)
        found.pages.append(pno)
    _form_back(pdf)
    mupdf.pdf_dict_dels(_root(pdf), KEY)
    _reload(doc, pdf)
    return found


def _lift(doc, pdf, page, layer) -> None:
    """Undo one flattening of one page."""
    drawings, added = _contents(page), [_number(one) for one in _items(mupdf.pdf_dict_gets(layer, "Added"))]
    named = mupdf.pdf_dict_gets(mupdf.pdf_dict_gets(page, "Resources"), "XObject")
    for number in added:
        for name in _DRAWN.findall(doc.xref_stream(number)):
            mupdf.pdf_dict_dels(named, name.decode("latin-1"))
    numbers = [_number(one) for one in drawings]
    if len(added) == 2 and [numbers[0], numbers[-1]] != added:
        # The two added drawings hold the page's own between "q" and "Q", which
        # keeps what it does to the paper to itself. More was drawn after them,
        # and that needs them still.
        closing = doc.get_new_xref()
        doc.update_object(closing, "<<>>")
        doc.update_stream(closing, b"Q\n", new=True)
        drawings[numbers.index(added[1])] = mupdf.pdf_new_indirect(pdf, closing, 0)
    else:
        drawings = [one for one, number in zip(drawings, numbers) if number not in added]
    _put(page, "Contents", drawings, pdf)

    now, kept = _annots(page), _annots(layer)
    here = {_number(one) for one in now} - {0}
    # Links were never flattened: only those that are still on the page stay.
    back = [one for one in kept if _kind(one) != "Link" or _number(one) in here]
    numbers = {_number(one) for one in back} - {0}
    _put(page, "Annots", back + [one for one in now if _number(one) not in numbers], pdf)


def _form_back(pdf) -> None:
    """Put the form's list of boxes back, joined with that of a form added since."""
    root = _root(pdf)
    for kept in reversed(kept_forms(pdf)):
        now = mupdf.pdf_dict_gets(root, "AcroForm")
        form = mupdf.pdf_copy_dict(now) if mupdf.pdf_is_dict(now) else mupdf.pdf_new_dict(pdf, 4)
        for index in range(mupdf.pdf_dict_len(kept)):
            key = mupdf.pdf_to_name(mupdf.pdf_dict_get_key(kept, index))
            value, has = mupdf.pdf_dict_get_val(kept, index), mupdf.pdf_dict_gets(form, key)
            if key in ("Fields", "CO"):
                first = _items(value)
                numbers = {_number(one) for one in first}
                mupdf.pdf_dict_puts(form, key, _array(pdf, first + [
                    one for one in _items(has) if _number(one) not in numbers]))
            elif mupdf.pdf_is_null(has):
                mupdf.pdf_dict_puts(form, key, value)
        mupdf.pdf_dict_puts(root, "AcroForm", form)


def _reload(doc, pdf) -> None:
    """A page that something still holds would go on with its old list of markups."""
    mupdf.pdf_sync_open_pages(pdf)
    doc._reset_page_refs()
