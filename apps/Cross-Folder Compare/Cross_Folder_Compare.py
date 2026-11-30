#!/usr/bin/env python3
"""
Cross Folder Compare - Backup Restore
=====================================
Two tabs:
  "Find look-alike copies" (below) finds photos and documents that two folders
  have in common, even under different names.
  "Restore from Backup" copies files between a backup (usually a flash drive) and a PC
  folder, either way, matched by name and place. Nothing is ticked at first;
  "Tick all missing" brings back lost files. A file on both sides but different
  can come in beside the current one with a dated name ("Beach (backup
  2026-10-03).jpg"), or replace the older or the newer copy. Whatever is replaced
  or set aside goes to "SET ASIDE BY BACKUP COPY" in the folder copied to, with a
  "copy list" report, and "Undo the last copy" takes it all back. Copies are made
  under a temporary name and checked, so a pulled-out flash drive never leaves a
  half-copied file in place. Flash-drive times (2-second rounding, 1-hour daylight
  saving time shifts on FAT32/exFAT) are allowed for.

Find look-alike copies
----------------------
Pick two folders (A and B). The program compares every photo and document in
folder A against every photo and document in folder B, and shows each pair that
matches, side by side, with file information and a picture or text preview.

  * Photos: pictures that look the same, even if one was resized or re-saved.
  * Documents: Word (.docx), OpenDocument (.odt), RTF, PDF, and plain text files
    that contain the same words. Formatting is ignored.
  * Photos are only compared with photos, and documents only with documents.

Match dropdown: 95%, 90%, 85%, 80%.
  The scan is done once at 80%, and the dropdown then shows or hides pairs
  instantly, so you do not have to rescan to change the setting.
  Every matching pair is listed, so a file in A with two copies in B shows twice.

Move the extra copies: pick ONE rule (keep the newer, older, bigger or smaller
  copy, or the sharper photo / longer document). It applies to every pair on the
  list at once, in both folders. The losing copy of each pair is MOVED - never
  deleted - into a folder named "REMOVED BY DUPLICATE SCAN" inside the folder it
  came from (Folder A or Folder B), keeping its subfolders. A tie (same date,
  same size...) moves nothing. A list of every move is saved in that folder, and
  "Undo the last move" puts the files back.

NOTHING IS EVER DELETED, on either tab. Until you click "Move the extra copies"
or "Copy now", the program only reads your files ("Look first" does tidy away its
own half-finished copies). You can save the look-alike list to a CSV file (it
opens in Excel) with the "Save list to CSV" button.

Windows 11:  double-click this file, or type in Command Prompt:
                 py Cross_Folder_Compare.py
             Self-test (checks the logic on sample files):
                 py Cross_Folder_Compare.py --selftest
The first run installs the free Pillow picture library (needs internet).
Without Pillow, documents still work; photos are skipped.
Optional PDF support:  py -m pip install pypdf
"""

import csv
import errno
import hashlib
import importlib
import importlib.util
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime

# The name people see: the window title and the headings of every box that pops up.
APP_NAME = "Cross Folder Compare - Backup Restore"

# The "Check for updates" button opens this page, which has the newest version of every program.
UPDATES_PAGE = "https://djt1953.github.io/office-tools-and-learning-games/"

try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    from tkinter import font as tkfont
    HAVE_TK = True
except Exception:
    HAVE_TK = False


# ---------------------------------------------------------------------------
# Picture library (Pillow). Only needed for photos.
# ---------------------------------------------------------------------------
def _ensure_pillow():
    if importlib.util.find_spec("PIL") is not None:
        return True
    if getattr(sys, "frozen", False):
        return False    # a built copy (the .exe from Setup) has Pillow inside, and no pip
    print("First-time setup: installing the Pillow picture library (needs internet)...")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "pillow"])
    except Exception as exc:
        print("Could not install Pillow automatically: %s" % exc)
        print("Photo comparison is off until you run:  py -m pip install pillow")
        return False
    importlib.invalidate_caches()
    return importlib.util.find_spec("PIL") is not None


PIL_OK = _ensure_pillow()
ImageTk = None
if PIL_OK:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = None
    _BOX = getattr(Image, "Resampling", Image).BOX
    if HAVE_TK:
        try:
            from PIL import ImageTk  # noqa: F811  (needs tkinter)
        except Exception:
            ImageTk = None
    try:
        import pillow_heif  # optional add-on for iPhone HEIC photos
        pillow_heif.register_heif_opener()
        PHOTO_EXTRA = {".heic", ".heif"}
    except Exception:
        PHOTO_EXTRA = set()
else:
    PHOTO_EXTRA = set()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff", ".webp"} | PHOTO_EXTRA
DOC_EXTS = {".docx", ".odt", ".rtf", ".pdf", ".txt", ".md", ".csv", ".htm", ".html"}
JUNK_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
REMOVED_DIR = "REMOVED BY DUPLICATE SCAN"   # extra copies are moved in here
SET_ASIDE_DIR = "SET ASIDE BY BACKUP COPY"   # "Restore from Backup": replaced and set-aside files go in here
TAKEN_BACK_DIR = "TAKEN BACK BY UNDO"        # inside one run's set-aside folder, when there's no Recycle Bin
SKIP_DIR_NAMES = {"$recycle.bin", "system volume information", REMOVED_DIR.lower(), SET_ASIDE_DIR.lower()}
SAME_TIME_SECONDS = 2.0       # dates this close count as the same (USB drives round to 2 s)
MOVE_LOG_FIELDS = ["status", "original place", "moved to", "kept copy", "rule"]
MOVED, PUT_BACK = "moved", "put back"
CHANGED_BY_HAND = "its line in the list of moved files was changed by hand, so where it goes is not known"
MATCH_CHOICES = ["95%", "90%", "85%", "80%"]
FLOOR = 80.0                  # scan once at this level; the dropdown filters the list
HASH_SIZE = 16
HASH_BITS = HASH_SIZE * HASH_SIZE
BRIGHTNESS_TOLERANCE = 25     # out of 255: stops "same outline, very different brightness"
SHINGLE = 5                   # words per phrase used to compare documents
LOG_NAME = "cross_folder_matches.csv"
PARTIAL_SUFFIX = ".cfc-partial"   # a copy being made; renamed to its real name only when complete
FAT32_LIMIT = 4 * 1024 ** 3 - 1   # the biggest file a FAT32 drive can hold
ONE_HOUR = 3600.0                 # FAT drives keep local time, so daylight saving time shifts them 1 hour
COPY_CHUNK = 1024 * 1024
STATUS_WIDTH = 190                # pixels: wide enough for "Changed, backup newer", the longest status
SHOWN_LINES = 3000               # the "Restore from Backup" list draws at most this many lines


if hasattr(int, "bit_count"):
    def popcount(x):
        return x.bit_count()
else:
    def popcount(x):
        return bin(x).count("1")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass
class Item:
    path: str
    rel: str            # path relative to the folder it was found in
    folder: str         # the folder the user chose (A or B)
    kind: str           # "photo" or "doc"
    size: int
    mtime: float
    ok: bool = False    # True once it was read successfully
    note: str = ""      # why it was skipped, if it was
    width: int = 0
    height: int = 0
    dhash: int = 0
    mean: float = 0.0
    words: int = 0
    shingles: frozenset = frozenset()


def fmt_size(nbytes):
    if nbytes >= 1024 * 1024:
        return "%.1f MB" % (nbytes / (1024 * 1024))
    return "%d KB" % max(1, round(nbytes / 1024))


