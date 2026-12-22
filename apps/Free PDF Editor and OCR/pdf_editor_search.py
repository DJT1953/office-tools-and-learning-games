"""Boolean searches for PDF Editor: which pages have these words?

Part of PDF Editor (AGPL-3.0, the license of PyMuPDF, which it uses).

parse() reads what was typed: words or phrases joined by AND, OR and NOT (any
letter case), with parentheses. NOT binds first, then AND, then OR.
* Words side by side are one phrase: Main Street AND riprap.
* Quotes make a phrase too, and AND, OR and NOT inside them are ordinary
  words: "curb and gutter" AND riprap. An inch mark right after a number is
  not a quote: 24" RCP AND riprap.
exact() takes the whole text as one phrase.

search() goes through the pages one at a time. A page matches or it doesn't;
the hits are only the words that made it match, so a word under NOT is never
a hit. Each phrase is looked for with pdf_editor_redact.find_on_page, so text
in markups, text read from a scan, accents, and phrases and numbers drawn in
pieces are found.

A scan nobody has read is `unread`: what it says isn't known. It matches only
by words that are seen on it (a text box, say), never because a word is
missing from it (ruling R63).
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from collections.abc import Iterator
from dataclasses import dataclass, field

import pymupdf

from pdf_editor_ocr import has_text_layer
from pdf_editor_redact import PageWords, can_look_for, find_on_page
from pdf_editor_scan import page_kind

EXAMPLE = "Try:  culvert AND riprap  or  culvert NOT temporary"
OPERATORS = ("AND", "OR", "NOT")
STRAIGHT, OPENING, CLOSING = '"', "\u201c\u201f\u201e", "\u201d"
QUOTES = STRAIGHT + OPENING + CLOSING


class QueryError(ValueError):
    """A search that can't be read. Its text is a plain sentence for a message box."""


# ------------------------------------------------------------ the search as a tree

@dataclass(frozen=True)
class _Term:
    text: str


@dataclass(frozen=True)
class _Not:
    part: object


@dataclass(frozen=True)
class _Group:
    kind: str                                  # "AND" or "OR"
    parts: tuple


def _group(kind: str, parts: list):
    """The parts joined, with groups of the same kind inside them opened up."""
    flat = []
    for part in parts:
        same = isinstance(part, _Group) and part.kind == kind
        flat += part.parts if same else [part]
    return flat[0] if len(flat) == 1 else _Group(kind, tuple(flat))


def _terms(node, under_not: bool = False) -> Iterator[tuple[str, bool]]:
    """Each phrase in the order typed, with whether a page must not have it."""
    if isinstance(node, _Term):
        yield node.text, under_not
    elif isinstance(node, _Not):
        yield from _terms(node.part, not under_not)
    else:
        for part in node.parts:
            yield from _terms(part, under_not)


def _judge(node, found: dict, read: bool, under_not: bool = False) -> tuple[bool | None, list[str]]:
    """(Whether a page matches, the phrases that made it match). None: it can't
    be told, because the page is a scan that hasn't been read."""
    if isinstance(node, _Not):
        return _judge(node.part, found, read, not under_not)
    if isinstance(node, _Term):
        has = True if found[node.text] else (False if read else None)
        if under_not:
            return (None if has is None else not has), []
        return has, [node.text] if has else []
    judged = [_judge(part, found, read, under_not) for part in node.parts]
    answers = [answer for answer, _ in judged]
    if (node.kind == "AND") != under_not:      # under NOT, AND and OR change places
        answer = False if False in answers else None if None in answers else True
    else:
        answer = True if True in answers else None if None in answers else False
    return answer, [text for said, texts in judged if answer and said for text in texts]


# ------------------------------------------------------------ the search in plain words

def _said(node) -> str:
    """A part of a search, to follow "with"."""
    if isinstance(node, _Term):
        return f'"{node.text}"'
    text = _clause(node)
    return f"({text.removeprefix('with ')})"


def _left_out(nodes: list) -> str:
    """What a page must not have, to follow "without" or "but not"."""
    plain, others = [], []
    for node in nodes:
        parts = node.parts if isinstance(node, _Group) and node.kind == "OR" else (node,)
        plain += [part for part in parts if isinstance(part, _Term)]
        others += [part for part in parts if not isinstance(part, _Term)]
    texts = [" or ".join(_said(part) for part in plain)] if plain else []
    for part in others:
        simple = isinstance(part, _Group) and all(isinstance(p, _Term) for p in part.parts)
        texts.append((("both " if len(part.parts) == 2 else "all of ")
                      + " and ".join(_said(p) for p in part.parts)) if simple else _said(part))
    return ", or ".join(texts)


