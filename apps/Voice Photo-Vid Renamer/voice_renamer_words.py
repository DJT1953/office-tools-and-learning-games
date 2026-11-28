"""
voice_renamer_words.py

Turns what the speech reader heard into commands and name text, for the Voice
Renamer. No Qt here, so it can be tested on its own.

A "piece" is what was said between two pauses. A command counts only when it is
the whole piece ("Done" said on its own), so "Done deal" can still be part of a
name. "The word done" puts the word itself into the name.
"""

import os
import re

# What can be said for each command. Short words are often misheard, so the
# sound-alikes found when testing the speech reader are listed too.
COMMANDS: dict[str, tuple[str, ...]] = {
    "done": ("done", "dun", "dunn", "all done", "done now"),
    "skip": ("skip", "skip it", "skip this", "skip this one", "skips", "skipped", "skim",
             "skib", "skeb"),
    # Next saves a name in the box (like Done), else goes on: said after a name, people
    # mean "save it and go on" (names were lost that way on 2026-11-28).
    "next": ("next", "next one"),
    "back": ("back", "go back", "vac", "previous", "previous one", "back up"),
    "clear": ("clear", "clear it", "clear all", "clear the name", "start over", "erase",
              "erase it"),
    "scratch": ("scratch that", "scratch it", "scratch", "delete that", "remove that",
                "take that out"),
    "undo": ("undo", "undue", "un do", "undo that", "undo it", "put it back"),
    "sound_on": ("sound on", "turn the sound on", "turn sound on", "play the sound",
                 "play sound", "volume on"),
    "sound_off": ("sound off", "turn the sound off", "turn sound off", "mute", "volume off"),
    "quit": ("quit", "quid", "quits", "quiet", "quit now", "i quit", "exit", "goodbye",
             "good bye", "bye", "close the program", "stop the program"),
}
# Words people add around a command that don't change it.
FILLER = {"please", "okay", "ok", "um", "uh"}

# The spoken words each command is shown with on screen.
SPOKEN = {
    "done": "Done (or Next)", "skip": "Skip", "next": "Next", "back": "Back", "clear": "Clear",
    "scratch": "Scratch that", "undo": "Undo", "sound_on": "Sound on",
    "sound_off": "Sound off", "quit": "Quit (or Exit, Goodbye)",
}

_LOOKUP = {said: command for command, saids in COMMANDS.items() for said in saids}

# Spellings to fix, applied to every piece: (heard, wanted). Whole words, any case.
# Names often hold family, event and civil-engineering words.
DEFAULT_FIXES: list[tuple[str, str]] = [
    ("wing wall", "wingwall"),
    ("wing walls", "wingwalls"),
    ("head wall", "headwall"),
    ("head walls", "headwalls"),
    ("rip rap", "riprap"),
    ("rip-rap", "riprap"),
    ("sub-grade", "subgrade"),
    ("sub grade", "subgrade"),
    ("sub-base", "subbase"),
    ("sub base", "subbase"),
    ("guard rail", "guardrail"),
    ("guard rails", "guardrails"),
    ("deck poor", "deck pour"),
    ("concrete poor", "concrete pour"),
    ("footing poor", "footing pour"),
    ("re-bar", "rebar"),
    ("right-of-way", "right of way"),
    ("box covert", "box culvert"),          # heard so on 2026-11-28 ("covert" alone stays)
    ("box coverts", "box culverts"),
]

FIXES_HEADER = """\
# Word variations for the Voice Photo-Vid Renamer.
# Each line is:  what the program hears = how you want it spelled
# Whole words only; capitals don't matter. Lines starting with # are notes.
# Save this file; the changes are used right away.
"""

# Small words that start a later piece in the middle of a name, so their capital
# (the speech reader capitalizes the start of every piece) is taken off.
_JOINING_WORDS = {
    "a", "an", "and", "the", "at", "on", "in", "of", "with", "for", "to", "from", "by",
    "near", "along", "before", "after", "during", "under", "over", "behind", "beside",
    "between", "into", "onto", "or", "but", "his", "her", "their", "our", "my", "its",
    "is", "was", "are", "were", "getting", "having", "looking", "about", "around",
}


def _plain(piece: str) -> str:
    """Lower case, no punctuation, no filler words, single spaces."""
    text = re.sub(r"[^\w' ]+", " ", piece.casefold().replace("’", "'"))
    words = [w for w in text.split() if w not in FILLER]
    return " ".join(words)


def command_in(piece: str) -> str | None:
    """The command when the whole piece is one, else None."""
    return _LOOKUP.get(_plain(piece))


def plain(piece: str) -> str:
    """What was said, lower case, without punctuation or filler words."""
    return _plain(piece)


# ------------------------------------------------------------ spoken codes

_DIGIT_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
                "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def _code_part(core: str) -> tuple[int, int, str] | None:
    """(digits, letters, text) for a word that can be part of a spelled-out code
    like 05V1: a digit word, a short number, a capital letter, or a short mix (V1)."""
    if core.casefold() in _DIGIT_WORDS:
        return 1, 0, _DIGIT_WORDS[core.casefold()]
    if core.isdigit() and len(core) <= 3:
        return len(core), 0, core
    if len(core) == 1 and core.isalpha() and core.isupper():
        return 0, 1, core
    if re.fullmatch(r"(?=.*\d)(?=.*[A-Z])[A-Z0-9]{2,4}", core):
        return sum(c.isdigit() for c in core), sum(c.isalpha() for c in core), core
    return None


