"""
voice_renamer.py

Rename pictures, RAW photos and videos (and title songs) by speaking. The file shows on the left;
the new name, the steps and the buttons are on the right.

  1. Pick the first file with the mouse. The other pictures, videos and songs in its
     folder follow, in name order.
  2. Say the name. Each piece you say (between pauses) is added to the name box.
  3. Pause, then say "Done": the file is renamed and the next one opens.

Spoken commands, each said on its own after a pause:
  Done / Next .. rename this one, then open the next (Next with an empty box goes on)
  Skip ......... leave this one as it is and go on (asks first if a name is in the box)
  Back ......... go back one
  Clear ........ empty the name box        Scratch that ... take back the last piece
  Undo ......... put the last new name back (works after a restart, too)
  Sound on / Sound off ... hear a video (other words are ignored while it plays)
  Quit / Exit / Goodbye .. close the program
  "The word done" puts the word itself into the name.

Each file keeps its ending (.jpg, .mp4). Files with the same name apart from the
ending (a phone's IMG_0001.HEIC, its IMG_0001.MOV and IMG_0001.AAE) are renamed
together. Camera RAW photos show the picture the camera stored inside them. A music
file keeps its name: what is said becomes its song title instead. Speech is read on
this PC; nothing is sent anywhere.

Requirements (one-time): PySide6, Pillow, pillow-heif, numpy, sherpa-onnx and mutagen; this
offers to install whatever the running Python lacks. The speech reader itself
(NVIDIA Parakeet, about 480 MB) is downloaded the first time, after asking.
"""

import ctypes
import importlib.util
import io
import os
import re
import site
import subprocess
import sys
import threading
import time
import traceback

TITLE = "Voice Photo-Vid Renamer"
VERSION = "1.0.1"
# The "Check for updates" button opens this page, which has the newest version of every program.
UPDATES_PAGE = "https://djt1953.github.io/office-tools-and-learning-games/"
CLICK_BOUNCE_S = 0.4            # a second click this soon after the last one is a shaky hand
PICTURE_BACKDROP = "#202020"    # around a picture, and behind a message in the picture area
# Before a file is picked the picture area is a plain middle teal with no words: dark with
# "Pick a file" in it, it looked like a button and drew clicks (asked for, 2026-11-28).
EMPTY_COLOR = "#2a8c8c"


# ------------------------------------------------------- start-up and crashes

def tk_message(kind, text):
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    answer = getattr(messagebox, kind)(TITLE, text)
    root.destroy()
    return answer


def show_crash(kind, value, tb):
    """A window started without a console closes the moment it fails, taking the
    error with it, so show anything unexpected in a box."""
    text = "".join(traceback.format_exception(kind, value, tb))
    print(text, file=sys.stderr)
    message = "Something went wrong:\n\n" + text[-1500:]
    qt_widgets = sys.modules.get("PySide6.QtWidgets")
    if qt_widgets and qt_widgets.QApplication.instance():
        qt_widgets.QMessageBox.critical(None, TITLE, message)
    else:
        tk_message("showerror", message)


# module to look for: (what pip installs, what it is for, download size in MB)
NEEDS = {
    "PySide6.QtMultimedia": ("pyside6>=6.10", "PySide6, which shows the window and the videos", 150),
    "PIL": ("pillow", "Pillow, which opens the pictures", 7),
    "pillow_heif": ("pillow-heif", "pillow-heif, which opens iPhone (HEIC) pictures", 10),
    "numpy": ("numpy", "numpy, which handles the sound", 13),
    "sherpa_onnx": ("sherpa-onnx>=2.0", "sherpa-onnx, which reads the speech", 40),
    "mutagen": ("mutagen>=1.47", "mutagen, which writes song titles", 1),
}


def has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def install_missing(needs=NEEDS):
    """Double-clicking can start a different Python from the one pip installed into,
    so offer to add whatever this one lacks. A built copy (the .exe from a Setup)
    already has everything inside it and never asks."""
    if getattr(sys, "frozen", False):
        return
    missing = [need for module, need in needs.items() if not has_module(module)]
    if not missing:
        return
    names = ", ".join(what for _, what, _ in missing)
    size = sum(mb for *_, mb in missing)
    if not tk_message("askyesno",
                      f"This copy of Python ({sys.version.split()[0]}) still needs {names}."
                      f"\n\nDownload and install now? This only happens once. It is about "
                      f"{size} MB, so it can take a few minutes; a window shows the progress."):
        sys.exit()
    command = [sys.executable, "-m", "pip", "install", *(pip for pip, _, _ in missing)]
    flags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0   # show pip's progress
    if subprocess.run(command, creationflags=flags, check=False).returncode:
        raise RuntimeError(f"Could not install {names}. Check the internet connection "
                           "and try again.")
    site.addsitedir(site.getusersitepackages())   # a first install may have just made it
    importlib.invalidate_caches()


if __name__ == "__main__":      # not when the tests import this file
    sys.excepthook = show_crash
    install_missing()

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtGui import QDesktopServices, QFont, QIcon, QImage, QPixmap  # noqa: E402
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer  # noqa: E402
from PySide6.QtMultimediaWidgets import QVideoWidget  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QStackedWidget, QToolBar, QVBoxLayout, QWidget,
)

import voice_renamer_dates as vd  # noqa: E402
import voice_renamer_files as vf  # noqa: E402
import voice_renamer_music as vm  # noqa: E402
import voice_renamer_speech as vs  # noqa: E402
import voice_renamer_words as vw  # noqa: E402
from voice_renamer_picker import PickerDialog  # noqa: E402


# ------------------------------------------------------------------ pictures

def _open_heic_too():
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass


# EXIF Orientation -> the turn that makes the picture upright.
_UPRIGHT = {2: "FLIP_LEFT_RIGHT", 3: "ROTATE_180", 4: "FLIP_TOP_BOTTOM", 5: "TRANSPOSE",
            6: "ROTATE_270", 7: "TRANSVERSE", 8: "ROTATE_90"}


def load_picture(path: str, longest: int = 2400) -> QImage:
    """The picture (for a camera RAW photo, the picture stored inside it), turned the
    way the camera meant and no bigger than longest pixels across, ready to show.
    Raises OSError/ValueError when it can't be read."""
    from PIL import Image, ImageOps
    _open_heic_too()
    Image.MAX_IMAGE_PIXELS = 250_000_000        # big panoramas are fine; past this, a bomb
    source, turn = path, None
    if vf.is_raw(path):
        inside = vf.raw_preview(path)
        if inside is None:
            raise ValueError("no picture inside this RAW file")
        source, turn = io.BytesIO(inside), vf.raw_orientation(path)
    with Image.open(source) as opened:           # closes the file at the end
        opened.draft("RGB", (longest, longest))      # JPEGs open smaller, much faster
        picture = opened
        if turn in _UPRIGHT and not opened.getexif().get(0x0112):
            picture = picture.transpose(getattr(Image.Transpose, _UPRIGHT[turn]))
        picture = ImageOps.exif_transpose(picture)
        picture.thumbnail((longest, longest))
        if picture.mode.startswith("I;16"):
            picture = picture.convert("I")
        if picture.mode in ("I", "F"):              # 16-bit scans: keep the gray levels
            picture = picture.point(lambda v: v / 256).convert("L")
        has_alpha = picture.mode in ("RGBA", "LA", "PA") or "transparency" in picture.info
        picture = picture.convert("RGBA" if has_alpha else "RGB")
        layout = QImage.Format.Format_RGBA8888 if has_alpha else QImage.Format.Format_RGB888
        width, height = picture.size
        data = picture.tobytes()
        return QImage(data, width, height, width * (4 if has_alpha else 3), layout).copy()


