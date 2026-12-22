"""Document core for PDF Editor: open a PDF, change its pages, save it.

PDF Editor is licensed AGPL-3.0 (the license of PyMuPDF, which it uses).

The window and every other part of the program go through PdfDoc. Three
rules shape how it works:

* Opening (R10). PdfDoc.open copies the chosen file to a private working
  copy (%TEMP%\\PDF Editor\\work-*.pdf) and opens that. MuPDF reads a file
  bit by bit and keeps it open, so without the copy we could neither
  replace the original when saving over it, nor keep reading safely if
  another program changed it. PdfDoc.close() deletes the working copy.

* Undo of page changes (R9). Undo steps from pdf_editor_undo name PDF
  objects by number. So adding, removing and moving pages never make
  copies of pages. Each such change remembers the text of the small
  objects it edited (the page tree, page dictionaries, bookmarks, page
  labels, the form's field list) as they were before and after. Undo
  writes the "before" text back, which links the very same page objects
  into the page tree again; Redo writes the "after" text. Unlinked pages
  simply stay inside the open document until a save copies the file.

* Saving (R8). A save never changes or garbage-collects the open
  document. It writes the open document to a temporary file as it is,
  opens that copy, applies the save choices (flatten, remove hidden
  information, shrink, password) to the copy only, writes the copy to
  "<target>.saving-tmp" with full clean-up, and then swaps it in with
  os.replace. A crash part way never leaves a half-written PDF where a
  good one was. Removed pages are cut loose on the copy first, so no
  trace of them (text, form answers) is hidden in the saved file.
"""
import contextlib
import errno
import gc
import os
import re
import shutil
import sys
import tempfile
import time

sys.dont_write_bytecode = True

from typing import Callable

import pymupdf
from pymupdf import mupdf

import pdf_editor_flat as flat
import pdf_editor_sheet as sheet
from pdf_editor_redact import find as find_words
from pdf_editor_undo import History

WORK_FOLDER_NAME = "PDF Editor"
PICTURE_TYPES = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif")
SHRINK_JPEG_QUALITY = 80
PASSWORD_LIMIT = 40  # PyMuPDF refuses longer passwords
ORIGINAL_LOCKED = ("The original is open in another program or the folder is "
                   "read-only. Use Save a copy.")


class OpenError(Exception):
    """A PDF or picture can't be opened. str() is a plain sentence to show."""


class SaveError(Exception):
    """A save didn't happen. str() is a plain sentence to show."""


class _Keep:
    """Type of KEEP."""

    def __repr__(self) -> str:
        return "KEEP"


# new_password=KEEP means: protect the saved file with the password the PDF
# was opened with, if it had one.
KEEP = _Keep()


# ------------------------------------------------------- small helpers

def work_folder() -> str:
    """The private folder for working copies, %TEMP%\\PDF Editor (made if missing)."""
    folder = os.path.join(tempfile.gettempdir(), WORK_FOLDER_NAME)
    os.makedirs(folder, exist_ok=True)
    return folder


def _new_temp_file(prefix: str) -> str:
    """Make an empty file with a random name in the work folder."""
    handle, path = tempfile.mkstemp(prefix=prefix, suffix=".pdf", dir=work_folder())
    os.close(handle)
    return path


def clean_work_folder(older_than: float = 3600) -> None:
    """Delete the working copies a crash left behind (they may be unlocked copies
    of private papers). One in use, here or in another window, can't be deleted,
    and a fresh one may be just about to be used."""
    for entry in list(os.scandir(work_folder())):
        with contextlib.suppress(OSError):
            if (entry.name.startswith(("work-", "save-")) and entry.name.endswith(".pdf")
                    and time.time() - entry.stat().st_mtime > older_than):
                os.remove(entry.path)


def _other_lock(doc, unlocked_by: int) -> str:
    """What a saved file can't keep of the locks a PDF came with, in words.
    unlocked_by: what MuPDF's authenticate said (2: the password to open it,
    4: the owner's, 6: they are the same)."""
    if unlocked_by in (2, 4):
        return ("This PDF has two passwords: one to open it and one for its owner. "
                "A saved file has only the one you typed.")
    if not unlocked_by and doc.metadata.get("encryption"):
        return "This PDF's owner has limited what can be done with it. A saved file doesn't have those limits."
    return ""


def _remove_quietly(path: str | None) -> None:
    """Delete a file if it is there. A file still in use is left for later."""
    if not path:
        return
    for attempt in (1, 2):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 1:
                # A document MuPDF failed to open may still hold the file
                # until Python frees it; free it now and try once more.
                gc.collect()


def _free_name(path: str) -> str:
    """The path itself if no file has it, else the same name with (2), (3)..."""
    if not os.path.exists(path):
        return path
    stem, extension = os.path.splitext(path)
    number = 2
    while os.path.exists(f"{stem} ({number}){extension}"):
        number += 1
    return f"{stem} ({number}){extension}"


def _plain_reason(error: OSError) -> str:
    """Why a file step failed, in plain words, without the system's own text.

    The system's text stays on the exception (raise ... from error) for a log.
    """
    if error.errno == errno.ENOSPC:
        return "The disk is full."
    if isinstance(error, FileNotFoundError):
        return "The folder may have been moved or deleted."
    return "The disk may be full, or the folder may not be available."


def _pages_phrase(count: int) -> str:
    return "1 page" if count == 1 else f"{count} pages"


def _page_label_text(numbers: list[int], one: str, many: str) -> str:
    """Undo label such as "Remove page 3" or "Remove 4 pages"."""
    if len(numbers) == 1:
        return f"{one} page {numbers[0] + 1}"
    return f"{many} {len(numbers)} pages"


def parse_page_list(text: str, page_count: int) -> list[int]:
    """Read pages typed like "3-7, 12" and return 0-based numbers, sorted.

    Commas, semicolons and spaces separate items; "7-3" counts as 3-7;
    a page named twice is used once. Bad input raises ValueError with a
    plain message.
    """
    example = "Type pages like 3-7, 12."
    cleaned = text.replace("–", "-").replace("—", "-")  # dashes from Word
    cleaned = re.sub(r"\s*-\s*", "-", cleaned.strip())
    items = [item for item in re.split(r"[,;\s]+", cleaned) if item]
    if not items:
        raise ValueError(f"No pages were typed. {example}")
    pages: set[int] = set()
    for item in items:
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", item)
        if not match:
            raise ValueError(f'"{item}" isn\'t a page number. {example}')
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        if first > last:
            first, last = last, first
        for number in (first, last):
            if not 1 <= number <= page_count:
                raise ValueError(f"Page {number} doesn't exist; "
                                 f"this PDF has {_pages_phrase(page_count)}.")
        pages.update(range(first - 1, last))
    return sorted(pages)


