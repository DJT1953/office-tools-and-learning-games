"""
voice_renamer_dates.py

Dates in spoken names, for the Voice Photo-Vid Renamer. No Qt here.

  numbers_from_words("May tenth nineteen forty one")  -> "May 10th 1941"
  format_dates("Uncle Bob May 10, 1941")             -> "1941 05 10 Uncle Bob"

Only numbers that belong to a date are turned into numerals ("Three brothers"
stays as it is). One date per name is written in the chosen style, and by
default moved to the start of the name, so the files sort in date order.
"""

import calendar
import re

# The styles offered in the window's pick list: key -> how it looks.
STYLES: dict[str, str] = {
    "ymd_space": "1941 05 10  (year first, spaces)",
    "ymd_dash": "1941-05-10  (year first, dashes)",
    "ymd_underscore": "1941_05_10  (year first, underscores)",
    "written": "May 10, 1941  (month written out)",
    "day_first": "10 May 1941  (day first)",
    "mdy_dash": "05-10-1941  (month, day, year)",
    "as_heard": "As said  (numerals only, nothing moved)",
}
DEFAULT_STYLE = "ymd_dash"          # chosen 2026-11-28

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
_MONTH_NUMBER = {name.casefold(): i for i, name in enumerate(MONTHS, 1)}
_MONTH_NUMBER.update({"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
                      "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12})

# ------------------------------------------------------------ number words

_ONES = {"zero": 0, "oh": 0, "o": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
         "six": 6, "seven": 7, "eight": 8, "nine": 9}
_TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
          "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_ORDINAL_ONES = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
                 "seventh": 7, "eighth": 8, "ninth": 9}
_ORDINAL_TEENS = {"tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
                  "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17,
                  "eighteenth": 18, "nineteenth": 19}
_ORDINAL_TENS = {"twentieth": 20, "thirtieth": 30}
_CENTURIES = {"seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}


def ordinal(n: int) -> str:
    """1 -> 1st, 2 -> 2nd, 11 -> 11th, 23 -> 23rd."""
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }".replace(" ", "")


def _small_number(words: list[str], i: int) -> tuple[int, int, bool] | None:
    """A number from 0 to 99 said at words[i:]: (value, words used, said as 'tenth')."""
    if i >= len(words):
        return None
    w = words[i]
    if w in _TENS:
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if nxt in _ONES and _ONES[nxt] > 0:
            return _TENS[w] + _ONES[nxt], 2, False
        if nxt in _ORDINAL_ONES:
            return _TENS[w] + _ORDINAL_ONES[nxt], 2, True
        return _TENS[w], 1, False
    for table, is_ordinal in ((_ONES, False), (_TEENS, False), (_ORDINAL_ONES, True),
                              (_ORDINAL_TEENS, True), (_ORDINAL_TENS, True)):
        if w in table:
            return table[w], 1, is_ordinal
    return None


def _tokens(text: str) -> list[tuple[str, str]]:
    """Words with their trailing punctuation: [("forty", ""), ("one", ","), ...]."""
    text = re.sub(r"\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)-(\w+)",
                  r"\1 \2", text, flags=re.IGNORECASE)
    tokens = []
    for raw in text.split():
        match = re.fullmatch(r"(.*?)([,.;:!?]*)", raw)
        tokens.append((match.group(1), match.group(2)))
    return tokens


def _year_at(words: list[str], i: int) -> tuple[int, int] | None:
    """A year said at words[i:] ("nineteen forty one", "twenty nineteen",
    "nineteen oh five", "two thousand and three", or digit by digit, "one nine four
    four"): (year, words used)."""
    four = words[i:i + 4]
    if len(four) == 4 and all(w in _ONES for w in four):
        value = int("".join(str(_ONES[w]) for w in four))
        if 1800 <= value <= 2099:
            return value, 4
    w = words[i]
    if w == "two" and i + 1 < len(words) and words[i + 1] == "thousand":
        j = i + 2 + (1 if i + 2 < len(words) and words[i + 2] == "and" else 0)
        number = _small_number(words, j)
        if number and not number[2] and number[0] > 0:
            return 2000 + number[0], j - i + number[1]
        return None
    if w not in _CENTURIES or i + 1 >= len(words):
        return None
    century, nxt = _CENTURIES[w], words[i + 1]
    if nxt == "hundred":
        return century * 100, 2
    if nxt in ("oh", "o") and i + 2 < len(words) and words[i + 2] in _ONES:
        return century * 100 + _ONES[words[i + 2]], 3
    number = _small_number(words, i + 1)
    if number and not number[2] and number[0] >= 10:
        return century * 100 + number[0], 1 + number[1]
    return None


def _day_or_month(words: list[str], i: int) -> tuple[str, int] | None:
    """After a year: "oh five" -> "05", "ten" -> "10" (a month or a day)."""
    if i < len(words) and words[i] in ("oh", "o") and i + 1 < len(words) and words[i + 1] in _ONES:
        return f"0{_ONES[words[i + 1]]}", 2
    number = _small_number(words, i)
    if number and 1 <= number[0] <= 31:
        return f"{number[0]:02}", number[1]
    return None


def _year_follows(words: list[str], i: int) -> bool:
    """A year comes next (said or as numerals), so the words before it are a date.
    Without one, "Fourth of July" or "May tenth" stays as it was said."""
    if i < len(words) and words[i] == ",":
        i += 1
    return i < len(words) and (_year_at(words, i) is not None
                               or re.fullmatch(r"1[89]\d\d|20\d\d", words[i]) is not None)


def numbers_from_words(text: str) -> str:
    """Turn the number words of a date into numerals; other number words stay words."""
    tokens = _tokens(text)
    words = [core.casefold() for core, _ in tokens]
    out: list[str] = []
    i = 0
    while i < len(tokens):
        word = words[i]
        year = _year_at(words, i)
        if year is None and re.fullmatch(r"1[89]\d\d|20\d\d", word):
            year = (int(word), 1)
        if year:
            value, used = year
            parts, j = [str(value)], i + used
            for _ in range(2):              # "nineteen forty one oh five ten"
                more = _day_or_month(words, j)
                if not more:
                    break
                parts.append(more[0])
                j += more[1]
            out.append(" ".join(parts) + tokens[j - 1][1])
            i = j
            continue
        if word.rstrip(".") in _MONTH_NUMBER and i + 1 < len(tokens):
            number = _small_number(words, i + 1)
            # "June nineteen sixty six" is a year, not the 19th; "May nineteen nineteen
            # forty one" is the 19th, then a year.
            year_next = _year_at(words, i + 1) is not None and not (
                number and _year_at(words, i + 1 + number[1]) is not None)
            year_before = bool(out) and re.fullmatch(r"(1[89]\d\d|20\d\d)[,.]?", out[-1])
            if (number and 1 <= number[0] <= 31 and not year_next
                    and (year_before or _year_follows(words, i + 1 + number[1]))):
                value, used, is_ordinal = number
                out.append(tokens[i][0] + tokens[i][1])
                out.append((ordinal(value) if is_ordinal else str(value)) + tokens[i + used][1])
                i += 1 + used
                continue
        number = _small_number(words, i)
        if (number and number[2] and i + number[1] + 1 < len(tokens)
                and words[i + number[1]] == "of"
                and words[i + number[1] + 1].rstrip(".") in _MONTH_NUMBER
                and _year_follows(words, i + number[1] + 2)):
            out.append(ordinal(number[0]) + tokens[i + number[1] - 1][1])     # "fourth of July"
            i += number[1]
            continue
        out.append(tokens[i][0] + tokens[i][1])
        i += 1
    return " ".join(out)


# ------------------------------------------------------------ finding a date

_Y = r"(?P<y>1[89]\d\d|20\d\d)"
_MON = r"(?P<mon>" + "|".join(sorted(_MONTH_NUMBER, key=len, reverse=True)) + r")\.?"
_D = r"(?P<d>\d{1,2})(?:st|nd|rd|th)?"
_PATTERNS = [re.compile(p, re.IGNORECASE) for p in (
    r"(?:\bthe\s+)?\b" + _D + r"\s+(?:of\s+)?" + _MON + r",?\s+" + _Y + r"\b",   # 4th of July 1976
    r"\b" + _MON + r"\s+" + _D + r",?\s+" + _Y + r"\b",                          # May 10, 1941
    r"\b" + _Y + r",?\s+" + _MON + r"\s+" + _D + r"\b",                          # 1941 May 10
    r"\b" + _Y + r"(?P<s>[-\s._/])(?P<m>0?[1-9]|1[0-2])(?P=s)(?P<d>0?[1-9]|[12]\d|3[01])\b",
    r"\b" + _Y + r"[-\s]?(?P<m>0[1-9]|1[0-2])(?P<d>0[1-9]|[12]\d|3[01])\b",     # 1941-0510
    r"\b(?P<m>0?[1-9]|1[0-2])(?P<s>[-./])(?P<d>0?[1-9]|[12]\d|3[01])(?P=s)" + _Y + r"\b",
    r"\b(?P<m>0?[1-9]|1[0-2])(?P<d>0[1-9]|[12]\d|3[01])-" + _Y + r"\b",         # 312-1980
    r"\b" + _Y + r"(?:[-._/](?P<m>0?[1-9]|1[0-2])|\s(?P<m2>0[1-9]))\b",          # 1966-06, 1966 06
    r"\b(?P<m>0[1-9]|1[0-2])-" + _Y + r"\b",                                      # 06-1966
    r"\b" + _MON + r",?\s+" + _Y + r"\b",                                         # June 1966
    r"\b" + _Y + r",?\s+" + _MON + r"\b",                                         # 1966 June
    r"\b" + _Y + r"\b",                                                           # 1987
)]


def _find(text: str):
    """The first date in the text: (start, end, year, month or None, day or None)."""
    for pattern in _PATTERNS:
        for match in pattern.finditer(text):
            parts = match.groupdict()
            year = int(parts["y"])
            month = parts.get("m") or parts.get("m2")
            month = int(month) if month else None
            if parts.get("mon"):
                month = _MONTH_NUMBER[parts["mon"].casefold().rstrip(".")]
            day = int(parts["d"]) if parts.get("d") else None
            if month is not None and not 1 <= month <= 12:
                continue
            if day is not None and not 1 <= day <= calendar.monthrange(year, month)[1]:
                continue
            return match.start(), match.end(), year, month, day
    return None


def write_date(year: int, month: int | None, day: int | None, style: str) -> str:
    """The date in one of the STYLES."""
    if month is None:
        return str(year)
    name = MONTHS[month - 1]
    if style == "written":
        return f"{name} {day}, {year}" if day else f"{name} {year}"
    if style == "day_first":
        return f"{day} {name} {year}" if day else f"{name} {year}"
    if style == "mdy_dash":
        return f"{month:02}-{day:02}-{year}" if day else f"{month:02}-{year}"
    joiner = {"ymd_dash": "-", "ymd_underscore": "_"}.get(style, " ")
    return joiner.join([str(year), f"{month:02}"] + ([f"{day:02}"] if day else []))


_LEFT_BEHIND = {"on", "in", "of", "the"}


def _tidy(text: str) -> str:
    text = re.sub(r",\s*(,\s*)+", ", ", text)
    text = " ".join(text.split())
    return text.strip(" ,;-")


def format_dates(text: str, style: str = DEFAULT_STYLE, date_first: bool = True) -> str:
    """Write the first date in the text in the chosen style; with date_first, move it
    to the start of the name. "as_heard" leaves the text as it is."""
    if style == "as_heard" or style not in STYLES:
        return text
    found = _find(text)
    if not found:
        return text
    start, end, year, month, day = found
    date = write_date(year, month, day, style)
    if not date_first:
        return _tidy(text[:start] + date + text[end:])
    before = text[:start].rstrip()
    last = before.split()[-1] if before.split() else ""
    if last.casefold() in _LEFT_BEHIND:         # "fireworks on July 4th" -> "... fireworks"
        before = before[: len(before) - len(last)]
    rest = _tidy(before + " " + text[end:])
    return f"{date} {rest}" if rest else date
