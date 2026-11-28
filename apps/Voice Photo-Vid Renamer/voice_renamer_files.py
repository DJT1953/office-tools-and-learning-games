"""
voice_renamer_files.py

Which files the Voice Photo-Vid Renamer goes through, the new names, the renaming itself
and Undo. No Qt here, so it can be tested on its own.

Files that share a name apart from their ending (a phone's IMG_0001.HEIC, its
Live Photo IMG_0001.MOV and its IMG_0001.AAE edit notes) are renamed together so
they stay paired; only one of them is shown.

Pictures, camera RAW photos, videos and music are gone through. A music file keeps its
name: what is said becomes its song title (voice_renamer_music), and Undo puts the old
title back.
"""

import datetime
import io
import json
import os
import re

import voice_renamer_music as vm
from voice_renamer_words import safe_name

PICTURES = {".avif", ".bmp", ".gif", ".heic", ".heif", ".jfif", ".jpeg", ".jpg", ".png",
            ".tif", ".tiff", ".webp"}
# Camera RAW photos. A plain ".raw" is left out: on this PC (and often) it is sound data.
RAWS = {".3fr", ".arw", ".cr2", ".cr3", ".crw", ".dng", ".erf", ".iiq", ".kdc", ".mrw",
        ".nef", ".nrw", ".orf", ".pef", ".raf", ".rw2", ".rwl", ".sr2", ".srf", ".srw", ".x3f"}
VIDEOS = {".3g2", ".3gp", ".asf", ".avi", ".divx", ".f4v", ".flv", ".m2ts", ".m2v", ".m4v",
          ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".mts", ".mxf", ".ogv", ".qt", ".ts",
          ".vob", ".webm", ".wmv"}
MUSIC = vm.MUSIC
RAW_DETAILS_BYTES = 1024 * 1024      # a RAW's camera details are near its start
RAW_READ_LIMIT = 400 * 1024 * 1024   # bigger than any camera's RAW file
LONGEST_PATH = 255          # Explorer and many programs can't open longer paths
HISTORY_KEEP = 5000         # renames remembered for Undo


class NameProblem(Exception):
    """Something the person needs to know about, in plain words."""


def natural_key(path: str) -> list:
    """Sort "IMG 2" before "IMG 10", ignoring capitals."""
    return [int(part) if part.isdigit() else part.casefold()
            for part in re.split(r"(\d+)", os.path.basename(path))]