def codes_from_speech(text: str) -> str:
    """Join a code said one character at a time: "zero five V one" -> "05V1",
    "oh three A L" -> "03AL". Only runs with letters AND at least two digits (or two
    letters and a digit) are joined, so "A one way street" stays as it is."""
    tokens = text.split()
    out: list[str] = []
    i = 0
    while i < len(tokens):
        run, digits, letters, j = [], 0, 0, i
        while j < len(tokens):
            core = tokens[j].rstrip(".,;!?")
            part = _code_part(core)
            if part is None:
                break
            run.append(part[2])
            digits, letters = digits + part[0], letters + part[1]
            j += 1
            if core != tokens[j - 1]:       # punctuation ends the code
                break
        is_code = len(run) >= 2 and ((digits >= 2 and letters >= 1) or (letters >= 2 and digits >= 1))
        if is_code:
            trail = tokens[j - 1][len(tokens[j - 1].rstrip(".,;!?")):]
            out.append("".join(run) + trail)
            i = j
        else:
            out.append(tokens[i])
            i += 1
    return " ".join(out)


# Said around the words to change ("ABC in quotes", "quote ABC unquote"): not part of them.
_QUOTE_WORDS = re.compile(r"\b(?:in\s+quotes?|(?:open|close|end)\s+quotes?|un\s?quote|quotes?)\b",
                          re.IGNORECASE)


def without_quote_words(text: str) -> str:
    """Spoken and written quote marks taken out, for the change window only."""
    text = _QUOTE_WORDS.sub(" ", re.sub(r"[\"“”]", " ", text))
    return re.sub(r"\s+", " ", text).strip()


def change_request(piece: str) -> tuple[str, str] | None:
    """"Change zero five V one to oh three A L" -> ("05V1", "03AL"), else None."""
    match = re.fullmatch(r"\s*change\s+(.+?)\s+(?:to|into)\s+(.+?)[\s.,!?]*", piece,
                         flags=re.IGNORECASE)
    if not match:
        return None
    find, replace = (codes_from_speech(without_quote_words(part)).strip(" .,;!?")
                     for part in match.groups())
    return (find, replace) if find and replace else None


_NOISE = {"mm", "mmm", "hmm", "hm", "uh", "um", "ah", "eh", "er", "erm", "oh", "huh"}


def is_noise(piece: str) -> bool:
    """True for a piece that is only a sound like "Mm" or "Uh", or nothing at all."""
    text = re.sub(r"[^\w'-]+", " ", piece.casefold()).strip()
    return not text or text in _NOISE


def literal(piece: str) -> str | None:
    """'The word done' -> 'done': a way to put a command word into a name."""
    match = re.fullmatch(r"\s*the\s+word\s+(.+?)[\s.,!?]*", piece, flags=re.IGNORECASE)
    return match.group(1).strip() if match else None


def _apply_fix(text: str, heard: str, wanted: str) -> str:
    parts = [re.escape(word) for word in re.split(r"[\s-]+", heard.strip()) if word]
    if not parts:
        return text
    # A space or dash between the words, as the speech reader may give either.
    pattern = re.compile(r"(?<![\w'])" + r"[\s-]+".join(parts) + r"(?![\w'])", re.IGNORECASE)

    def swap(match):
        found = match.group(0)
        if found[:1].isupper() and wanted[:1].islower():
            return wanted[:1].upper() + wanted[1:]
        return wanted

    return pattern.sub(swap, text)


def tidy_piece(piece: str, fixes: list[tuple[str, str]]) -> str:
    """Clean what was heard: no full stop or comma at the end, "12 plus 50" and
    "12 + 50" -> "12+50" (station numbers), and the spelling fixes."""
    text = " ".join(piece.replace("’", "'").split())
    text = text.strip(" .,;!?")
    text = re.sub(r"\b(\d+)\s*(?:plus|\+)\s*(\d\d)\b", r"\1+\2", text, flags=re.IGNORECASE)
    for heard, wanted in fixes:
        text = _apply_fix(text, heard, wanted)
    return text


def join_pieces(name: str, piece: str) -> str:
    """Add a piece to the end of the name."""
    name, piece = name.strip(), piece.strip()
    if not piece:
        return name
    if not name:
        return piece
    first = piece.split()[0]
    if first.casefold() in _JOINING_WORDS and first[:1].isupper():
        piece = piece[:1].lower() + piece[1:]
    return f"{name} {piece}"


def name_from(pieces: list[str]) -> str:
    """The name made from the pieces heard so far, in order."""
    name = ""
    for piece in pieces:
        name = join_pieces(name, piece)
    return name


_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)),
             *(f"lpt{i}" for i in range(10))}


def safe_name(text: str) -> str:
    """A file name (without its ending) Windows accepts, or '' if nothing is left.
    The same rules as the Document Renamer."""
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"[/\\|]", "-", text)
    text = text.replace('"', "'")
    text = re.sub(r"\s*:\s*", " - ", text)
    text = re.sub(r"[<>*?\x00-\x1f]", "", text)
    text = " ".join(text.split())
    text = text.rstrip(" .-")
    if text.strip(" .-") == "":
        return ""
    if text.casefold() in _RESERVED:
        text = "_" + text
    return text


def load_fixes(path: str) -> list[tuple[str, str]]:
    """Read the word-fix file, making it with the starting list when it isn't there.
    A file that can't be read gives the starting list."""
    if not os.path.isfile(path):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(FIXES_HEADER + "\n")
                f.writelines(f"{heard} = {wanted}\n" for heard, wanted in DEFAULT_FIXES)
        except OSError:
            pass
        return list(DEFAULT_FIXES)
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return list(DEFAULT_FIXES)
    # The starting list always counts (so fixes added in a newer version reach an older
    # file too); the file's own lines come after, so they can change one.
    fixes = list(DEFAULT_FIXES)
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        heard, wanted = (part.strip() for part in line.split("=", 1))
        if heard and wanted and (heard, wanted) not in fixes:
            fixes.append((heard, wanted))
    return fixes
