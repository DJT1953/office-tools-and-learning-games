"""
pdf_editor.py: Free PDF Editor and OCR

Read, clean up, search, mark up, rearrange, fill in and save PDFs. Made for big
plan sets and scanned forms.

  1. OPEN a PDF (or photos and scans, which become a PDF), or start a new one.
     Drop a file on the window, or on Run_PdfEditor.bat, to open it too.
  2. CLEAN UP SCANS: straighten, whiten, remove specks.
  3. READ TEXT: make scanned pages searchable; save the words to Word or as text.
  4. EDIT: text boxes, notes, highlights, lines, shapes, clouds, stamps,
     measurements, a signature, pictures, white-out; and whole pages: add,
     remove, rotate, move, crop, put on another size of sheet, or save some as
     a new PDF.
  5. FORMS: fill in a PDF form.
  6. FLATTEN markups and form answers into the page.
  7. SAVE a copy, or over the original, with more choices.

Everything stays on this PC. Undo takes back any step until the PDF is closed.

Requirements (one-time): PyMuPDF, PySide6, RapidOCR with ONNX Runtime, OpenCV,
numpy, Pillow and python-docx; this offers to install whatever the running Python
lacks. RapidOCR fetches its reading files (about 30 MB) the first time it reads.

Free software: you can share and change it under the GNU Affero General Public
License, version 3 (AGPL-3.0, in licenses\\AGPL-3.0.txt), the license of PyMuPDF,
which it uses. It comes with no warranty.
"""
import sys

sys.dont_write_bytecode = True

import ctypes
import importlib.util
import multiprocessing
import os
import site
import subprocess
import traceback

TITLE = "Free PDF Editor and OCR"
VERSION = "1.1.0"      # the Setup's AppVersion must match (test_the_version_matches_the_setup)
# The "Check for updates" button opens this page, which has the newest version of every program.
UPDATES_PAGE = "https://djt1953.github.io/office-tools-and-learning-games/"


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
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    message = "Something went wrong:\n\n" + text[-1500:]
    qt_widgets = sys.modules.get("PySide6.QtWidgets")
    if qt_widgets and qt_widgets.QApplication.instance():
        qt_widgets.QMessageBox.critical(None, TITLE, message)
    else:
        tk_message("showerror", message)


# module to look for: (what pip installs, what it is for, download size in MB)
NEEDS = {
    "pymupdf": ("pymupdf>=2.1", "PyMuPDF, which opens and saves the PDFs", 20),
    "PySide6.QtWidgets": ("pyside6>=6.10", "PySide6, which shows the window", 150),
    "rapidocr": ("rapidocr>=3.10", "RapidOCR, which reads scanned words", 30),
    "onnxruntime": ("onnxruntime", "ONNX Runtime, which RapidOCR runs on", 15),
    "cv2": ("opencv-python-headless", "OpenCV, which straightens and whitens scans", 40),
    "numpy": ("numpy", "numpy, which handles the page pictures", 13),
    "PIL": ("pillow", "Pillow, which opens photos", 7),
    "docx": ("python-docx", "python-docx, which writes Word files", 1),
}


# The Pythons every add-on above installs on: ONNX Runtime and pyclipper (which RapidOCR needs)
# have no copy for 3.15 yet, and PyMuPDF and ONNX Runtime none for 3.10. Run_PdfEditor.bat
# keeps to the same range.
PYTHONS = ((3, 11), (3, 14))


def python_problem(version=None):
    """Why this Python can't get the add-ons, in words for the user, or "" when it can."""
    version = tuple(version or sys.version_info[:2])
    oldest, newest = PYTHONS
    if oldest <= version <= newest:
        return ""
    return (f"This copy of Python ({'.'.join(map(str, version))}) is "
            f"{'too old' if version < oldest else 'too new'} for some of the parts {TITLE} "
            f"needs: they install on Python {oldest[0]}.{oldest[1]} to {newest[0]}.{newest[1]}."
            f"\n\nPlease start it by double-clicking Run_PdfEditor.bat. It uses Python 3.14, the "
            f"version {TITLE} is tested with, and adds it if this PC doesn't have it.")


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
    problem = python_problem()
    if problem:                 # pip would fail partway through a long download
        tk_message("showerror", problem)
        sys.exit()
    names = "\n".join(f"  - {what}" for _, what, _ in missing)
    size = sum(mb for *_, mb in missing)
    if not tk_message("askyesno",
                      f"This copy of Python ({sys.version.split()[0]}) still needs:\n\n{names}"
                      f"\n\nDownload and install now? This only happens once. It is about "
                      f"{size} MB, so it can take a few minutes; a window shows the progress."):
        sys.exit()
    command = [sys.executable, "-m", "pip", "install", *(pip for pip, _, _ in missing)]
    flags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0   # show pip's progress
    if subprocess.run(command, creationflags=flags, check=False).returncode:
        raise RuntimeError("Could not install what is missing. Check the internet connection "
                           "and try again.")
    site.addsitedir(site.getusersitepackages())   # a first install may have just made it
    importlib.invalidate_caches()


def main(argv):
    """Open the window, with the file in argv[1] (dropped on the start file) if there is one."""
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    if os.name == "nt":     # its own taskbar button, not Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DJT.PdfEditor")
    app = QApplication(argv)
    app.setApplicationName(TITLE)
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)     # black on light, whatever Windows has
    here = os.path.dirname(os.path.abspath(__file__))     # in the built .exe: where its parts are
    for folder in (here, os.path.join(here, "Installers", TITLE)):
        icon = os.path.join(folder, f"{TITLE}.ico")
        if os.path.isfile(icon):
            app.setWindowIcon(QIcon(icon))
            break

    from pdf_editor_window import MainWindow
    window = MainWindow(version=VERSION, updates_page=UPDATES_PAGE)
    window.first_size()
    window.show()
    given = [os.path.abspath(name) for name in argv[1:] if os.path.isfile(name)]
    QTimer.singleShot(0, lambda: window.start(given))
    return app.exec()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.excepthook = show_crash
    install_missing()
    sys.exit(main(sys.argv))
