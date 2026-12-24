"""Divide a picture between its texts, so that several engines can read it at once.

The picture stays in memory.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

from PIL import Image

# Letters are at least twice as high, so a space between lines is still visible.
_REDUCTION = 4
# A pixel that differs from its surroundings belongs to a letter or a border. The engine also
# reads pale letters, so little is enough.
_INK = [255 if value < 220 else 0 for value in range(256)]
# The mean of a row that only a thin border crosses.
_EMPTY = 1
# All sizes below are in reduced pixels.
# So many are not white in a picture with 2,000 to 3,000 letters. Less text is read fast enough as
# a whole, and the engine makes fewer mistakes with it, for example in a chat.
_LITTLE_TEXT = 35_000
_BORDER = 2
# The engine reads one or two lines alone badly.
_LEAST_SIDE = 40
_LEAST_EDGE = 10
_TURN = Image.Transpose.TRANSPOSE


class _Space(NamedTuple):
    least: int
    # A wider space is a better place for a cut, up to this width.
    widest: int
    # How much width a cut at the edge has to make up for.
    uneven: int


_ROW = _Space(2, 12, 20)
# In a list the spaces between words can stand below each other, so a column needs more.
_COLUMN = _Space(12, 24, 4)


class Part(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int

    @property
    def area(self) -> int:
        return (self.right - self.left) * (self.bottom - self.top)


def divide(ink: Image.Image, count: int) -> list[Part]:
    """Cut a picture with dark letters on white into about so many parts, or leave it whole.

    A cut crosses no letters, apart from a lone thin stroke. Texts without a common space stay
    together.
    """
    small = ink.point(_INK).reduce(_REDUCTION)
    whole = Part(0, 0, small.width, small.height)
    if whole.area - small.histogram()[0] < _LITTLE_TEXT:
        return [Part(0, 0, *ink.size)]
    return [
        Part(
            part.left * _REDUCTION,
            part.top * _REDUCTION,
            ink.width if part.right == small.width else part.right * _REDUCTION,
            ink.height if part.bottom == small.height else part.bottom * _REDUCTION,
        )
        for part in _divide(small, whole, 1.5 * whole.area / count)
    ]


def _divide(ink: Image.Image, part: Part, largest: float) -> Iterator[Part]:
    if part.area <= largest:
        yield part
        return
    left, top, right, bottom = part
    content = ink.crop(part)
    halves = None
    # Rows go first. A column alone can lose the lines that its parts have beside it.
    if (y := _best_cut(content, _ROW)) is not None:
        halves = Part(left, top, right, top + y), Part(left, top + y, right, bottom)
    # Turned by a quarter, a column is a row.
    elif (x := _best_cut(content.transpose(_TURN), _COLUMN)) is not None:
        halves = Part(left, top, left + x, bottom), Part(left + x, top, right, bottom)
    # A line below two columns can be all that keeps them together.
    elif (y := _best_cut(content, _ROW, _LEAST_EDGE)) is not None:
        halves = Part(left, top, right, top + y), Part(left, top + y, right, bottom)
    if halves is None:
        yield part
        return
    for half in halves:
        yield from _divide(ink, half, largest)


def _best_cut(ink: Image.Image, space: _Space, least_side: int = _LEAST_SIDE) -> int | None:
    """Find a row in the middle of a wide space that is not far from the middle of the picture."""
    height = ink.height
    rows = _profile(ink)
    found = []
    for start, end in _runs(rows, empty=True):
        middle = (start + end) // 2
        if end - start < space.least or not least_side <= middle <= height - least_side:
            continue
        value = min(end - start, space.widest) - space.uneven * abs(middle / height - 0.5)
        found.append((value, middle, start, end))
    for _, middle, start, end in sorted(found, reverse=True):
        # Only a border may cross the space, and not a line of another column.
        crossing = _profile(ink.crop((0, start, ink.width, end)).transpose(_TURN))
        if all(right - left <= _BORDER for left, right in _runs(crossing, empty=False)):
            return middle
    return None


def _profile(ink: Image.Image) -> bytes:
    """The mean of each row."""
    return ink.resize((1, ink.height), Image.Resampling.BOX).tobytes()


def _runs(rows: bytes, *, empty: bool) -> Iterator[tuple[int, int]]:
    """Find where empty rows, or the others, follow each other."""
    start = None
    for index, value in enumerate(rows):
        if (value <= _EMPTY) is empty:
            if start is None:
                start = index
        elif start is not None:
            yield start, index
            start = None
    if start is not None:
        yield start, len(rows)