def ending(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def is_picture(path: str) -> bool:
    return ending(path) in PICTURES


def is_video(path: str) -> bool:
    return ending(path) in VIDEOS


def is_raw(path: str) -> bool:
    return ending(path) in RAWS


def is_music(path: str) -> bool:
    return ending(path) in MUSIC


def is_listed(path: str) -> bool:
    """One of the kinds the program goes through."""
    return is_picture(path) or is_raw(path) or is_video(path) or is_music(path)


# ------------------------------------------------------------------ camera RAW photos

# Olympus (ORF) and Panasonic (RW2) start like a TIFF file but with their own mark.
_TIFF_MARKS = {b"IIRO": b"II*\x00", b"IIRS": b"II*\x00", b"MMOR": b"MM\x00*",
               b"IIU\x00": b"II*\x00"}


def _raw_exif(path: str):
    """The camera's details at the start of a RAW file (TIFF style, as in CR2, NEF, ARW,
    DNG, ORF, RW2...), or None."""
    from PIL import Image
    try:
        with open(path, "rb") as f:
            data = f.read(RAW_DETAILS_BYTES)
        if data[:4] in _TIFF_MARKS:
            data = _TIFF_MARKS[data[:4]] + data[4:]
        exif = Image.Exif()
        exif.load(data)
    except (OSError, ValueError, SyntaxError, KeyError, TypeError, EOFError, IndexError):
        return None
    return exif if len(exif) else None


def raw_orientation(path: str) -> int | None:
    """How the camera was held (EXIF Orientation 1-8), or None."""
    exif = _raw_exif(path)
    turn = exif.get(0x0112) if exif else None
    return turn if isinstance(turn, int) and 1 <= turn <= 8 else None


def raw_preview(path: str) -> bytes | None:
    """The biggest JPEG picture inside a RAW file that can be read (cameras keep one
    for their own screen; often full size), as bytes from its start; None when there
    is none."""
    from PIL import Image
    try:
        with open(path, "rb") as f:
            data = f.read(RAW_READ_LIMIT)
    except OSError:
        return None
    found = []                                  # (area, where)
    where = data.find(b"\xff\xd8\xff")
    while where != -1:
        try:        # the picture's size is near its start, so only that much is read
            with Image.open(io.BytesIO(data[where:where + RAW_DETAILS_BYTES])) as picture:
                if picture.format in ("JPEG", "MPO"):       # MPO: a JPEG with extras
                    found.append((picture.size[0] * picture.size[1], where))
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            pass
        where = data.find(b"\xff\xd8\xff", where + 3)
    for _, where in sorted(found, reverse=True):
        try:        # read it small (fast) to be sure it isn't cut short or of a kind
            with Image.open(io.BytesIO(data[where:])) as picture:   # that can't be shown
                picture.draft("RGB", (160, 160))
                picture.load()
            return data[where:]
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            continue
    return None


def same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _stem_key(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0].casefold()


def _files_in(folder: str) -> list[str]:
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    paths = (os.path.join(folder, name) for name in names)
    return [p for p in paths if os.path.isfile(p)]


# The orders the files can be gone through in (and sorted by in the picker).
ORDERS: dict[str, str] = {
    "name": "Name (A to Z)",
    "name_desc": "Name (Z to A)",
    "taken_old": "Date taken (oldest first)",
    "taken_new": "Date taken (newest first)",
    "modified_old": "Date modified (oldest first)",
    "modified_new": "Date modified (newest first)",
    "size_small": "Size (smallest first)",
    "size_big": "Size (biggest first)",
}
DEFAULT_ORDER = "name"


def date_taken(path: str) -> datetime.datetime | None:
    """The camera's date in a picture or RAW photo (EXIF Date taken), or None (videos,
    music, scans, pictures without one, damaged files)."""
    if is_raw(path):
        return _exif_date(_raw_exif(path))
    if not is_picture(path):
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    try:
        with Image.open(path) as picture:
            return _exif_date(picture.getexif())
    except (OSError, ValueError, TypeError, KeyError, SyntaxError, Image.DecompressionBombError):
        return None


def _exif_date(exif) -> datetime.datetime | None:
    """Date taken (or, failing that, the date the camera wrote the file) from EXIF."""
    if exif is None:
        return None
    try:
        text = exif.get_ifd(0x8769).get(36867) or exif.get(36867) or exif.get(306)
        if not text:
            return None
        return datetime.datetime.strptime(str(text).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
    except (OSError, ValueError, TypeError, KeyError, SyntaxError, EOFError):
        return None


def modified(path: str) -> datetime.datetime:
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path))
    except (OSError, ValueError, OverflowError):
        return datetime.datetime.min


def size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def sort_files(paths: list[str], order: str = DEFAULT_ORDER) -> list[str]:
    """The files in one of the ORDERS. Ties (and an unknown order) go by name. For
    "Date taken", a file without a camera date counts by its date modified."""
    by_name = sorted(paths, key=natural_key)
    if order == "name_desc":
        return by_name[::-1]
    keys = {
        "taken_old": lambda p: date_taken(p) or modified(p),
        "taken_new": lambda p: date_taken(p) or modified(p),
        "modified_old": modified, "modified_new": modified,
        "size_small": size, "size_big": size,
    }
    if order not in keys:
        return by_name
    newest_first = order in ("taken_new", "modified_new", "size_big")
    return sorted(by_name, key=keys[order], reverse=newest_first)


def files_from(first: str, order: str = DEFAULT_ORDER) -> list[str]:
    """The pictures, RAW photos, videos and music directly in first's folder, in the
    chosen order. Of files sharing a name (apart from the ending) only one is listed:
    always the file that was picked, else a picture, then a RAW photo, then a video.
    A song is always listed on its own (it is never renamed along with another file)."""
    first = os.path.abspath(first)
    folder = os.path.dirname(first)
    shown = [p for p in _files_in(folder) if is_listed(p)]
    if not any(same_file(p, first) for p in shown) and os.path.isfile(first):
        shown.append(first)
    groups: dict[str, list[str]] = {}
    for path in sorted(shown, key=natural_key):
        key = os.path.normcase(path) if is_music(path) else _stem_key(path)
        groups.setdefault(key, []).append(path)
    leads = []
    for members in groups.values():
        picked = [p for p in members if same_file(p, first)]
        best = sorted(members, key=lambda p: (not is_picture(p), not is_raw(p), not is_video(p)))
        leads.append((picked or best)[0])
    return sort_files(leads, order)