def fmt_date(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def fmt_when(ts, seconds=False):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M" + (":%S" if seconds else ""))


def detail(item):
    if item.kind == "photo":
        return "%d x %d" % (item.width, item.height) if item.width else "(not read)"
    return "{:,} words".format(item.words) if item.words else "(not read)"


# ---------------------------------------------------------------------------
# Finding files
# ---------------------------------------------------------------------------
def collect(folder, include_sub, kinds):
    """Every photo/document under folder (only the kinds asked for)."""
    out = []
    for cur, dirs, files in os.walk(folder):
        if include_sub:
            dirs[:] = [d for d in dirs
                       if not d.startswith(".") and not d.startswith("@")
                       and d.lower() not in SKIP_DIR_NAMES]
        else:
            dirs[:] = []
        for name in files:
            low = name.lower()
            if low in JUNK_NAMES or low.startswith("._"):
                continue
            ext = os.path.splitext(low)[1]
            if ext in PHOTO_EXTS:
                kind = "photo"
            elif ext in DOC_EXTS:
                kind = "doc"
            else:
                continue
            if kind not in kinds:
                continue
            full = os.path.join(cur, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_size == 0:
                continue
            out.append(Item(full, os.path.relpath(full, folder), folder, kind,
                            st.st_size, st.st_mtime))
    return out


# ---------------------------------------------------------------------------
# Reading photos and documents
# ---------------------------------------------------------------------------
def eight_bit(im):
    """16-bit pictures (high-quality scans) -> 8-bit; as they are, they turn all white.
    Pillow can't scale the Mac byte order (I;16B) directly, so it is made plain first."""
    if im.mode.startswith("I"):
        if im.mode not in ("I", "I;16"):
            im = im.convert("I")
        im = im.point(lambda v: v * (1.0 / 256.0))
    return im


def photo_print(path):
    """(width, height, 256-bit look fingerprint, average brightness)."""
    with Image.open(path) as im:
        width, height = im.size
        im.draft("L", (128, 128))
        im = eight_bit(ImageOps.exif_transpose(im))
        small = im.convert("L").resize((HASH_SIZE + 1, HASH_SIZE), _BOX)
    data = small.tobytes()
    stride = HASH_SIZE + 1
    bits = 0
    for row in range(HASH_SIZE):
        base = row * stride
        for col in range(HASH_SIZE):
            bits = (bits << 1) | (1 if data[base + col] > data[base + col + 1] else 0)
    return width, height, bits, sum(data) / len(data)


class PdfMissing(Exception):
    pass


def _read_text_file(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def extract_text(path):
    """Plain words of a document, with formatting dropped. Raises on failure."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        paras = ["".join(t.text or "" for t in p.iter() if t.tag.endswith("}t"))
                 for p in root.iter() if p.tag.endswith("}p")]
        return "\n".join(paras)
    if ext == ".odt":
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("content.xml"))
        return " ".join(root.itertext())
    if ext == ".rtf":
        text = _read_text_file(path)
        text = re.sub(r"\\'[0-9a-fA-F]{2}", " ", text)
        text = re.sub(r"\\[a-zA-Z]+-?\d* ?", " ", text)
        return re.sub(r"[{}\\]", " ", text)
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise PdfMissing() from None
        return " ".join((page.extract_text() or "") for page in PdfReader(path).pages)
    text = _read_text_file(path)
    if ext in (".htm", ".html"):
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
    return text


def shingle_set(words):
    """Set of SHINGLE-word phrases (as numbers). Short texts count as one phrase."""
    if not words:
        return frozenset()
    if len(words) < SHINGLE:
        return frozenset([zlib.crc32(" ".join(words).encode("utf-8"))])
    return frozenset(zlib.crc32(" ".join(words[i:i + SHINGLE]).encode("utf-8"))
                     for i in range(len(words) - SHINGLE + 1))


def fingerprint(item):
    """Fill in the comparison data for one item. Never raises; sets item.ok."""
    try:
        if item.kind == "photo":
            w, h, bits, mean = photo_print(item.path)
            item.width, item.height, item.dhash, item.mean = w, h, bits, mean
        else:
            words = re.findall(r"\w+", extract_text(item.path).lower())
            item.words = len(words)
            item.shingles = shingle_set(words)
        item.ok = True
    except PdfMissing:
        item.note = "pdf"
    except Exception:
        item.note = "unreadable"


def run_parallel(items, progress, cancel):
    """Fingerprint all items on several threads. Returns False if Stop was pressed."""
    total = len(items)
    if total == 0:
        return True
    workers = min(8, (os.cpu_count() or 2) + 2)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(fingerprint, it) for it in items]
        for n, fut in enumerate(as_completed(futures), 1):
            if cancel.is_set():
                for f in futures:
                    f.cancel()
                return False
            fut.result()
            if n % 20 == 0 or n == total:
                progress("Reading files", n, total)
    return True


# ---------------------------------------------------------------------------
# Matching. Each returns (a_item, b_item, percent, how) for every A/B pair
# whose percent is at least FLOOR.
# ---------------------------------------------------------------------------
def match_photos(A, B, floor):
    """Look-alike pictures. Percent = share of the 256 fingerprint bits that agree."""
    max_dist = int(HASH_BITS * (100.0 - floor) / 100.0 + 1e-9)
    nb = max_dist + 1
    # Pigeonhole trick: two prints within max_dist differing bits must agree
    # exactly on at least one of (max_dist + 1) slices. So only those need checking.
    bounds = [(k * HASH_BITS) // nb for k in range(nb + 1)]
    bands = [(bounds[k], (1 << (bounds[k + 1] - bounds[k])) - 1) for k in range(nb)]
    tables = [defaultdict(list) for _ in range(nb)]
    for j, b in enumerate(B):
        for k, (shift, mask) in enumerate(bands):
            tables[k][(b.dhash >> shift) & mask].append(j)
    out = []
    for a in A:
        cand = set()
        for k, (shift, mask) in enumerate(bands):
            cand.update(tables[k].get((a.dhash >> shift) & mask, ()))
        for j in sorted(cand):
            b = B[j]
            d = popcount(a.dhash ^ b.dhash)
            if d <= max_dist and abs(a.mean - b.mean) <= BRIGHTNESS_TOLERANCE:
                out.append((a, b, 100.0 * (1 - d / HASH_BITS), "Photo"))
    return out


def match_docs(A, B, floor):
    """Documents. Percent = share of word-phrases the two documents have in common."""
    postings = defaultdict(list)
    for j, b in enumerate(B):
        for sh in b.shingles:
            postings[sh].append(j)
    out = []
    for a in A:
        if not a.shingles:
            continue
        shared = defaultdict(int)
        for sh in a.shingles:
            for j in postings.get(sh, ()):
                shared[j] += 1
        na = len(a.shingles)
        for j in sorted(shared):
            inter = shared[j]
            union = na + len(B[j].shingles) - inter
            if inter * 100 >= floor * union:          # exact whole-number test
                out.append((a, B[j], 100.0 * inter / union, "Document"))
    return out


def compare_job(dir_a, dir_b, include_sub, kinds, cancel, out_q):
    """Runs in a background thread. Reports through out_q."""
    def progress(label, done, total):
        out_q.put(("progress", label, done, total))
    try:
        notes = []
        if "photo" in kinds and not PIL_OK:
            kinds = kinds - {"photo"}
            notes.append("photos skipped: Pillow library not installed")
        A = collect(dir_a, include_sub, kinds)
        B = collect(dir_b, include_sub, kinds)
        stats = {"a": len(A), "b": len(B), "bad": 0, "pdf": 0, "notes": notes}
        if not A or not B:
            out_q.put(("done", [], stats))
            return
        if not run_parallel(A + B, progress, cancel):
            out_q.put(("cancelled",))
            return
        for it in A + B:
            if not it.ok:
                stats["bad"] += 1
                if it.note == "pdf":
                    stats["pdf"] += 1
        ok_a = [i for i in A if i.ok]
        ok_b = [i for i in B if i.ok]
        pairs = []
        pa = [i for i in ok_a if i.kind == "photo"]
        pb = [i for i in ok_b if i.kind == "photo"]
        if pa and pb:
            pairs += match_photos(pa, pb, FLOOR)
        da = [i for i in ok_a if i.kind == "doc"]
        db = [i for i in ok_b if i.kind == "doc"]
        if da and db:
            pairs += match_docs(da, db, FLOOR)
        pairs = [p for p in pairs if p[0].path != p[1].path]   # never pair a file with itself
        pairs.sort(key=lambda p: (-p[2], p[0].rel.lower(), p[1].rel.lower()))
        out_q.put(("done", pairs, stats))
    except Exception as exc:
        out_q.put(("error", "%s: %s" % (type(exc).__name__, exc)))


# ---------------------------------------------------------------------------
# Moving the extra copies. One rule decides, for every pair, which copy is
# moved. Files are only ever moved (renamed into REMOVED_DIR), never deleted.
# ---------------------------------------------------------------------------
KEEP_RULES = [   # (key, words in the dropdown, what a tie means)
    ("newer", "the newer copy (move the older)", "same date and time"),
    ("older", "the older copy (move the newer)", "same date and time"),
    ("bigger", "the bigger file (move the smaller)", "same size"),
    ("smaller", "the smaller file (move the bigger)", "same size"),
    ("sharper", "the sharper photo / longer document", "same pixels or words"),
]
RULE_WORDS = {key: words for key, words, _tie in KEEP_RULES}
RULE_TIE = {key: tie for key, _words, tie in KEEP_RULES}


def _quality(item):
    return item.width * item.height if item.kind == "photo" else item.words


def loser(a, b, rule):
    """The copy that `rule` moves out of the pair (a, b), or None for a tie."""
    if rule in ("newer", "older"):
        if abs(a.mtime - b.mtime) <= SAME_TIME_SECONDS:
            return None
        older, newer = (a, b) if a.mtime < b.mtime else (b, a)
        return older if rule == "newer" else newer
    if rule in ("bigger", "smaller"):
        if a.size == b.size:
            return None
        smaller, bigger = (a, b) if a.size < b.size else (b, a)
        return smaller if rule == "bigger" else bigger
    if rule == "sharper":
        qa, qb = _quality(a), _quality(b)
        if qa == qb:
            return None
        return a if qa < qb else b
    raise ValueError("unknown rule: %r" % (rule,))


def verdict(a, b, rule):
    """Words for the "Will move" column."""
    out = loser(a, b, rule)
    if out is None:
        return "Tie - stays"
    return "A file" if out is a else "B file"


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def n_files(n):
    return "1 file" if n == 1 else "{:,} files".format(n)


def plan_moves(pairs, rule):
    """Which files `rule` moves. Returns (moves, ties).

    moves: list of (item_to_move, kept_item), each file at most once, in list order.
    ties:  number of pairs where the rule could not choose, so nothing moved.
    A file that loses in any pair is moved; the copy it lost to is better by
    the rule, so the best copy of every set of matches always stays.
    """
    moves, seen, ties = [], set(), 0
    for a, b, _pct, _how in pairs:
        out = loser(a, b, rule)
        if out is None:
            ties += 1
            continue
        kept = b if out is a else a
        if _key(out.path) not in seen:
            seen.add(_key(out.path))
            moves.append((out, kept))
    return moves, ties


def removed_root(folder):
    return os.path.join(folder, REMOVED_DIR)


def free_name(path):
    """`path`, or "name (2).ext", "name (3).ext"... if that name is taken."""
    if not os.path.lexists(long_path(path)):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(long_path("%s (%d)%s" % (stem, n, ext))):
        n += 1
    return "%s (%d)%s" % (stem, n, ext)


def _move_one(src, dst):
    """Move one file without ever overwriting another. Raises on failure."""
    if os.path.lexists(long_path(dst)):
        raise FileExistsError(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.rename(src, dst)
    except OSError as exc:
        # A different drive (for example a linked folder): copy, then remove the original.
        if getattr(exc, "winerror", None) == 17 or exc.errno == errno.EXDEV:
            shutil.move(src, dst)
        else:
            raise


def write_move_log(path, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=MOVE_LOG_FIELDS)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in MOVE_LOG_FIELDS})


class LogBusy(Exception):
    """A list of moved files is open in another program, usually Excel, so Undo
    couldn't mark what it put back. Nothing has been changed."""


def log_in_use(path):
    """True if the list exists but can't be saved over now. Excel lets other
    programs read a file it has open, but not change it."""
    if os.name != "nt" or not os.path.isfile(path):
        return False
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    # write and delete, as saving the list needs; share with everyone; open the existing file only
    handle = kernel.CreateFileW(path, 0x40000000 | 0x10000, 0x7, None, 3, 0x80, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return True
    kernel.CloseHandle(handle)
    return False


def read_move_log(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if rows and not {"status", "original place", "moved to"} <= set(rows[0]):
        raise ValueError("This is not a list of moved files made by %s." % APP_NAME)
    return rows


def move_extras(moves, rule, when=None):
    """Move each loser into REMOVED_DIR inside its own chosen folder, keeping subfolders.

    Returns (rows, failed, logs): rows = dicts as written to the move lists,
    failed = [(path, reason)], logs = paths of the move lists written (one per
    REMOVED_DIR used).
    """
    when = when or datetime.now()
    rows, failed, by_root = [], [], {}
    for item, kept in moves:
        root = removed_root(item.folder)
        dst = free_name(os.path.join(root, item.rel))
        try:
            _move_one(item.path, dst)
        except Exception as exc:
            failed.append((item.path, _why(exc)))
            continue
        row = {"status": MOVED, "original place": item.path, "moved to": dst,
               "kept copy": kept.path, "rule": "keep " + RULE_WORDS.get(rule, rule)}
        rows.append(row)
        by_root.setdefault(root, []).append(row)
    logs = []
    for root, root_rows in by_root.items():
        log = free_name(os.path.join(root, "moved list %s.csv" % when.strftime("%Y-%m-%d %H-%M-%S")))
        try:
            write_move_log(log, root_rows)
            logs.append(log)
        except Exception as exc:
            failed.append((log, "the list of moves could not be saved: " + _why(exc)))
    return rows, failed, logs


def undo_moves(logs):
    """Put back every file the move lists `logs` say is still moved.

    Never overwrites: a file whose old place is taken again stays where it is.
    Each list is rewritten with "put back" against the files returned.
    Returns (put_back, problems): paths put back, and [(path, reason)].
    """
    busy = [log for log in logs if log_in_use(log)]
    if busy:
        raise LogBusy(busy[0])
    put_back, problems = [], []
    for log in logs:
        rows = read_move_log(log)
        changed = False
        for row in rows:
            if row.get("status") != MOVED:
                continue
            # A row cut short in Excel has None in its missing cells, not ""
            src, dst = row.get("moved to"), row.get("original place")
            if not src or not dst:
                problems.append((dst or src or os.path.basename(log), CHANGED_BY_HAND))
                continue
            if not os.path.lexists(src):
                problems.append((dst, "it is no longer in %s" % os.path.dirname(src)))
                continue
            if os.path.lexists(dst):
                problems.append((dst, "another file with that name is in its old place now"))
                continue
            try:
                _move_one(src, dst)
            except Exception as exc:
                problems.append((dst, _why(exc)))
                continue
            row["status"] = PUT_BACK
            put_back.append(dst)
            changed = True
        if changed:
            write_move_log(log, rows)
            _remove_empty_dirs(os.path.dirname(log))
    return put_back, problems


def _remove_empty_dirs(root):
    """Remove empty subfolders left in REMOVED_DIR (never the folder itself)."""
    for cur, _dirs, _files in os.walk(root, topdown=False):
        if os.path.normcase(cur) != os.path.normcase(root):
            try:
                os.rmdir(cur)       # only succeeds when the folder is empty
            except OSError:
                pass


DRIVE_TROUBLE = {   # Windows error numbers that say something about the drive, not the file
    19: "the drive is write-protected (a flash drive may have a small lock switch)",
    21: "the drive is not ready",
    23: "the drive could not be read (a data error)",
    64: "the network drive stopped answering",
    1117: "the drive reported a read or write error"}


def _why(exc):
    if getattr(exc, "winerror", None) in DRIVE_TROUBLE:
        return DRIVE_TROUBLE[exc.winerror]
    if isinstance(exc, PermissionError):
        return "Windows would not let go of it (is it open in another program?)"
    if isinstance(exc, FileExistsError):
        return "a file with that name is already there"
    if isinstance(exc, FileNotFoundError):
        return "it is not there any more"
    return str(exc) or type(exc).__name__


# ---------------------------------------------------------------------------
# Copying a backup (the "Restore from Backup" tab). Files are paired by name and
# place, never by look. Nothing is deleted: a file that is replaced or taken
# away is set aside in SET_ASIDE_DIR, and Undo puts it back.
#   "from" = the side being copied from, "to" = the side being copied to.
#   from_side is "backup" (Backup -> PC) or "PC" (PC -> Backup).
# ---------------------------------------------------------------------------
MISSING, CHANGED, SAME, ONLY_TO, CANT = "missing", "changed", "same", "only", "cant"
R_KEEP, R_OLDER, R_NEWER = "keep both", "replace older", "replace newer"
A_COPY, A_KEEP, A_REPLACE, A_ASIDE, A_STAY, A_SKIP, A_CANT = (
    "copy", "keep both", "replace", "set aside", "stay", "skip", "cant")
DOING = (A_COPY, A_KEEP, A_REPLACE, A_ASIDE)     # actions that change something
FAT_SYSTEMS = {"FAT", "FAT12", "FAT16", "FAT32", "EXFAT"}
COPY_LOG_FIELDS = ["done", "file", "from", "to", "set aside to", "size", "mtime", "modified", "check"]
DONE_COPIED, DONE_BROUGHT, DONE_REPLACED, DONE_ASIDE = "copied", "brought in", "replaced", "set aside"
DONE_FAILED, DONE_TAKEN, DONE_PUT = "failed", "taken back", "put back"
TO_UNDO = (DONE_COPIED, DONE_BROUGHT, DONE_REPLACED, DONE_ASIDE)


def other_side(side):
    return "PC" if side == "backup" else "backup"


def long_path(path):
    """The \\\\?\\ form of a path on Windows, so names longer than 260 characters work."""
    if os.name != "nt" or not path:
        return path
    if path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def plain_path(path):
    """A path as people see it (without the \\\\?\\ in front)."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _drive_root(path):
    drive = os.path.splitdrive(os.path.abspath(plain_path(path)))[0]
    return drive + "\\" if drive else ""


def _drive_type(path):
    """Windows' drive type: 2 = removable (flash drive), 3 = fixed, 0 = unknown."""
    root = _drive_root(path)
    if os.name != "nt" or not root:
        return 0
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(root)
    except Exception:
        return 0


def drive_info(path):
    """(is it on a flash drive, its file system in capitals such as "NTFS" or "FAT32", or "")."""
    root = _drive_root(path)
    if os.name != "nt" or not root:
        return False, ""
    try:
        import ctypes
        name = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, 64)
        return _drive_type(path) == 2, (name.value.upper() if ok else "")
    except Exception:
        return False, ""


def is_fat(fs):
    return fs in FAT_SYSTEMS


def drive_words(path):
    """ "(flash drive, FAT32)", "(exFAT drive)" or "", shown after a chosen folder."""
    removable, fs = drive_info(path)
    shown = "exFAT" if fs == "EXFAT" else fs
    if removable:
        return "(flash drive, %s)" % shown if shown else "(flash drive)"
    return "(%s drive)" % shown if is_fat(fs) else ""


def removable_drives():
    """Flash drives plugged in now, such as ["E:\\\\"]."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        return []
    roots = ["%s:\\" % chr(65 + i) for i in range(26) if mask & (1 << i)]
    return [r for r in roots if _drive_type(r) == 2 and os.path.isdir(r)]


def folder_clash(a, b):
    """Why folders a and b can't be used together, or "" if they can."""
    ka, kb = (os.path.normcase(os.path.abspath(p)).rstrip("\\/") for p in (a, b))
    if ka == kb:
        return "The backup folder and the PC folder are the same folder. Choose two different folders."
    if (ka + os.sep).startswith(kb + os.sep) or (kb + os.sep).startswith(ka + os.sep):
        return ("One of these folders is inside the other, so the program would copy a folder into "
                "itself. Choose two separate folders.")
    return ""


def same_time(t1, t2, fat):
    """True if two "last changed" times count as the same. FAT32 drives round to 2 seconds,
    and on FAT32/exFAT drives the clocks changing for daylight saving time shows times 1 hour off."""
    d = abs(t1 - t2)
    return d <= SAME_TIME_SECONDS or (fat and abs(d - ONE_HOUR) <= SAME_TIME_SECONDS)


def which_newer(t_from, t_to, fat):
    """ "from", "to", or "" when the times count as the same."""
    if same_time(t_from, t_to, fat):
        return ""
    return "from" if t_from > t_to else "to"


@dataclass
class FileInfo:
    path: str       # as people see it; long_path(path) for file operations
    rel: str        # path inside the chosen folder
    size: int
    mtime: float


def _skip_folder(entry):
    """Links to other folders are not followed, so a folder can't loop into itself."""
    try:
        if entry.is_symlink():
            return True
        if hasattr(entry, "is_junction"):
            return entry.is_junction()
        return bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def scan_tree(root, cancel=None):
    """Every file under root: ({normcase(rel): FileInfo}, {normcase(rel) of folders}, [half-copies]).
    Returns None if cancel was set."""
    files, dirs, partials = {}, set(), []
    base = long_path(root).rstrip("\\/")
    cut = len(base) + 1
    stack = [base + os.sep]
    while stack:
        if cancel is not None and cancel.is_set():
            return None
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                found = list(it)
        except OSError:
            continue        # a folder Windows won't open (no permission): nothing in it can be copied
        for e in found:
            low = e.name.lower()
            rel = e.path[cut:]
            try:
                if e.is_dir(follow_symlinks=False):
                    if low not in SKIP_DIR_NAMES and not _skip_folder(e):
                        dirs.add(os.path.normcase(rel))
                        stack.append(e.path)
                    continue
                if e.is_symlink() or low in JUNK_NAMES or low.startswith("._"):
                    continue
                if low.endswith(PARTIAL_SUFFIX):
                    partials.append(e.path)
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            files[os.path.normcase(rel)] = FileInfo(plain_path(e.path), rel, st.st_size, st.st_mtime)
    return files, dirs, partials


def same_contents(path_a, path_b, cancel=None):
    """True if the two files hold exactly the same bytes. Raises OSError if one can't be read."""
    with open(long_path(path_a), "rb") as fa, open(long_path(path_b), "rb") as fb:
        while True:
            if cancel is not None and cancel.is_set():
                return False
            a, b = fa.read(COPY_CHUNK), fb.read(COPY_CHUNK)
            if a != b:
                return False
            if not a:
                return True


def keep_both_name(rel, mtime, from_side):
    """ "Photos\\Beach.jpg" -> "Photos\\Beach (backup 2026-10-03).jpg": the date is the day the
    copied file was last changed. From the PC it is "(PC copy 2026-11-29)"."""
    stem, ext = os.path.splitext(rel)
    tag = "backup" if from_side == "backup" else "PC copy"
    return "%s (%s %s)%s" % (stem, tag, datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"), ext)


def numbered(rel, n):
    """rel with " (n)" before its extension (n >= 2); rel itself for n = 1."""
    if n < 2:
        return rel
    stem, ext = os.path.splitext(rel)
    return "%s (%d)%s" % (stem, n, ext)


@dataclass
class Entry:
    """One line of the "Restore from Backup" list."""
    rel: str
    key: str
    src: object = None      # FileInfo on the "from" side, or None
    dst: object = None      # FileInfo on the "to" side, or None
    status: str = SAME
    newer: str = ""         # "from", "to" or "" (same time)
    reason: str = ""        # why it can't be copied
    ticked: bool = False
    brought_in: bool = False


@dataclass
class LookResult:
    entries: list
    partials_removed: int
    fat: bool
    to_fs: str
    n_from: int
    n_to: int


def _matches(info, other, fat, deep, cancel=None):
    """Do two FileInfos count as the same file?"""
    if info.size != other.size:
        return False
    if deep:
        return same_contents(info.path, other.path, cancel)
    return same_time(info.mtime, other.mtime, fat)


def _brought_in(src, dst, to_files, from_side, fat, deep):
    """Is the dated keep-both copy of src already next to dst?"""
    base = keep_both_name(dst.rel, src.mtime, from_side)
    n = 1
    while os.path.normcase(numbered(base, n)) in to_files:
        if _matches(src, to_files[os.path.normcase(numbered(base, n))], fat, deep):
            return True
        n += 1
    return False


def look_first(from_root, to_root, from_side, deep=False, cancel=None, progress=None):
    """Compare the two folders by name and place. Copies nothing; only removes the program's
    own half-made copies. Returns a LookResult, or None if cancel was set."""
    cancel = cancel or threading.Event()
    progress = progress or (lambda *_a: None)
    progress("Reading the folders", 0, 0)
    got_from = scan_tree(from_root, cancel)
    got_to = scan_tree(to_root, cancel) if got_from is not None else None
    if got_to is None:
        return None
    src_files, _src_dirs, part_a = got_from
    dst_files, dst_dirs, part_b = got_to
    removed = 0
    for p in part_a + part_b:
        try:
            os.remove(p)
            removed += 1
        except OSError:
            pass
    from_fs, to_fs = drive_info(from_root)[1], drive_info(to_root)[1]
    fat = is_fat(from_fs) or is_fat(to_fs)
    to_words = "the " + other_side(from_side)
    entries = []
    keys = set(src_files) | set(dst_files)
    deep_total = sum(1 for k in keys if k in src_files and k in dst_files
                     and src_files[k].size == dst_files[k].size) if deep else 0
    deep_done = 0
    for key in keys:
        s, d = src_files.get(key), dst_files.get(key)
        e = Entry((s or d).rel, key, s, d)
        if s is None:
            e.status = ONLY_TO
        else:
            parts = key.split(os.sep)
            if d is None and key in dst_dirs:
                e.status, e.reason = CANT, "a folder on %s has this name" % to_words
            elif d is None and any(os.sep.join(parts[:i]) in dst_files for i in range(1, len(parts))):
                e.status, e.reason = CANT, "a file on %s has the name of its folder" % to_words
            elif d is None:
                e.status = MISSING
            else:
                try:
                    if deep and s.size == d.size:
                        deep_done += 1
                        progress("Looking inside files", deep_done, deep_total)
                    if _matches(s, d, fat, deep, cancel):
                        e.status = SAME
                    else:
                        e.status = CHANGED
                        e.newer = which_newer(s.mtime, d.mtime, fat)
                        e.brought_in = _brought_in(s, d, dst_files, from_side, fat, deep)
                except OSError as exc:
                    e.status, e.reason = CANT, "it can't be read: " + _why(exc)
                if cancel.is_set():
                    return None
            if e.status in (MISSING, CHANGED) and to_fs in ("FAT", "FAT16", "FAT32") and s.size > FAT32_LIMIT:
                e.status, e.reason = CANT, "too big for this drive (FAT32 holds up to 4 GB per file)"
        entries.append(e)
    entries.sort(key=lambda x: x.rel.lower())
    return LookResult(entries, removed, fat, to_fs, len(src_files), len(dst_files))


def status_words(e, from_side):
    """The "Status" column."""
    to = other_side(from_side)
    if e.status == MISSING:
        return "Missing on %s" % to
    if e.status == CHANGED:
        return {"from": "Changed, %s newer" % from_side, "to": "Changed, %s newer" % to}.get(
            e.newer, "Changed, same date")
    if e.status == ONLY_TO:
        return "Only on %s" % to
    return "Same" if e.status == SAME else "Can't copy"


def action(e, rule, set_aside_only, from_side):
    """(what happens to this line if it is ticked, in words for the "Will do" column)."""
    to = other_side(from_side)
    if e.status == MISSING:
        return A_COPY, "Copy to the %s" % to
    if e.status == SAME:
        return A_SKIP, "Same, skipped"
    if e.status == CANT:
        return A_CANT, "Can't: " + e.reason
    if e.status == ONLY_TO:
        return (A_ASIDE, "Set aside") if set_aside_only else (A_STAY, "Stays")
    if rule == R_KEEP:
        if e.brought_in:
            return A_STAY, "Already brought in"
        return A_KEEP, "Bring in as " + os.path.basename(keep_both_name(e.dst.rel, e.src.mtime, from_side))
    if not e.newer:
        return A_STAY, "Stays: dated the same; use Keep both"
    wins = "from" if rule == R_OLDER else "to"
    if e.newer == wins:
        return A_REPLACE, "Replace (%s copy set aside)" % to
    return A_STAY, "Stays: the %s copy is %s" % (to, "newer" if rule == R_OLDER else "older")


def work_list(entries, rule, set_aside_only, from_side):
    """[(entry, action)] for every ticked line that changes something, in list order."""
    out = []
    for e in entries:
        if e.ticked:
            code = action(e, rule, set_aside_only, from_side)[0]
            if code in DOING:
                out.append((e, code))
    return out


def room_needed(work):
    """Bytes the new copies take on the "to" drive (setting aside is a move: it takes none)."""
    return sum(e.src.size for e, code in work if code in (A_COPY, A_KEEP, A_REPLACE))


class CopyStopped(Exception):
    """The whole copy stops: why is "drive" (pulled out), "full" or "cancel"."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class Refused(Exception):
    """This one file is not copied, for the reason given; the rest carry on."""


@dataclass
class CopyResult:
    rows: list          # one dict per line written to the copy list
    failed: list        # [(rel, reason)]
    log: object         # path of the copy list, or None if nothing was written
    run_dir: str        # this copy's folder inside SET_ASIDE_DIR
    stopped: str = ""   # "", "drive", "full", "cancel" or "list" (the copy list couldn't be saved)


def _disk_full(exc):
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112)


def _still_there(info):
    """Refused unless the file is just as it was when the folders were looked through."""
    try:
        st = os.stat(long_path(info.path))
    except FileNotFoundError:
        raise Refused("it is not there any more") from None
    if st.st_size != info.size or abs(st.st_mtime - info.mtime) > 0.001:
        raise Refused("it was changed after \"Look first\", so it was left as it is. "
                      "Click \"3. Look first\" again")


def _wait_while_paused(pause, cancel):
    while pause.is_set() and not cancel.wait(0.1):
        pass
    if cancel.is_set():
        raise CopyStopped("cancel")


def _copy_bytes(src, dst, pause, cancel, moved):
    """Copy src to the new file dst (never over an existing one). Returns the SHA-256 of what was read."""
    digest = hashlib.sha256()
    with open(long_path(src), "rb") as fi, open(long_path(dst), "xb") as fo:
        while True:
            _wait_while_paused(pause, cancel)
            buf = fi.read(COPY_CHUNK)
            if not buf:
                break
            fo.write(buf)
            digest.update(buf)
            moved(len(buf))
        fo.flush()
        os.fsync(fo.fileno())
    return digest.digest()


def _file_hash(path, cancel):
    digest = hashlib.sha256()
    with open(long_path(path), "rb") as f:
        while True:
            if cancel.is_set():
                raise CopyStopped("cancel")
            buf = f.read(COPY_CHUNK)
            if not buf:
                return digest.digest()
            digest.update(buf)


def _remove_quietly(path):
    try:
        os.remove(long_path(path))
    except OSError:
        pass


def _copy_marks(src, dst):
    """Give the copy the original's read-only, hidden and system marks."""
    if os.name != "nt":
        return
    attrs = getattr(os.stat(long_path(src)), "st_file_attributes", 0) & (0x1 | 0x2 | 0x4 | 0x20)
    if attrs & 0x7:
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(long_path(dst), attrs)


def _rename_when_free(src, dst):
    """os.rename, trying again for a few seconds if Windows says no: a virus scanner often holds a
    new file for a moment, and the copy would fail for no reason you could fix. Never replaces dst."""
    for pause in (0.2, 0.5, 1.0, 2.0, None):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if pause is None:
                raise
            time.sleep(pause)


def _make_copy(src, target, check, pause, cancel, moved):
    """Copy src next to target under a temporary name, checked if asked. Returns
    (temporary path, words for the "check" column). Tries a second time if the check fails."""
    tmp = target + PARTIAL_SUFFIX
    for _attempt in (1, 2):
        _remove_quietly(tmp)
        try:
            read = _copy_bytes(src.path, tmp, pause, cancel, moved)
            st = os.stat(long_path(src.path))
            os.utime(long_path(tmp), ns=(st.st_atime_ns, st.st_mtime_ns))
            if not check:
                return tmp, "not checked"
            if _file_hash(tmp, cancel) == read:
                return tmp, "matched the original"
        except BaseException:
            _remove_quietly(tmp)
            raise
        _remove_quietly(tmp)
        moved(-src.size)
    raise Refused("the copy didn't match the original, twice, so it was not kept")


def _keep_both_target(e, to_root, from_side, fat):
    """Where the keep-both copy goes, or None if it is already there."""
    base = keep_both_name(e.dst.rel, e.src.mtime, from_side)
    n = 1
    while True:
        target = os.path.join(to_root, numbered(base, n))
        if not os.path.lexists(long_path(target)):
            return target
        try:
            st = os.stat(long_path(target))
            if st.st_size == e.src.size and same_time(st.st_mtime, e.src.mtime, fat):
                return None
        except OSError:
            pass
        n += 1


def _copy_one(e, code, to_root, run_dir, from_side, check, fat, pause, cancel, moved):
    """Do one line of the work. Returns the row for the copy list, or None if nothing was needed."""
    aside = ""
    if code == A_ASIDE:
        _still_there(e.dst)
        aside = free_name(os.path.join(run_dir, e.dst.rel))
        _move_one(long_path(e.dst.path), long_path(aside))
        return {"done": DONE_ASIDE, "file": e.rel, "from": "", "to": e.dst.path, "set aside to": aside,
                "size": e.dst.size, "mtime": repr(e.dst.mtime), "modified": fmt_when(e.dst.mtime, True),
                "check": ""}
    if code == A_COPY:
        target, done = os.path.join(to_root, e.rel), DONE_COPIED
    elif code == A_KEEP:
        target, done = _keep_both_target(e, to_root, from_side, fat), DONE_BROUGHT
        if target is None:
            return None
    else:
        _still_there(e.dst)
        target, done = e.dst.path, DONE_REPLACED
    if code != A_REPLACE and os.path.lexists(long_path(target)):
        raise Refused("a file with that name is there now. Click \"3. Look first\" again")
    os.makedirs(long_path(os.path.dirname(target)), exist_ok=True)
    tmp, checked = _make_copy(e.src, target, check, pause, cancel, moved)
    try:
        if code == A_REPLACE:
            _still_there(e.dst)
            aside = free_name(os.path.join(run_dir, e.dst.rel))
            _move_one(long_path(target), long_path(aside))
        try:
            _rename_when_free(long_path(tmp), long_path(target))      # never replaces an existing file
        except OSError:
            if aside:
                _move_one(long_path(aside), long_path(target))     # put the old copy straight back
            raise
    except BaseException:
        _remove_quietly(tmp)
        raise
    try:
        _copy_marks(e.src.path, target)
    except OSError:
        pass
    st = os.stat(long_path(target))
    return {"done": done, "file": e.rel, "from": e.src.path, "to": target, "set aside to": aside,
            "size": st.st_size, "mtime": repr(st.st_mtime), "modified": fmt_when(st.st_mtime, True),
            "check": checked}


def run_copy(work, from_root, to_root, from_side, check=True, pause=None, cancel=None, progress=None,
             when=None, fat=False):
    """Do the ticked work. Each finished file is written to the copy list at once, so the list
    is right even if the drive is pulled out. Never raises for one file: it is listed in `failed`."""
    pause = pause or threading.Event()
    cancel = cancel or threading.Event()
    progress = progress or (lambda *_a: None)
    stamp = (when or datetime.now()).strftime("%Y-%m-%d %H-%M-%S")
    run_dir = free_name(os.path.join(to_root, SET_ASIDE_DIR, stamp))
    log = os.path.join(run_dir, "copy list %s.csv" % stamp)
    rows, failed, stopped, out = [], [], "", None
    total_bytes, done_bytes = room_needed(work), [0]
    state = {"n": 0, "rel": ""}

    def moved(nbytes):
        done_bytes[0] += nbytes
        progress(state["n"], len(work), done_bytes[0], total_bytes, state["rel"])

    def write(row):
        nonlocal out
        if out is None:
            os.makedirs(long_path(run_dir), exist_ok=True)
            out = open(long_path(log), "w", newline="", encoding="utf-8-sig")
            csv.DictWriter(out, fieldnames=COPY_LOG_FIELDS).writeheader()
        csv.DictWriter(out, fieldnames=COPY_LOG_FIELDS).writerow({k: row.get(k, "") for k in COPY_LOG_FIELDS})
        out.flush()
        os.fsync(out.fileno())

    def gone():
        return not (os.path.isdir(long_path(from_root)) and os.path.isdir(long_path(to_root)))

    try:
        for n, (e, code) in enumerate(work):
            state["n"], state["rel"] = n, e.rel
            progress(n, len(work), done_bytes[0], total_bytes, e.rel)
            try:
                if cancel.is_set():
                    raise CopyStopped("cancel")
                row = _copy_one(e, code, to_root, run_dir, from_side, check, fat, pause, cancel, moved)
            except CopyStopped as stop:
                stopped = stop.why
                break
            except Refused as why:
                row = {"done": DONE_FAILED, "file": e.rel, "check": str(why)}
                failed.append((e.rel, str(why)))
            except OSError as exc:
                if _disk_full(exc):
                    stopped = "full"
                    break
                if gone():
                    stopped = "drive"
                    break
                row = {"done": DONE_FAILED, "file": e.rel, "check": _why(exc)}
                failed.append((e.rel, _why(exc)))
            if row is None:
                continue
            try:
                write(row)
            except OSError as exc:
                # Nothing more is copied without a record of it, so Undo can always take it back.
                stopped = "full" if _disk_full(exc) else "drive" if gone() else "list"
                failed.append((os.path.basename(log), "the copy list could not be saved: " + _why(exc)))
                rows.append(row)
                break
            rows.append(row)
        else:
            progress(len(work), len(work), done_bytes[0], total_bytes, "")
    finally:
        if out is not None:
            try:
                out.close()
            except OSError:
                pass
    return CopyResult(rows, failed, log if out is not None else None, run_dir, stopped)


def write_copy_log(path, rows):
    with open(long_path(path), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COPY_LOG_FIELDS)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in COPY_LOG_FIELDS})


def read_copy_log(path):
    with open(long_path(path), newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if rows and not {"done", "to", "set aside to"} <= set(rows[0]):
        raise ValueError("This is not a list of copied files made by %s." % APP_NAME)
    return rows


def can_recycle(path):
    """The Recycle Bin is used only on a fixed NTFS or ReFS drive. Flash drives have none, and
    on other drives Windows might delete for good instead, so those copies are moved instead."""
    return (os.name == "nt" and len(path) < 255 and _drive_type(path) == 3
            and drive_info(path)[1] in ("NTFS", "REFS"))


def recycle(path):
    """Send one file to the Recycle Bin. True if it went."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]
    # FO_DELETE; FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
    op = SHFILEOPSTRUCTW(None, 3, os.path.abspath(path) + "\0", None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000)
    try:
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    except Exception:
        return False
    return code == 0 and not op.fAnyOperationsAborted and not os.path.lexists(path)


def _same_as_row(path, row):
    """Is the copy just as it was right after it was made?"""
    try:
        st = os.stat(long_path(path))
        return st.st_size == int(row.get("size") or -1) and \
            abs(st.st_mtime - float(row.get("mtime") or 0)) <= SAME_TIME_SECONDS
    except (OSError, ValueError):
        return False


def _take_away(path, run_dir, rel):
    """Take back a copy: to the Recycle Bin where there is one, else into this copy's set-aside folder."""
    if can_recycle(path) and recycle(path):
        return
    _move_one(long_path(path), long_path(free_name(os.path.join(run_dir, TAKEN_BACK_DIR, rel))))


def undo_copy(logs):
    """Take back everything the copy lists `logs` say was done. Never deletes and never overwrites:
    a copy changed since it was made is left, and a file whose place is taken stays set aside.
    Returns (done, problems): paths dealt with, and [(path, reason)]."""
    busy = [log for log in logs if log_in_use(log)]
    if busy:
        raise LogBusy(busy[0])
    done, problems = [], []
    for log in logs:
        rows = read_copy_log(log)
        run_dir = os.path.dirname(log)
        changed = False
        for row in rows:
            what = row.get("done")
            if what not in TO_UNDO:
                continue
            to, aside = row.get("to") or "", row.get("set aside to") or ""
            if not to or (what in (DONE_REPLACED, DONE_ASIDE) and not aside):
                problems.append((to or os.path.basename(log), CHANGED_BY_HAND))
                continue
            if what in (DONE_REPLACED, DONE_ASIDE) and not os.path.lexists(long_path(aside)):
                problems.append((to, "it is no longer in %s" % os.path.dirname(aside)))
                continue
            try:
                if what != DONE_ASIDE and os.path.lexists(long_path(to)):
                    if not _same_as_row(to, row):
                        problems.append((to, "it was changed after the copy, so it was left as it is"))
                        continue
                    _take_away(to, run_dir, os.path.join(os.path.dirname(row.get("file") or ""),
                                                         os.path.basename(to)))
                if what in (DONE_REPLACED, DONE_ASIDE):
                    if os.path.lexists(long_path(to)):
                        problems.append((to, "another file with that name is in its old place now"))
                        continue
                    _move_one(long_path(aside), long_path(to))
            except Exception as exc:
                problems.append((to, _why(exc)))
                continue
            row["done"] = DONE_PUT if what in (DONE_REPLACED, DONE_ASIDE) else DONE_TAKEN
            done.append(to)
            changed = True
        if changed:
            write_copy_log(log, rows)
            _remove_empty_dirs(run_dir)
    return done, problems


# ---------------------------------------------------------------------------
# Previews
# ---------------------------------------------------------------------------
def text_snippet(path, max_words=55):
    try:
        text = extract_text(path)
    except PdfMissing:
        return "(PDF preview needs the free pypdf library)"
    except Exception:
        return "(cannot read this file)"
    shown = "\n".join(ln for ln in text.splitlines() if ln.strip())
    shown = " ".join(shown.split()[:max_words])
    if len(text.split()) > max_words:
        shown += " ..."
    return shown or "(no text found in this file)"


def preview_image(path, maxsize=(380, 200)):
    """The small picture shown for a photo, the right way up."""
    with Image.open(path) as im:
        im.draft("RGB", (maxsize[0] * 2, maxsize[1] * 2))
        im = eight_bit(ImageOps.exif_transpose(im)).convert("RGB")
    im.thumbnail(maxsize)
    return im


def make_thumb(path, maxsize=(380, 200)):
    if ImageTk is None:
        return None
    try:
        return ImageTk.PhotoImage(preview_image(path, maxsize))
    except Exception:
        return None


def work_area(root):
    """(left, top, width, height) of the screen space not covered by the taskbar."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 60


def info_text(item, short=False):
    if short:   # two lines, so a short screen keeps room for the list
        return ("%s\nSize: %s   Modified: %s   %s"
                % (item.rel, fmt_size(item.size), fmt_when(item.mtime, seconds=True), detail(item)))
    return ("%s\nFolder: %s\nSize: %s\nModified: %s\n%s"
            % (item.rel, os.path.dirname(item.path), fmt_size(item.size),
               fmt_when(item.mtime, seconds=True), detail(item)))


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_NAME)
        # Text follows the screen's size setting in Windows (125%, 150%...), but plain pixel numbers do
        # not. So every pixel number in the window goes through px(): at 150% it is 1.5 times as big.
        self.ui = max(1.0, root.winfo_fpixels("1i") / 96.0)
        # A short screen is judged as it would be at 100%: 1920x1080 at 150% is as short as 1280x720.
        self.short = root.winfo_screenheight() / self.ui < 1000
        # On a very short one (1366x768 at 125%, or 1280x720) there is no room for the pictures: the
        # file details are still shown, and the list of files keeps its room.
        self.tiny = root.winfo_screenheight() / self.ui < 740
        # Fit above the taskbar, so the bottom buttons are never hidden on short screens.
        left, top, width, height = work_area(root)
        w = min(self.px(1240), width)
        h = max(self.px(480), min(self.px(880), height - 50))      # 50 = title bar and window edges
        x = left + max(0, (width - w) // 2)
        y = top + max(0, (height - h - 40) // 2)
        root.geometry("%dx%d+%d+%d" % (w, h, x, y))
        root.minsize(min(self.px(1000), w), min(self.px(640), h))
        base = tkfont.nametofont("TkDefaultFont", root=root)
        base.configure(size=11)
        tkfont.nametofont("TkTextFont", root=root).configure(size=11)
        style = ttk.Style(root)
        style.configure("Treeview", rowheight=self.px(26), font=base)
        style.configure("Treeview.Heading", font=(base.actual("family"), 11, "bold"))

        self.dir_a = None
        self.dir_b = None
        self.all_pairs = []     # everything found at the 80% floor
        self.shown = {}         # tree id -> pair currently listed
        self.stats = None
        self.q = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self._imgs = []
        self.last_logs = []         # move lists written by the last move in this window
        self.undo_snapshot = None   # (dir_a, dir_b, pairs, stats) from before that move
        # Smaller previews on short screens, so the buttons and the list still fit.
        self.preview_h = self.px(110 if self.short else 210)

        self.label_a = tk.StringVar(value="(not chosen)")
        self.label_b = tk.StringVar(value="(not chosen)")
        self.sub_var = tk.BooleanVar(value=True)
        self.photo_var = tk.BooleanVar(value=True)
        self.doc_var = tk.BooleanVar(value=True)
        self.pct_var = tk.StringVar(value="95%")
        self.rule_var = tk.StringVar(value=RULE_WORDS["newer"])
        self.status_var = tk.StringVar(value="Step 1: choose Folder A.")
        self.summary_var = tk.StringVar(value="")

        self._build()
        self._refresh()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    def px(self, n):
        """n pixels at 100% screen size, as pixels on this screen."""
        return round(n * self.ui)

    def on_close(self):
        if self.backup.busy == "copy":
            if not self._ask("Close " + APP_NAME,
                             "A copy is still running.\n\nStop it and close? The file being copied now is "
                             "finished or taken away first, so nothing is left half-copied. What's already "
                             "copied stays, and \"5. Undo the last copy\" can take it back later.",
                             "Stop and close", "Keep copying"):
                return
            self.cancel.set()
            self.backup.close_when_done()
            return
        self.cancel.set()
        self.backup.cancel.set()
        self.root.destroy()

    def check_for_updates(self):
        """Opens UPDATES_PAGE in the web browser, or says where to go when that can't be done."""
        try:
            opened = webbrowser.open(UPDATES_PAGE)
        except Exception:
            opened = False
        if not opened:
            messagebox.showinfo(APP_NAME, "The web browser could not be opened. To "
                                f"check for a newer version, go to:\n\n{UPDATES_PAGE}", parent=self.root)

    def _build(self):
        pad = {"padx": 10, "pady": 3}
        family = tkfont.nametofont("TkDefaultFont", root=self.root).actual("family")
        ttk.Style(self.root).configure("TNotebook.Tab", padding=(16, 5), font=(family, 11, "bold"))
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=4, pady=(2, 4))
        self.tab_find = ttk.Frame(self.notebook)
        self.tab_copy = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_find, text="Find look-alike copies")
        self.notebook.add(self.tab_copy, text="Restore from Backup")
        # In the top right corner, over the row of tabs, so it shows on both tabs
        self.btn_updates = ttk.Button(self.root, text="Check for updates", command=self.check_for_updates)
        self.btn_updates.place(relx=1.0, x=-8, y=3, anchor="ne")
        host = self.tab_find
        top = ttk.Frame(host)
        top.pack(side="top", fill="x", **pad)

        r1 = ttk.Frame(top)
        r1.pack(fill="x", pady=2)
        self.btn_a = ttk.Button(r1, text="1. Choose Folder A...", command=lambda: self.choose("A"))
        self.btn_a.pack(side="left")
        ttk.Label(r1, textvariable=self.label_a).pack(side="left", padx=10)

        r2 = ttk.Frame(top)
        r2.pack(fill="x", pady=2)
        self.btn_b = ttk.Button(r2, text="2. Choose Folder B...", command=lambda: self.choose("B"))
        self.btn_b.pack(side="left")
        ttk.Label(r2, textvariable=self.label_b).pack(side="left", padx=10)

        r3 = ttk.Frame(top)
        r3.pack(fill="x", pady=2)
        ttk.Checkbutton(r3, text="Include subfolders", variable=self.sub_var).pack(side="left")
        ttk.Checkbutton(r3, text="Photos", variable=self.photo_var).pack(side="left", padx=12)
        ttk.Checkbutton(r3, text="Documents", variable=self.doc_var).pack(side="left")
        ttk.Label(r3, text="     Show matches at least").pack(side="left")
        self.pct_box = ttk.Combobox(r3, values=MATCH_CHOICES, state="readonly", width=6,
                                    textvariable=self.pct_var)
        self.pct_box.pack(side="left", padx=4)
        self.pct_box.bind("<<ComboboxSelected>>", lambda e: self.on_pct())

        r4 = ttk.Frame(top)
        r4.pack(fill="x", pady=2)
        self.btn_compare = ttk.Button(r4, text="3. Compare the two folders", command=self.start_compare)
        self.btn_compare.pack(side="left")
        self.btn_stop = ttk.Button(r4, text="Stop", command=self.stop_compare)
        self.btn_stop.pack(side="left", padx=6)
        self.progress = ttk.Progressbar(r4, mode="determinate", length=320)
        self.progress.pack(side="left", padx=10)
        self.status_lbl = ttk.Label(top, textvariable=self.status_var, anchor="w", justify="left")
        self.status_lbl.pack(fill="x", pady=(2, 0))
        top.bind("<Configure>", lambda e: self.status_lbl.configure(wraplength=max(300, e.width - 20)))

        # Bottom blocks first, so a short window squeezes the list, not the buttons.
        bot = ttk.Frame(host)
        bot.pack(side="bottom", fill="x", **pad)
        self.btn_save = ttk.Button(bot, text="Save list to CSV...", command=self.save_csv)
        self.btn_save.pack(side="right")
        ttk.Label(bot, textvariable=self.summary_var, anchor="w").pack(side="left", fill="x", expand=True)

        movebox = ttk.LabelFrame(host, text="Move the extra copies (nothing is deleted)")
        movebox.pack(side="bottom", fill="x", **pad)
        mrow = ttk.Frame(movebox)
        mrow.pack(fill="x", padx=6, pady=4)
        ttk.Label(mrow, text="For every pair on the list, keep:").pack(side="left")
        self.rule_box = ttk.Combobox(mrow, values=[w for _k, w, _t in KEEP_RULES], state="readonly",
                                     width=36, textvariable=self.rule_var)
        self.rule_box.pack(side="left", padx=6)
        self.rule_box.bind("<<ComboboxSelected>>", lambda e: self.on_rule())
        self.btn_move = ttk.Button(mrow, text="4. Move the extra copies...", command=self.move_click)
        self.btn_move.pack(side="left", padx=(10, 6))
        self.btn_undo = ttk.Button(mrow, text="5. Undo the last move...", command=self.undo_click)
        self.btn_undo.pack(side="left")

        prev = ttk.Frame(host)
        prev.pack(side="bottom", fill="x", **pad)
        self.box_a = ttk.LabelFrame(prev, text="FOLDER A file (selected row)")
        self.box_b = ttk.LabelFrame(prev, text="FOLDER B file (selected row)")
        self.box_a.pack(side="left", fill="both", expand=True, padx=(0, 6))
        self.box_b.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self.img_a, self.info_a = self._preview_slot(self.box_a)
        self.img_b, self.info_b = self._preview_slot(self.box_b)

        mid = ttk.Frame(host)
        mid.pack(side="top", fill="both", expand=True, **pad)
        cols = ("match", "kind", "a_rel", "a_size", "a_date", "a_detail",
                "b_rel", "b_size", "b_date", "b_detail", "move")
        # These widths add up to less than the window's width, so every column shows in full and the
        # scroll bar has room. The two file-name columns take up whatever space is left over.
        heads = [
            ("match", "Match", 62, "center", False),
            ("kind", "Kind", 86, "w", False),
            ("a_rel", "Folder A file", 130, "w", True),
            ("a_size", "A size", 70, "e", False),
            ("a_date", "A date", 130, "center", False),
            ("a_detail", "A pixels/words", 124, "w", False),
            ("b_rel", "Folder B file", 130, "w", True),
            ("b_size", "B size", 70, "e", False),
            ("b_date", "B date", 130, "center", False),
            ("b_detail", "B pixels/words", 124, "w", False),
            ("move", "Will move", 100, "center", False),
        ]
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="browse", height=6)
        for cid, text, width, anc, stretch in heads:
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=self.px(width), anchor=anc, stretch=stretch)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")     # first, so a wide list can never squeeze it out
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.show_preview)
        self.backup = BackupTab(self.tab_copy, self)

    def _preview_slot(self, parent):
        if self.tiny:
            img = ttk.Label(parent)         # never shown: only the details of the file are
        else:
            frame = ttk.Frame(parent, width=self.px(400), height=self.preview_h)
            frame.pack(padx=6, pady=4)
            frame.pack_propagate(False)
            img = ttk.Label(frame, anchor="center", justify="left")
            img.place(relx=0.5, rely=0.45, anchor="center")
        info = ttk.Label(parent, anchor="w", justify="left", wraplength=self.px(470))
        info.pack(fill="x", padx=6, pady=(0, 4))
        return img, info

    # ----- state -----
    def _refresh(self):
        def st(on):
            return "normal" if on else "disabled"
        idle = not self.busy
        ready = bool(self.dir_a and self.dir_b)
        self.btn_a.configure(state=st(idle))
        self.btn_b.configure(state=st(idle))
        self.btn_compare.configure(state=st(idle and ready))
        self.btn_stop.configure(state=st(self.busy))
        self.btn_save.configure(state=st(idle and bool(self.shown)))
        self.btn_move.configure(state=st(idle and bool(self.shown)))
        self.btn_undo.configure(state=st(idle))   # with no move here, it opens a saved list
        self.pct_box.configure(state="readonly" if idle else "disabled")
        self.rule_box.configure(state="readonly" if idle else "disabled")

    def _clear_results(self):
        self.tree.delete(*self.tree.get_children())
        self.shown = {}
        self.all_pairs = []
        self.stats = None
        self._clear_preview()
        self.summary_var.set("")

    def _clear_preview(self):
        self._imgs = []
        self.img_a.configure(image="", text="")
        self.img_b.configure(image="", text="")
        self.info_a.configure(text="")
        self.info_b.configure(text="")

    # ----- actions -----
    def choose(self, which):
        d = filedialog.askdirectory(title="Choose Folder %s" % which)
        if not d:
            return
        d = os.path.normpath(d)
        other = self.dir_b if which == "A" else self.dir_a
        if other and os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(other)):
            messagebox.showwarning(APP_NAME,
                                   "Folder A and Folder B are the same folder. Choose two different folders.")
            return
        if which == "A":
            self.dir_a = d
            self.label_a.set(d)
        else:
            self.dir_b = d
            self.label_b.set(d)
        self._clear_results()
        self.progress.configure(value=0)
        self.status_var.set("Step 3: click \"Compare the two folders\".")
        self._refresh()

    def start_compare(self):
        if not (self.dir_a and self.dir_b) or self.busy:
            return
        if not (self.photo_var.get() or self.doc_var.get()):
            messagebox.showwarning(APP_NAME, "Tick Photos, Documents, or both.")
            return
        kinds = set()
        if self.photo_var.get():
            kinds.add("photo")
        if self.doc_var.get():
            kinds.add("doc")
        self._clear_results()
        self.cancel.clear()
        self.busy = True
        self.progress.configure(value=0, maximum=100)
        self.status_var.set("Looking through the two folders...")
        self._refresh()
        threading.Thread(target=compare_job, daemon=True, args=(
            self.dir_a, self.dir_b, self.sub_var.get(), kinds, self.cancel, self.q)).start()
        self.root.after(100, self._poll)

    def stop_compare(self):
        self.cancel.set()
        self.status_var.set("Stopping...")

    def _poll(self):
        finished, latest = False, None
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "progress":
                    latest = msg
                elif msg[0] == "done":
                    self._finish(msg[1], msg[2])
                    finished = True
                elif msg[0] == "cancelled":
                    self.status_var.set("Stopped. Nothing was changed.")
                    finished = True
                elif msg[0] == "error":
                    self.status_var.set("Something went wrong.")
                    messagebox.showerror(APP_NAME, msg[1])
                    finished = True
        except queue.Empty:
            pass
        if latest is not None and not finished:
            _, label, done, total = latest
            self.progress.configure(maximum=max(1, total), value=done)
            self.status_var.set("%s... %d of %d" % (label, done, total))
        if finished:
            self.busy = False
            self._refresh()
        else:
            self.root.after(100, self._poll)

    def _finish(self, pairs, stats):
        self.all_pairs = pairs
        self.stats = stats
        self.progress.configure(value=self.progress.cget("maximum"))
        self._redraw()
        notes = list(stats["notes"])
        if stats["bad"]:
            notes.append("%d file(s) could not be read and were skipped" % stats["bad"])
        if stats["pdf"]:
            notes.append("%d PDF(s) skipped - install the free pypdf library" % stats["pdf"])
        tail = ("  (" + "; ".join(notes) + ")") if notes else ""
        if stats["a"] == 0 or stats["b"] == 0:
            self.status_var.set("One of the folders has no photos or documents to compare." + tail)
        else:
            self.status_var.set("Compared %d files in A with %d files in B. Pick a match level above."
                                % (stats["a"], stats["b"]) + tail)

    def on_pct(self):
        if self.all_pairs:
            self._redraw()

    def _threshold(self):
        return float(self.pct_var.get().rstrip("%"))

    def _redraw(self):
        self.tree.delete(*self.tree.get_children())
        self.shown = {}
        self._clear_preview()
        t = self._threshold()
        rows = [p for p in self.all_pairs if p[2] >= t - 1e-9]
        rule = self._rule()
        for a, b, pct, how in rows:
            iid = self.tree.insert("", "end", values=(
                "%.1f%%" % pct, how,
                a.rel, fmt_size(a.size), fmt_when(a.mtime), detail(a),
                b.rel, fmt_size(b.size), fmt_when(b.mtime), detail(b), verdict(a, b, rule)))
            self.shown[iid] = (a, b, pct, how)
        if self.all_pairs:
            self.summary_var.set("Showing %d matching pair(s) at %g%% or higher (%d found at 80%% or higher)."
                                 % (len(rows), t, len(self.all_pairs)))
        else:
            self.summary_var.set("")
        if self.stats is not None and self.stats["a"] and self.stats["b"]:
            if not rows:
                self.status_var.set("No pairs at %g%% or higher. Try a lower match level." % t)
        self._refresh()

    def _show(self, img_label, info_label, item):
        if self.tiny:
            info_label.configure(text=info_text(item, True))
            return
        if item.kind == "photo" and PIL_OK:
            img = make_thumb(item.path, (self.px(380), self.preview_h - 10))
            if img is not None:
                self._imgs.append(img)
                img_label.place_configure(relx=0.5, rely=0.5, anchor="center")
                img_label.configure(image=img, text="")
                info_label.configure(text=info_text(item, self.short))
                return
        img_label.place_configure(relx=0.0, rely=0.0, anchor="nw")
        if item.kind == "doc":
            img_label.configure(image="", text=text_snippet(item.path), wraplength=self.px(385))
        else:
            img_label.configure(image="", text="(picture cannot be shown)")
        info_label.configure(text=info_text(item, self.short))

    def show_preview(self, _event=None):
        sel = self.tree.selection()
        if not sel or sel[0] not in self.shown:
            return
        a, b, _pct, _how = self.shown[sel[0]]
        self._imgs = []
        self._show(self.img_a, self.info_a, a)
        self._show(self.img_b, self.info_b, b)

    # ----- moving the extra copies -----
    def _rule(self):
        words = self.rule_var.get()
        for key, w, _tie in KEEP_RULES:
            if w == words:
                return key
        return "newer"

    def on_rule(self):
        rule = self._rule()
        for iid, (a, b, _pct, _how) in self.shown.items():
            self.tree.set(iid, "move", verdict(a, b, rule))
        if self.shown:
            self.status_var.set("The \"Will move\" column now shows what \"keep %s\" would move."
                                % RULE_WORDS[rule])

    def _ask(self, title, text, yes_text, no_text):
        """A question with worded buttons. True if the first button was clicked."""
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        answer = [False]

        def close(value):
            answer[0] = value
            win.destroy()
        ttk.Label(win, text=text, justify="left", wraplength=self.px(620)).pack(padx=18, pady=(16, 10), anchor="w")
        row = ttk.Frame(win)
        row.pack(pady=(0, 14), padx=18, anchor="e")
        yes = ttk.Button(row, text=yes_text, padding=(12, 4), command=lambda: close(True))
        yes.pack(side="left", padx=6)
        ttk.Button(row, text=no_text, padding=(12, 4), command=lambda: close(False)).pack(side="left")
        win.bind("<Escape>", lambda e: close(False))
        win.protocol("WM_DELETE_WINDOW", lambda: close(False))
        win.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - win.winfo_width()) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - win.winfo_height()) // 3)
        win.geometry("+%d+%d" % (x, y))
        win.grab_set()
        yes.focus_set()
        self.root.wait_window(win)
        return answer[0]

    def _busy_cursor(self, on):
        self.root.configure(cursor="watch" if on else "")
        self.root.update_idletasks()

    def _where_lines(self, from_a, from_b):
        out = []
        for n, label, folder in ((from_a, "Folder A", self.dir_a), (from_b, "Folder B", self.dir_b)):
            if n:
                out += ["%s from %s, into:" % (n_files(n), label), "    " + removed_root(folder)]
        return out

    @staticmethod
    def _list_problems(problems, limit=8):
        lines = ["  %s - %s" % (os.path.basename(p), why) for p, why in problems[:limit]]
        if len(problems) > limit:
            lines.append("  ...and %d more" % (len(problems) - limit))
        return "\n".join(lines)

    def move_click(self):
        if self.busy:
            return
        if not self.shown:
            messagebox.showinfo(APP_NAME,
                                "Compare two folders first (steps 1 to 3). The extra copies are "
                                "picked from the list of matching pairs.")
            return
        rule = self._rule()
        moves, ties = plan_moves(list(self.shown.values()), rule)
        if not moves:
            messagebox.showinfo(APP_NAME,
                                "Every pair on the list is a tie (%s), so nothing would move.\n\n"
                                "Pick a different \"keep\" choice." % RULE_TIE[rule])
            return
        from_a = sum(1 for item, _k in moves if item.folder == self.dir_a)
        from_b = len(moves) - from_a
        lines = ["Move %s into a folder named %s?" % (n_files(len(moves)), REMOVED_DIR), ""]
        lines += self._where_lines(from_a, from_b)
        if ties:
            lines += ["", ("1 pair is a tie (%s) and stays where it is." if ties == 1 else
                           "%d pairs are ties (%s) and stay where they are.") % (
                               (RULE_TIE[rule],) if ties == 1 else (ties, RULE_TIE[rule]))]
        lines += ["", "Rule: keep %s." % RULE_WORDS[rule]]
        if self._threshold() < 90:
            lines += ["", "Careful: the list shows pairs only %g%% alike. Some may be different "
                          "versions of a document, not copies. Check them first, or pick 95%% in "
                          "\"Show matches at least\"." % self._threshold()]
        lines += ["", "Subfolders are kept. Nothing is deleted. A list of every move is saved in "
                      "that folder, and \"5. Undo the last move\" puts the files back."]
        if not self._ask("Move the extra copies", "\n".join(lines), "Move them", "Cancel"):
            self.status_var.set("Nothing was moved.")
            return
        self.status_var.set("Moving %d file(s)..." % len(moves))
        self._busy_cursor(True)
        try:
            rows, failed, logs = move_extras(moves, rule)
        finally:
            self._busy_cursor(False)
        moved = {_key(r["original place"]) for r in rows}
        if rows:
            self.undo_snapshot = (self.dir_a, self.dir_b, list(self.all_pairs), self.stats)
            self.last_logs = logs
            self.all_pairs = [p for p in self.all_pairs
                              if _key(p[0].path) not in moved and _key(p[1].path) not in moved]
            self._redraw()
        done_a = sum(1 for item, _k in moves if item.folder == self.dir_a and _key(item.path) in moved)
        done_b = len(rows) - done_a
        msg = ["Moved %s." % n_files(len(rows)), ""] + self._where_lines(done_a, done_b)
        if logs:
            msg += ["", "A list of the moves is saved there as \"%s\"." % os.path.basename(logs[0]),
                    "To put the files back, click \"5. Undo the last move\"."]
        if failed:
            msg += ["", "%d could not be moved and stayed where they were:" % len(failed),
                    self._list_problems(failed)]
        self.status_var.set("Moved %s into %s.%s" % (
            n_files(len(rows)), REMOVED_DIR, ("  %d could not be moved." % len(failed)) if failed else ""))
        if not rows:
            messagebox.showerror(APP_NAME, "\n".join(msg))
            return
        if self._ask("Move the extra copies", "\n".join(msg), "Show the moved files", "OK"):
            try:
                os.startfile(os.path.dirname(logs[0]) if logs else removed_root(moves[0][0].folder))
            except Exception as exc:
                messagebox.showerror(APP_NAME, "Could not open the folder:\n%s" % exc)

    def undo_click(self):
        if self.busy:
            return
        logs = [log for log in self.last_logs if os.path.exists(log)]
        try:
            if logs:
                waiting = [r for log in logs for r in read_move_log(log) if r.get("status") == MOVED]
                if not waiting:
                    self.last_logs = []
                    messagebox.showinfo(APP_NAME,
                                        "The files from the last move are already back.\n\n"
                                        "To undo an older move, click \"5. Undo the last move\" "
                                        "again and pick its \"moved list\" file.")
                    return
                text = "Put back the %s moved by the last move?" % n_files(len(waiting))
            else:
                start = next((removed_root(d) for d in (self.dir_a, self.dir_b)
                              if d and os.path.isdir(removed_root(d))), self.dir_a or os.path.expanduser("~"))
                path = filedialog.askopenfilename(
                    title="No move was made in this window - pick a \"moved list\" file to put those files back",
                    initialdir=start,
                    filetypes=[("List of moved files", "moved list*.csv"), ("CSV file", "*.csv")])
                if not path:
                    self.status_var.set("Nothing was put back.")
                    return
                logs = [os.path.normpath(path)]
                waiting = [r for r in read_move_log(logs[0]) if r.get("status") == MOVED]
                if not waiting:
                    messagebox.showinfo(APP_NAME,
                                        "Everything in that list is already back in its old place.")
                    return
                text = "Put back the %s in this list?\n\n    %s" % (n_files(len(waiting)), logs[0])
        except Exception as exc:
            messagebox.showerror(APP_NAME, "Could not read the list of moved files:\n%s" % exc)
            return
        text += ("\n\nEach file goes back to the exact place it came from. If another file now has "
                 "its old name there, it is left in %s, so nothing is ever overwritten." % REMOVED_DIR)
        if not self._ask("Undo the move", text, "Put them back", "Cancel"):
            self.status_var.set("Nothing was put back.")
            return
        self._busy_cursor(True)
        try:
            put_back, problems = undo_moves(logs)
        except LogBusy as busy:
            self.status_var.set("Nothing was put back. The list of moved files is open in another program.")
            messagebox.showwarning(
                APP_NAME,
                "Nothing was put back.\n\nThe list of moved files is open in another program, most likely "
                "Excel:\n\n%s\n\nClose it there, then press \"5. Undo the last move...\" again." % busy.args[0])
            return
        except Exception as exc:
            put_back, problems = [], [("", str(exc))]
        finally:
            self._busy_cursor(False)
        was_last = logs == [log for log in self.last_logs if os.path.exists(log)]
        snap = self.undo_snapshot
        if was_last and not problems and snap and snap[0] == self.dir_a and snap[1] == self.dir_b:
            self.all_pairs, self.stats = snap[2], snap[3]
            self.undo_snapshot = None
            self._redraw()
            tail = ""
        else:
            tail = "  Click \"3. Compare the two folders\" to list them again." if put_back else ""
        if was_last and not problems:
            self.last_logs = []
        msg = "Put back %s where %s came from." % (n_files(len(put_back)),
                                                     "it" if len(put_back) == 1 else "they")
        if problems:
            msg += ("\n\n%d could not be put back and stayed in %s:\n%s"
                    % (len(problems), REMOVED_DIR, self._list_problems(problems)))
        self.status_var.set(msg.split("\n")[0] + tail)
        (messagebox.showwarning if problems else messagebox.showinfo)(APP_NAME, msg + (
            "\n\n" + tail.strip() if tail else ""))

    def save_csv(self):
        if not self.shown or not self.dir_b:
            return
        path = filedialog.asksaveasfilename(
            title="Save the list", defaultextension=".csv", initialfile=LOG_NAME,
            filetypes=[("CSV file", "*.csv")])
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                rule = self._rule()
                w.writerow(["match_percent", "kind", "folder_A_file", "A_size_bytes", "A_modified",
                            "A_details", "folder_B_file", "B_size_bytes", "B_modified", "B_details",
                            "will_move (keep %s)" % RULE_WORDS[rule]])
                for a, b, pct, how in self.shown.values():
                    w.writerow(["%.1f" % pct, how, a.path, a.size, fmt_when(a.mtime, True), detail(a),
                                b.path, b.size, fmt_when(b.mtime, True), detail(b), verdict(a, b, rule)])
            messagebox.showinfo(APP_NAME, "Saved:\n%s" % path)
        except Exception as exc:
            messagebox.showerror(APP_NAME, "Could not save the file:\n%s" % exc)