def suggested_copy_name(path: str) -> str:
    """"<name> - edited.pdf" beside the original, or "... (2).pdf" if taken."""
    folder, filename = os.path.split(path)
    stem = os.path.splitext(filename)[0]
    return _free_name(os.path.join(folder, f"{stem} - edited.pdf"))


# ----------------------------------------------------- opening helpers

def _make_working_copy(path: str) -> str:
    """Copy the user's file into the work folder and return the copy's path."""
    name = os.path.basename(path)
    if not os.path.isfile(path):
        raise OpenError(f"Couldn't find {name}. It may have been moved, renamed or deleted.")
    try:
        size = os.path.getsize(path)
    except OSError as error:
        raise OpenError(f"Couldn't read {name}.") from error
    if size == 0:
        raise OpenError(f"{name} is empty (0 bytes), so there is nothing to open.")
    work = _new_temp_file("work-")
    try:
        shutil.copyfile(path, work)
    except PermissionError as error:
        _remove_quietly(work)
        raise OpenError(f"Couldn't read {name}. Another program may be holding it, "
                        f"or you may not have permission to open it.") from error
    except OSError as error:
        _remove_quietly(work)
        raise OpenError(f"Couldn't make a working copy of {name} in the temporary "
                        f"folder. {_plain_reason(error)}") from error
    return work


def _looks_like_pdf(path: str) -> bool:
    """True if the start of the file has the "%PDF" mark every PDF has."""
    try:
        with open(path, "rb") as file:
            return b"%PDF" in file.read(1024)
    except OSError:
        return False


def _open_with_mupdf(path: str, **options):
    """pymupdf.open, or None if MuPDF can't open the file.

    The error is dropped on purpose: MuPDF's exception keeps the half-opened
    file locked for as long as it lives, and an OpenError raised inside the
    except block would keep it alive (as its __context__).
    """
    try:
        return pymupdf.open(path, **options)
    except Exception:
        return None


def _open_pdf_file(work: str, name: str):
    """Open the working copy with MuPDF, turning its errors into OpenError."""
    doc = _open_with_mupdf(work, filetype="pdf")
    if doc is not None and not doc.is_pdf:
        doc.close()
        doc = None
    if doc is None:
        if _looks_like_pdf(work):
            raise OpenError(f"{name} is damaged, so it can't be opened.")
        raise OpenError(f"{name} isn't a PDF. It may be another kind of file "
                        f"with .pdf at the end of its name.")
    return doc


def _check_pages_load(doc, name: str) -> None:
    try:
        if doc.page_count < 1:
            raise ValueError("no pages")
        doc.load_page(0)
    except Exception as error:
        raise OpenError(f"{name} is damaged, so it can't be opened.") from error


def _picture_pages(path: str):
    """A PDF (in memory) with one page per picture, every TIFF page included.

    The page size follows the picture's DPI (96 DPI when it has none).
    """
    name = os.path.basename(path)
    if os.path.splitext(path)[1].lower() not in PICTURE_TYPES:
        raise OpenError(f"{name} isn't a picture this program can read. "
                        f"Use JPG, PNG or TIFF pictures.")
    if not os.path.isfile(path):
        raise OpenError(f"Couldn't find {name}. It may have been moved, renamed or deleted.")
    try:
        with pymupdf.open(path) as picture:
            if picture.is_pdf or picture.page_count < 1:
                raise ValueError("not a picture")
            data = picture.convert_to_pdf()
        return pymupdf.open("pdf", data)
    except Exception as error:
        raise OpenError(f"{name} couldn't be read as a picture. "
                        f"It may be damaged.") from error


def _open_source_pdf(path: str):
    """Open another PDF to take pages from."""
    name = os.path.basename(path)
    if not os.path.isfile(path):
        raise OpenError(f"Couldn't find {name}. It may have been moved, renamed or deleted.")
    if os.path.getsize(path) == 0:
        raise OpenError(f"{name} is empty (0 bytes), so it has no pages to add.")
    doc = _open_pdf_file(path, name)
    if doc.needs_pass:
        doc.close()
        raise OpenError(f"{name} is protected by a password, so its pages can't be "
                        f"added. Open it on its own, save a copy without a password, "
                        f"and add pages from that copy.")
    try:
        _check_pages_load(doc, name)
    except OpenError:
        doc.close()
        raise
    return doc


def pages_in(path: str) -> int:
    """How many pages another PDF has. Raises OpenError if none can be taken from it."""
    with contextlib.closing(_open_source_pdf(path)) as source:
        return source.page_count


# ------------------------------------------- the objects of page changes

def _add_if_indirect(obj, found: set[int]) -> None:
    if mupdf.pdf_is_indirect(obj):
        found.add(mupdf.pdf_to_num(obj))


def _is_tree_object(obj) -> bool:
    """True for a page, a page-tree node or the catalog (never walked into)."""
    kind = mupdf.pdf_dict_gets(obj, "Type")
    return mupdf.pdf_is_name(kind) and mupdf.pdf_to_name(kind) in ("Page", "Pages", "Catalog")


def _add_whole_tree(obj, found: set[int]) -> None:
    """Add every indirect object under obj (used for the small page-label tree)."""
    if mupdf.pdf_is_indirect(obj):
        number = mupdf.pdf_to_num(obj)
        if number in found or _is_tree_object(obj):
            return
        found.add(number)
    if mupdf.pdf_is_dict(obj):
        for index in range(mupdf.pdf_dict_len(obj)):
            _add_whole_tree(mupdf.pdf_dict_get_val(obj, index), found)
    elif mupdf.pdf_is_array(obj):
        for index in range(mupdf.pdf_array_len(obj)):
            _add_whole_tree(mupdf.pdf_array_get(obj, index), found)