def _clause(node) -> str:
    if isinstance(node, _Term):
        return "with " + _said(node)
    if isinstance(node, _Not):
        return "without " + _left_out([node.part])
    if node.kind == "OR":
        if all(isinstance(part, _Term) for part in node.parts):
            return "with " + " or ".join(_said(part) for part in node.parts)
        return ", or ".join(_clause(part).replace('", but not', '" but not') for part in node.parts)
    has = [part for part in node.parts if not isinstance(part, _Not)]
    lacks = [part.part for part in node.parts if isinstance(part, _Not)]
    if not has:
        return "without " + _left_out(lacks)
    text = "with " + " and ".join(_said(part) for part in has)
    return text + (", but not " + _left_out(lacks) if lacks else "")


@dataclass(frozen=True)
class Query:
    """A search that has been read. Make one with parse() or exact()."""
    tree: object

    @property
    def reading(self) -> str:
        """The search in plain words, for showing under the search box."""
        return f"Pages {_clause(self.tree)}."

    @property
    def terms(self) -> list[str]:
        """Every word or phrase that is looked for, once each."""
        return list(dict.fromkeys(text for text, _ in _terms(self.tree)))

    @property
    def has_words(self) -> bool:
        """False when every word is under NOT, so there is nothing to highlight."""
        return any(not under_not for _, under_not in _terms(self.tree))


# ------------------------------------------------------------ reading what was typed

def _wanted(text: str) -> str:
    """The phrase with single spaces; "" when it has no letter, number or sign
    that could be looked for."""
    text = " ".join(text.split())
    return "" if all(sign in QUOTES for sign in text) or not can_look_for(text) else text


def _is_inch_mark(text: str, at: int, in_quotes: bool) -> bool:
    """Whether the quote sign at `at` is the inch mark of a number (24" RCP)."""
    if text[at] in OPENING or not at or not text[at - 1].isdigit():
        return False
    if not in_quotes:
        return True
    later = next((k for k in range(at + 1, len(text)) if text[k] in QUOTES), None)
    # Inside quotes it is one only when the quotes are still closed later on.
    return (later is not None and text[later] not in OPENING and not text[later - 1].isspace()
            and text[later - 1] != "(")


def _pieces(text: str) -> list[tuple[str, str]]:
    """What was typed, cut up: ("word", w), ("phrase", p), ("(", "("), (")", ")")."""
    pieces, at = [], 0
    while at < len(text):
        sign = text[at]
        if sign.isspace():
            at += 1
        elif sign in "()":
            pieces.append((sign, sign))
            at += 1
        elif sign in QUOTES:
            end = at + 1
            while end < len(text) and (text[end] not in QUOTES or _is_inch_mark(text, end, True)):
                end += 1
            if end == len(text):
                raise QueryError('A quote is opened but not closed. Put one at each end of the '
                                 'phrase.\n\nTry:  "curb and gutter" AND riprap')
            phrase = _wanted(text[at + 1:end])
            if not phrase:
                raise QueryError('There is nothing between the quotes. Type the words there.'
                                 '\n\nTry:  "curb and gutter" AND riprap')
            pieces.append(("phrase", phrase))
            at = end + 1
        else:
            end = at
            while end < len(text) and not text[end].isspace() and text[end] not in "()" and (
                    text[end] not in QUOTES or _is_inch_mark(text, end, False)):
                end += 1
            pieces.append(("word", text[at:end]))
            at = end
    return pieces