# ---------------------------------------------------------------------------
# The "Restore from Backup" tab
# ---------------------------------------------------------------------------
TICK_ON, TICK_OFF = "☑", "☐"
SHOW_KEYS = ["mc", "m", "c", "o", "all"]       # the "Show" choices, in order
SHOW_WANT = {"mc": (MISSING, CHANGED, CANT), "m": (MISSING,), "c": (CHANGED,), "o": (ONLY_TO,), "all": None}


def fmt_amount(nbytes):
    """Sizes as people read them: 0 KB, 12 KB, 3.4 MB, 2.1 GB."""
    if nbytes >= 1024 ** 3:
        return "{:,.1f} GB".format(nbytes / 1024 ** 3)
    return "0 KB" if nbytes == 0 else fmt_size(nbytes)


def enough_room(need, free):
    return free >= need + max(16 * 1024 * 1024, need // 100)


def _s(n, one, many):
    return one if n == 1 else many


class BackupTab:
    """Copy files between a backup (usually a flash drive) and a PC folder, by name and place,
    without ever losing a file or a version of one."""

    def __init__(self, parent, app):
        self.app, self.root, self.host = app, app.root, parent
        self.dir_backup = self.dir_pc = None
        self.result = None           # LookResult of the last "Look first"
        self.entries = []
        self.rows = {}               # tree id -> Entry
        self.hidden_lines = 0
        self.q = queue.Queue()
        self.cancel = threading.Event()
        self.pause = threading.Event()
        self.busy = None             # None, "look" or "copy"
        self.worker = None
        self.closing = False
        self.stopped = False         # the last copy stopped part way: "4. Copy now" carries on
        self.then_copy = False
        self.resume_keys = None
        self.last_logs = []
        self.last_report = None
        self._imgs = []
        self._find_job = None
        self.px = app.px
        self.preview_h = self.px(92 if app.short else 180)

        self.label_backup = tk.StringVar(value="(not chosen)")
        self.label_pc = tk.StringVar(value="(not chosen)")
        self.dir_var = tk.StringVar(value="to_pc")
        self.rule_var = tk.StringVar(value=R_KEEP)
        self.aside_var = tk.BooleanVar(value=False)
        self.check_var = tk.BooleanVar(value=True)
        self.deep_var = tk.BooleanVar(value=False)
        self.find_var = tk.StringVar()
        self.show_var = tk.StringVar()
        self.keep_words = tk.StringVar()
        self.only_words = tk.StringVar()
        self.status_var = tk.StringVar(value="Step 1: choose the backup folder (usually on the flash drive).")
        self.counts_var = tk.StringVar()
        self.room_var = tk.StringVar()
        self.copy_var = tk.StringVar()
        self._build()
        self._side_words()
        self._refresh()

    # ----- which way -----
    @property
    def from_side(self):
        return "backup" if self.dir_var.get() == "to_pc" else "PC"

    @property
    def from_root(self):
        return self.dir_backup if self.from_side == "backup" else self.dir_pc

    @property
    def to_root(self):
        return self.dir_pc if self.from_side == "backup" else self.dir_backup

    # ----- building the tab -----
    def _build(self):
        pad = {"padx": 10, "pady": 2}
        host = self.host
        top = ttk.Frame(host)
        top.pack(side="top", fill="x", **pad)
        r1 = ttk.Frame(top)
        r1.pack(fill="x", pady=(4, 2))
        self.btn_backup = ttk.Button(r1, text="1. Choose the backup folder...", command=lambda: self.choose("backup"))
        self.btn_backup.pack(side="left")
        ttk.Label(r1, textvariable=self.label_backup).pack(side="left", padx=10)
        r2 = ttk.Frame(top)
        r2.pack(fill="x", pady=2)
        self.btn_pc = ttk.Button(r2, text="2. Choose the PC folder...", command=lambda: self.choose("PC"))
        self.btn_pc.pack(side="left")
        ttk.Label(r2, textvariable=self.label_pc).pack(side="left", padx=10)

        choices = ttk.Frame(top)
        choices.pack(fill="x", pady=(4, 2))
        left = ttk.Frame(choices)
        left.pack(side="left", anchor="n")
        right = ttk.Frame(choices)
        right.pack(side="left", anchor="n", padx=(28, 0))
        way = ttk.Frame(left)
        way.pack(anchor="w")
        ttk.Label(way, text="Copy which way:").pack(side="left", anchor="n")
        ways = ttk.Frame(way)
        ways.pack(side="left", padx=(self.px(8), 0))
        self.choice_widgets = [
            ttk.Radiobutton(ways, text="Backup → PC: bring files back to the PC", value="to_pc",
                            variable=self.dir_var, command=self.on_direction),
            ttk.Radiobutton(ways, text="PC → Backup: make or update the backup", value="to_backup",
                            variable=self.dir_var, command=self.on_direction)]
        for w in self.choice_widgets:
            w.pack(anchor="w")
        only = ttk.Frame(left)
        only.pack(anchor="w", pady=(3, 0))
        ttk.Label(only, textvariable=self.only_words).pack(side="left")
        for text, value in (("Leave them", False), ("Set them aside", True)):
            rb = ttk.Radiobutton(only, text=text, value=value, variable=self.aside_var, command=self.on_choice)
            rb.pack(side="left", padx=(8, 0))
            self.choice_widgets.append(rb)
        for text, var, cmd in (("Check every copy afterward (safer, a bit slower)", self.check_var, None),
                               ("Look inside files that are the same size (slower)", self.deep_var, self.on_deep)):
            cb = ttk.Checkbutton(left, text=text, variable=var, command=cmd)
            cb.pack(anchor="w", pady=(3, 0))
            self.choice_widgets.append(cb)
        ttk.Label(right, text="When a ticked file is on both sides but different:").pack(anchor="w")
        for value, words in ((R_KEEP, None), (R_OLDER, "Replace the older copy (the newer one wins)"),
                             (R_NEWER, "Replace the newer copy (the older one wins)")):
            rb = ttk.Radiobutton(right, value=value, variable=self.rule_var, command=self.on_choice)
            if words:
                rb.configure(text=words)
            else:
                rb.configure(textvariable=self.keep_words)
            rb.pack(anchor="w", padx=(12, 0), pady=(2, 0))
            self.choice_widgets.append(rb)

        r3 = ttk.Frame(top)
        r3.pack(fill="x", pady=(6, 2))
        self.btn_look = ttk.Button(r3, text="3. Look first (copies nothing)", command=self.look_click)
        self.btn_look.pack(side="left")
        self.btn_stop = ttk.Button(r3, text="Stop", command=self.stop_look)
        self.btn_stop.pack(side="left", padx=6)
        self.progress = ttk.Progressbar(r3, mode="determinate", length=200)
        self.progress.pack(side="left", padx=6)
        ttk.Label(r3, textvariable=self.counts_var).pack(side="left", padx=6)
        self.status_lbl = ttk.Label(top, textvariable=self.status_var, anchor="w", justify="left")
        self.status_lbl.pack(fill="x", pady=(1, 0))
        top.bind("<Configure>", lambda e: self.status_lbl.configure(wraplength=max(300, e.width - 20)))
        r4 = ttk.Frame(top)
        r4.pack(fill="x", pady=(3, 0))
        ttk.Label(r4, text="Find:").pack(side="left")
        self.find_entry = ttk.Entry(r4, textvariable=self.find_var, width=22)
        self.find_entry.pack(side="left", padx=(4, 12))
        self.find_var.trace_add("write", lambda *_a: self._find_later())
        ttk.Label(r4, text="Show:").pack(side="left")
        self.show_box = ttk.Combobox(r4, state="readonly", width=21, textvariable=self.show_var)
        self.show_box.pack(side="left", padx=(4, 12))
        self.show_box.bind("<<ComboboxSelected>>", lambda e: self._redraw())
        self.btn_tick_missing = ttk.Button(r4, text="Tick all missing", command=self.tick_missing)
        self.btn_tick_shown = ttk.Button(r4, text="Tick all shown", command=self.tick_shown)
        self.btn_untick = ttk.Button(r4, text="Untick all", command=self.untick_all)
        for b in (self.btn_tick_missing, self.btn_tick_shown, self.btn_untick):
            b.pack(side="left", padx=(0, 6))

        # Bottom blocks first, so a short window squeezes the list, not the buttons.
        bot = ttk.Frame(host)
        bot.pack(side="bottom", fill="x", padx=10, pady=(2, 6))
        self.btn_copy = ttk.Button(bot, text="4. Copy now", command=self.copy_click)
        self.btn_copy.pack(side="left")
        self.btn_pause = ttk.Button(bot, text="Pause", command=self.pause_click)
        self.btn_pause.pack(side="left", padx=(6, 0))
        self.btn_cancel = ttk.Button(bot, text="Cancel", command=self.cancel_click)
        self.btn_cancel.pack(side="left", padx=6)
        self.copy_bar = ttk.Progressbar(bot, mode="determinate", length=180)
        self.copy_bar.pack(side="left", padx=6)
        self.btn_report = ttk.Button(bot, text="Show the report", command=self.report_click)
        self.btn_report.pack(side="right")
        self.btn_undo = ttk.Button(bot, text="5. Undo the last copy...", command=self.undo_click)
        self.btn_undo.pack(side="right", padx=6)
        ttk.Label(bot, textvariable=self.copy_var).pack(side="left", padx=6)

        prev = ttk.Frame(host)
        prev.pack(side="bottom", fill="x", padx=10, pady=2)
        box_b = ttk.LabelFrame(prev, text="Backup copy (clicked line)")
        box_p = ttk.LabelFrame(prev, text="PC copy (clicked line)")
        box_b.pack(side="left", fill="both", expand=True, padx=(0, 6))
        box_p.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self.img_backup, self.info_backup = self._slot(box_b)
        self.img_pc, self.info_pc = self._slot(box_p)
        ttk.Label(host, textvariable=self.room_var, anchor="w").pack(side="bottom", fill="x", padx=12)

        mid = ttk.Frame(host)
        mid.pack(side="top", fill="both", expand=True, padx=10, pady=2)
        heads = [("tick", "Copy", 48, "center", False), ("status", "Status", STATUS_WIDTH, "w", False),
                 ("file", "File", 210, "w", True), ("b_size", "Backup size", 88, "e", False),
                 ("b_date", "Backup changed", 136, "center", False), ("p_size", "PC size", 70, "e", False),
                 ("p_date", "PC changed", 136, "center", False), ("will", "Will do", 290, "w", True)]
        self.tree = ttk.Treeview(mid, columns=[h[0] for h in heads], show="headings", selectmode="browse",
                                 height=4)
        for cid, text, width, anc, stretch in heads:
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=self.px(width), anchor=anc, stretch=stretch)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")     # first, so a wide list can never squeeze it out
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show_preview())
        self.tree.bind("<Button-1>", self.list_clicked)
        self.tree.bind("<space>", lambda e: self.toggle(self.tree.focus()))

    def _slot(self, parent):
        if self.app.tiny:
            img = ttk.Label(parent)         # never shown: only the details of the file are
        else:
            frame = ttk.Frame(parent, width=self.px(400), height=self.preview_h)
            frame.pack(padx=6, pady=(2, 0))
            frame.pack_propagate(False)
            img = ttk.Label(frame, anchor="center", justify="left")
            img.place(relx=0.5, rely=0.5, anchor="center")
        info = ttk.Label(parent, anchor="w", justify="left", wraplength=self.px(560))
        info.pack(fill="x", padx=6, pady=(0, 3))
        return img, info

    def _side_words(self):
        f = self.from_side
        to = other_side(f)
        self.only_words.set("Files only on the %s:" % to)
        self.keep_words.set("Keep both: the %s copy comes in beside it, dated: \"Beach (%s 2026-10-03).jpg\""
                            % (f, "backup" if f == "backup" else "PC copy"))
        index = max(0, self.show_box.current())
        self.show_box.configure(values=["Missing and changed", "Missing", "Changed", "Only on the %s" % to,
                                        "Everything"])
        self.show_box.current(index)

    def _refresh(self):
        def st(on):
            return "normal" if on else "disabled"
        idle = self.busy is None
        ready = bool(self.dir_backup and self.dir_pc)
        listed = idle and self.result is not None
        for b in (self.btn_backup, self.btn_pc):
            b.configure(state=st(idle))
        self.btn_look.configure(state=st(idle and ready))
        self.btn_stop.configure(state=st(self.busy == "look"))
        self.btn_copy.configure(state=st(listed))
        self.btn_pause.configure(state=st(self.busy == "copy"))
        self.btn_cancel.configure(state=st(self.busy == "copy"))
        self.btn_undo.configure(state=st(idle))   # with no copy here, it opens a saved copy list
        self.btn_report.configure(state=st(idle and bool(self.last_report)
                                          and os.path.exists(long_path(self.last_report))))
        for b in (self.btn_tick_missing, self.btn_tick_shown, self.btn_untick):
            b.configure(state=st(listed))
        for w in self.choice_widgets:
            w.state(["!disabled"] if idle else ["disabled"])
        self.show_box.configure(state="readonly" if idle else "disabled")
        self.find_entry.configure(state=st(idle))

    def _clear(self):
        self.result, self.entries, self.rows, self.hidden_lines = None, [], {}, 0
        self.tree.delete(*self.tree.get_children())
        self.counts_var.set("")
        self.room_var.set("")
        self._clear_preview()

    def _clear_preview(self):
        self._imgs = []
        for img, info in ((self.img_backup, self.info_backup), (self.img_pc, self.info_pc)):
            img.configure(image="", text="")
            info.configure(text="")

    def _direction_words(self):
        return "Copies from the %s (%s) to the %s (%s)." % (self.from_side, self.from_root,
                                                            other_side(self.from_side), self.to_root)

    # ----- steps 1 and 2 -----
    def choose(self, which):
        if self.busy:
            return
        start = None
        if which == "backup":
            drives = removable_drives()
            start = drives[0] if drives else None
        d = filedialog.askdirectory(parent=self.root, initialdir=start,
                                    title="Choose the backup folder" if which == "backup" else "Choose the PC folder")
        if not d:
            self.status_var.set("No folder was chosen.")
            return
        d = os.path.normpath(d)
        other = self.dir_pc if which == "backup" else self.dir_backup
        clash = folder_clash(d, other) if other else ""
        if clash:
            messagebox.showwarning(APP_NAME, clash, parent=self.root)
            self.status_var.set(clash)
            return
        words = drive_words(d)
        shown = d + ("    " + words if words else "")
        if which == "backup":
            self.dir_backup = d
            self.label_backup.set(shown)
        else:
            self.dir_pc = d
            self.label_pc.set(shown)
        self._clear()
        self.stopped = False
        if not self.dir_pc:
            self.status_var.set("Step 2: choose the PC folder.")
        elif not self.dir_backup:
            self.status_var.set("Step 1: choose the backup folder (usually on the flash drive).")
        else:
            self.status_var.set(self._direction_words() + "  Step 3: click \"3. Look first\". It copies nothing.")
        self._refresh()

    # ----- choices -----
    def on_direction(self):
        rule = R_KEEP if self.from_side == "backup" else R_OLDER
        self.rule_var.set(rule)
        self._side_words()
        had = self.result is not None
        self._clear()
        self.stopped = False
        words = []
        if self.dir_backup and self.dir_pc:
            words.append(self._direction_words())
        if self.from_side == "PC":
            words.append("The choice for changed files is now \"Replace the older copy\", the usual one "
                         "for making a backup.")
        else:
            words.append("The choice for changed files is now \"Keep both\", so nothing on the PC is replaced.")
        if self.dir_backup and self.dir_pc:
            words.append("Click \"3. Look first\"%s." % (" again" if had else ""))
        self.status_var.set("  ".join(words))
        self._refresh()

    def on_choice(self):
        if not self.aside_var.get():
            for e in self.entries:
                if e.status == ONLY_TO:
                    e.ticked = False
        if self.result is not None:
            self._redraw()

    def on_deep(self):
        if self.result is not None:
            self.status_var.set("Click \"3. Look first\" again to use this.")

    # ----- step 3: look first -----
    def look_click(self):
        if self.busy:
            return
        if not (self.dir_backup and self.dir_pc):
            messagebox.showinfo(APP_NAME, "Choose both folders first (steps 1 and 2).",
                                parent=self.root)
            return
        for side, path, again in (
                ("backup", self.dir_backup, ("Is the flash drive plugged in? Its drive letter may have changed. "
                                             "Click \"1. Choose the backup folder...\" to choose it again.")),
                ("PC", self.dir_pc, "Click \"2. Choose the PC folder...\" to choose it again.")):
            if not os.path.isdir(long_path(path)):
                msg = "The %s folder can't be found:\n\n    %s\n\n%s" % (side, path, again)
                self.status_var.set("The %s folder can't be found. %s" % (side, again))
                messagebox.showwarning(APP_NAME, msg, parent=self.root)
                return
        self.stopped = False
        self._start_look()

    def _start_look(self, resume_keys=None, then_copy=False):
        self.cancel.clear()
        self.busy, self.then_copy, self.resume_keys = "look", then_copy, resume_keys
        self._clear()
        self.progress.configure(mode="indeterminate")
        self.progress.start(15)
        if not then_copy:
            self.status_var.set("Looking through the two folders...")
        self._refresh()
        self.worker = threading.Thread(target=self._look_job, daemon=True, args=(
            self.from_root, self.to_root, self.from_side, self.deep_var.get()))
        self.worker.start()
        self.root.after(100, self._poll)

    def _look_job(self, from_root, to_root, from_side, deep):
        try:
            res = look_first(from_root, to_root, from_side, deep, self.cancel,
                             lambda label, done, total: self.q.put(("progress", label, done, total)))
            self.q.put(("looked", res))
        except Exception as exc:
            self.q.put(("error", "%s: %s" % (type(exc).__name__, exc)))

    def stop_look(self):
        self.cancel.set()
        self.status_var.set("Stopping...")

    def _poll(self):
        if self.closing:
            return
        finished, latest = None, None
        try:
            while finished is None:
                msg = self.q.get_nowait()
                if msg[0] in ("progress", "copying"):
                    latest = msg
                else:
                    finished = msg
        except queue.Empty:
            pass
        if latest is not None and latest[0] == "progress" and latest[3]:
            _, label, done, total = latest
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=max(1, total), value=done)
            self.status_var.set("%s... %s of %s" % (label, "{:,}".format(done), "{:,}".format(total)))
        elif latest is not None and latest[0] == "copying":
            _, n, total, bdone, btotal, rel = latest
            self.copy_bar.configure(maximum=max(1, btotal), value=min(bdone, btotal))
            self.copy_var.set("%s of %s, %s of %s" % ("{:,}".format(n), n_files(total), fmt_amount(bdone),
                                                    fmt_amount(btotal)))
            if not self.pause.is_set() and not self.cancel.is_set():
                self.status_var.set("Copying: %s" % rel if rel else "Finishing...")
        if finished is None:
            self.root.after(100, self._poll)
            return
        self.busy = None
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        if finished[0] == "looked":
            self._finish_look(finished[1])
        elif finished[0] == "copied":
            self._finish_copy(finished[1])
        else:
            self.status_var.set("Something went wrong. Nothing more was done.")
            self._refresh()
            messagebox.showerror(APP_NAME, finished[1], parent=self.root)

    def _finish_look(self, res):
        if res is None:
            self.status_var.set("Stopped. Nothing was copied.")
            self._refresh()
            return
        self.result, self.entries = res, res.entries
        if self.resume_keys:
            for e in self.entries:
                e.ticked = e.key in self.resume_keys and self._tickable(e)
        self.resume_keys = None
        self._show_counts()
        self._redraw()
        self._refresh()
        if self.then_copy:
            self.then_copy = False
            self.copy_click()
            return
        to = other_side(self.from_side)
        words = ["Looked through %s on the %s and %s on the %s." % (
            n_files(res.n_from), self.from_side, n_files(res.n_to), to)]
        if res.partials_removed:
            words.append("Removed %s left half-copied by an earlier copy." % n_files(res.partials_removed))
        if not res.n_from:
            words.append("The %s folder has no files in it, so there is nothing to copy." % self.from_side)
        elif not any(e.status in (MISSING, CHANGED) for e in self.entries):
            words.append("Nothing is missing or changed: the %s already has everything the %s has."
                         % (to, self.from_side))
        else:
            words.append("Nothing is ticked yet. Tick the files you want, or click \"Tick all missing\".")
            if res.n_to and not any(e.status in (SAME, CHANGED) for e in self.entries):
                words.append("No file has the same name and place on both sides. Check that you chose "
                             "matching folders, for example the same \"Photos\" folder on each side.")
        self.status_var.set("  ".join(words))

    def _show_counts(self):
        count = defaultdict(int)
        missing_bytes = 0
        for e in self.entries:
            count[e.status] += 1
            if e.status == MISSING:
                missing_bytes += e.src.size
        to = other_side(self.from_side)
        parts = ["Missing on %s: %s (%s)" % (to, "{:,}".format(count[MISSING]), fmt_amount(missing_bytes)),
                 "Changed: {:,}".format(count[CHANGED]), "Same: {:,}".format(count[SAME]),
                 "Only on %s: %s" % (to, "{:,}".format(count[ONLY_TO]))]
        if count[CANT]:
            parts.append("Can't copy: {:,}".format(count[CANT]))
        self.counts_var.set("    ".join(parts))

    # ----- the list -----
    def _tickable(self, e):
        return e.status in (MISSING, CHANGED) or (e.status == ONLY_TO and self.aside_var.get())

    def _filtered(self):
        want = SHOW_WANT[SHOW_KEYS[max(0, self.show_box.current())]]
        find = self.find_var.get().strip().lower()
        return [e for e in self.entries
                if (want is None or e.status in want) and (not find or find in e.rel.lower())]

    def _will_do(self, e):
        code, words = action(e, self.rule_var.get(), self.aside_var.get(), self.from_side)
        return "Not ticked" if code in DOING and not e.ticked else words

    def _values(self, e):
        b, p = (e.src, e.dst) if self.from_side == "backup" else (e.dst, e.src)
        tick = TICK_ON if e.ticked else (TICK_OFF if self._tickable(e) else "")
        return (tick, status_words(e, self.from_side), e.rel,
                fmt_amount(b.size) if b else "-", fmt_when(b.mtime) if b else "-",
                fmt_amount(p.size) if p else "-", fmt_when(p.mtime) if p else "-", self._will_do(e))

    def _redraw(self):
        sel = self.tree.selection()
        keep = self.rows[sel[0]].key if sel and sel[0] in self.rows else None
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        shown = self._filtered()
        for e in shown[:SHOWN_LINES]:
            iid = self.tree.insert("", "end", values=self._values(e))
            self.rows[iid] = e
            if e.key == keep:
                self.tree.selection_set(iid)
                self.tree.see(iid)
        self.hidden_lines = max(0, len(shown) - SHOWN_LINES)
        if keep is None or not self.tree.selection():
            self._clear_preview()
        self._update_room()

    def _drive_name(self):
        """ "the C: drive", for the drive being copied to."""
        return "the %s drive" % (os.path.splitdrive(self.to_root)[0] or self.to_root)

    def _free_space(self):
        try:
            return shutil.disk_usage(long_path(self.to_root)).free
        except (OSError, TypeError, ValueError):
            return None

    def _update_room(self):
        parts = []
        if self.hidden_lines:
            parts.append("Showing the first {:,} of {:,} lines; use Find or Show to see fewer.".format(
                SHOWN_LINES, SHOWN_LINES + self.hidden_lines))
        if self.result is not None:
            work = work_list(self.entries, self.rule_var.get(), self.aside_var.get(), self.from_side)
            if not work:
                parts.append("The ticked lines all stay as they are (see \"Will do\")."
                             if any(e.ticked for e in self.entries) else
                             "Nothing ticked yet: click \"Tick all missing\", or tick the files you want.")
            else:
                need, free = room_needed(work), self._free_space()
                parts.append("Ticked: %s, %s." % (n_files(len(work)), fmt_amount(need)))
                if free is not None:
                    parts.append(("Room on %s: %s, enough." if enough_room(need, free) else
                                  "Not enough room on %s: it has %s. Untick some files or make room.")
                                 % (self._drive_name(), fmt_amount(free)))
        self.room_var.set("  ".join(parts))

    def _find_later(self):
        if self._find_job is not None:
            self.root.after_cancel(self._find_job)
        self._find_job = self.root.after(250, self._find_now)

    def _find_now(self):
        if self._find_job is not None:
            self.root.after_cancel(self._find_job)
        self._find_job = None
        if self.result is not None:
            self._redraw()

    def list_clicked(self, event):
        if self.tree.identify_region(event.x, event.y) == "cell" and self.tree.identify_column(event.x) == "#1":
            iid = self.tree.identify_row(event.y)
            if iid:
                self.toggle(iid)

    def toggle(self, iid):
        e = self.rows.get(iid)
        if e is None or self.busy:
            return
        if not self._tickable(e):
            if e.status == SAME:
                why = "That file is the same in both places, so there is nothing to copy."
            elif e.status == CANT:
                why = "That file can't be copied: %s." % e.reason
            else:
                why = "To set that file aside, choose \"Set them aside\" above first."
            self.status_var.set(why)
            return
        e.ticked = not e.ticked
        self.tree.item(iid, values=self._values(e))
        self.status_var.set(("Ticked: %s" if e.ticked else "Unticked: %s") % e.rel)
        self._update_room()

    def tick_missing(self):
        missing = [e for e in self.entries if e.status == MISSING]
        for e in missing:
            e.ticked = True
        to = other_side(self.from_side)
        self.status_var.set("Ticked all {:,} files missing on the {}.".format(len(missing), to) if missing else
                            "Nothing is missing on the %s, so there is nothing to tick." % to)
        self._redraw()

    def tick_shown(self):
        can = [e for e in self._filtered() if self._tickable(e)]
        for e in can:
            e.ticked = True
        self.status_var.set("Ticked {:,} lines.".format(len(can)) if can else
                            "None of the lines shown can be ticked (they are the same, or can't be copied).")
        self._redraw()

    def untick_all(self):
        for e in self.entries:
            e.ticked = False
        self.status_var.set("Nothing is ticked now.")
        self._redraw()

    def show_preview(self):
        sel = self.tree.selection()
        e = self.rows.get(sel[0]) if sel else None
        if e is None:
            return
        b, p = (e.src, e.dst) if self.from_side == "backup" else (e.dst, e.src)
        self._imgs = []
        self._show_side(self.img_backup, self.info_backup, b, "backup")
        self._show_side(self.img_pc, self.info_pc, p, "PC")

    def _show_side(self, img, info, fi, side):
        if self.app.tiny:
            info.configure(text=("(not on the %s)" % side) if fi is None else
                           "Size: %s     Changed: %s" % (fmt_amount(fi.size), fmt_when(fi.mtime, seconds=True)))
            return
        if fi is None:
            img.place_configure(relx=0.5, rely=0.5, anchor="center")
            img.configure(image="", text="(not on the %s)" % side)
            info.configure(text="")
            return
        info.configure(text="Size: %s     Changed: %s" % (fmt_amount(fi.size), fmt_when(fi.mtime, seconds=True)))
        ext = os.path.splitext(fi.path)[1].lower()
        if ext in PHOTO_EXTS and PIL_OK:
            thumb = make_thumb(long_path(fi.path), (self.px(380), self.preview_h - 8))
            if thumb is not None:
                self._imgs.append(thumb)
                img.place_configure(relx=0.5, rely=0.5, anchor="center")
                img.configure(image=thumb, text="")
                return
        img.place_configure(relx=0.0, rely=0.0, anchor="nw")
        if ext in DOC_EXTS:
            img.configure(image="", text=text_snippet(long_path(fi.path), 35), wraplength=self.px(385))
        elif ext in PHOTO_EXTS:
            img.configure(image="", text="(picture cannot be shown)")
        else:
            img.configure(image="", text="(no preview for this kind of file)")

    # ----- step 4: copy now -----
    def copy_click(self):
        if self.busy:
            return
        if self.result is None:
            messagebox.showinfo(APP_NAME, "Click \"3. Look first\" first. It shows what would be "
                                "copied, and copies nothing.", parent=self.root)
            return
        if self.stopped:      # carry on where the last copy stopped: look again, keeping the ticks
            keys = {e.key for e in self.entries if e.ticked}
            self.stopped = False
            self.status_var.set("Looking again, to carry on where the copy stopped...")
            self._start_look(resume_keys=keys, then_copy=True)
            return
        work = work_list(self.entries, self.rule_var.get(), self.aside_var.get(), self.from_side)
        if not work:
            msg = ("The ticked lines all stay as they are (see the \"Will do\" column), so there is nothing "
                   "to copy." if any(e.ticked for e in self.entries) else
                   "Nothing is ticked yet. Tick the files you want (click the box at the left of a line), "
                   "or click \"Tick all missing\".")
            self.status_var.set(msg)
            messagebox.showinfo(APP_NAME, msg, parent=self.root)
            return
        need, free = room_needed(work), self._free_space()
        if free is not None and not enough_room(need, free):
            msg = ("Not enough room on %s. The ticked files need %s, and it has %s.\n\nUntick some files, "
                   "or make room on the drive, then click \"4. Copy now\" again." % (
                       self._drive_name(), fmt_amount(need), fmt_amount(free)))
            self.status_var.set(msg.split("\n")[0])
            messagebox.showwarning(APP_NAME, msg, parent=self.root)
            return
        if not self.app._ask("Restore from Backup", self._confirm_text(work), "Copy them", "Cancel"):
            self.status_var.set("Nothing was copied.")
            return
        self._start_copy(work)

    def _confirm_text(self, work):
        f = self.from_side
        to = other_side(f)
        n = defaultdict(int)
        for _e, code in work:
            n[code] += 1
        lines = ["Copy from the %s to the %s?" % (f, to), "",
                 "    From:  %s" % self.from_root, "    To:      %s" % self.to_root, ""]
        if n[A_COPY]:
            lines.append("%s %s missing on the %s and %s back to where %s." % (
                n_files(n[A_COPY]), _s(n[A_COPY], "is", "are"), to, _s(n[A_COPY], "comes", "come"),
                _s(n[A_COPY], "it was", "they were")))
        if n[A_KEEP]:
            lines.append("%s %s in next to the %s copy, with a dated name. Nothing on the %s is replaced." % (
                n_files(n[A_KEEP]), _s(n[A_KEEP], "comes", "come"), to, to))
        if n[A_REPLACE]:
            lines.append("%s %s the %s copy. Each %s copy is set aside first, in:" % (
                n_files(n[A_REPLACE]), _s(n[A_REPLACE], "replaces", "replace"), to, to))
            lines.append("    " + os.path.join(self.to_root, SET_ASIDE_DIR))
        if n[A_ASIDE]:
            lines.append("%s only on the %s %s set aside: moved, not deleted, %s.%s" % (
                n_files(n[A_ASIDE]), to, _s(n[A_ASIDE], "is", "are"),
                "into that folder too" if n[A_REPLACE] else "into the folder below",
                (" %s may be newer work on the PC." % _s(n[A_ASIDE], "It", "They")) if to == "PC" else ""))
            if not n[A_REPLACE]:
                lines.append("    " + os.path.join(self.to_root, SET_ASIDE_DIR))
        lines += ["", "In all: %s, %s of new copies." % (n_files(len(work)), fmt_amount(room_needed(work)))]
        lines.append("Every copy is checked against the original afterward." if self.check_var.get() else
                     "Copies are not checked afterward (that box is not ticked).")
        if to == "backup" and (n[A_REPLACE] or n[A_ASIDE]):
            lines.append("Old copies kept on the backup take up room there. Delete the %s folder when you "
                         "no longer need them." % SET_ASIDE_DIR)
        lines.append("Nothing is deleted. \"5. Undo the last copy\" takes it all back.")
        return "\n".join(lines)

    def _start_copy(self, work):
        self.cancel.clear()
        self.pause.clear()
        self.busy = "copy"
        self.btn_pause.configure(text="Pause")
        self.copy_bar.configure(value=0, maximum=max(1, room_needed(work)))
        self.copy_var.set("")
        self.status_var.set("Copying...")
        self._refresh()
        self.worker = threading.Thread(target=self._copy_job, daemon=True, args=(
            work, self.from_root, self.to_root, self.from_side, self.check_var.get(), self.result.fat))
        self.worker.start()
        self.root.after(100, self._poll)

    def _copy_job(self, work, from_root, to_root, from_side, check, fat):
        try:
            res = run_copy(work, from_root, to_root, from_side, check, self.pause, self.cancel,
                           lambda *a: self.q.put(("copying",) + a), fat=fat)
            self.q.put(("copied", res))
        except Exception as exc:
            self.q.put(("error", "%s: %s" % (type(exc).__name__, exc)))

    def pause_click(self):
        if self.busy != "copy":
            return
        if self.pause.is_set():
            self.pause.clear()
            self.btn_pause.configure(text="Pause")
            self.status_var.set("Copying...")
        else:
            self.pause.set()
            self.btn_pause.configure(text="Keep going")
            self.status_var.set("Paused. Click \"Keep going\" to carry on.")

    def cancel_click(self):
        if self.busy != "copy":
            return
        if self.app._ask("Stop copying", "Stop copying?\n\nWhat's already copied stays, and \"5. Undo the last "
                         "copy\" can take it back. The file being copied now is not left half done.",
                         "Stop", "Keep copying"):
            self.cancel.set()
            self.pause.clear()
            self.status_var.set("Stopping...")

    def _finish_copy(self, res):
        if res.log:
            self.last_logs, self.last_report = [res.log], res.log
        kinds = defaultdict(int)
        for row in res.rows:
            kinds[row.get("done")] += 1
        copied = kinds[DONE_COPIED] + kinds[DONE_BROUGHT] + kinds[DONE_REPLACED]
        to = other_side(self.from_side)
        msg = ["Copied %s to the %s." % (n_files(copied), to)]
        if kinds[DONE_BROUGHT]:
            msg.append("%s came in next to the %s copy, with a dated name." % (n_files(kinds[DONE_BROUGHT]), to))
        if kinds[DONE_REPLACED] or kinds[DONE_ASIDE]:
            msg.append("%s set aside in %s." % (n_files(kinds[DONE_REPLACED] + kinds[DONE_ASIDE]), res.run_dir))
        if res.failed:
            msg += ["", "%d could not be copied and were left as they are:" % len(res.failed),
                    self.app._list_problems(res.failed)]
        stop_words = {
            "drive": "The copy stopped: a drive was unplugged or stopped answering. Nothing was left half-copied. "
                     "Plug it back in, then click \"4. Copy now\" again: it carries on where it stopped.",
            "full": "The copy stopped: %s is full. Nothing was left half-copied. Make room, then click "
                    "\"4. Copy now\" again: it carries on where it stopped." % self._drive_name(),
            "cancel": "You stopped the copy. Click \"4. Copy now\" to carry on where it stopped, or "
                      "\"5. Undo the last copy\" to take back what was copied.",
            "list": "The copy stopped, because the list of what was copied couldn't be saved. Nothing more was "
                    "copied without a record of it."}
        self.copy_var.set("")
        self.copy_bar.configure(value=0)
        if res.stopped:
            self.stopped = res.stopped != "list"
            msg = [stop_words[res.stopped], ""] + msg
            self.status_var.set(stop_words[res.stopped])
            self._refresh()
            messagebox.showwarning(APP_NAME, "\n".join(msg), parent=self.root)
            return
        self.status_var.set(msg[0] + ("  %d could not be copied." % len(res.failed) if res.failed else ""))
        self._refresh()
        if res.log and self.app._ask("Restore from Backup", "\n".join(msg + ["", "A report is saved as:",
                                                                           "    " + res.log]),
                                     "Show the report", "OK"):
            self.report_click()
        elif not res.log:
            messagebox.showinfo(APP_NAME, "\n".join(msg), parent=self.root)
        status = self.status_var.get()
        self._start_look()
        self.status_var.set(status + "  Looking again, so the list shows what's left...")

    def report_click(self):
        if not (self.last_report and os.path.exists(long_path(self.last_report))):
            messagebox.showinfo(APP_NAME, "No copy has been made in this window yet. Each copy "
                                "saves its report in the %s folder." % SET_ASIDE_DIR, parent=self.root)
            return
        try:
            os.startfile(self.last_report)
        except Exception as exc:
            messagebox.showerror(APP_NAME, "Could not open the report:\n%s" % exc, parent=self.root)

    # ----- step 5: undo -----
    def undo_click(self):
        if self.busy:
            return
        logs = [log for log in self.last_logs if os.path.exists(long_path(log))]
        try:
            if logs:
                waiting = [r for log in logs for r in read_copy_log(log) if r.get("done") in TO_UNDO]
                if not waiting:
                    self.last_logs = []
                    messagebox.showinfo(APP_NAME, "The last copy has already been taken back.\n\n"
                                        "To undo an older copy, click \"5. Undo the last copy\" again and pick "
                                        "its \"copy list\" file.", parent=self.root)
                    return
                text = "Take back the last copy?"
            else:
                start = next((p for p in (os.path.join(d, SET_ASIDE_DIR) for d in (self.dir_pc, self.dir_backup)
                                          if d) if os.path.isdir(p)), self.dir_pc or os.path.expanduser("~"))
                path = filedialog.askopenfilename(
                    parent=self.root, initialdir=start,
                    title="No copy was made in this window - pick a \"copy list\" file to take that copy back",
                    filetypes=[("List of copied files", "copy list*.csv"), ("CSV file", "*.csv")])
                if not path:
                    self.status_var.set("Nothing was taken back.")
                    return
                logs = [os.path.normpath(path)]
                waiting = [r for r in read_copy_log(logs[0]) if r.get("done") in TO_UNDO]
                if not waiting:
                    messagebox.showinfo(APP_NAME, "Everything in that list has already been "
                                        "taken back.", parent=self.root)
                    return
                text = "Take back the copy in this list?\n\n    %s" % logs[0]
        except Exception as exc:
            messagebox.showerror(APP_NAME, "Could not read the copy list:\n%s" % exc, parent=self.root)
            return
        copies = sum(1 for r in waiting if r["done"] in (DONE_COPIED, DONE_BROUGHT, DONE_REPLACED))
        back = sum(1 for r in waiting if r["done"] in (DONE_REPLACED, DONE_ASIDE))
        lines = [text, ""]
        if copies:
            lines.append("The %s it made %s taken away: into the Recycle Bin on the PC, or on a flash drive "
                         "(which has no Recycle Bin) into the %s folder." % (
                             n_files(copies), _s(copies, "is", "are"), SET_ASIDE_DIR))
        if back:
            lines.append("The %s it replaced or set aside %s put back where %s." % (
                n_files(back), _s(back, "goes", "go"), _s(back, "it was", "they were")))
        lines.append("A copy you have changed since is left alone, and nothing is ever overwritten.")
        if not self.app._ask("Undo the last copy", "\n".join(lines), "Take it back", "Cancel"):
            self.status_var.set("Nothing was taken back.")
            return
        self.app._busy_cursor(True)
        try:
            done, problems = undo_copy(logs)
        except LogBusy as busy:
            self.status_var.set("Nothing was taken back. The copy list is open in another program.")
            messagebox.showwarning(
                APP_NAME, "Nothing was taken back.\n\nThe copy list is open in another program, "
                "most likely Excel:\n\n%s\n\nClose it there, then click \"5. Undo the last copy...\" again."
                % busy.args[0], parent=self.root)
            return
        except Exception as exc:
            done, problems = [], [("", str(exc))]
        finally:
            self.app._busy_cursor(False)
        if logs == self.last_logs and not problems:
            self.last_logs = []
        msg = "Undo finished: %s taken back or put back." % n_files(len(done))
        if problems:
            msg += ("\n\n%d could not be undone and were left as they are:\n%s"
                    % (len(problems), self.app._list_problems(problems)))
        self.status_var.set(msg.split("\n")[0])
        (messagebox.showwarning if problems else messagebox.showinfo)(APP_NAME, msg,
                                                                      parent=self.root)
        if self.dir_backup and self.dir_pc:
            status = self.status_var.get()
            self._start_look()
            self.status_var.set(status + "  Looking again, so the list is up to date...")

    def close_when_done(self):
        """Closing during a copy: stop it, wait for the file being copied, then close."""
        self.closing = True
        self.pause.clear()
        self.cancel.set()

        def wait():
            if self.worker is not None and self.worker.is_alive():
                self.root.after(100, wait)
            else:
                self.root.destroy()
        wait()


