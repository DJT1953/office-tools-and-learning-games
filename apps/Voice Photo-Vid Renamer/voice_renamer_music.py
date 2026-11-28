"""
voice_renamer_music.py

Song details for the Voice Photo-Vid Renamer: for a music file the spoken name becomes
the song's title inside the file (what music players and Windows Explorer show), and
the file name stays as it is (the user's choice, 2026-11-28). No Qt here, so it can be
tested on its own. Uses mutagen to read and write the details.

Each kind keeps its title in its own place: MP3, WAV and AIFF in an ID3 tag (TIT2),
M4A in an MP4 tag, WMA in its ASF header, FLAC, OGG and OPUS in Vorbis comments.
Windows Explorer reads a WAV's title from the file's INFO list instead, so a WAV gets
both. Writing details never changes the file's "date modified".
"""

import os
import struct

# Music files the program goes through: the kinds whose title it can write.
MUSIC = {".aif", ".aiff", ".flac", ".m4a", ".mp3", ".oga", ".ogg", ".opus", ".wav", ".wma"}

_CHUNK = 1024 * 1024


class SongProblem(Exception):
    """Something the person needs to know about a music file, in plain words."""


# --------------------------------------------------------------- reading the details

def _open(path: str):
    import mutagen
    try:
        song = mutagen.File(path)
    except mutagen.MutagenError as error:
        cause = error.__cause__ or error.__context__
        if isinstance(cause, OSError):          # locked, gone: Windows' own reason
            raise cause from error
        raise SongProblem(f"{os.path.basename(path)} can't be read as music; it may be "
                          "damaged.") from error
    if song is None:
        raise SongProblem(f"{os.path.basename(path)} isn't a kind of music file that can "
                          "hold a song title.")
    return song


def _kind(song) -> str:
    from mutagen.aiff import AIFF
    from mutagen.asf import ASF
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    from mutagen.wave import WAVE
    if isinstance(song, (MP3, WAVE, AIFF)):
        return "id3"
    if isinstance(song, MP4):
        return "mp4"
    if isinstance(song, ASF):
        return "asf"
    return "vorbis"             # FLAC, Ogg Vorbis, Opus