def _structure_objects(doc) -> set[int]:
    """Numbers of the small objects that adding, removing or moving pages can edit.

    PyMuPDF's delete_pages also grays out bookmarks that point at removed
    pages and deletes links on other pages that point at them; MuPDF also
    shifts page labels when pages come and go, and inserting pages from a
    form adds to the form's field list. All of those live here:
    the catalog; every page-tree node and its /Kids array; every page
    dictionary and its /Annots array; the bookmark (outline) items; the
    page-label tree; the form's /AcroForm, /Fields and /CO.
    """
    pdf = pymupdf._as_pdf_document(doc)  # what PyMuPDF's own page code uses
    root = mupdf.pdf_dict_gets(mupdf.pdf_trailer(pdf), "Root")
    found: set[int] = set()
    _add_if_indirect(root, found)

    nodes = [mupdf.pdf_dict_gets(root, "Pages")]
    seen_nodes: set[int] = set()
    while nodes:
        node = nodes.pop()
        number = mupdf.pdf_to_num(node)
        if number in seen_nodes:
            continue  # a broken tree that loops back on itself
        seen_nodes.add(number)
        _add_if_indirect(node, found)
        kids = mupdf.pdf_dict_gets(node, "Kids")
        _add_if_indirect(kids, found)
        for index in range(mupdf.pdf_array_len(kids)):
            kid = mupdf.pdf_array_get(kids, index)
            if mupdf.pdf_is_array(mupdf.pdf_dict_gets(kid, "Kids")):
                nodes.append(kid)  # a branch of the tree
            else:
                _add_if_indirect(kid, found)  # a page
                _add_if_indirect(mupdf.pdf_dict_gets(kid, "Annots"), found)

    _add_if_indirect(mupdf.pdf_dict_gets(root, "Outlines"), found)
    found.update(doc.get_outline_xrefs())
    _add_whole_tree(mupdf.pdf_dict_gets(root, "PageLabels"), found)
    form = mupdf.pdf_dict_gets(root, "AcroForm")
    _add_if_indirect(form, found)
    for key in ("Fields", "CO"):
        _add_if_indirect(mupdf.pdf_dict_gets(form, key), found)
    found.discard(0)
    return found


def _object_texts(doc, numbers) -> dict[int, str]:
    """The text of each object (dictionaries and arrays only, never streams)."""
    limit = doc.xref_length()
    return {number: doc.xref_object(number, compressed=True)
            for number in numbers
            if 0 < number < limit and not doc.xref_is_stream(number)}


def _page_numbers_in_tree(doc) -> set[int]:
    return {doc.page_xref(pno) for pno in range(doc.page_count)}


def _annot_numbers(page_obj) -> set[int]:
    """The page's markups and form boxes, also those a flattened page keeps inside."""
    annots = mupdf.pdf_dict_gets(page_obj, "Annots")
    numbers = set()
    for index in range(mupdf.pdf_array_len(annots)):
        _add_if_indirect(mupdf.pdf_array_get(annots, index), numbers)
    for annot in flat.kept_annots(page_obj):
        _add_if_indirect(annot, numbers)
    return numbers


def _cut_references(obj, gone: set[int]) -> None:
    """Replace every reference to a `gone` object inside obj with null."""
    if mupdf.pdf_is_dict(obj):
        for index in range(mupdf.pdf_dict_len(obj)):
            value = mupdf.pdf_dict_get_val(obj, index)
            if mupdf.pdf_is_indirect(value):
                if mupdf.pdf_to_num(value) in gone:
                    mupdf.pdf_dict_put(obj, mupdf.pdf_dict_get_key(obj, index), mupdf.PDF_NULL)
            elif mupdf.pdf_is_dict(value) or mupdf.pdf_is_array(value):
                _cut_references(value, gone)
    elif mupdf.pdf_is_array(obj):
        for index in range(mupdf.pdf_array_len(obj)):
            value = mupdf.pdf_array_get(obj, index)
            if mupdf.pdf_is_indirect(value):
                if mupdf.pdf_to_num(value) in gone:
                    mupdf.pdf_array_put(obj, index, mupdf.PDF_NULL)
            elif mupdf.pdf_is_dict(value) or mupdf.pdf_is_array(value):
                _cut_references(value, gone)


def _is_box(field) -> bool:
    """True if a form field object is also the box drawn on a page (a widget)."""
    subtype = mupdf.pdf_dict_gets(field, "Subtype")
    return ((mupdf.pdf_is_name(subtype) and mupdf.pdf_to_name(subtype) == "Widget")
            or mupdf.pdf_is_array(mupdf.pdf_dict_gets(field, "Rect")))


def _prune_form_fields(copy) -> None:
    """Keep only form fields that still have a box on a page in the page tree.

    Fields without any box (hidden data fields) are kept. A parent field
    whose boxes are all gone goes too, and so does its entry in /CO. The same
    goes for the lists that a flattened PDF keeps for Unflatten.
    """
    pdf = pymupdf._as_pdf_document(copy)
    on_pages: set[int] = set()
    for pno in range(copy.page_count):
        on_pages |= _annot_numbers(mupdf.pdf_lookup_page_obj(pdf, pno))
    for form in (mupdf.pdf_dict_gets(mupdf.pdf_dict_gets(mupdf.pdf_trailer(pdf), "Root"), "AcroForm"),
                 *flat.kept_forms(pdf)):
        _prune_fields_of(form, on_pages)


def _prune_fields_of(form, on_pages: set[int]) -> None:
    fields = mupdf.pdf_dict_gets(form, "Fields")
    if not mupdf.pdf_is_array(fields):
        return
    kept: set[int] = set()
    visited: set[int] = set()

    def keep(field) -> bool:
        if not mupdf.pdf_is_dict(field):
            return False  # null: its object was cut
        number = mupdf.pdf_to_num(field) if mupdf.pdf_is_indirect(field) else 0
        if number:
            if number in visited:
                return number in kept  # a damaged tree that loops
            visited.add(number)
        kids = mupdf.pdf_dict_gets(field, "Kids")
        if mupdf.pdf_array_len(kids) > 0:
            prune(kids)
            result = mupdf.pdf_array_len(kids) > 0
        elif _is_box(field):
            result = number in on_pages  # is the box on a page?
        else:
            result = True
        if result and number:
            kept.add(number)
        return result

    def prune(array) -> None:
        for index in reversed(range(mupdf.pdf_array_len(array))):
            if not keep(mupdf.pdf_array_get(array, index)):
                mupdf.pdf_array_delete(array, index)

    prune(fields)
    order = mupdf.pdf_dict_gets(form, "CO")  # the order fields are calculated in
    for index in reversed(range(mupdf.pdf_array_len(order))):
        item = mupdf.pdf_array_get(order, index)
        if not (mupdf.pdf_is_indirect(item) and mupdf.pdf_to_num(item) in kept):
            mupdf.pdf_array_delete(order, index)


