"""
voice_renamer_speech.py

Listening for the Voice Photo-Vid Renamer: the microphone, cutting the sound into pieces at
the pauses, and reading each piece into words. Everything runs on this PC; nothing
is sent anywhere.

  Reader  - NVIDIA's Parakeet TDT 0.6B v2 speech reader (English), through sherpa-onnx.
  Cutter  - the Silero pause detector, which finds where speech starts and stops.
  Listener - takes sound from the microphone (through Qt), and gives each piece heard
            as text, from a worker thread so the window never freezes.

The speech reader is a one-time 480 MB download (download_model), checked against
the SHA-256 published with it, and kept in %LOCALAPPDATA%\\Voice Photo-Vid Renamer\\speech.
A "speech" folder next to the program is used first, for a copy that brings it along.
"""

import hashlib
import os
import queue
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.request
from typing import Callable

import numpy as np

RATE = 16000                            # samples a second the speech reader wants
MODEL_NAME = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
MODEL_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
VAD_FILE = "silero_vad.onnx"
_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
# (address, SHA-256, size in bytes, is it a .tar.bz2 to unpack). The SHA-256 values are
# the ones GitHub publishes for these files (checked 2026-11-27).
DOWNLOADS = [
    (_BASE + MODEL_NAME + ".tar.bz2",
     "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714", 482440461, True),
    (_BASE + VAD_FILE,
     "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6", 643854, False),
]
DOWNLOAD_MB = round(sum(size for _, _, size, _ in DOWNLOADS) / 1_000_000)
UNKNOWN_CERTIFICATE = 20                # OpenSSL's number for it
ROOM_NEEDED = 1_300_000_000             # the download and its unpacked files, side by side

PAUSE_SECONDS = 0.8                     # a pause this long ends a piece
# The pause detector starts a piece ~0.2 s late and ends it before a last "t" or "k" is
# out, so this much of the sound around it is added back (best of four tried, 2026-11-27).
LEAD_IN = int(0.45 * RATE)
END_EXTRA = int(0.3 * RATE)
TAIL = np.zeros(int(0.2 * RATE), np.float32)   # the reader needs a moment after the last word
KEEP = 30 * RATE                        # recent sound kept, to add the lead-in back
SILENT_MIC_SECONDS = 3

SILENT_MIC_TEXT = (
    "Nothing is coming from the microphone.\n\n"
    "Check that it is plugged in and switched on (some have a mute button or a light).\n\n"
    "If it is, Windows may be blocking it: open Start > Settings > Privacy & security > "
    "Microphone, and turn on \"Microphone access\" and \"Let desktop apps access your "
    "microphone\". Then click Start listening again.")
NO_MIC_TEXT = ("Windows doesn't show any microphone on this PC. Plug one in (a headset or a "
               "webcam with a microphone works), then click Start listening again.")


class DownloadProblem(Exception):
    """The download failed; the message says why in plain words."""


class Stopped(Exception):
    """The person stopped the download."""


# ------------------------------------------------------------------ where it lives

def program_folder() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def data_folder() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Voice Photo-Vid Renamer", "speech")


def complete(folder: str) -> bool:
    """True when the folder holds the whole speech reader and the pause detector."""
    paths = [os.path.join(folder, MODEL_NAME, name) for name in MODEL_FILES]
    paths.append(os.path.join(folder, VAD_FILE))
    return all(os.path.isfile(p) and os.path.getsize(p) > 0 for p in paths)


def model_folder() -> str | None:
    """Where the speech reader is, or None when it hasn't been downloaded yet."""
    for folder in (os.environ.get("VOICE_RENAMER_SPEECH"),
                   os.path.join(program_folder(), "speech"), data_folder()):
        if folder and complete(folder):
            return folder
    return None


# ------------------------------------------------------------------ download

Progress = Callable[[str, int, int], bool]     # (what, done, total) -> keep going?


