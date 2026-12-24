"""Tie the recognised text of a picture to its places, also while the user corrects it (ADR-082).

The picture and the text stay in memory. Neither may reach the log.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from dlx_tray.services.ocr import Fragment, Recognition, TextLine, space_between

PARAGRAPH = "\n\n"
# Everything up to the next blank line, without the space around it.
_PARAGRAPH = re.compile(r"\S(?:(?!\n[^\S\n]*\n).)*(?<!\s)", re.DOTALL)
# How much of a line its places have to hold before they replace it.
_MOST_LETTERS = 0.8
# A place with so many more letters shows that the reading for the review has cut its line off.
_CUT_OFF = 1.3


@dataclass(frozen=True, slots=True)
class Paragraph:
    text: str
    # The index of its place, or None if the picture has none for it.
    place: int | None = None
    # Places whose text the user has joined to this paragraph.
    joined: tuple[int, ...] = ()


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
    covered = [_places_of(line, places) for line in recognition.lines]
    seen = {place for found in covered for place in found}
    # The engine has read more in these places than they say. Without a tie their lines keep the
    # order of the reading, and the picture stays as it was there.
    unsure = {
        place
        for line, found in zip(recognition.lines, covered, strict=True)
        if len(found) > 1 and _letters_in(line, found, places) < _MOST_LETTERS * _letters(line.text)
        for place in found
    }
    # A place that shares a line with an unsure one would lose that line only.
    while (
        touched := {place for found in covered if unsure.intersection(found) for place in found}
        - unsure
    ):
        unsure |= touched
    for line, found in zip(recognition.lines, covered, strict=True):
        if len(found) > 1 and not unsure.intersection(found):
            for place in found:
                _add(drafts, by_place, _text_in(line, places[place]), place, line, PARAGRAPH)
            continue
        place = found[0] if found and not unsure.intersection(found) else None
        text = line.text
        if place is not None:
            whole = _text_in(line, places[place])
            # Two lines in one fragment are halves of a row and complete together.
            alone = not any(
                other is not line and _overlaps(other, fragment)
                for fragment in places[place]
                if _overlaps(line, fragment)
                for other in recognition.lines
            )
            if alone and _letters(whole) >= _CUT_OFF * _letters(text):
                text = whole
        _add(drafts, by_place, text, place, line, line.separator)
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
    """The places that the line covers, in the order of reading."""
    found = {
        index: min(fragment.left for fragment in lines if _overlaps(line, fragment))
        for index, lines in enumerate(places)
        if any(_overlaps(line, fragment) for fragment in lines)
    }
    lines = [fragment for index in found for fragment in places[index]]
    from_right = sum(fragment.right_to_left for fragment in lines) > len(lines) / 2
    return sorted(found, key=lambda index: found[index], reverse=from_right)


def _letters_in(line: TextLine, found: Sequence[int], places: Sequence[Sequence[Fragment]]) -> int:
    return sum(_letters(_text_in(line, places[place])) for place in found)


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
        # The deleted paragraphs. Text that is added where they were does not contain them.
        self._deleted: frozenset[int] = frozenset()
        # The state for every text that was there. Undo returns to exactly one of them.
        self._known = {hash(self.text): (tuple(self._starts), self._deleted)}

    def edit(self, text: str) -> None:
        old = self.text
        if text == old:
            return
        self.text = text
        known = self._known.get(hash(text))
        if known is not None:
            self._starts, self._deleted = list(known[0]), known[1]
            return
        first, end, last = self._difference(old, text)
        deleted = self._deleted | self._removed(old, first, end, last)
        if first == 0 and end == len(old) and len(self._starts) > 1:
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
        if deleted:
            # A new text in the place of a deleted one belongs to it.
            deleted -= {self._owner(match.start()) for match in _PARAGRAPH.finditer(text)}
        self._deleted = deleted
        self._known[hash(text)] = tuple(self._starts), deleted

    def _owner(self, position: int) -> int:
        return bisect_right(self._starts, position) - 1

    def _removed(self, old: str, first: int, end: int, last: int) -> set[int]:
        """The paragraphs of which an edit leaves nothing."""
        removed = set()
        stops = [*self._starts[1:], len(old)]
        for index, start in enumerate(self._starts):
            text = old[start : stops[index]].rstrip()
            rewritten = start == first and last > first
            if text and first <= start and start + len(text) <= end and not rewritten:
                removed.add(index)
        return removed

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
        """The present text, divided at its blank lines and nowhere else.

        A paragraph belongs to the last place that begins before it or with it.
        """
        result = []
        for match in _PARAGRAPH.finditer(self.text):
            begin, end = match.span()
            own = self._owner(begin)
            joined = tuple(
                place
                for index, place in enumerate(self._places)
                if index > own
                and index not in self._deleted
                and place is not None
                and begin < self._starts[index] < end
                and self._starts[index] < min([*self._starts[index + 1 :], end])
            )
            place = self._places[own] if own >= 0 else None
            result.append(Paragraph(match[0], place, joined))
        return result