# ---------------------------------------------------------------------------
# Self-test: builds sample files, checks every match rule on the exact limits.
#   py Cross_Folder_Compare.py --selftest
# ---------------------------------------------------------------------------
def self_test():
    import random
    fails, count = [], [0]

    def check(label, ok):
        count[0] += 1
        print(("PASS  " if ok else "FAIL  ") + label)
        if not ok:
            fails.append(label)

    with tempfile.TemporaryDirectory() as tmp:
        A_dir = os.path.join(tmp, "A")
        B_dir = os.path.join(tmp, "B")
        os.makedirs(os.path.join(A_dir, "sub"))
        os.makedirs(B_dir)
        rnd = random.Random(7)

        def put(folder, name, data):
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)

        # Documents: a.txt (A) and b.txt (B) share the same words; c.txt is different
        base_text = " ".join("word%d" % i for i in range(200))
        put(A_dir, "a.txt", base_text.encode())
        put(B_dir, "b.txt", ("Heading\n" + base_text + "\n").encode())
        put(A_dir, "sub/c.txt", b"completely unrelated text about boats and rivers " * 5)
        put(B_dir, "d.txt", b"nothing in common here at all whatsoever " * 5)

        # Photos: p1 (A) original; p2 (B) resized copy; p3 (B) random noise
        if PIL_OK:
            pw, ph = 400, 300
            buf = bytearray()
            for y in range(ph):
                for x in range(pw):
                    buf += bytes((x * 255 // (pw - 1), y * 255 // (ph - 1), ((x + y) // 3) % 256))
            base = Image.frombytes("RGB", (pw, ph), bytes(buf))
            base.save(os.path.join(A_dir, "p1.png"))
            base.resize((200, 150), _BOX).save(os.path.join(B_dir, "p2.jpg"), quality=85)
            Image.frombytes("RGB", (pw, ph), rnd.randbytes(pw * ph * 3)).save(os.path.join(B_dir, "p3.png"))

        files_a = collect(A_dir, True, {"photo", "doc"})
        files_b = collect(B_dir, True, {"photo", "doc"})
        check("collect: finds files in A (including subfolder) and in B",
              len(files_a) == (3 if PIL_OK else 2) and len(files_b) == (4 if PIL_OK else 2))
        for it in files_a + files_b:
            fingerprint(it)
        check("fingerprint: every file read successfully", all(it.ok for it in files_a + files_b))

        A = [i for i in files_a if i.kind == "doc"]
        B = [i for i in files_b if i.kind == "doc"]
        pairs = match_docs(A, B, FLOOR)
        check("docs: a.txt matches b.txt (same words, extra heading)",
              len(pairs) == 1 and os.path.basename(pairs[0][0].path) == "a.txt"
              and os.path.basename(pairs[0][1].path) == "b.txt")
        check("docs: unrelated files do not match",
              all(os.path.basename(p[0].path) != "c.txt" for p in pairs))
        check("docs: the match is shown as very high (over 95%%)", pairs and pairs[0][2] > 95)

        if PIL_OK:
            A = [i for i in files_a if i.kind == "photo"]
            B = [i for i in files_b if i.kind == "photo"]
            pp = match_photos(A, B, FLOOR)
            check("photos: p1.png matches p2.jpg (resized copy)",
                  len(pp) == 1 and os.path.basename(pp[0][1].path) == "p2.jpg")
            check("photos: random noise picture is not matched", all(
                os.path.basename(p[1].path) != "p3.png" for p in pp))

        # Boundary checks with fabricated items, so the exact limits are tested
        def photo(bits):
            return Item("x", "x", "A", "photo", 1, 0.0, ok=True, width=10, height=10,
                        dhash=bits, mean=128.0)
        a = photo(0)
        check("two copies in B of one A photo are both listed",
              len(match_photos([a], [photo(0), photo(1)], 95.0)) == 2)
        check("photo limit: 12 bits differ (95.3%) is listed at 95%",
              len(match_photos([a], [photo((1 << 12) - 1)], 95.0)) == 1)
        check("photo limit: 13 bits differ (94.9%) is not listed at 95%",
              match_photos([a], [photo((1 << 13) - 1)], 95.0) == [])
        check("photo limit: 51 bits differ (80.1%) is listed at 80%",
              len(match_photos([a], [photo((1 << 51) - 1)], 80.0)) == 1)
        check("photo limit: 52 bits differ (79.7%) is not listed at 80%",
              match_photos([a], [photo((1 << 52) - 1)], 80.0) == [])

        def doc(words):
            return Item("y", "y", "A", "doc", 1, 0.0, ok=True, words=len(words),
                        shingles=shingle_set(words))
        base_words = ["w%d" % i for i in range(194)]                  # 190 phrases
        changed = ["zz%d" % i for i in range(10)] + base_words[10:]   # overlap 180 of 200 = 90%
        check("doc limit: exactly 90% shared phrases is listed at 90%",
              len(match_docs([doc(base_words)], [doc(changed)], 90.0)) == 1)
        check("doc limit: exactly 90% shared phrases is not listed at 91%",
              match_docs([doc(base_words)], [doc(changed)], 91.0) == [])

        # Moving the extra copies: rule, tie, move with subfolders kept, and Undo
        M = os.path.join(tmp, "M")
        os.makedirs(os.path.join(M, "A", "sub"))
        os.makedirs(os.path.join(M, "B"))

        def mk(folder, rel, mtime):
            path = os.path.join(M, folder, rel)
            with open(path, "w") as f:
                f.write(rel)
            os.utime(path, (mtime, mtime))
            return Item(path, rel, os.path.join(M, folder), "doc", os.path.getsize(path), mtime, ok=True)
        old = mk("A", os.path.join("sub", "old.txt"), 1e9)
        new = mk("B", "new.txt", 1e9 + 100)
        twin_a, twin_b = mk("A", "twin.txt", 1e9), mk("B", "twin.txt", 1e9 + 1)
        moves, ties = plan_moves([(old, new, 99.0, "Document"), (twin_a, twin_b, 99.0, "Document")], "newer")
        check("move: keep the newer picks the older copy; 1 second apart is a tie",
              [m.path for m, _k in moves] == [old.path] and ties == 1)
        _rows, failed, logs = move_extras(moves, "newer")
        check("move: older copy is in REMOVED BY DUPLICATE SCAN, subfolder kept, list saved",
              not failed and len(logs) == 1 and not os.path.exists(old.path)
              and os.path.isfile(os.path.join(M, "A", REMOVED_DIR, "sub", "old.txt")))
        put_back, problems = undo_moves(logs)
        check("move: Undo puts the file back where it was",
              put_back == [old.path] and not problems and os.path.isfile(old.path))

    print()
    if fails:
        print("%d of %d checks FAILED: %s" % (len(fails), count[0], "; ".join(fails)))
        return 1
    print("All %d checks passed." % count[0])
    return 0


def show_crash(kind, value, tb):
    """The program runs without a console window, so an unexpected error would
    vanish and the click would seem to do nothing: show it in a box instead."""
    text = "".join(traceback.format_exception(kind, value, tb))
    print(text)
    try:
        messagebox.showerror(APP_NAME, "Something went wrong:\n\n" + text[-1500:])
    except Exception:
        pass


def make_root():
    """The main window, with errors after a click shown in a box."""
    root = tk.Tk()
    root.report_callback_exception = show_crash
    return root


def main():
    if "--selftest" in sys.argv:
        sys.exit(self_test())
    if not HAVE_TK:
        print("This program needs Python's built-in window toolkit (Tkinter). Install Python from\n"
              "https://www.python.org/downloads/ (the Windows installer includes it).")
        sys.exit(1)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    sys.excepthook = show_crash
    root = make_root()
    App(root)
    root.mainloop()
    os._exit(0)   # window closed: stop any background reading at once


if __name__ == "__main__":
    main()
