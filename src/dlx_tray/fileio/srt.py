"""Find the texts of SRT subtitles. Numbers, times, tags and the number of lines stay."""

from __future__ import annotations

import re
from functools import partial

from .pieces import Pieces

_TIME = r"\d+:\d{2}:\d{2}[,.]\d{1,3}"
_TIMING = re.compile(rf"\s*{_TIME}\s*-->\s*{_TIME}")
# A tag of HTML or a position like {\an8}, and the dash of a new speaker.
_KEPT = re.compile(r"<[^<>\n]*>|\{[^{}\n]*\}|(?:(?<=\n)|^)[ \t]*[-\u2013\u2014](?=\s*\S)")


def parse_srt(content: str) -> Pieces:
    """Raise ValueError if the document has no subtitles."""
    pieces = Pieces()
    lines = content.splitlines(keepends=True)
    index = 0
    found = False
    while index < len(lines):
        line = lines[index]
        # As plain text a subtitle is one line, without its number and its time.
        pieces.keep(line, "\n")
        index += 1
        if not _TIMING.match(line):
            continue
        found = True
        first = index
        while index < len(lines) and lines[index].strip() and not _begins(lines, index):
            index += 1
        _add_subtitle(pieces, "".join(lines[first:index]))
    if not found:
        raise ValueError("The file has no subtitles.")
    return pieces


def _begins(lines: list[str], index: int) -> bool:
    """Whether the next subtitle begins here, also without a blank line before it."""
    if _TIMING.match(lines[index]):
        return True
    following = lines[index + 1] if index + 1 < len(lines) else ""
    return lines[index].strip().isdecimal() and _TIMING.match(following) is not None


def _add_subtitle(pieces: Pieces, text: str) -> None:
    start = 0
    for kept in _KEPT.finditer(text):
        _add(pieces, text[start : kept.start()])
        is_tag = kept.group()[0] in "<{"
        pieces.keep(kept.group(), "" if is_tag else "\n" + kept.group().strip())
        start = kept.end()
    _add(pieces, text[start:])


def _add(pieces: Pieces, raw: str) -> None:
    lines = raw.strip().splitlines()
    newline = "\r\n" if "\r\n" in raw else "\n"
    pieces.add(raw, partial(wrap_lines, count=len(lines), newline=newline), joins_lines=True)


def wrap_lines(text: str, count: int, newline: str) -> str:
    """Divide a text into at most this many lines of similar length."""
    words = text.split(" ")
    count = min(count, len(words))
    if count < 2:
        return text
    lines: list[str] = []
    while count > 1:
        target = len(" ".join(words)) / count
        size = 1
        # Each of the other lines needs a word.
        while size < len(words) - count + 1:
            shorter, longer = len(" ".join(words[:size])), len(" ".join(words[: size + 1]))
            if abs(longer - target) > abs(shorter - target):
                break
            size += 1
        lines.append(" ".join(words[:size]))
        words = words[size:]
        count -= 1
    return newline.join([*lines, " ".join(words)])
