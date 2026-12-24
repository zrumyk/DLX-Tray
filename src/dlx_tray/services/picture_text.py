"""Tie the recognised text of a picture to its places, also while the user corrects it (ADR-082).

The picture and the text stay in memory. Neither may reach the log.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from dlx_tray.services.ocr import Fragment, Recognition, TextLine, space_between

PARAGRAPH = "\n\n"
_BLANK_LINE = re.compile(r"\n[^\S\n]*\n\s*")
# How much of a line its places have to hold before they replace it.
_MOST_LETTERS = 0.8


@dataclass(frozen=True, slots=True)
class Paragraph:
    text: str
    # The index of its place, or None if the picture has none for it.
    place: int | None = None


@dataclass(slots=True)
class _Draft:
    text: str
    place: int | None
    left: float
    top: float


def combine(recognition: Recognition, places: Sequence[Sequence[Fragment]]) -> list[Paragraph]:
    """Divide the recognised text where the places change. No text is lost.

    The text comes from the reading for the review. A place that only the other reading has
    found adds its own text.
    """
    drafts: list[_Draft] = []
    by_place: dict[int, _Draft] = {}
    seen: set[int] = set()
    for line in recognition.lines:
        found = _places_of(line, places)
        seen.update(found)
        if len(found) > 1:
            parts = {place: _text_in(line, places[place]) for place in found}
            if sum(map(_letters, parts.values())) >= _MOST_LETTERS * _letters(line.text):
                for place in found:
                    _add(drafts, by_place, parts[place], place, line, PARAGRAPH)
                continue
            # The engine has read more here than its places say.
            _add(drafts, by_place, line.text, None, line, PARAGRAPH)
        else:
            _add(drafts, by_place, line.text, found[0] if found else None, line, line.separator)
    for place, lines in enumerate(places):
        if place in seen:
            continue
        text = lines[0].text
        for fragment in lines[1:]:
            text += space_between(text, fragment.text) + fragment.text
        left, top = min(item.left for item in lines), min(item.top for item in lines)
        row = lines[0].height / 2
        before = [
            index
            for index, draft in enumerate(drafts)
            if draft.top < top - row or (draft.top < top + row and draft.left < left)
        ]
        drafts.insert(before[-1] + 1 if before else 0, _Draft(text, place, left, top))
    return [Paragraph(draft.text, draft.place) for draft in drafts]


def _add(
    drafts: list[_Draft],
    by_place: dict[int, _Draft],
    text: str,
    place: int | None,
    line: TextLine,
    separator: str,
) -> None:
    known = by_place.get(place) if place is not None else None
    if known is not None:
        # One place is one paragraph, whatever the other reading has seen between its lines.
        between = separator if separator == "\n" else space_between(known.text, text)
        known.text += between + text
        return
    if place is None and drafts and drafts[-1].place is None and separator != PARAGRAPH:
        drafts[-1].text += separator + text
        return
    draft = _Draft(text, place, line.left, line.top)
    drafts.append(draft)
    if place is not None:
        by_place[place] = draft


def _letters(text: str) -> int:
    return sum(map(str.isalnum, text))


def _overlaps(line: TextLine, fragment: Fragment) -> bool:
    height = min(line.bottom, fragment.bottom) - max(line.top, fragment.top)
    smaller = min(line.bottom - line.top, fragment.height)
    return height > 0.5 * smaller and min(line.right, fragment.right) > max(
        line.left, fragment.left
    )


def _places_of(line: TextLine, places: Sequence[Sequence[Fragment]]) -> list[int]:
    """The places that the line covers, from left to right."""
    found = {
        index: min(fragment.left for fragment in lines if _overlaps(line, fragment))
        for index, lines in enumerate(places)
        if any(_overlaps(line, fragment) for fragment in lines)
    }
    return sorted(found, key=lambda index: found[index])


def _text_in(line: TextLine, place: Sequence[Fragment]) -> str:
    parts = sorted(
        (fragment for fragment in place if _overlaps(line, fragment)), key=lambda item: item.left
    )
    return " ".join(fragment.text for fragment in parts)


class TiedText:
    """Remember which part of an edited text belongs to which place.

    New text belongs to the paragraph before it. An undone edit brings the old ties back.
    """

    def __init__(self, paragraphs: Sequence[Paragraph] = ()) -> None:
        self.text = ""
        self._places = [paragraph.place for paragraph in paragraphs]
        self._starts: list[int] = []
        for paragraph in paragraphs:
            self._starts.append(len(self.text) + (len(PARAGRAPH) if self.text else 0))
            self.text += (PARAGRAPH if self.text else "") + paragraph.text
        # The starts for every text that was there. Undo returns to exactly one of them.
        self._known = {hash(self.text): tuple(self._starts)}

    def edit(self, text: str) -> None:
        old = self.text
        if text == old:
            return
        self.text = text
        known = self._known.get(hash(text))
        if known is not None:
            self._starts = list(known)
            return
        first, end, last = self._difference(old, text)
        if first == 0 and end == len(old):
            # Another text altogether has no place in the picture.
            self._starts = [len(text)] * len(self._starts)
        else:
            moved = last - end
            # A whole paragraph before another one does not belong to that one.
            pushes = first == end and text[first:last].endswith("\n")
            self._starts = [
                start
                if start < first or (start == first and not pushes)
                else last
                if start < end
                else start + moved
                for start in self._starts
            ]
        self._known[hash(text)] = tuple(self._starts)

    def _difference(self, old: str, new: str) -> tuple[int, int, int]:
        """Return the changed part: its start, its end in the old text and in the new one."""
        shortest = min(len(old), len(new))
        first = 0
        while first < shortest and old[first] == new[first]:
            first += 1
        same = 0
        while same < shortest - first and old[-1 - same] == new[-1 - same]:
            same += 1
        end, last = len(old) - same, len(new) - same
        if first in (end, last):
            # The same letters around a deleted or added part leave its place open. A paragraph
            # is the best guess.
            longer = old if end > last else new
            size = abs(end - last)
            for start in range(first, -1, -1):
                if start in self._starts:
                    return start, end - (first - start), last - (first - start)
                if not start or longer[start - 1] != longer[start - 1 + size]:
                    break
        return first, end, last

    def paragraphs(self) -> list[Paragraph]:
        """The present text. A paragraph with a blank line inside stands there as several."""
        edges = [0, *self._starts, len(self.text)]
        result = []
        for place, start, end in zip([None, *self._places], edges[:-1], edges[1:], strict=True):
            for text in _BLANK_LINE.split(self.text[start:end].strip()):
                if text.strip():
                    result.append(Paragraph(text.strip(), place))
        return result