class _Reader:
    """Reads the pieces as a tree: NOT binds first, then AND, then OR."""

    def __init__(self, pieces: list) -> None:
        self.pieces, self.at, self.open = pieces, 0, 0

    def next(self) -> str:
        """"AND", "OR", "NOT", "(", ")", "text", or "" at the end."""
        if self.at == len(self.pieces):
            return ""
        kind, text = self.pieces[self.at]
        if kind == "word":
            return text.upper() if text.upper() in OPERATORS else "text"
        return "text" if kind == "phrase" else kind

    def whole(self):
        tree = self.either()
        if self.next() == ")":
            raise QueryError("There is a ) without a ( before it.\n\n"
                             "Try:  (culvert OR pipe) AND riprap")
        return tree

    def either(self):
        parts = [self.every()]
        while self.next() == "OR":
            self.at += 1
            parts.append(self.every("OR"))
        return _group("OR", parts)

    def every(self, after: str = ""):
        parts = [self.one(after)]
        while self.next() in ("AND", "NOT"):
            word = self.next()
            if word == "AND":                  # "culvert NOT pipe" means AND NOT
                self.at += 1
            parts.append(self.one(word if word == "AND" else ""))
        if self.next() in ("text", "("):
            raise QueryError("Put AND, OR or NOT between the two parts of the search.\n\n"
                             + 'Try:  "curb and gutter" AND riprap')
        return _group("AND", parts)

    def one(self, after: str):
        kind = self.next()
        if kind == "NOT":
            self.at += 1
            part = self.one("NOT")
            return part.part if isinstance(part, _Not) else _Not(part)
        if kind == "(":
            self.at += 1
            if self.next() == ")":
                raise QueryError("There is nothing between ( and ).\n\n"
                                 "Try:  (culvert OR pipe) AND riprap")
            tree = self.either()
            if self.next() != ")":
                raise QueryError("There is a ( without a ) after it.\n\n"
                                 "Try:  (culvert OR pipe) AND riprap")
            self.at += 1
            return tree
        if kind == "text":
            return self.text()
        if after:
            raise QueryError(f"A word is missing after {after}.\n\n{EXAMPLE}")
        if kind in OPERATORS:
            raise QueryError(f"A word is missing before {kind}. To look for the word "
                             f"itself, put it in quotes.\n\n{EXAMPLE}")
        raise QueryError(f"A word is missing before the ).\n\n{EXAMPLE}" if kind
                         else f"Type the words to look for.\n\n{EXAMPLE}")

    def text(self):
        """One quoted phrase, or all the words up to the next sign or operator."""
        kind, text = self.pieces[self.at]
        self.at += 1
        while kind == "word" and self.next() == "text" and self.pieces[self.at][0] == "word":
            text += " " + self.pieces[self.at][1]
            self.at += 1
        return _Term(text)


def parse(text: str) -> Query:
    """The boolean search that was typed. Raises QueryError with a plain
    sentence when it can't be read."""
    return Query(_Reader(_pieces(text)).whole())


def exact(text: str) -> Query:
    """A search for the whole text as one phrase; AND, OR and NOT are words in it."""
    wanted = _wanted(text)
    if not wanted:
        raise QueryError("Type the words to look for.")
    return Query(_Term(wanted))


# ------------------------------------------------------------ searching the pages

@dataclass
class PageResult:
    """What a search found on one page. `unread`: it has a picture or drawing
    of words, perhaps, that haven't been read (see the top of this file)."""
    pno: int
    matched: bool
    unread: bool
    hits: list[tuple[str, pymupdf.Rect]] = field(default_factory=list)


def is_unread(page, words: PageWords | None = None) -> bool:
    """Whether the page may say more than a search can see: it has no hidden
    text from a scan reader, and it is a scan, or has drawings or a picture
    but not one word. A blank page has nothing more to say."""
    kind = page_kind(page)
    if kind == "text" or has_text_layer(page):
        return False
    if kind == "scan":
        return True
    words = words or PageWords(page)
    return not words.words and bool(page.get_bboxlog())


def search(doc, query: Query, whole_words: bool = False,
           pnos: list[int] | None = None) -> Iterator[PageResult]:
    """One PageResult for each page (all pages, or those in `pnos`), made as it
    is asked for, so that a long search can show how far it is and stop. The
    boxes are in the same space as PdfDoc.find's."""
    terms = query.terms
    for pno in range(doc.page_count) if pnos is None else pnos:
        page = doc[pno]
        words = PageWords(page)
        unread = is_unread(page, words)
        found = {text: find_on_page(page, text, whole_words, words) for text in terms}
        matched, texts = _judge(query.tree, found, not unread)
        hits = [(text, rect) for text in dict.fromkeys(texts) for rect in found[text]]
        yield PageResult(pno, matched is True, unread, hits)