# Where each detail is kept, for each kind.
_KEYS = {
    "id3": {"title": "TIT2", "artist": "TPE1", "album": "TALB"},
    "mp4": {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb"},
    "asf": {"title": "Title", "artist": "Author", "album": "WM/AlbumTitle"},
    "vorbis": {"title": "title", "artist": "artist", "album": "album"},
}


def _text(value) -> str:
    """The words of a detail, whichever way the kind stores them."""
    if isinstance(value, list):
        value = value[0] if value else ""
    if hasattr(value, "text"):          # an ID3 frame
        value = value.text[0] if value.text else ""
    return str(getattr(value, "value", value)).strip()


def song_details(path: str) -> dict[str, str]:
    """Title, artist and album (those that are there); {} when it can't be read."""
    try:
        song = _open(path)
    except (SongProblem, OSError):
        return {}
    details = {}
    tags = song.tags
    if tags is not None:
        for detail, key in _KEYS[_kind(song)].items():
            try:
                found = tags.get(key)
            except (KeyError, ValueError):
                found = None
            words = _text(found) if found else ""
            if words:
                details[detail] = words
    if path.lower().endswith(".wav"):
        for detail, words in _wav_info(path).items():
            details.setdefault(detail, words)
    return details


def song_title(path: str) -> str | None:
    return song_details(path).get("title")


# --------------------------------------------------------------- writing the title

def set_song_title(path: str, title: str | None) -> None:
    """Write the song's title (None takes it out). Raises SongProblem when this file
    can't hold one, OSError when Windows won't let it be changed (open, read-only).
    The file's Date modified and Date created stay as they were."""
    stamp = os.stat(path)
    try:
        before = _write_tag_title(path, title)
        if path.lower().endswith(".wav"):
            try:
                _set_wav_info_title(path, title)
            except (OSError, SongProblem):
                try:                    # don't leave the two titles disagreeing
                    _write_tag_title(path, before)
                except (OSError, SongProblem):
                    pass
                raise
    finally:
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        created = getattr(stamp, "st_birthtime_ns", None)
        if created and os.stat(path).st_birthtime_ns != created:
            keep_date_created(path, created)


def _write_tag_title(path: str, title: str | None) -> str | None:
    """Write the title into the file's own tag; returns the tag's title before."""
    import mutagen
    from mutagen.id3 import TIT2
    song = _open(path)
    kind = _kind(song)
    key = _KEYS[kind]["title"]
    try:
        had_tag = song.tags is not None
        if not had_tag:
            song.add_tags()
        tags = song.tags
        found = tags.get(key)
        before = (_text(found) if found else "") or None
        if kind == "id3":
            # Keep the tag's own version: turning 2.4 into 2.3 drops a few details
            # (like sort names). A new tag is 2.3, the version Windows reads best.
            version = 4 if had_tag and tags.version >= (2, 4, 0) else 3
            if title:
                tags.setall(key, [TIT2(encoding=3, text=[title])])
            else:
                tags.delall(key)
            song.save(v2_version=version)
        else:
            if title:
                tags[key] = [title]
            elif key in tags:
                del tags[key]
            song.save()
    except mutagen.MutagenError as error:
        cause = error.__cause__ or error.__context__
        if isinstance(cause, OSError):
            raise cause from error
        raise SongProblem(f"The title of {os.path.basename(path)} couldn't be written; the "
                          "file may be damaged.") from error
    return before


def keep_date_created(path: str, created_ns: int) -> None:
    """Set a file's Date created (Windows gives a file swapped in place a new one)."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.HANDLE)
    kernel32.SetFileTime.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                                     ctypes.POINTER(wintypes.FILETIME),
                                     ctypes.POINTER(wintypes.FILETIME))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    write_attributes, share_all, open_existing = 0x0100, 0x7, 3
    handle = kernel32.CreateFileW(path, write_attributes, share_all, None, open_existing,
                                  0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return                          # best effort: the title is written either way
    try:
        ticks = created_ns // 100 + 116_444_736_000_000_000     # 100 ns since 1601
        when = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        kernel32.SetFileTime(handle, ctypes.byref(when), None, None)
    finally:
        kernel32.CloseHandle(handle)


# --------------------------------------------------------------- a WAV's INFO list

_INFO_KEYS = {b"INAM": "title", b"IART": "artist", b"IPRD": "album"}


def _wav_chunks(f, size: int) -> list[tuple[bytes, int, int]] | None:
    """(id, where its header starts, length) of each part of a WAV; None when the file
    isn't a plain WAV or a part runs past the end (then it is left alone)."""
    f.seek(0)
    head = f.read(12)
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    chunks, where = [], 12
    while where + 8 <= size:
        f.seek(where)
        chunk_id, length = struct.unpack("<4sI", f.read(8))
        if where + 8 + length > size:
            return None
        chunks.append((chunk_id, where, length))
        where += 8 + length + (length & 1)
    return chunks


def _info_items(f, where: int, length: int) -> list[tuple[bytes, bytes]]:
    f.seek(where + 12)                  # past "LIST", its length and "INFO"
    data = f.read(length - 4)
    items, at = [], 0
    while at + 8 <= len(data):
        item_id, item_length = struct.unpack("<4sI", data[at:at + 8])
        items.append((item_id, data[at + 8:at + 8 + item_length]))
        at += 8 + item_length + (item_length & 1)
    return items


def _find_info(f, chunks):
    for chunk_id, where, length in chunks:
        if chunk_id == b"LIST" and length >= 4:
            f.seek(where + 8)
            if f.read(4) == b"INFO":
                return where, length
    return None


def _wav_info(path: str) -> dict[str, str]:
    try:
        with open(path, "rb") as f:
            chunks = _wav_chunks(f, os.path.getsize(path))
            found = _find_info(f, chunks) if chunks else None
            if not found:
                return {}
            items = _info_items(f, *found)
    except (OSError, struct.error):
        return {}
    return {_INFO_KEYS[item_id]: data.rstrip(b"\x00").decode("cp1252", "replace").strip()
            for item_id, data in items if item_id in _INFO_KEYS and data.rstrip(b"\x00")}


def _set_wav_info_title(path: str, title: str | None) -> None:
    """Put the title in the WAV's INFO list too (copying the file part by part, then
    swapping it in), keeping the INFO list's other details."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        chunks = _wav_chunks(f, size)
        if chunks is None:
            return
        found = _find_info(f, chunks)
        items = [item for item in (_info_items(f, *found) if found else [])
                 if item[0] != b"INAM"]
        if title:
            items.insert(0, (b"INAM", title.encode("cp1252", "replace") + b"\x00"))
        info = b"INFO" + b"".join(item_id + struct.pack("<I", len(data)) + data
                                  + (b"\x00" if len(data) & 1 else b"")
                                  for item_id, data in items)
        part = path + ".titling"
        try:
            with open(part, "wb") as out:
                out.write(b"RIFF\x00\x00\x00\x00WAVE")
                for _chunk_id, where, length in chunks:
                    if found and where == found[0]:
                        continue                # the old INFO list
                    f.seek(where)
                    left = 8 + length + (length & 1)
                    while left:
                        block = f.read(min(_CHUNK, left))
                        if not block:
                            break
                        out.write(block)
                        left -= len(block)
                    if out.tell() & 1:          # the last part had no pad byte
                        out.write(b"\x00")
                if items:
                    out.write(b"LIST" + struct.pack("<I", len(info)) + info)
                total = out.tell()
                out.seek(4)
                out.write(struct.pack("<I", total - 8))
        except OSError:
            if os.path.exists(part):
                os.remove(part)
            raise
    os.replace(part, path)