def _cut_removed_pages(copy, known_pages: set[int]) -> None:
    """Make pages that left the page tree unreachable, so the save drops them.

    A removed page stays inside the open PDF (Undo needs it), and other
    objects can still point at it: a form field's /P, a named destination,
    the accessibility tags (/Pg) that Word puts in its PDFs. Any of those
    would carry the page, its text and its form answers into the saved
    file, hidden. On the save copy only, those pointers become null, and
    the form's field list keeps only fields still on a page. known_pages
    is every page that has been in the tree, so pages that were never
    meant to be shown (such as form templates) are left alone.
    """
    pdf = pymupdf._as_pdf_document(copy)
    limit = copy.xref_length()
    live = _page_numbers_in_tree(copy)
    gone = {number for number in known_pages - live
            if 0 < number < limit and copy.xref_get_key(number, "Type")[1] == "/Page"}
    if not gone:
        return
    live_annots: set[int] = set()
    for number in live:
        live_annots |= _annot_numbers(mupdf.pdf_load_object(pdf, number))
    for number in list(gone):
        gone |= _annot_numbers(mupdf.pdf_load_object(pdf, number)) - live_annots
    for number in range(1, limit):
        if number not in gone:
            _cut_references(mupdf.pdf_load_object(pdf, number), gone)
    _prune_form_fields(copy)


def _reorder_pages(doc, order: list[int]) -> None:
    """doc.select(order) with every page still there, but keep the catalog.

    MuPDF's page rearranging leaves little in the catalog but the pages and
    the bookmarks: a form's fill-in boxes would become plain annotations, and
    the page labels would be gone. No page goes away here, so all of it still holds.
    """
    catalog = doc.pdf_catalog()
    text = doc.xref_object(catalog, compressed=True)
    doc.select(order)
    pages = doc.xref_get_key(catalog, "Pages")[1]
    doc.update_object(catalog, text)
    doc.xref_set_key(catalog, "Pages", pages)


def _select_pages_keeping_form(copy, pages: list[int]) -> None:
    """copy.select(pages), but keep the form's field list.

    MuPDF's page rearranging drops /AcroForm, which turns fill-in boxes
    into plain annotations. Put it back; _cut_removed_pages then keeps
    only the fields on the chosen pages.
    """
    catalog = copy.pdf_catalog()
    kind, value = copy.xref_get_key(catalog, "AcroForm")
    form_text = copy.xref_object(int(value.split()[0])) if kind == "xref" else value
    flat_kind, flat_text = copy.xref_get_key(catalog, flat.KEY)      # what Unflatten needs of a form
    copy.select(pages)
    if flat_kind == "dict":
        copy.xref_set_key(catalog, flat.KEY, flat_text)
    if kind in ("xref", "dict") and copy.xref_get_key(catalog, "AcroForm")[0] == "null":
        if kind == "xref":
            number = int(value.split()[0])
            copy.update_object(number, form_text)
            copy.xref_set_key(catalog, "AcroForm", f"{number} 0 R")
        else:
            copy.xref_set_key(catalog, "AcroForm", form_text)