def companions(path: str) -> list[str]:
    """Other files in the folder with the same name apart from the ending, renamed with
    it. Songs are left out both ways: music keeps its file names (as asked)."""
    if is_music(path):
        return []
    key = _stem_key(path)
    return sorted((p for p in _files_in(os.path.dirname(os.path.abspath(path)))
                   if _stem_key(p) == key and not same_file(p, path) and not is_music(p)),
                  key=natural_key)


def plan_rename(path: str, name: str, reserved: set[str] | None = None) -> list[tuple[str, str]]:
    """(old, new) paths for the file and its companions. Each keeps its own ending.
    A name already used by another file (or in reserved, names other files of the same
    batch will take) gets " (2)", " (3)"..., the same number for the whole group.
    Empty when nothing would change."""
    stem = safe_name(name)
    if not stem:
        raise NameProblem("The name is empty, or has only characters Windows doesn't allow "
                          "in file names. Say a name first.")
    group = [os.path.abspath(path)] + companions(path)
    folder = os.path.dirname(group[0])

    def targets(candidate):
        return [os.path.join(folder, candidate + os.path.splitext(p)[1]) for p in group]

    number = 1
    while True:
        candidate = stem if number == 1 else f"{stem} ({number})"
        new_paths = targets(candidate)
        taken = any((os.path.exists(new) and not any(same_file(new, own) for own in group))
                    or os.path.normcase(new) in (reserved or ())
                    for new in new_paths)
        if not taken:
            break
        number += 1
    longest = max(len(p) for p in new_paths)
    if longest > LONGEST_PATH:
        raise NameProblem(f"The name is too long for Windows, by {longest - LONGEST_PATH} "
                          "letters. Say Clear and try a shorter name.")
    return [(old, new) for old, new in zip(group, new_paths, strict=True)
            if os.path.basename(old) != os.path.basename(new)]


def plan_batch(paths: list[str], find: str, replace: str) -> list[tuple[str, str]]:
    """(old, new) pairs for changing find to replace (capitals ignored) in each file's
    name, companions included. Files without find are left out; two files that would
    end up with the same name get " (2)"."""
    if not find.strip():
        raise NameProblem("Say what to change first.")
    pattern = re.compile(re.escape(find), re.IGNORECASE)
    pairs: list[tuple[str, str]] = []
    reserved: set[str] = set()
    for path in paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        if not pattern.search(stem):
            continue
        planned = plan_rename(path, pattern.sub(lambda _: replace, stem), reserved)
        pairs += planned
        reserved.update(os.path.normcase(new) for _, new in planned)
    return pairs


def _plain_error(error: OSError, path: str, doing: str = "renamed") -> str:
    name = os.path.basename(path)
    if isinstance(error, FileNotFoundError):
        return (f"{name} isn't there any more. Was the flash drive taken out, or the file "
                "moved or renamed in another program?")
    if isinstance(error, PermissionError):
        return (f"Windows won't let {name} be {doing}: it may be open in another program, "
                "or the drive may be locked (read-only). Close it there and try again.")
    if isinstance(error, FileExistsError):
        return f"Another file named {name} appeared meanwhile. Try again."
    return f"{name} couldn't be {doing}: {error.strerror or error}."


def _free_temp(path: str) -> str:
    temp = path + ".renaming"
    number = 2
    while os.path.exists(temp):
        temp = f"{path}.renaming{number}"
        number += 1
    return temp


