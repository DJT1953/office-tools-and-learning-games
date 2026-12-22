"""What PDF Editor remembers between visits, in %APPDATA%\\PDF Editor.

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

settings.json: recent files, each page's drawing scale, the last colors and
sizes. signature.png: the drawn signature. Recovery: safety copies of PDFs
with unsaved work, made around long jobs. A copy whose program is still
running has a lock file that the program holds open; Windows won't delete an
open file, which is how a copy left behind by a crash is told from one in use.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import json
import os
import uuid
from datetime import datetime

FOLDER = "PDF Editor"     # the folder's name stays as it is, so settings made earlier are found
RECENT = 10               # files in the Recent list
SCALES = 200              # files whose page scales are remembered


def folder() -> str:
    """The settings folder (made if missing)."""
    path = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), FOLDER)
    os.makedirs(path, exist_ok=True)
    return path


def _write(path: str, text: str) -> None:
    """Write a small file whole or not at all."""
    part = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(part, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


def load() -> dict:
    """Everything remembered; {} the first time, or when the file can't be read."""
    try:
        with open(os.path.join(folder(), "settings.json"), encoding="utf-8") as file:
            found = json.load(file)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def save(settings: dict) -> None:
    """Remember these settings. A disk that is full or locked is no reason to
    stop work on a PDF, so it just isn't remembered then."""
    try:
        _write(os.path.join(folder(), "settings.json"), json.dumps(settings, indent=1))
    except OSError:
        pass


def remember(key: str, value) -> None:
    """Change one setting and keep the others."""
    settings = load()
    settings[key] = value
    save(settings)


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def recent() -> list[str]:
    """The files opened last, newest first, those that are still there."""
    files = load().get("recent", [])
    return [path for path in files if isinstance(path, str) and os.path.isfile(path)]


def remember_recent(path: str) -> None:
    """Put a file at the top of the Recent list."""
    path = os.path.abspath(path)
    files = [old for old in load().get("recent", []) if isinstance(old, str) and _key(old) != _key(path)]
    remember("recent", [path, *files][:RECENT])


def page_scales(path: str | None) -> dict[int, str]:
    """All the scales typed for this file: {page number: scale}."""
    found = load().get("scales", {}).get(_key(path), {}) if path else {}
    return {int(pno): text for pno, text in found.items() if pno.isdigit()}


def set_page_scales(path: str | None, texts: dict[int, str]) -> None:
    """Remember the scales of a file's pages for the next time it is opened."""
    if not path or not (texts or page_scales(path)):
        return
    scales = load().get("scales", {})
    scales.pop(_key(path), None)               # put back last: the newest is kept longest
    scales[_key(path)] = {str(pno): text for pno, text in texts.items()}
    remember("scales", dict(list(scales.items())[-SCALES:]))


def signature_path() -> str:
    return os.path.join(folder(), "signature.png")


# ------------------------------------------------------------ safety copies

def recovery_folder() -> str:
    path = os.path.join(folder(), "Recovery")
    os.makedirs(path, exist_ok=True)
    return path


class SafetyCopy:
    """The safety copy of one open PDF. Nothing is written until refresh()."""

    def __init__(self, original: str | None) -> None:
        self.original = original
        self.path = os.path.join(recovery_folder(), uuid.uuid4().hex[:12] + ".pdf")
        self.state = None                      # the history.state of the PDF that is in the copy
        self._lock = None

    @property
    def exists(self) -> bool:
        return os.path.exists(self.path)

    def refresh(self, pdf) -> None:
        """Write the PDF as it is now. `pdf` is the open PdfDoc; its Undo list
        and unsaved changes stay as they are."""
        if self._lock is None:
            self._lock = open(self.path + ".lock", "w", encoding="utf-8")
        pdf.save_safety_copy(self.path)
        _write(self.path + ".json", json.dumps({
            "original": self.original, "written": datetime.now().isoformat(timespec="seconds")}))
        self.state = pdf.history.state

    def delete(self) -> None:
        """Take the copy away (the work was saved, or isn't wanted)."""
        if self._lock is not None:
            self._lock.close()
            self._lock = None
        delete_recovery(self.path)


def delete_recovery(path: str) -> None:
    for name in (path, path + ".json", path + ".lock"):
        try:
            os.remove(name)
        except OSError:
            pass


def pending_recoveries() -> list[dict]:
    """The safety copies a closed program left behind, newest first: each with
    `path` (the copy), `original` (the file it was, or None), `name` and
    `written` (a datetime)."""
    found = []
    place = recovery_folder()
    for name in os.listdir(place):
        path = os.path.join(place, name)
        if not name.endswith(".pdf"):
            continue
        try:
            if os.path.exists(path + ".lock"):
                os.remove(path + ".lock")      # refused while its program is running
            with open(path + ".json", encoding="utf-8") as file:
                about = json.load(file)
            original = about.get("original")
            found.append({"path": path, "original": original,
                          "name": os.path.basename(original) if original else "a new PDF",
                          "written": datetime.fromisoformat(about["written"])})
        except PermissionError:
            continue
        except (OSError, ValueError, KeyError):    # no note beside it: say when it was made
            found.append({"path": path, "original": None, "name": "a PDF",
                          "written": datetime.fromtimestamp(os.path.getmtime(path))})
    return sorted(found, key=lambda one: one["written"], reverse=True)