def _shrink_options(dpi: int):
    """MuPDF settings to store color and gray pictures at `dpi` as JPEG.

    Only pictures more than a fifth sharper than `dpi` are touched, and a
    picture is only replaced when the new one is smaller. Bicubic resampling
    lands on `dpi` itself (MuPDF's default only halves, so 300 DPI could
    become 150 but never 100). Black-and-white pictures are left alone:
    JPEG would make them bigger and blurry.
    """
    options = mupdf.PdfImageRewriterOptions()
    options.recompress_when = mupdf.FZ_RECOMPRESS_WHEN_SMALLER
    for kind in ("color_lossless", "color_lossy", "gray_lossless", "gray_lossy"):
        setattr(options, f"{kind}_image_recompress_method", mupdf.FZ_RECOMPRESS_JPEG)
        setattr(options, f"{kind}_image_recompress_quality", str(SHRINK_JPEG_QUALITY))
        setattr(options, f"{kind}_image_subsample_method", mupdf.FZ_SUBSAMPLE_BICUBIC)
        setattr(options, f"{kind}_image_subsample_threshold", dpi + dpi // 5 + 1)
        setattr(options, f"{kind}_image_subsample_to", dpi)
    return options


def _drop_xfa_copy(doc) -> None:
    """Drop a form's XFA copy of its answers (R19a) from a copy about to be saved.

    A form can keep its answers twice: in the fields and in an XFA data block.
    Redacting a field leaves the block holding the typed words. So the block
    goes on the copy, unless the Catalog says /NeedsRendering true: that is a
    dynamic XFA-only form, which has nothing else to draw from.
    """
    catalog = doc.pdf_catalog()
    if doc.xref_get_key(catalog, "AcroForm/XFA")[0] == "null":
        return
    if doc.xref_get_key(catalog, "NeedsRendering")[1] == "true":
        return
    doc.xref_set_key(catalog, "AcroForm/XFA", "null")


def _pages_with_redactions(doc) -> list[int]:
    """Page numbers that hold Redact annotations not yet applied."""
    pdf = pymupdf._as_pdf_document(doc)
    pages = []
    for pno in range(doc.page_count):
        annots = mupdf.pdf_dict_gets(mupdf.pdf_lookup_page_obj(pdf, pno), "Annots")
        for index in range(mupdf.pdf_array_len(annots)):
            subtype = mupdf.pdf_dict_gets(mupdf.pdf_array_get(annots, index), "Subtype")
            if mupdf.pdf_is_name(subtype) and mupdf.pdf_to_name(subtype) == "Redact":
                pages.append(pno)
                break
    return pages


# ------------------------------------------------------------ PdfDoc

class PdfDoc:
    """One open PDF: its pages, its Undo list and how it is saved.

    Attributes:
        doc        the open pymupdf.Document
        path       the user's original file (None for a PDF made from pictures)
        work_path  the private working copy MuPDF reads (None if none)
        copy_path  where "Save a copy" last wrote, or None
        password   the password the original is protected with, or None
        history    the Undo / Redo list

    After a page is added, removed or moved (or such a change is undone),
    earlier pymupdf.Page objects are stale: get pages again with doc[pno].
    """

    def __init__(self, doc, path: str | None, work_path: str | None = None,
                 password: str | None = None) -> None:
        self.doc = doc
        self.path = path
        self.work_path = work_path
        self.copy_path: str | None = None
        self.password = password
        self.other_lock = ""             # what a saved file can't keep, see _other_lock
        self.history = History()
        # Told when pages were made smaller or larger: {page object: how much}.
        self.scaled: Callable[[dict[int, float]], object] = lambda factors: None
        # Every page object that has been in the page tree. A save leaves out
        # the ones no longer in it (see _cut_removed_pages).
        self._known_pages = _page_numbers_in_tree(doc)

    # -- opening and closing ------------------------------------------

    @classmethod
    def open(cls, path: str, ask_password: Callable[[int], str | None]) -> "PdfDoc":
        """Open a PDF through a private working copy.

        ask_password(try_number) is called (1, 2, 3) only if the PDF needs a
        password; it returns the password, or None if the user cancels.
        Raises OpenError with a plain message on any problem.
        """
        name = os.path.basename(path)
        work = _make_working_copy(path)
        doc = None
        try:
            doc = _open_pdf_file(work, name)
            password, unlocked_by = None, 0
            if doc.needs_pass:
                for try_number in (1, 2, 3):
                    answer = ask_password(try_number)
                    if answer is None:
                        raise OpenError("Opening was canceled.")
                    if unlocked_by := doc.authenticate(answer):
                        password = answer
                        break
                    if try_number < 3:
                        # Start the next try fresh, so nothing from the wrong
                        # password is left behind inside MuPDF.
                        doc.close()
                        doc = _open_pdf_file(work, name)
                else:
                    raise OpenError("The password didn't work.")
            _check_pages_load(doc, name)
            opened = cls(doc, path, work_path=work, password=password)
            opened.other_lock = _other_lock(doc, unlocked_by)
            return opened
        except BaseException:
            if doc is not None:
                doc.close()
            _remove_quietly(work)
            raise

    @classmethod
    def from_pictures(cls, paths: list[str]) -> "PdfDoc":
        """A new, unsaved PDF with one page per picture (every TIFF page).

        It counts as changed (history.changed is True) until it is saved, so
        closing it asks to save, even after every change is undone.
        """
        if not paths:
            raise OpenError("No pictures were chosen.")
        doc = pymupdf.open()
        try:
            for path in paths:
                with _picture_pages(path) as pictures:
                    doc.insert_pdf(pictures)
        except BaseException:
            doc.close()
            raise
        pdf = cls(doc, None)
        pdf.history.mark_never_saved()
        return pdf

    @classmethod
    def blank(cls, wide: float, tall: float) -> "PdfDoc":
        """A new, unsaved PDF with one empty page of so many points."""
        doc = pymupdf.open()
        doc.new_page(width=wide, height=tall)
        return cls(doc, None)

    def close(self) -> None:
        """Close the PDF and delete the working copy. Safe to call twice."""
        if self.doc is not None and not self.doc.is_closed:
            self.doc.close()
        _remove_quietly(self.work_path)
        self.work_path = None

    @property
    def page_count(self) -> int:
        return self.doc.page_count

    # -- checking page numbers ------------------------------------------

    def _check_page(self, pno: int) -> int:
        if not isinstance(pno, int) or not 0 <= pno < self.page_count:
            shown = pno + 1 if isinstance(pno, int) else pno
            raise ValueError(f"Page {shown} doesn't exist; "
                             f"this PDF has {_pages_phrase(self.page_count)}.")
        return pno

    def _check_pages(self, pnos: list[int], keep_order: bool = False) -> list[int]:
        """Checked page numbers, each once (sorted unless keep_order)."""
        numbers = list(dict.fromkeys(self._check_page(pno) for pno in pnos))
        return numbers if keep_order else sorted(numbers)

    def _check_position(self, at: int) -> int:
        """A place to insert pages: 0 (before page 1) to page_count (at the end)."""
        if not isinstance(at, int) or not 0 <= at <= self.page_count:
            raise ValueError(f"Pages can only be added from position 1 to "
                             f"{self.page_count + 1}.")
        return at

    # -- page changes, each one undo step --------------------------------

    def _change_structure(self, label: str, change: Callable[[], object]):
        """Run a change to the page tree and record it as one undo step (R9).

        Copies the text of the objects in _structure_objects before and after
        the change. Undo writes back the "before" text of each one that
        changed, Redo the "after" text. Page objects are never copied, so
        their numbers (which other undo steps rely on) stay the same.
        """
        watched = _structure_objects(self.doc)
        before = _object_texts(self.doc, watched)
        try:
            result = change()
        except BaseException:
            self._put_back(before)
            raise
        self._known_pages |= _page_numbers_in_tree(self.doc)
        after = _object_texts(self.doc, _structure_objects(self.doc) | watched)
        undo_texts = {n: text for n, text in before.items() if after.get(n) != text}
        redo_texts = {n: text for n, text in after.items() if before.get(n) != text}
        self.history.record(label, lambda: self._put_back(undo_texts),
                            lambda: self._put_back(redo_texts))
        return result

    def _put_back(self, texts: dict[int, str]) -> None:
        """Write objects back, then tell MuPDF and PyMuPDF the pages changed."""
        for number, text in texts.items():
            self.doc.update_object(number, text)
        pdf = pymupdf._as_pdf_document(self.doc)
        # MuPDF keeps a page-number map. It drops it by itself when /Kids is
        # edited in place, but not when a whole tree object is replaced as
        # here; turning the cache off and on drops it. (pdf_drop_page_tree,
        # which older PyMuPDF code calls, does nothing in MuPDF 1.28.)
        mupdf.pdf_set_page_tree_cache(pdf, 0)
        mupdf.pdf_set_page_tree_cache(pdf, 1)
        # Same as PyMuPDF's own move/copy/delete code: old Page objects are stale.
        self.doc._reset_page_refs()

    def add_blank(self, at: int, like: int) -> None:
        """Add a blank page before page `at`, the size of page `like` as shown."""
        self._check_position(at)
        size = self.doc[self._check_page(like)].rect
        where = -1 if at == self.page_count else at
        self._change_structure("Add blank page", lambda: self.doc.new_page(
            where, width=size.width, height=size.height))

    def add_from_pdf(self, path: str, at: int, pages: list[int] | None) -> int:
        """Add pages of another PDF before page `at`; pages=None adds all.

        Returns how many pages were added. Raises OpenError if the other
        file can't be read, ValueError for a page it doesn't have.
        """
        self._check_position(at)
        name = os.path.basename(path)
        source = _open_source_pdf(path)
        try:
            if pages is not None:
                for pno in pages:
                    if not isinstance(pno, int) or not 0 <= pno < source.page_count:
                        shown = pno + 1 if isinstance(pno, int) else pno
                        raise ValueError(f"Page {shown} doesn't exist; {name} has "
                                         f"{_pages_phrase(source.page_count)}.")
                if not pages:
                    return 0
                source.select(list(pages))
            count = source.page_count
            label = "Add 1 page" if count == 1 else f"Add {count} pages"
            self._change_structure(label, lambda: self.doc.insert_pdf(source, start_at=at))
            return count
        finally:
            source.close()

    def add_pictures(self, paths: list[str], at: int) -> int:
        """Add one page per picture (every TIFF page) before page `at`.

        Returns how many pages were added. Every picture is read before
        anything changes, so a bad one leaves the PDF as it was.
        """
        self._check_position(at)
        pictures = []
        try:
            for path in paths:
                pictures.append(_picture_pages(path))
            count = sum(picture.page_count for picture in pictures)
            if not count:
                return 0

            def insert_all():
                position = at
                for picture in pictures:
                    self.doc.insert_pdf(picture, start_at=position)
                    position += picture.page_count

            label = ("Add 1 page from a picture" if count == 1
                     else f"Add {count} pages from pictures")
            self._change_structure(label, insert_all)
            return count
        finally:
            for picture in pictures:
                picture.close()

    def remove_pages(self, pnos: list[int]) -> None:
        """Remove pages. Undo links the same pages back, with their bookmarks and links."""
        numbers = self._check_pages(pnos)
        if not numbers:
            return
        if len(numbers) >= self.page_count:
            raise ValueError("A PDF must keep at least one page, so not every page "
                             "can be removed.")
        label = _page_label_text(numbers, "Remove", "Remove")
        self._change_structure(label, lambda: self.doc.delete_pages(numbers))

    def move_page(self, src: int, dst: int) -> None:
        """Move page `src` so it ends up at position `dst` (both 0-based)."""
        self._check_page(src)
        self._check_page(dst)
        if src == dst:
            return
        count = self.page_count
        # PyMuPDF's move_page puts the page *before* page `to` (-1 = at the end).
        if dst < src:
            to = dst
        else:
            to = dst + 1 if dst + 1 < count else -1
        self._change_structure(f"Move page {src + 1}", lambda: self.doc.move_page(src, to))

    def move_pages(self, pnos: list[int], before: int) -> None:
        """Move pages, kept in their order, so that they come right before the page
        that is now page `before` (page_count: to the end). One undo step."""
        moving = self._check_pages(pnos)
        if not 0 <= before <= self.page_count:
            raise ValueError("There is no such place in this PDF.")
        left = [pno for pno in range(self.page_count) if pno not in moving]
        at = sum(pno < before for pno in left)
        order = left[:at] + moving + left[at:]
        if order == list(range(self.page_count)):
            return
        self._change_structure(_page_label_text(moving, "Move", "Move"), lambda: _reorder_pages(self.doc, order))

    def turn(self, pnos: list[int], degrees: int) -> None:
        """Turn pages by 90 (right), -90 (left) or 180 degrees. One undo step."""
        if degrees not in (90, -90, 180):
            raise ValueError("Pages can only be rotated by 90, -90 or 180 degrees.")
        numbers = self._check_pages(pnos)
        if not numbers:
            return
        xrefs = [self.doc.page_xref(pno) for pno in numbers]
        # The page's own /Rotate entry ("null" if it has none and inherits one).
        old = [self.doc.xref_get_key(xref, "Rotate")[1] for xref in xrefs]
        try:
            for pno in numbers:
                page = self.doc[pno]
                page.set_rotation((page.rotation + degrees) % 360)
        except BaseException:
            self._set_rotate_entries(xrefs, old)
            raise
        new = [self.doc.xref_get_key(xref, "Rotate")[1] for xref in xrefs]
        self.history.record(_page_label_text(numbers, "Rotate", "Rotate"),
                            lambda: self._set_rotate_entries(xrefs, old),
                            lambda: self._set_rotate_entries(xrefs, new), numbers)

    def _set_rotate_entries(self, xrefs: list[int], values: list[str]) -> None:
        for xref, value in zip(xrefs, values):
            self.doc.xref_set_key(xref, "Rotate", value)  # "null" removes it

    # -- sheet size and edges -------------------------------------------

    def put_on_sheet(self, pnos: list[int], wide: float, tall: float, way: str = "page",
                     enlarge: bool = True) -> list[int]:
        """Put pages in the middle of a sheet of `wide` x `tall` points, everything
        on them shrunk or enlarged to fit. way: "page" (the sheet lies as each
        page does), "upright" or "sideways". enlarge=False only shrinks what
        doesn't fit. One undo step. Returns the pages that weren't that size yet."""
        sheets = {}
        for pno in self._check_pages(pnos):
            page = self.doc[pno]
            size = sheet.sheet_for(page, wide, tall, way)
            if not sheet.is_same(page, *size):
                sheets[pno] = size
        if not sheets:
            return []
        factors = self._change_paper("Sheet size", list(sheets),
                                     lambda edits: sheet.put_on_sheets(edits, sheets, enlarge),
                                     lambda factors: self.scaled(factors))
        self.scaled(factors)
        return list(sheets)

    def crop(self, pnos: list[int], trims, same_size: bool = False) -> None:
        """Trim so many points off the left, top, right and bottom of pages, as
        they are shown. One undo step. It only hides them: see uncrop.
        same_size: the pages keep their size, and what is left is enlarged to
        fill them; then only Undo brings the edges back."""
        numbers = self._check_pages(pnos)
        if not numbers or not any(trims):
            return

        def change(edits):
            sizes = {pno: tuple(self.doc[pno].rect.br) for pno in numbers}
            for pno in numbers:
                sheet.crop(edits, pno, trims)
            return sheet.put_on_sheets(edits, sizes, True) if same_size else {}
        self.scaled(self._change_paper("Crop", numbers, change, lambda factors: self.scaled(factors)))

    def trimmed(self, pnos: list[int]) -> list[int]:
        """Those of the pages that have edges that don't show."""
        return [pno for pno in self._check_pages(pnos) if sheet.is_trimmed(self.doc, pno)]

    def uncrop(self, pnos: list[int]) -> list[int]:
        """Show trimmed edges again. One undo step. Returns the pages that had any."""
        numbers = self.trimmed(pnos)
        if numbers:
            self._change_paper("Uncrop", numbers, lambda edits: [sheet.uncrop(edits, pno) for pno in numbers])
        return numbers

    def _change_paper(self, label: str, pnos: list[int], change: Callable[[sheet.Edits], object],
                      told: Callable[[dict[int, float]], object] | None = None):
        """Run a change that says which objects it is about to edit, as one undo step."""
        edits = sheet.Edits(self.doc)
        try:
            result = change(edits)
        except ValueError:
            self._put_markups_back(edits.before)
            raise
        except Exception as error:
            self._put_markups_back(edits.before)
            raise ValueError("Part of this PDF is damaged, so that can't be done. Nothing was changed.") from error
        before, after = edits.before, edits.after()
        mupdf.pdf_sync_open_pages(edits.pdf)
        self.doc._reset_page_refs()
        back = {number: 1 / by for number, by in result.items()} if told else {}

        def undo():
            self._put_markups_back(before)
            if told:
                told(back)

        def redo():
            self._put_markups_back(after)
            if told:
                told(result)
        self.history.record(label, undo, redo, pnos)
        return result

    # -- flatten and unflatten ------------------------------------------

    def flatten(self, keep: bool) -> flat.Flat:
        """Make all markups and form answers part of their pages. One undo step.
        keep: they stay in the file as well, for unflatten."""
        return self._change_markups("Flatten", lambda: flat.flatten(self.doc, keep))

    def unflatten(self) -> flat.Flat:
        """Bring back the markups and form boxes that flatten(keep=True) kept."""
        return self._change_markups("Unflatten", lambda: flat.unflatten(self.doc))

    def _change_markups(self, label: str, change: Callable[[], flat.Flat]) -> flat.Flat:
        """Run a change that stays inside the page objects and the catalog, as one
        undo step. (Copying whole pages would take far too much room here.)"""
        watched = {self.doc.page_xref(pno): pno for pno in range(self.page_count)}
        watched[self.doc.pdf_catalog()] = None
        before = _object_texts(self.doc, watched)
        try:
            result = change()
        except Exception as error:
            self._put_markups_back(before)
            raise ValueError("Part of this PDF is damaged, so that can't be done. Nothing was changed.") from error
        after = _object_texts(self.doc, watched)
        changed = [number for number, text in before.items() if after[number] != text]
        if changed:
            self.history.record(label, lambda: self._put_markups_back({n: before[n] for n in changed}),
                                lambda: self._put_markups_back({n: after[n] for n in changed}),
                                sorted(watched[n] for n in changed if watched[n] is not None))
        return result

    def _put_markups_back(self, texts: dict[int, str]) -> None:
        self._put_back(texts)
        mupdf.pdf_sync_open_pages(pymupdf._as_pdf_document(self.doc))

    # -- reading out ---------------------------------------------------

    def extract(self, pnos: list[int], out_path: str) -> None:
        """Save chosen pages, in the order given, as a new PDF. Not an undo step.

        The new PDF keeps the password the original was opened with, if any.
        """
        numbers = self._check_pages(pnos, keep_order=True)
        if not numbers:
            raise ValueError("No pages were chosen.")
        self._write_copy(out_path, pages=numbers, password=self.password)

    def find(self, text: str) -> list[tuple[int, pymupdf.Rect]]:
        """Every place the words appear, as (page number, box), also as part of
        a longer word. Case doesn't matter.

        Includes invisible OCR text, so scanned pages that were read are found.
        pdf_editor_redact.find_on_page does the looking (ruling R37).
        """
        if not text.strip():
            return []
        return find_words(self.doc, text, whole_words=False)

    def pending_redactions(self) -> list[int]:
        """Pages with redaction boxes that have not been applied yet."""
        return _pages_with_redactions(self.doc)

    def export_pictures(self, pnos: list[int], folder: str, dpi: int = 200,
                        fmt: str = "png") -> list[str]:
        """Save pages as pictures "<name> - page N.png" in a folder.

        fmt is "png" or "jpg". An existing picture is never overwritten; the
        new one gets " (2)" and so on. Returns the paths written.
        """
        kind = fmt.lower().lstrip(".")
        kind = "jpg" if kind == "jpeg" else kind
        if kind not in ("png", "jpg"):
            raise ValueError("Pages can be saved as PNG or JPG pictures.")
        numbers = self._check_pages(pnos, keep_order=True)
        stem = os.path.splitext(os.path.basename(self.path))[0] if self.path else "Untitled"
        os.makedirs(folder, exist_ok=True)
        written = []
        for pno in numbers:
            target = _free_name(os.path.join(folder, f"{stem} - page {pno + 1}.{kind}"))
            self.doc[pno].get_pixmap(dpi=dpi, alpha=False).save(target)
            written.append(target)
        return written

    # -- saving --------------------------------------------------------

    def save_copy(self, path: str, *, flatten: bool = False, scrub: bool = False,
                  new_password=KEEP, shrink_dpi: int | None = None) -> None:
        """Save to `path` (replacing a file already there, whole and safely).

        flatten: make markups and form answers part of the page, for good.
        scrub: remove hidden information (author, title and other document
            details, XML metadata, page thumbnails). Old versions kept inside
            a file are always dropped, because every save writes a fresh file.
        new_password: KEEP (the password the PDF was opened with), None (no
            password) or a new password (AES-256).
        shrink_dpi: store color and gray pictures that are sharper than this
            at this sharpness, as JPEG (50 to 600); black-and-white pictures
            are left alone.
        Unapplied redaction boxes are left out of the saved file.
        The open PDF is not changed, so Undo keeps working.
        """
        password = self._password_for(new_password)
        self._write_copy(path, flatten=flatten, scrub=scrub, password=password,
                         shrink_dpi=shrink_dpi)
        self.copy_path = path
        self.history.mark_saved()

    def save_over_original(self, *, flatten: bool = False, scrub: bool = False,
                           new_password=KEEP, shrink_dpi: int | None = None) -> None:
        """Save over the original file. Same choices as save_copy.

        If the original can't be replaced, raises SaveError and leaves it
        exactly as it was.
        """
        if self.path is None:
            raise SaveError("This PDF hasn't been saved yet, so there is no original "
                            "to save over. Use Save a copy.")
        password = self._password_for(new_password)
        self._write_copy(self.path, flatten=flatten, scrub=scrub, password=password,
                         shrink_dpi=shrink_dpi, locked_message=ORIGINAL_LOCKED)
        self.password, self.other_lock = password, ""
        self.history.mark_saved()

    def save_safety_copy(self, path: str) -> None:
        """Write the PDF as it is to `path`, in case the program closes before it
        is saved. It isn't a save: the PDF still counts as changed, and "Save"
        still goes where it would have gone."""
        self._write_copy(path, password=self.password)

    def _password_for(self, new_password) -> str | None:
        if new_password is KEEP:
            return self.password
        if new_password is None or new_password == "":
            return None
        if not isinstance(new_password, str):
            raise TypeError("new_password must be KEEP, None or text")
        if len(new_password) > PASSWORD_LIMIT:
            raise SaveError(f"A password can be at most {PASSWORD_LIMIT} characters long.")
        return new_password

    def _write_copy(self, target: str, *, pages: list[int] | None = None,
                    flatten: bool = False, scrub: bool = False,
                    password: str | None = None, shrink_dpi: int | None = None,
                    locked_message: str | None = None) -> None:
        """Write the PDF to `target` through a copy (R8). See the module notes."""
        if shrink_dpi is not None and not (isinstance(shrink_dpi, int) and 50 <= shrink_dpi <= 600):
            raise ValueError("Shrink needs a picture sharpness from 50 to 600 DPI.")
        name = os.path.basename(target)
        temp_target = target + ".saving-tmp"
        plain = None
        copy = None
        try:
            # Steps 1-3 happen in the private work folder.
            try:
                plain = _new_temp_file("save-")
                # 1. The open PDF as it is, unencrypted (the file is deleted
                #    below). garbage=0: never renumber or free its objects,
                #    because undo steps name them by number.
                self.doc.save(plain, garbage=0, encryption=pymupdf.PDF_ENCRYPT_NONE)
                # 2-3. Reopen that copy (same object numbers, as garbage=0
                #      doesn't renumber) and make the save choices on it only.
                copy = pymupdf.open(plain)
                known_pages = self._known_pages | _page_numbers_in_tree(copy)
                if pages is not None:
                    _select_pages_keeping_form(copy, pages)
                _cut_removed_pages(copy, known_pages)
                self._prepare_copy(copy, flatten, scrub, shrink_dpi)
            except OSError as error:
                raise SaveError(f"Couldn't save {name}: the temporary folder couldn't "
                                f"be used. {_plain_reason(error)}") from error
            except Exception as error:
                raise SaveError(f"Couldn't save {name}. Part of the PDF couldn't be "
                                f"written, so nothing was saved.") from error

            # Steps 4-5 happen in the target's folder.
            try:
                # 4. Write the finished file beside the target. Python makes
                #    the file first, so a read-only folder is a PermissionError.
                with open(temp_target, "wb"):
                    pass
                options = {"garbage": 3, "deflate": True}
                if password:
                    options.update(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                                   user_pw=password, owner_pw=password)
                copy.save(temp_target, **options)
                copy.close()
                copy = None
                with open(temp_target, "rb+") as file:
                    os.fsync(file.fileno())  # on the disk before the swap
                # 5. Swap it in, all at once.
                os.replace(temp_target, target)
            except PermissionError as error:
                raise SaveError(locked_message or
                                f"Couldn't save {name}. It is open in another program, "
                                f"or the folder is read-only. Pick another name or "
                                f"folder.") from error
            except OSError as error:
                raise SaveError(f"Couldn't save {name}. {_plain_reason(error)}") from error
            except Exception as error:
                raise SaveError(f"Couldn't save {name}. Part of the PDF couldn't be "
                                f"written, so nothing was saved.") from error
        finally:
            if copy is not None:
                copy.close()
            _remove_quietly(plain)
            _remove_quietly(temp_target)  # only still there if something failed

    @staticmethod
    def _prepare_copy(copy, flatten: bool, scrub: bool, shrink_dpi: int | None) -> None:
        """Apply the save choices to the reopened copy (never the open PDF)."""
        # Unapplied redaction boxes never go into a file: the words under
        # them are still there, and a box would suggest they are gone.
        for pno in _pages_with_redactions(copy):
            page = copy[pno]
            for xref in [annot.xref for annot in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]:
                page.delete_annot(page.load_annot(xref))
        _drop_xfa_copy(copy)
        if flatten:
            flat.flatten(copy, keep=False)
        if scrub:
            # Only document details. PyMuPDF's other scrub choices would wipe
            # form answers, links and the invisible OCR text, so they are off.
            copy.scrub(attached_files=False, clean_pages=False, embedded_files=False,
                       hidden_text=False, javascript=False, metadata=True,
                       redactions=False, remove_links=False, reset_fields=False,
                       reset_responses=False, thumbnails=True, xml_metadata=True)
        if shrink_dpi:
            flat.forget(copy)       # every page is written anew, so its markups couldn't be taken out again
            copy.rewrite_images(options=_shrink_options(shrink_dpi))