class PictureView(QLabel):
    """Shows a picture as big as fits, a message in words, or nothing (before a pick)."""

    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setMinimumSize(200, 200)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._backdrop(PICTURE_BACKDROP)
        self.image: QImage | None = None

    def _backdrop(self, color: str) -> None:
        self.setStyleSheet(f"background: {color}; color: white; padding: 24px;")

    def show_image(self, image: QImage) -> None:
        self._backdrop(PICTURE_BACKDROP)
        self.image = image
        self._fit()

    def show_words(self, text: str, color: str = PICTURE_BACKDROP) -> None:
        self._backdrop(color)
        self.image = None
        self.setPixmap(QPixmap())
        self.setText(text)

    def show_empty(self) -> None:
        self.show_words("", EMPTY_COLOR)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.clicked.emit()

    def _fit(self) -> None:
        if self.image is None or self.image.isNull():
            return
        size = self.contentsRect().size()
        pixmap = QPixmap.fromImage(self.image).scaled(
            size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.setText("")
        self.setPixmap(pixmap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


# ------------------------------------------------------------------ helpers

def onedrive_installed() -> bool:
    return any(os.path.isfile(os.path.expandvars(p)) for p in (
        r"%LOCALAPPDATA%\Microsoft\OneDrive\OneDrive.exe",
        r"%ProgramFiles%\Microsoft OneDrive\OneDrive.exe"))


def start_folder() -> str:
    """Where the picker opens: Pictures, or the Desktop when there is no Pictures folder
    (then the home folder). If Windows still points Pictures at a OneDrive folder after
    OneDrive was removed, the plain Pictures folder is used."""
    home = os.path.expanduser("~")
    plain_pictures = os.path.join(home, "Pictures")
    pictures = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
    if (pictures and "onedrive" in pictures.lower() and not onedrive_installed()
            and os.path.isdir(plain_pictures)):
        pictures = plain_pictures
    desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    for folder in (pictures, plain_pictures, desktop, os.path.join(home, "Desktop")):
        if folder and os.path.isdir(folder):
            return os.path.normpath(folder)
    return home


def settings_folder() -> str:
    return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), TITLE)


def open_updates_page(parent):
    """Opens UPDATES_PAGE in the web browser, or says where to go when that can't be done."""
    if not QDesktopServices.openUrl(QUrl(UPDATES_PAGE)):
        QMessageBox.information(parent, TITLE, "The web browser could not be opened. To check "
                                f"for a newer version, go to:\n\n{UPDATES_PAGE}")


def add_updates_button(window):
    """A "Check for updates" button at the top right, on a thin bar (not in a menu bar's
    corner, where screen readers can't see it). Returns the button."""
    button = QPushButton("Check for updates")
    button.setToolTip("Open the web page with the newest version of this program and the others")
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.clicked.connect(lambda: open_updates_page(window))
    bar = QToolBar("Updates bar")
    bar.setObjectName("updates_bar")
    bar.setMovable(False)
    bar.setFloatable(False)
    bar.toggleViewAction().setVisible(False)
    gap = QWidget()
    gap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    bar.addWidget(gap)
    bar.addWidget(button)
    window.addToolBar(Qt.ToolBarArea.TopToolBarArea, bar)
    window.updates_bar = bar
    return button