def _move_in_two_steps(pairs: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Rename each old to new through a temporary name, so capitals-only changes
    and swaps work. Undoes every step done when one fails, then raises NameProblem."""
    for old, _ in pairs:
        if not os.path.exists(old):
            raise NameProblem(_plain_error(FileNotFoundError(), old))
    moved = []                  # (old, temp, new)
    done_steps = []             # (where it is now, where it was), to go back
    culprit = pairs[0][0]       # the file being renamed when something fails
    try:
        for old, new in pairs:
            culprit = old
            temp = _free_temp(old)
            os.rename(old, temp)
            done_steps.append((temp, old))
            moved.append((old, temp, new))
        for old, temp, new in moved:
            culprit = new if os.path.exists(new) else old
            if os.path.exists(new) and not same_file(new, old):
                raise FileExistsError(17, "exists", new)
            culprit = old
            os.rename(temp, new)
            done_steps.append((new, temp))
    except OSError as error:
        for now, before in reversed(done_steps):
            try:
                os.rename(now, before)
            except OSError:
                pass
        raise NameProblem(_plain_error(error, culprit)) from error
    return moved


class History:
    """The renames done, newest last, kept in a file so Undo works after a restart.
    Each rename is written down BEFORE it happens."""

    def __init__(self, path: str):
        self.path = path
        self.entries = self._load()

    def _load(self) -> list:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            entries = data["renames"]
            if not isinstance(entries, list):
                raise ValueError
            return entries
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                os.replace(self.path, f"{self.path}.damaged-{stamp}")
            except OSError:
                pass
            return []

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        part = self.path + ".part"
        with open(part, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "renames": self.entries[-HISTORY_KEEP:]}, f,
                      ensure_ascii=False, indent=1)
        os.replace(part, self.path)

    def has_any(self) -> bool:
        return bool(self.entries)

    def last_names(self) -> list[tuple[str, str]]:
        """(old, new) of the newest rename, for showing what Undo would do."""
        return ([(p["old"], p["new"]) for p in self.entries[-1].get("pairs", [])]
                if self.entries else [])

    def last_title(self) -> dict | None:
        """{"path", "old", "new"} when the newest change was a song title, else None."""
        return self.entries[-1].get("title") if self.entries else None

    def record_title(self, path: str, old: str | None, new: str) -> None:
        self.entries.append({"when": datetime.datetime.now().isoformat(timespec="seconds"),
                             "title": {"path": path, "old": old, "new": new}})
        self._save()

    def record(self, pairs: list[tuple[str, str]], note: str | None = None) -> None:
        entry = {"when": datetime.datetime.now().isoformat(timespec="seconds"),
                 "pairs": [{"old": old, "new": new} for old, new in pairs]}
        if note:
            entry["note"] = note        # what a many-names change did, for the window
        self.entries.append(entry)
        self._save()

    def drop_last(self) -> None:
        if self.entries:
            self.entries.pop()
            self._save()

    def undo_last(self) -> list[tuple[str, str]]:
        """Put the newest rename's old names back (or a song's old title: then [] is
        returned). Returns (now, old) pairs. Keeps the entry when it can't be done, so
        it can be tried again."""
        if not self.entries:
            raise NameProblem("There is nothing to undo.")
        title = self.last_title()
        if title:
            _write_title(title["path"], title["old"])
            self.entries.pop()
            self._save()
            return []
        back = []
        for pair in self.entries[-1]["pairs"]:
            old, new = pair["old"], pair["new"]
            now = new if os.path.exists(new) else None
            if now is None:     # left half-way by a program that stopped mid-rename?
                temps = [t for t in (old + ".renaming", *(f"{old}.renaming{n}" for n in range(2, 9)))
                         if os.path.exists(t)]
                now = temps[0] if temps else None
            if now is None:
                if os.path.exists(old):
                    continue            # already back
                raise NameProblem(f"Can't put back {os.path.basename(old)}: "
                                  f"{os.path.basename(new)} isn't there any more.")
            if os.path.exists(old) and not same_file(old, now):
                raise NameProblem(f"Can't put back the old name {os.path.basename(old)}: "
                                  "another file has that name now.")
            back.append((now, old))
        if back:
            _move_in_two_steps(back)
        self.entries.pop()
        self._save()
        return back


def do_rename(pairs: list[tuple[str, str]], history: History, note: str | None = None) -> None:
    """Rename as planned by plan_rename or plan_batch, written into the history first
    (one entry, so one Undo puts them all back)."""
    if not pairs:
        return
    for old, _ in pairs:
        if not os.path.exists(old):
            raise NameProblem(_plain_error(FileNotFoundError(), old))
    history.record(pairs, note)
    try:
        _move_in_two_steps(pairs)
    except NameProblem:
        history.drop_last()
        raise


def _write_title(path: str, title: str | None) -> None:
    """Write a song title, turning any trouble into a NameProblem in plain words."""
    if not os.path.exists(path):
        raise NameProblem(_plain_error(FileNotFoundError(), path))
    try:
        vm.set_song_title(path, title)
    except vm.SongProblem as problem:
        raise NameProblem(str(problem)) from problem
    except OSError as error:
        raise NameProblem(_plain_error(error, path, "changed")) from error


def do_retitle(path: str, title: str, history: History) -> bool:
    """Make title the song's title, written into the history first. False when it
    already was."""
    if not os.path.exists(path):
        raise NameProblem(_plain_error(FileNotFoundError(), path))
    old = vm.song_title(path)
    if old == title:
        return False
    history.record_title(path, old, title)
    try:
        _write_title(path, title)
    except NameProblem:
        history.drop_last()
        raise
    return True