def open_url(request: urllib.request.Request | str, timeout: float):
    """urllib's urlopen, made to work on a new Windows too. Windows fetches a website's
    certificate the first time one of its own programs visits, and Python doesn't make it do
    that. So when the certificate is unknown, Windows' curl visits, and Python reads the list
    again. A site that still can't be trusted is refused, as before."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.URLError as error:
        if getattr(error.reason, "verify_code", None) != UNKNOWN_CERTIFICATE:
            raise
    address = request if isinstance(request, str) else request.full_url
    curl = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    try:
        subprocess.run([curl, "-q", "-sIL", "-m", "10", "-o", "NUL", address.split("?")[0]],
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:                         # an old Windows 10 without curl
        pass
    urllib.request.install_opener(urllib.request.build_opener())
    return urllib.request.urlopen(request, timeout=timeout)


def _fetch(url: str, part: str, digest: str, size: int, progress: Progress) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "Voice-Photo-Vid-Renamer/1.0"})
    checker = hashlib.sha256()
    done = 0
    try:
        with open_url(request, timeout=30) as response, open(part, "wb") as f:
            total = int(response.headers.get("Content-Length") or size)
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                checker.update(chunk)
                done += len(chunk)
                if not progress("Downloading", done, total):
                    raise Stopped()
    except Stopped:
        raise
    except (urllib.error.URLError, OSError, ValueError) as error:
        reason = getattr(error, "reason", None) or error
        raise DownloadProblem("The speech reader couldn't be downloaded. Check the internet "
                              f"connection and try again.\n\n({reason})") from error
    if checker.hexdigest() != digest:
        raise DownloadProblem("The download came out damaged (it isn't the file that was "
                              "published). Please try again.")


def _unpack(part: str, folder: str, progress: Progress) -> None:
    """Unpack into a side folder first, so a stop half-way leaves nothing that looks whole."""
    side = os.path.join(folder, "unpacking")
    shutil.rmtree(side, ignore_errors=True)
    total = os.path.getsize(part)
    with open(part, "rb") as raw, tarfile.open(fileobj=raw, mode="r:bz2") as tar:
        for member in tar:              # one pass: a .bz2 can't jump back cheaply
            if "/test_wavs" in member.name:
                continue
            tar.extract(member, side, filter="data")
            if not progress("Unpacking", raw.tell(), total):
                raise Stopped()
    final = os.path.join(folder, MODEL_NAME)
    shutil.rmtree(final, ignore_errors=True)
    os.replace(os.path.join(side, MODEL_NAME), final)
    shutil.rmtree(side, ignore_errors=True)


def download_model(progress: Progress) -> str:
    """Download and unpack the speech reader into data_folder(); returns that folder.
    progress is called often; when it returns False the download stops (Stopped)."""
    folder = data_folder()
    try:
        os.makedirs(folder, exist_ok=True)
        free = shutil.disk_usage(folder).free
    except OSError as error:
        raise DownloadProblem(f"The folder for the speech reader can't be made: {error}") from error
    if free < ROOM_NEEDED:
        raise DownloadProblem(f"The speech reader needs about {ROOM_NEEDED // 1_000_000:,} MB "
                              f"free on drive {os.path.splitdrive(folder)[0] or 'C:'}, which has "
                              f"{free // 1_000_000:,} MB. Free some room and try again.")
    for url, digest, size, unpack in DOWNLOADS:
        name = url.rsplit("/", 1)[-1]
        part = os.path.join(folder, name + ".part")
        try:
            _fetch(url, part, digest, size, progress)
            if unpack:
                _unpack(part, folder, progress)
                os.remove(part)
            else:                       # the pause detector, the only plain file
                os.replace(part, os.path.join(folder, VAD_FILE))
        except (Stopped, DownloadProblem):
            raise
        except (OSError, tarfile.TarError) as error:
            raise DownloadProblem(f"The speech reader couldn't be unpacked: {error}") from error
        finally:
            if os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass
            shutil.rmtree(os.path.join(folder, "unpacking"), ignore_errors=True)
    if not complete(folder):
        raise DownloadProblem("The speech reader's files are incomplete. Please try again.")
    return folder


# ------------------------------------------------------------------ reading speech

def _threads() -> int:
    return max(1, min(8, (os.cpu_count() or 2) // 2))


class Reader:
    """Turns a piece of speech (16 kHz numbers between -1 and 1) into words."""

    def __init__(self, folder: str):
        import sherpa_onnx
        model = os.path.join(folder, MODEL_NAME)
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=os.path.join(model, "encoder.int8.onnx"),
            decoder=os.path.join(model, "decoder.int8.onnx"),
            joiner=os.path.join(model, "joiner.int8.onnx"),
            tokens=os.path.join(model, "tokens.txt"),
            num_threads=_threads(), model_type="nemo_transducer")

    def read(self, samples: np.ndarray) -> str:
        stream = self.recognizer.create_stream()
        stream.accept_waveform(RATE, np.concatenate([np.asarray(samples, np.float32), TAIL]))
        self.recognizer.decode_stream(stream)
        return stream.result.text.strip()


class Cutter:
    """Cuts a stream of sound into pieces of speech at the pauses."""

    def __init__(self, folder: str, pause_s: float = PAUSE_SECONDS):
        import sherpa_onnx
        config = sherpa_onnx.VadModelConfig()
        config.silero_vad.model = os.path.join(folder, VAD_FILE)
        config.silero_vad.threshold = 0.5
        config.silero_vad.min_silence_duration = pause_s
        config.silero_vad.min_speech_duration = 0.15
        config.silero_vad.max_speech_duration = 20
        config.sample_rate = RATE
        self.window = config.silero_vad.window_size
        self.vad = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60)
        self.reset_buffers()

    def reset_buffers(self) -> None:
        self.left = np.zeros(0, np.float32)      # less than a window, waiting for more
        self.kept = np.zeros(0, np.float32)      # the most recent sound given to the detector
        self.kept_from = 0                       # its first sample's number

    def reset(self) -> None:
        """Forget anything half-heard (used when listening stops)."""
        self.vad.reset()
        self.reset_buffers()

    def speaking(self) -> bool:
        return bool(self.vad.is_speech_detected())

    def _keep(self, chunk: np.ndarray) -> None:
        self.kept = np.concatenate([self.kept, chunk])
        extra = len(self.kept) - KEEP
        if extra > 0:
            self.kept = self.kept[extra:]
            self.kept_from += extra

    def _take(self) -> list[np.ndarray]:
        pieces = []
        while not self.vad.empty():
            segment = self.vad.front
            end = segment.start + len(segment.samples)
            start = max(segment.start - LEAD_IN, self.kept_from)
            if end - self.kept_from <= len(self.kept):
                end = min(end + END_EXTRA, self.kept_from + len(self.kept))
                pieces.append(self.kept[start - self.kept_from:end - self.kept_from].copy())
            else:
                pieces.append(np.array(segment.samples, np.float32))
            self.vad.pop()
        return pieces

    def feed(self, samples: np.ndarray) -> list[np.ndarray]:
        """Give it more sound; returns the pieces that have finished."""
        data = np.concatenate([self.left, np.asarray(samples, np.float32)])
        usable = len(data) // self.window * self.window
        for start in range(0, usable, self.window):
            self.vad.accept_waveform(data[start:start + self.window])
        self._keep(data[:usable])
        self.left = data[usable:]
        return self._take()

    def flush(self) -> list[np.ndarray]:
        """The end of the sound: returns the last piece, if one was going on."""
        if len(self.left):
            padded = np.concatenate([self.left, np.zeros(self.window - len(self.left), np.float32)])
            self.vad.accept_waveform(padded)
            self._keep(padded)
            self.left = np.zeros(0, np.float32)
        self.vad.flush()
        return self._take()


# ------------------------------------------------------------------ the microphone

from PySide6.QtCore import QObject, QTimer, Signal                  # noqa: E402
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices, QtAudio  # noqa: E402


def loudness(samples: np.ndarray) -> float:
    """0 (silence) to 1 (very loud), on a scale that suits a level bar."""
    if not len(samples):
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    if rms <= 1e-5:
        return 0.0
    return max(0.0, min(1.0, (20 * np.log10(rms) + 60) / 54))


_SCALE = {QAudioFormat.SampleFormat.Int16: (np.int16, 32768.0),
          QAudioFormat.SampleFormat.Int32: (np.int32, 2147483648.0),
          QAudioFormat.SampleFormat.Float: (np.float32, 1.0),
          QAudioFormat.SampleFormat.UInt8: (np.uint8, 128.0)}


class Listener(QObject):
    """Listens to the microphone and gives each piece of speech heard as text.

    Signals: piece(text), level(0..1), hearing(True while someone is speaking),
    mic_problem(message), ready() when the speech reader has loaded, failed(message)."""

    piece = Signal(str)
    level = Signal(float)
    hearing = Signal(bool)
    mic_problem = Signal(str)
    ready = Signal()
    failed = Signal(str)

    def __init__(self, folder: str | None, parent: QObject | None = None):
        super().__init__(parent)
        self.folder = folder
        self.listening = False
        self._ready = False
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._source: QAudioSource | None = None
        self._device_io = None
        self._format: QAudioFormat | None = None
        self._carry = np.zeros(0, np.float32)    # odd samples left over when converting rates
        self._quiet = 0                          # samples of total silence in a row
        self._warned = False
        self._arrived = 0                        # samples since the last watchdog check
        self._dry_checks = 0
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(1000)
        self._watchdog.timeout.connect(self._check_flow)

    # --- the speech reader, in its own thread
    def load(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="speech", daemon=True)
            self._thread.start()

    def is_ready(self) -> bool:
        return self._ready

    def _work(self) -> None:
        try:
            cutter = Cutter(self.folder)
            reader = Reader(self.folder)
        except Exception as error:      # damaged files, too little memory...
            self.failed.emit(f"The speech reader couldn't start: {error}")
            return
        self._ready = True
        self.ready.emit()
        speaking = False
        while True:
            job, samples = self._jobs.get()
            if job == "stop":
                return
            if job == "reset":
                cutter.reset()
                speaking = False
                continue
            pieces = cutter.feed(samples)
            if cutter.speaking() != speaking:
                speaking = not speaking
                self.hearing.emit(speaking)
            for piece in pieces:
                try:
                    text = reader.read(piece)
                except Exception as error:
                    self.failed.emit(f"The speech reader stopped working: {error}")
                    return
                if text:
                    self.piece.emit(text)

    # --- sound coming in
    def take_audio(self, samples: np.ndarray) -> None:
        """16 kHz sound from the microphone (or a test)."""
        if not self.listening:
            return
        samples = np.asarray(samples, np.float32)
        self._arrived += len(samples)
        self.level.emit(loudness(samples))
        if len(samples) and float(np.max(np.abs(samples))) < 1e-6:     # not even hiss
            self._quiet += len(samples)
            if self._quiet >= SILENT_MIC_SECONDS * RATE and not self._warned:
                self._warned = True
                self.mic_problem.emit(SILENT_MIC_TEXT)
        else:
            self._quiet = 0
            self._warned = False
        if self._ready:
            self._jobs.put(("audio", samples))

    def _to_16k(self, raw: bytes) -> np.ndarray:
        fmt = self._format
        kind, scale = _SCALE.get(fmt.sampleFormat(), (np.int16, 32768.0))
        data = np.frombuffer(raw[:len(raw) // np.dtype(kind).itemsize * np.dtype(kind).itemsize],
                             dtype=kind).astype(np.float32)
        if kind == np.uint8:
            data -= 128.0
        data /= scale
        channels = max(1, fmt.channelCount())
        if channels > 1:
            data = data[:len(data) // channels * channels].reshape(-1, channels).mean(axis=1)
        rate = fmt.sampleRate()
        if rate == RATE:
            return data
        data = np.concatenate([self._carry, data])
        if rate % RATE == 0:                    # 32, 48, 96 kHz: average each group
            step = rate // RATE
            usable = len(data) // step * step
            self._carry = data[usable:]
            return data[:usable].reshape(-1, step).mean(axis=1)
        self._carry = np.zeros(0, np.float32)
        count = int(len(data) * RATE / rate)
        return np.interp(np.arange(count) * rate / RATE, np.arange(len(data)), data).astype(np.float32)

    def _read_mic(self) -> None:
        if self._device_io is not None:
            raw = self._device_io.readAll().data()
            if raw:
                self.take_audio(self._to_16k(bytes(raw)))

    def _check_flow(self) -> None:
        """Some blocked microphones send nothing at all instead of silence."""
        if not self.listening:
            return
        broken = self._source is not None and self._source.error() != QtAudio.Error.NoError
        if self._arrived == 0 or broken:
            self._dry_checks += 1
        else:
            self._dry_checks = 0
        self._arrived = 0
        if self._dry_checks == SILENT_MIC_SECONDS and not self._warned:
            self._warned = True
            self.mic_problem.emit(SILENT_MIC_TEXT)

    def set_listening(self, on: bool) -> bool:
        """Turn the microphone on or off. Returns whether it is now on."""
        if on == self.listening:
            return on
        if not on:
            self.listening = False
            self._watchdog.stop()
            if self._source is not None:
                self._source.stop()
                self._source.deleteLater()
            self._source = self._device_io = None
            self._jobs.put(("reset", None))
            self.hearing.emit(False)
            self.level.emit(0.0)
            return False
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            self.mic_problem.emit(NO_MIC_TEXT)
            return False
        fmt = QAudioFormat()
        fmt.setSampleRate(RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(fmt):
            fmt = device.preferredFormat()
        self._format = fmt
        self._carry = np.zeros(0, np.float32)
        self._source = QAudioSource(device, fmt, self)
        self._device_io = self._source.start()
        if self._device_io is None or self._source.error() != QtAudio.Error.NoError:
            self._source.deleteLater()
            self._source = self._device_io = None
            self.mic_problem.emit(SILENT_MIC_TEXT)
            return False
        self._device_io.readyRead.connect(self._read_mic)
        self.listening = True
        self._quiet = self._arrived = self._dry_checks = 0
        self._warned = False
        self._watchdog.start()
        return True

    def close(self) -> None:
        self.set_listening(False)
        self._jobs.put(("stop", None))
        if self._thread is not None:
            self._thread.join(timeout=3)