def first_size(window, width, height):
    """The first time it opens: width x height, but smaller on a small screen, and in its
    middle, so no part is under the taskbar (a 1366 x 768 laptop has 728 pixels above it)."""
    screen = window.screen()
    if screen is None:
        window.resize(width, height)
        return
    room = screen.availableGeometry()
    width = min(width, room.width() - 16)
    height = min(height, room.height() - 40)
    window.resize(width, height)
    width, height = window.width(), window.height()
    window.move(room.x() + max(0, (room.width() - width - 16) // 2),
                room.y() + max(0, (room.height() - height - 40) // 2))


def short(path: str) -> str:
    return os.path.basename(path)


def song_words(details: dict[str, str]) -> str:
    """What the picture area says for a song: its details and what to do."""
    lines = [f"{label}:  {details[key]}" for key, label in
             (("title", "Title"), ("artist", "Artist"), ("album", "Album")) if details.get(key)]
    return ("Music\n\n" + ("\n".join(lines) or "(no song details inside it yet)") +
            "\n\nSay the new song title, then Done. The file's name stays as it is."
            "\nSay Sound on to hear it.")


def recently_renamed(entries: list[dict], count: int = 3, look_back: int = 300) -> list[str]:
    """Lines for "Just renamed", newest first: each file once, from its first name to its
    newest one, even when it was renamed several times; a many-names change as its note;
    a song's new title (its newest one)."""
    shown: list[dict] = []
    by_name: dict[str, dict] = {}          # a shown file's earlier name -> its line
    titled: set[str] = set()               # songs whose newest title is already shown
    for entry in reversed(entries[-look_back:]):
        title = entry.get("title")
        if title:
            song = os.path.normcase(title["path"])
            if song not in titled and len(shown) < count:
                shown.append({"note": f"{short(title['path'])}:  title  →  {title['new']}"})
            titled.add(song)
            continue
        if not entry.get("pairs"):
            continue
        if entry.get("note"):
            if len(shown) < count:
                shown.append({"note": entry["note"]})
            continue
        old, new = entry["pairs"][0]["old"], entry["pairs"][0]["new"]
        line = by_name.pop(os.path.normcase(new), None)
        if line is not None:                   # renamed again later: start from this name
            line["from"] = old
        elif len(shown) < count:
            line = {"from": old, "to": new}
            shown.append(line)
        else:
            continue
        by_name[os.path.normcase(old)] = line
    return [line.get("note") or f"{short(line['from'])}  →  {short(line['to'])}"
            for line in shown]


# ------------------------------------------------------------------ download window

class DownloadWindow(QDialog):
    """Shows the speech reader's download, with a Stop button. The work runs in a thread."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(f"{TITLE} - getting the speech reader")
        self.setModal(True)
        self.words = QLabel("Starting the download...")
        self.words.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setMinimumHeight(48)
        self.stop_button.clicked.connect(self._stop)
        layout = QVBoxLayout(self)
        layout.addWidget(self.words)
        layout.addWidget(self.bar)
        layout.addWidget(self.stop_button)
        self.resize(560, 180)
        self.stopping = False
        self.state = ("Starting", 0, 1)
        self.result: str | None = None
        self.problem: str | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self._update)

    def _stop(self):
        self.stopping = True
        self.stop_button.setText("Stopping...")

    def _progress(self, what, done, total):
        self.state = (what, done, total)
        return not self.stopping

    def _work(self):
        try:
            self.result = vs.download_model(self._progress)
        except vs.Stopped:
            self.problem = "stopped"
        except vs.DownloadProblem as problem:
            self.problem = str(problem)
        except Exception as error:      # shown, never lost
            self.problem = f"The download failed: {error}"

    def _update(self):
        what, done, total = self.state
        self.bar.setValue(int(1000 * done / total) if total else 0)
        if what == "Downloading":
            self.words.setText(f"Downloading the speech reader: {done / 1e6:,.0f} of "
                               f"{total / 1e6:,.0f} MB. This happens only once.")
        elif what == "Unpacking":
            self.words.setText("Unpacking it (about a minute)...")
        if not self.thread.is_alive():
            self.timer.stop()
            self.accept() if self.result else self.reject()

    def run(self) -> tuple[str | None, str | None]:
        """Returns (folder, None) when done, or (None, why not)."""
        self.thread = threading.Thread(target=self._work, name="download", daemon=True)
        self.thread.start()
        self.timer.start()
        self.exec()
        while self.thread.is_alive():   # closed with the X: stop and wait for it
            self.stopping = True
            self.thread.join(0.2)
        return self.result, (None if self.result else self.problem or "stopped")


# ------------------------------------------------------------------ change in many names

CANCEL_WORDS = {"cancel", "never mind", "nevermind", "close", "close it", "stop", "quit", "exit",
                "goodbye", "good bye", "bye"}


class ChangeDialog(QDialog):
    """Change a word (or a code like 05V1) in the names of many files at once.
    Everything said while it is open comes here: "change 05V1 to 03AL", or first the
    words to change and then what they become; "Done" changes the ticked files."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.paths: list[str] = []
        self.last_field = None
        self.setWindowTitle(f"{TITLE} - change a word in many names")
        self.setModal(True)
        base = QApplication.font().pointSizeF() or 10.0

        def font(scale, bold=False):
            f = QFont(QApplication.font())
            f.setPointSizeF(base * scale)
            f.setBold(bold)
            return f

        how = QLabel("Say:  change zero five V one to oh three A L\n"
                     "or say what to change, pause, then what it becomes. "
                     "Then say Done (or Cancel).")
        how.setWordWrap(True)
        how.setFont(font(1.0, True))
        self.find = QLineEdit()
        self.replace = QLineEdit()
        for box, hint in ((self.find, "What to change, like 05V1"),
                          (self.replace, "What it becomes, like 03AL")):
            box.setFont(font(1.5))
            box.setPlaceholderText(hint)
            box.setStyleSheet("QLineEdit { color: black; background: white; "
                              "border: 2px solid #444; padding: 4px; }")
            box.textChanged.connect(self.refresh)
        boxes = QGridLayout()
        for row, (label, box) in enumerate((("Change:", self.find), ("To:", self.replace))):
            words = QLabel(label)
            words.setFont(font(1.2, True))
            boxes.addWidget(words, row, 0)
            boxes.addWidget(box, row, 1)
        self.files = QListWidget()
        self.files.setFont(font(1.0))
        self.files.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.files.itemChanged.connect(lambda _: self._note())
        self.files.itemClicked.connect(self._toggle)     # a click anywhere on the row
        self.last_toggle = 0.0

        def button(text, slot, height, bold=False):
            b = QPushButton(text)
            b.setMinimumHeight(height)
            b.setFont(font(1.1 if bold else 1.0, bold))
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(slot)
            return b

        self.tick_all = button("Tick all", lambda: self._tick(True), 44)
        self.untick_all = button("Untick all", lambda: self._tick(False), 44)
        self.go_button = button("Change them", self.go, 64, bold=True)
        self.cancel_button = button("Cancel", self.reject, 64)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setFont(font(1.05, True))
        ticks = QHBoxLayout()
        ticks.addWidget(self.tick_all)
        ticks.addWidget(self.untick_all)
        ticks.addStretch(1)
        actions = QHBoxLayout()
        actions.addWidget(self.go_button, 2)
        actions.addWidget(self.cancel_button, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(how)
        layout.addLayout(boxes)
        files_label = QLabel("Files in this folder that have it (untick any to leave alone):")
        files_label.setFont(font(1.0, True))
        layout.addWidget(files_label)
        layout.addWidget(self.files, 1)
        layout.addLayout(ticks)
        layout.addWidget(self.note)
        layout.addLayout(actions)
        self.resize(820, 600)

    def start(self, paths: list[str], find: str = "", replace: str = "") -> None:
        self.paths = list(paths)
        self.find.setText(find)
        self.replace.setText(replace)
        self.last_field = self.replace if replace else (self.find if find else None)
        self.refresh()
        self.show()
        self.raise_()

    def refresh(self) -> None:
        find, replace = self.find.text(), self.replace.text()
        self.files.blockSignals(True)
        self.files.clear()
        if find.strip():
            pattern = re.compile(re.escape(find), re.IGNORECASE)
            for path in self.paths:
                stem, end = os.path.splitext(os.path.basename(path))
                if not pattern.search(stem):
                    continue
                new = vw.safe_name(pattern.sub(lambda _: replace, stem)) or "(no name left)"
                item = QListWidgetItem(f"{short(path)}  \u2192  {new}{end}")
                # The tick shows, but only _toggle changes it: the whole row is the target,
                # not the small box (and a bounce can't undo the click).
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                item.setData(Qt.ItemDataRole.UserRole, path)
                self.files.addItem(item)
        self.files.blockSignals(False)
        self._note()

    def _toggle(self, item) -> None:
        now = time.monotonic()
        if now - self.last_toggle < CLICK_BOUNCE_S:
            return
        self.last_toggle = now
        item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked
                           else Qt.CheckState.Checked)

    def _tick(self, on: bool) -> None:
        for row in range(self.files.count()):
            self.files.item(row).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self._note()

    def ticked(self) -> list[str]:
        return [self.files.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.files.count())
                if self.files.item(row).checkState() == Qt.CheckState.Checked]

    def ticked_count(self) -> int:
        return len(self.ticked())

    def _note(self, text: str = "", problem: bool = False) -> None:
        if not text:
            find = self.find.text()
            if not find.strip():
                text = "Say what to change."
            elif not self.files.count():
                text, problem = f"No file in this folder has \u201c{find}\u201d in its name.", True
            else:
                text = (f"{self.ticked_count()} of {self.files.count()} ticked. Say Done or click "
                        "Change them.")
        self.note.setText(text)
        self.note.setStyleSheet("color: #a00000;" if problem else "color: black;")

    def hear(self, text: str) -> None:
        """A piece of speech said while this window is open."""
        request = vw.change_request(text)
        command = vw.command_in(text)
        said = vw.plain(text)
        if request:
            self.find.setText(request[0])
            self.replace.setText(request[1])
            self.last_field = self.replace
        elif command == "done":
            self.go()
        elif said in CANCEL_WORDS:
            self.reject()
        elif command == "clear":
            self.find.clear()
            self.replace.clear()
            self.last_field = None
        elif command == "scratch":
            if self.last_field is not None:
                self.last_field.clear()
                self.last_field = self.find if self.last_field is self.replace else None
        else:
            words = vw.codes_from_speech(vw.tidy_piece(vw.without_quote_words(text), []))
            if not words:                       # only "in quotes" or the like was said
                return
            if not self.find.text():
                self.find.setText(words)
                self.last_field = self.find
            else:
                self.replace.setText(words)
                self.last_field = self.replace

    def go(self) -> None:
        if not self.find.text().strip():
            self._note("Say what to change first.", problem=True)
            return
        paths = self.ticked()
        if not paths:
            self._note("No file is ticked: nothing to change." if self.files.count()
                       else f"No file in this folder has \u201c{self.find.text()}\u201d "
                            "in its name.", problem=True)
            return
        problem = self.window.change_many(paths, self.find.text(), self.replace.text())
        if problem:
            self._note(problem, problem=True)
        else:
            self.accept()


# ------------------------------------------------------------------ main window

class MainWindow(QMainWindow):

    def __init__(self, settings: QSettings, history: vf.History, fixes_path: str,
                 listener_factory=None):
        super().__init__()
        self.settings = settings
        self.history = history
        # "Just renamed" shows only what is renamed from now on; the saved list stays,
        # so Undo still works on renames from earlier runs.
        self.shown_from = len(history.entries)
        self.fixes_path = fixes_path
        self.fixes = vw.load_fixes(fixes_path)
        self.fixes_stamp = self._stamp()
        self.listener_factory = listener_factory or (lambda folder: vs.Listener(folder, self))
        self.listener = None
        self.want_listening = True       # start listening as soon as a file is picked
        self.files: list[str] = []
        self.index = -1
        self.before_pieces: list[str] = []   # the name box before each piece, for Scratch that
        self.box_shows_current = False       # the box holds the name Undo put back
        self.sound_playing = False
        self.last_click = 0.0
        self.change_dialog: ChangeDialog | None = None
        chosen_order = self.settings.value("order", vf.DEFAULT_ORDER)
        self.order = chosen_order if chosen_order in vf.ORDERS else vf.DEFAULT_ORDER
        self.setWindowTitle(TITLE)
        self._build()
        self.show_nothing()

    # --- building the window
    def roomy(self) -> bool:
        """Room for the biggest buttons (on a 1366 x 768 laptop they are a little smaller)."""
        screen = self.screen() or QApplication.primaryScreen()
        return screen is None or screen.availableGeometry().height() >= 860

    def _build(self):
        add_updates_button(self)
        roomy = self.roomy()
        big_height, small_height = (76, 60) if roomy else (48, 40)
        gap = 9 if roomy else 5                 # inside the numbered boxes
        base = QApplication.font().pointSizeF()
        if base <= 0:
            base = 10.0

        def font(scale, bold=False):
            f = QFont(QApplication.font())
            f.setPointSizeF(base * scale)
            f.setBold(bold)
            return f

        def button(text, slot, height, tip, bold=False, scale=1.05):
            b = QPushButton(text)
            b.setMinimumHeight(height)
            b.setFont(font(scale, bold))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)    # Enter in the name box stays Done
            b.clicked.connect(lambda: self._clicked(slot))
            return b

        # Left: the picture or video, its name, and the words that can be said.
        self.picture = PictureView()
        self.picture.clicked.connect(self._picture_clicked)
        if not roomy:                           # a 1366 x 768 laptop: a smaller picture
            self.picture.setMinimumSize(200, 130)
        self.video = QVideoWidget()
        self.video.setStyleSheet("background: black;")
        self.preview = QStackedWidget()
        self.preview.addWidget(self.picture)
        self.preview.addWidget(self.video)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setMuted(True)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._video_error)
        self.caption = QLabel("")
        self.caption.setFont(font(1.25, True))
        self.caption.setWordWrap(True)
        say_rows = [("Done (or Next)", "rename, then next"), ("Skip", "leave it, go on"),
                    ("Back", "go back one"), ("Scratch that", "take back the last piece"),
                    ("Clear", "empty the name box"), ("Undo", "put the last name back"),
                    ("Sound on / off", "hear a video or song"),
                    ("Change ABC to XYZ", "in multiple file names"),
                    ("The word done", "puts “done” in the name"),
                    ("Quit (or Exit, Goodbye)", "close the program")]
        self.say_these = QLabel("<table cellspacing='0' cellpadding='1'>" + "".join(
            f"<tr><td><b>{said}</b>&nbsp;&nbsp;</td><td>{meaning}</td></tr>"
            for said, meaning in say_rows) + "</table>")
        self.say_these.setFont(font(0.95))
        self.say_these.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        say_group = QGroupBox("You can say (each on its own, after a pause)")
        QVBoxLayout(say_group).addWidget(self.say_these)

        # The last 3 renamed and the next 3 coming up, side by side.
        def three_line_list():
            box = QListWidget()
            box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            box.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            box.setTextElideMode(Qt.TextElideMode.ElideMiddle)     # keep the endings in view
            box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            box.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            box.setFont(font(0.95))
            box.addItem("Sample row")           # measure a real row: Windows' look pads them
            row = box.sizeHintForRow(0)
            box.clear()
            box.setFixedHeight(row * 3 + 2 * box.frameWidth() + 4)
            return box

        self.renamed_list = three_line_list()
        self.coming_list = three_line_list()
        renamed_group = QGroupBox("Just renamed (newest first)")
        QVBoxLayout(renamed_group).addWidget(self.renamed_list)
        coming_group = QGroupBox("Coming up next")
        QVBoxLayout(coming_group).addWidget(self.coming_list)
        stacked = QVBoxLayout()                 # just renamed above coming up
        stacked.addWidget(renamed_group)
        stacked.addWidget(coming_group)
        lists_row = QHBoxLayout()               # what can be said on the left, the lists right
        lists_row.addWidget(say_group, 1)
        lists_row.addLayout(stacked, 1)

        # How spoken dates are written.
        self.date_style = QComboBox()
        for key, label in vd.STYLES.items():
            self.date_style.addItem(label, key)
        chosen = self.settings.value("date_style", vd.DEFAULT_STYLE)
        self.date_style.setCurrentIndex(max(0, self.date_style.findData(chosen)))
        tools_height = 36           # the two bottom rows: compact, so the picture gets the room
        self.date_style.setFixedHeight(tools_height)
        self.date_style.setToolTip("How a date you say is written in the name")
        self.date_first = QCheckBox("Prefix date before description")
        self.date_first.setChecked(str(self.settings.value("date_first", "true")).lower() == "true")
        self.date_style.currentIndexChanged.connect(self._date_choice_changed)
        self.date_first.toggled.connect(self._date_choice_changed)
        # "&&" shows one "&" (a single "&" would underline the next letter instead).
        self.fixes_button = button("See && Add to Word Variations", self.open_fixes,
                                   tools_height,
                                   "Spellings the program fixes, like rip rap -> riprap")
        # Under the dates, not in "4. More": its long words made the right side too wide,
        # and a row of its own there made it too tall for a 1366 x 768 laptop.
        self.change_button = button("Enter text to change in multiple file names",
                                    self.open_change, tools_height,
                                    "Like ABC to XYZ in every file name that has it")
        for compact in (self.fixes_button, self.change_button):
            compact.setFixedHeight(tools_height)
        dates_row = QHBoxLayout()
        dates_label = QLabel("Write dates as:")
        dates_label.setFont(font(1.0, True))
        dates_row.addWidget(dates_label)
        dates_row.addWidget(self.date_style)
        dates_row.addWidget(self.fixes_button)
        dates_row.addStretch(1)
        first_row = QHBoxLayout()
        first_row.addWidget(self.date_first)
        first_row.addSpacing(24)
        first_row.addWidget(self.change_button)
        first_row.addStretch(1)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 8, 4, 8)
        left_layout.addWidget(self.preview, 1)
        left_layout.addWidget(self.caption)
        left_layout.addLayout(lists_row)
        tools = QVBoxLayout()
        tools.setSpacing(4)
        tools.addLayout(dates_row)
        tools.addLayout(first_row)
        left_layout.addLayout(tools)

        # Right: what is being named, the new name, what was heard, and the steps.
        self.now_naming = QLabel("")
        self.now_naming.setFont(font(1.05, True))
        self.now_naming.setWordWrap(True)
        self.also = QLabel("")
        self.also.setWordWrap(True)
        self.name_box = QLineEdit()
        self.name_box.setFont(font(1.75 if roomy else 1.45))
        self.name_box.setPlaceholderText("The new name appears here")
        self.name_box.setStyleSheet("QLineEdit { color: black; background: white; "
                                    "border: 2px solid #444; padding: 6px; }")
        self.name_box.setAccessibleName("New name")
        self.name_box.returnPressed.connect(self.done)
        # Typing changes the box itself, so it no longer just shows the name Undo put back.
        self.name_box.textEdited.connect(lambda _text: setattr(self, "box_shows_current", False))
        self.heard = QLabel("Heard: nothing yet")
        self.heard.setFont(font(1.0))
        self.heard.setWordWrap(True)
        self.status = QLabel("")
        self.status.setFont(font(1.05, True))
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(int(base * (4.2 if roomy else 2.2)))
        self.status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        group1 = QGroupBox("1. Pick the first file")
        self.pick_button = button("Pick a file...", self.pick_file, small_height,
                                  "Choose the first file; the others in its folder follow")
        QVBoxLayout(group1).addWidget(self.pick_button)

        group2 = QGroupBox("2. Say the name")
        self.listen_button = button("Start listening", self.toggle_listening, big_height,
                                    "Turn the microphone on or off", bold=True, scale=1.2)
        self.scratch_button = button("Scratch that", self.scratch, small_height,
                                     "Take back the last piece added to the name")
        self.clear_button = button("Clear", self.clear, small_height, "Empty the name box")
        g2 = QGridLayout(group2)
        g2.addWidget(self.listen_button, 0, 0, 1, 2)
        g2.addWidget(self.scratch_button, 1, 0)
        g2.addWidget(self.clear_button, 1, 1)

        group3 = QGroupBox("3. Save it")
        self.done_button = button("Done: rename, then next", self.done, big_height,
                                  "Give this file the name in the box, then open the next one",
                                  bold=True, scale=1.2)
        self.skip_button = button("Skip", self.skip, small_height,
                                  "Leave this one as it is and go to the next")
        self.back_button = button("Back", self.back, small_height, "Go back one")
        self.undo_button = button("Undo", self.undo, small_height,
                                  "Put the last new name back to the old one")
        g3 = QGridLayout(group3)
        g3.addWidget(self.done_button, 0, 0, 1, 3)
        g3.addWidget(self.skip_button, 1, 0)
        g3.addWidget(self.back_button, 1, 1)
        g3.addWidget(self.undo_button, 1, 2)

        group4 = QGroupBox("4. More")
        self.sound_button = button("Sound on", self.toggle_sound, small_height,
                                   "Hear this video or song (listening for names pauses meanwhile)")
        self.quit_button = button("Quit", self.close, small_height, "Close the program")
        g4 = QGridLayout(group4)        # the word variations and change buttons are on the left
        g4.addWidget(self.sound_button, 0, 0)
        g4.addWidget(self.quit_button, 0, 1)
        for group in (group1, group2, group3, group4):
            group.setFont(font(1.0, True))
            group.layout().setContentsMargins(gap, gap, gap, gap)
            group.layout().setSpacing(gap)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 8, 8, 8)
        right_layout.setSpacing(gap)
        right_layout.addWidget(self.now_naming)
        right_layout.addWidget(self.also)
        right_layout.addWidget(self.name_box)
        right_layout.addWidget(self.heard)
        right_layout.addWidget(self.status)
        for group in (group1, group2, group3, group4):
            right_layout.addWidget(group)
        right_layout.addStretch(1)
        scroll = QScrollArea()          # a safety net for very small screens
        scroll.setWidget(right)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumWidth(460)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(left)
        split.addWidget(scroll)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)
        self.split = split
        self.right_panel = right
        self.left_panel = left

    # --- feedback
    def say(self, text: str, problem: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #a00000;" if problem else "color: black;")

    def _picture_clicked(self) -> None:
        if self.index < 0:              # the empty teal area: say where to go
            self.say("Click  1. Pick a file...  on the right to choose the first one.")

    def _clicked(self, slot):
        """Every button goes through here: a second click right after the first (a hand
        that shakes) is ignored."""
        now = time.monotonic()
        if now - self.last_click < CLICK_BOUNCE_S:
            return
        self.last_click = now
        slot()

    # --- speech reader
    def prepare_speech(self) -> None:
        """Start loading the speech reader; offer the download if it isn't here yet."""
        folder = vs.model_folder()
        if folder:
            self._start_listener(folder)
        else:
            self.offer_download()

    def offer_download(self) -> None:
        answer = QMessageBox.question(
            self, TITLE,
            "To understand speech, the Voice Photo-Vid Renamer needs its speech reader: a one-time "
            f"download of about {vs.DOWNLOAD_MB} MB (NVIDIA's free Parakeet reader). After "
            "that it works without the internet, and nothing you say leaves this PC.\n\n"
            "Download it now?")
        if answer != QMessageBox.StandardButton.Yes:
            self.say("Without the speech reader you can still type names in the box. Click "
                     "Start listening when you want to download it.")
            return
        folder, problem = DownloadWindow(self).run()
        if folder:
            self._start_listener(folder)
        elif problem == "stopped":
            self.say("The download was stopped. Click Start listening to try again.")
        else:
            QMessageBox.warning(self, TITLE, problem)
            self.say("The speech reader isn't here yet. Click Start listening to try again.",
                     problem=True)

    def _start_listener(self, folder: str) -> None:
        self.listener = self.listener_factory(folder)
        self.listener.piece.connect(self.on_piece)
        self.listener.hearing.connect(self._hearing)
        self.listener.mic_problem.connect(self._mic_problem)
        self.listener.ready.connect(self._speech_ready)
        self.listener.failed.connect(self._speech_failed)
        self.listener.load()
        self.say("Getting the speech reader ready (a few seconds)...")

    def _speech_ready(self) -> None:
        if self.index >= 0 and self.want_listening:
            self.set_listening(True)
        elif self.index < 0:
            self.say("Ready. Click 1. Pick a file... to choose the first one.")

    def _speech_failed(self, why: str) -> None:
        self.set_listening(False)
        QMessageBox.warning(self, TITLE, why + "\n\nYou can still type names in the box.")
        self.say("The speech reader isn't working. You can still type names.", problem=True)

    def _mic_problem(self, why: str) -> None:
        self.set_listening(False)
        QMessageBox.warning(self, TITLE, why)
        self.say("Not listening: the microphone isn't sending any sound.", problem=True)

    def _hearing(self, speaking: bool) -> None:
        if speaking:
            self.heard.setText("Hearing you...")

    def set_listening(self, on: bool) -> None:
        if self.listener is None or not self.listener.is_ready():
            on = False
        elif self.listener.set_listening(on) != on:
            on = False
        self.listen_button.setText("Stop listening" if on else "Start listening")
        if on:
            self.say(f"Listening. Say {self._what_to_say()}; pause; then say Done."
                     if self.index >= 0
                     else "Listening. Click 1. Pick a file... to choose the first file.")

    def _what_to_say(self) -> str:
        """A song gets a title; everything else a name."""
        music = self.index >= 0 and vf.is_music(self.files[self.index])
        return "the song title" if music else "the name"

    def is_listening(self) -> bool:
        return bool(self.listener and self.listener.listening)

    def toggle_listening(self) -> None:
        if self.listener is None:
            self.offer_download()
            if self.listener is not None:
                self.want_listening = True
            return
        if not self.listener.is_ready():
            self.say("The speech reader is still getting ready. It starts listening by itself.")
            self.want_listening = True
            return
        on = not self.is_listening()
        self.want_listening = on
        self.set_listening(on)
        if not on:
            self.say("Not listening. Click Start listening to talk again.")

    # --- what was said
    def _fresh_fixes(self) -> list[tuple[str, str]]:
        stamp = self._stamp()
        if stamp != self.fixes_stamp:
            self.fixes, self.fixes_stamp = vw.load_fixes(self.fixes_path), stamp
        return self.fixes

    def _stamp(self):
        try:
            return os.path.getmtime(self.fixes_path)
        except OSError:
            return None

    def on_piece(self, text: str) -> None:
        if vw.is_noise(text):
            return
        if self.change_dialog is not None and self.change_dialog.isVisible():
            self.heard.setText(f"Heard (for the change window): \u201c{text}\u201d")
            self.change_dialog.hear(text)
            return
        command = vw.command_in(text)
        if self.sound_playing:
            if command in ("sound_off", "quit"):
                self.heard.setText(f"Heard: “{text}”")
                self.run_command(command)
            else:
                self.heard.setText(f"Heard (not used while the sound plays): “{text}”")
            return
        self.heard.setText(f"Heard: \u201c{text}\u201d")
        word = vw.literal(text)
        request = vw.change_request(text)
        if request:
            self.open_change(*request)
        elif word:
            self.add_piece(word)
        elif command:
            self.run_command(command)
        else:
            self.add_piece(vw.codes_from_speech(vw.tidy_piece(text, self._fresh_fixes())))

    def run_command(self, command: str) -> None:
        {"done": self.done, "skip": self.skip, "next": self.next_one, "back": self.back,
         "clear": self.clear,
         "scratch": self.scratch, "undo": self.undo, "sound_on": self.sound_on,
         "sound_off": self.sound_off, "quit": self.close}[command]()

    def add_piece(self, piece: str) -> None:
        if not piece:
            return
        if self.index < 0:
            self.say("Pick the first file first: click 1. Pick a file...", problem=True)
            return
        self.before_pieces.append(self.name_box.text())
        if self.box_shows_current:      # the name put back by Undo: a new name replaces it
            self.box_shows_current = False
            text = piece
        else:
            text = vw.join_pieces(self.name_box.text(), piece)
        self.name_box.setText(self._with_dates(text))
        self.name_box.setCursorPosition(len(self.name_box.text()))
        self.say("Say more, or pause and say Done. (Scratch that takes the last piece back.)")

    # --- dates
    def _with_dates(self, text: str) -> str:
        """Spoken number words in a date become numerals, written in the chosen style."""
        return vd.format_dates(vd.numbers_from_words(text), self.date_style.currentData(),
                               self.date_first.isChecked())

    def _date_choice_changed(self, *_):
        self.settings.setValue("date_style", self.date_style.currentData())
        self.settings.setValue("date_first", "true" if self.date_first.isChecked() else "false")
        if self.name_box.text():
            self.name_box.setText(self._with_dates(self.name_box.text()))
        example = vd.format_dates("Fishing trip June 10, 1966", self.date_style.currentData(),
                                  self.date_first.isChecked())
        self.say(f"Dates will be written like this: {example}")

    # --- the two lists on the left
    def _refresh_lists(self) -> None:
        self.renamed_list.clear()
        self.shown_from = min(self.shown_from, len(self.history.entries))   # after Undo
        recent = recently_renamed(self.history.entries[self.shown_from:])
        for line in recent:
            self.renamed_list.addItem(line)
        if not recent:
            self.renamed_list.addItem("(nothing renamed yet)")
        self.coming_list.clear()
        if self.index < 0:
            self.coming_list.addItem("(pick the first file)")
            return
        upcoming = self.files[self.index + 1:self.index + 4]
        for path in upcoming:
            self.coming_list.addItem(short(path))
        if not upcoming:
            self.coming_list.addItem("(this is the last one in the folder)")

    # --- the files
    def pick_file(self) -> None:
        picked = PickerDialog(self, start_folder(), self.order).choose()
        if picked:
            path, self.order = picked
            self.settings.setValue("order", self.order)
            self.open_first(os.path.normpath(path))
        elif self.index < 0:
            self.say("No file picked. Click 1. Pick a file... to choose the first one.")

    def open_first(self, path: str) -> None:
        self.files = vf.files_from(path, self.order)
        found = [i for i, f in enumerate(self.files) if vf.same_file(f, path)]
        self.go(found[0] if found else 0)
        loading = (self.listener is not None and not self.listener.is_ready()) or (
            self.listener is None and vs.model_folder() is not None)
        if self.listener is not None and self.listener.is_ready() and self.want_listening:
            self.set_listening(True)
        elif loading:
            self.say("Getting the speech reader ready: it starts listening by itself in a few "
                     "seconds. You can type in the box meanwhile.")
        elif self.listener is None:
            self.say("You can type the name in the box. To say it, click Start listening "
                     "(the speech reader is downloaded the first time).")

    def go(self, index: int, note: str = "") -> None:
        """Show files[index], passing over any that have gone (flash drive out...)."""
        gone = []
        while 0 <= index < len(self.files) and not os.path.exists(self.files[index]):
            gone.append(short(self.files.pop(index)))
        if not self.files:
            self.show_nothing()
            self.say("The files aren't there any more (was the flash drive taken out?). "
                     "Click 1. Pick a file... to choose again.", problem=True)
            return
        index = max(0, min(index, len(self.files) - 1))
        self.index = index
        self.show_current()
        if gone:
            note = (f"{', '.join(gone)} isn't there any more, so it was passed over. " + note)
        if note:
            self.say(note, problem=bool(gone))
        elif self.is_listening():
            self.say(f"Listening. Say {self._what_to_say()}; pause; then say Done.")
        else:
            self.say(f"Type or say {self._what_to_say()}, then Done.")

    def show_nothing(self) -> None:
        self.release_video()
        self.index = -1
        self.files = []
        self.picture.show_empty()
        self.preview.setCurrentWidget(self.picture)
        self.caption.setText("")
        self.now_naming.setText("Nothing picked yet.")
        self.also.setText("")
        self.name_box.clear()
        self.before_pieces.clear()
        self._refresh_lists()

    def show_current(self) -> None:
        self.sound_off(quietly=True)
        path = self.files[self.index]
        self.name_box.clear()
        self.box_shows_current = False
        self.before_pieces.clear()
        self.caption.setText(short(path))
        music = vf.is_music(path)       # a song keeps its name; what is said is its title
        self.now_naming.setText(f"{'Song title for' if music else 'Now naming'}:  {short(path)}"
                                f"     ({self.index + 1} of {len(self.files)})")
        self.name_box.setPlaceholderText("New song title here" if music
                                         else "The new name appears here")
        others = [] if music else vf.companions(path)
        self.also.setText(("Also renamed with it, to keep them together: " +
                           ", ".join(short(p) for p in others)) if others else "")
        self._refresh_lists()
        if vf.is_video(path):
            self.preview.setCurrentWidget(self.video)
            self.player.setSource(QUrl.fromLocalFile(path))
            self.player.setLoops(QMediaPlayer.Loops.Infinite)
            self.player.play()
            return
        self.release_video()
        self.preview.setCurrentWidget(self.picture)
        if music:
            self.picture.show_words(song_words(vm.song_details(path)))
            self.player.setSource(QUrl.fromLocalFile(path))     # played only on Sound on
            return
        if not (vf.is_picture(path) or vf.is_raw(path)):
            self.picture.show_words(f"{short(path)}\n\nisn't a picture, video or song, so it "
                                    "can't be shown, but it can still be renamed.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.picture.show_image(load_picture(path))
        except Exception as error:      # damaged, empty, too big, or not really a picture
            why = ("It is too big to show (over 250 million dots)."
                   if type(error).__name__ == "DecompressionBombError" else "It may be damaged.")
            self.picture.show_words(f"Can't show this picture.\n\n{why} It can still be renamed.")
        finally:
            QApplication.restoreOverrideCursor()

    def release_video(self) -> None:
        """Windows won't rename a file that is open, so let go of the video first."""
        if self.player.source().isEmpty():
            return
        self.player.stop()
        self.player.setSource(QUrl())
        deadline = time.monotonic() + 1.5
        while (self.player.mediaStatus() != QMediaPlayer.MediaStatus.NoMedia
               and time.monotonic() < deadline):
            QApplication.processEvents()
            time.sleep(0.02)

    def _media_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.sound_playing:
            self.sound_off()

    def _video_error(self, error, text) -> None:
        if error == QMediaPlayer.Error.NoError or self.index < 0:
            return
        path = self.files[self.index]
        if not vf.same_file(self.player.source().toLocalFile() or path, path):
            return              # an old video's late message
        self.preview.setCurrentWidget(self.picture)
        if vf.is_music(path):
            self.picture.show_words(f"Can't play this song.\n\n{text}\n\n"
                                    "Its title can still be changed.")
        else:
            self.picture.show_words(f"Can't play this video.\n\n{text}\n\nIt can still be renamed.")

    def _with_retries(self, action):
        """Do action, trying again for a moment if Windows still has the file open."""
        for attempt in range(12):
            try:
                return action()
            except vf.NameProblem as problem:
                if not isinstance(problem.__cause__, PermissionError) or attempt == 11:
                    raise
            QApplication.processEvents()
            time.sleep(0.2)

    def _rename(self, pairs, note: str | None = None) -> None:
        self._with_retries(lambda: vf.do_rename(pairs, self.history, note))

    def _retitle(self, path: str, title: str) -> None:
        """A song keeps its name: what was said becomes its title inside the file."""
        self.release_video()
        try:
            changed = self._with_retries(lambda: vf.do_retitle(path, title, self.history))
        except vf.NameProblem as problem:
            self.show_current()
            self.name_box.setText(title)
            self.say(str(problem), problem=True)
            return
        self._next(f"Song title set to “{title}”." if changed
                   else "It already has that title.")

    # --- the steps
    def _need_file(self) -> bool:
        if self.index < 0:
            self.say("Pick the first file first: click 1. Pick a file...", problem=True)
            return False
        return True

    def done(self) -> None:
        if not self._need_file():
            return
        name = self.name_box.text().strip()
        if not name:
            self.say("Say the name first, then Done. (Or say Skip to leave this one as it is.)",
                     problem=True)
            return
        path = self.files[self.index]
        if vf.is_music(path):
            self._retitle(path, name)
            return
        try:
            pairs = vf.plan_rename(path, name)
        except vf.NameProblem as problem:
            self.say(str(problem), problem=True)
            return
        if not pairs:
            self._next(f"{short(path)} already has that name.")
            return
        self.release_video()
        try:
            self._rename(pairs)
        except vf.NameProblem as problem:
            self.show_current()
            self.name_box.setText(name)
            self.say(str(problem), problem=True)
            return
        new = dict(pairs).get(path, path)
        self.files[self.index] = new
        extra = len(pairs) - (1 if path in dict(pairs) else 0)
        with_it = f" (and {extra} file{'s' if extra != 1 else ''} with it)" if extra else ""
        self._next(f"Renamed to {short(new)}{with_it}.")

    def _next(self, note: str) -> None:
        if self.index + 1 < len(self.files):
            self.go(self.index + 1, note)
        else:
            self.go(self.index, note + "  That was the last one in this folder. Click 1. "
                    "Pick a file... to go on elsewhere, or say Quit.")

    def skip(self) -> None:
        if not self._need_file():
            return
        name = self.name_box.text().strip()
        if name and name != self._current_name():   # never throw away a name that was said
            # Short: a third line would push the buttons down under a shaky hand.
            self.say("There's a name in the box. Say Done to save it, or Clear, then Skip.",
                     problem=True)
            return
        self._next(f"Skipped {short(self.files[self.index])}.")

    def next_one(self) -> None:
        """Next: with a new name in the box it renames, like Done; else it goes on."""
        name = self.name_box.text().strip()
        if name and name != self._current_name():
            self.done()
        else:
            self.skip()

    def _current_name(self) -> str:
        """The file's name as it is now, without its ending; a song's title."""
        if self.index < 0:
            return ""
        path = self.files[self.index]
        if vf.is_music(path):
            return vm.song_title(path) or ""
        return os.path.splitext(os.path.basename(path))[0]

    def _show_name_in_box(self, name: str) -> None:
        """After Undo: the name (or title) as it is again, in the box, so it is plain the
        Undo finished. A name said or typed next replaces it instead of adding to it."""
        self.name_box.setText(name)
        self.name_box.selectAll()               # typing replaces it
        self.box_shows_current = True

    def back(self) -> None:
        if not self._need_file():
            return
        if self.index == 0:
            self.say("This is the first one in the folder.", problem=True)
        else:
            self.go(self.index - 1, "Went back one.")

    def clear(self) -> None:
        if not self.name_box.text():
            self.say("The name box is already empty.")
            return
        self.before_pieces.append(self.name_box.text())
        self.name_box.clear()
        self.say("Cleared. Say the name again. (Scratch that brings it back.)")

    def scratch(self) -> None:
        if not self.before_pieces:
            self.say("There is nothing to take back.", problem=True)
            return
        self.name_box.setText(self.before_pieces.pop())
        self.box_shows_current = self.name_box.text().strip() == self._current_name()
        self.say("Took the last piece back.")

    def undo(self) -> None:
        if not self.history.has_any():
            self.say("There is nothing to undo.", problem=True)
            return
        self.release_video()
        title = self.history.last_title()
        try:
            back = self.history.undo_last()
        except vf.NameProblem as problem:
            if self.index >= 0:
                self.show_current()
            self.say(str(problem), problem=True)
            return
        if title:
            self._title_put_back(title)
            return
        old_names = {os.path.normcase(now): old for now, old in back}
        changed = []
        for i, path in enumerate(self.files):
            old = old_names.get(os.path.normcase(path))
            if old:
                self.files[i] = old
                changed.append(i)
        lead = back[0][1] if back else ""
        if len(changed) > 1:            # a many-names change: stay where we were
            self.go(self.index if self.index >= 0 else changed[0],
                    f"Undo finished: {len(changed)} files have their old names back.")
        elif changed:
            target = changed[0]
            self.go(target, "Undo finished. The old name is back, shown in the box.")
            self._show_name_in_box(self._current_name())
        else:
            if self.index >= 0:
                self.show_current()
            self.say(f"Undo finished: {short(lead)} has its old name back "
                     f"(in {os.path.dirname(lead)}).")
            self._refresh_lists()

    def _title_put_back(self, title: dict) -> None:
        old = title["old"]
        said = ("Undo finished. The old title is back, shown in the box." if old
                else "Undo finished. The song has no title again, as before.")
        song = [i for i, path in enumerate(self.files) if vf.same_file(path, title["path"])]
        if song:
            self.go(song[0], said)
            if old:
                self._show_name_in_box(old)
            return
        if self.index >= 0:
            self.show_current()
        self.say(f"Undo finished: {short(title['path'])} has its old title back.")
        self._refresh_lists()

    def toggle_sound(self) -> None:
        if self.sound_playing:
            self.sound_off()
        else:
            self.sound_on()

    def sound_on(self) -> None:
        path = self.files[self.index] if self.index >= 0 else ""
        if not (vf.is_video(path) or vf.is_music(path)):
            self.say("Sound on is for videos and songs; this is neither.", problem=True)
            return
        if self.player.source().isEmpty():
            self.player.setSource(QUrl.fromLocalFile(path))
        self.sound_playing = True
        self.audio.setMuted(False)
        self.player.setLoops(1)
        self.player.setPosition(0)
        self.player.play()
        self.sound_button.setText("Sound off")
        self.say("Playing with sound. Say Sound off (or click it) to stop. Other words are not "
                 "used while it plays.")

    def sound_off(self, quietly: bool = False) -> None:
        was = self.sound_playing
        self.sound_playing = False
        self.audio.setMuted(True)
        self.sound_button.setText("Sound on")
        if was and self.index >= 0 and vf.is_video(self.files[self.index]):
            self.player.setLoops(QMediaPlayer.Loops.Infinite)
            self.player.play()
        elif was and self.index >= 0 and vf.is_music(self.files[self.index]):
            self.player.stop()
        if was and not quietly:
            self.say("Sound off. Listening for the name again.")

    def open_fixes(self) -> None:
        vw.load_fixes(self.fixes_path)          # makes the file if it isn't there yet
        try:
            os.startfile(self.fixes_path)
            self.say("Word variations opened in Notepad. Save there; used right away.")
        except OSError:
            self.say(f"The word variations are in {self.fixes_path}", problem=True)

    # --- change a word in many names
    def open_change(self, find: str = "", replace: str = "") -> None:
        if self.index < 0:
            self.say("Pick a file first: click 1. Pick a file... The change works on the "
                     "files in its folder.", problem=True)
            return
        if self.change_dialog is None:
            self.change_dialog = ChangeDialog(self)
        self.change_dialog.start(self.files, find, replace)
        self.say("The change window is open. Untick any to leave alone, then say Done "
                 "(or Cancel).")

    def change_many(self, paths: list[str], find: str, replace: str) -> str | None:
        """Change find to replace in these files' names. Returns why not, or None."""
        try:
            pairs = vf.plan_batch(paths, find, replace)
        except vf.NameProblem as problem:
            return str(problem)
        if not pairs:
            return "Nothing would change."
        leads = {os.path.normcase(p) for p in paths}
        count = sum(os.path.normcase(old) in leads for old, _ in pairs)
        note = f"{find} \u2192 {replace} in {count} name{'s' if count != 1 else ''}"
        self.release_video()
        try:
            self._rename(pairs, note)
        except vf.NameProblem as problem:
            self.show_current()
            return str(problem)
        new_names = {os.path.normcase(old): new for old, new in pairs}
        self.files = [new_names.get(os.path.normcase(p), p) for p in self.files]
        self.go(self.index, f"Changed {find} to {replace} in {count} name"
                f"{'s' if count != 1 else ''}. Say Undo to put them all back.")
        return None

    def closeEvent(self, event):
        if self.change_dialog is not None:
            self.change_dialog.close()
        if self.listener is not None:
            self.listener.close()
        self.release_video()
        event.accept()


# ------------------------------------------------------------------ start

def main():
    sys.excepthook = show_crash
    if os.name == "nt":     # its own taskbar button, not Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DJT.VoicePhotoVidRenamer")
    os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg*=false")
    app = QApplication(sys.argv)
    app.setApplicationName(TITLE)
    here = vs.program_folder()
    for icon in (os.path.join(here, "Voice Photo-Vid Renamer.ico"),
                 os.path.join(here, "Installers", "Voice Photo-Vid Renamer", "Voice Photo-Vid Renamer.ico")):
        if os.path.isfile(icon):
            app.setWindowIcon(QIcon(icon))
            break
    folder = settings_folder()
    settings = QSettings(os.path.join(folder, "settings.ini"), QSettings.Format.IniFormat)
    history = vf.History(os.path.join(folder, "history.json"))
    window = MainWindow(settings, history, os.path.join(folder, "Word fixes.txt"))
    first_size(window, 1500, 960)
    window.show()
    given = [a for a in sys.argv[1:] if os.path.isfile(a)]
    if given:
        window.open_first(os.path.abspath(given[0]))
    QTimer.singleShot(300, window.prepare_speech)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
