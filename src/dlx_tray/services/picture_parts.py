"""Divide a picture between its texts, so that several engines can read it at once.

The picture stays in memory.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

from PIL import Image

# Letters are at least twice as high, so a space between lines is still visible.
_REDUCTION = 4
# A pixel that differs this much from its surroundings belongs to a letter or a border.
_INK = [255 if value < 150 else 0 for value in range(256)]
# The mean of a row or a column that only a thin border crosses.
_EMPTY = 1
# In reduced pixels. The engine reads one or two lines alone badly.
_LEAST_SIDE = 40
_LINE_SPACE = 2
# In a list the spaces between words can stand below each other, so a column needs more.
_COLUMN_SPACE = 12
# A wider space is a better place for a cut, up to this width.
_WIDEST_ROW, _WIDEST_COLUMN = 6, 24
# How much an uneven cut costs, in reduced pixels of space.
_UNEVEN_ROW, _UNEVEN_COLUMN = 10, 4
_MOST_UNEVEN = 0.35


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

    A cut never crosses a letter. Texts without a common space stay together.
    """
    small = ink.point(_INK).reduce(_REDUCTION)
    whole = Part(0, 0, small.width, small.height)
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
    width, height = right - left, bottom - top
    content = ink.crop(part)
    rows = content.resize((1, height), Image.Resampling.BOX).tobytes()
    y = _best_cut(rows, _LINE_SPACE, _WIDEST_ROW, _UNEVEN_ROW)
    x = None
    if y is None or abs(y / height - 0.5) > _MOST_UNEVEN:
        columns = content.resize((width, 1), Image.Resampling.BOX).tobytes()
        x = _best_cut(columns, _COLUMN_SPACE, _WIDEST_COLUMN, _UNEVEN_COLUMN)
    if x is not None:
        yield from _divide(ink, Part(left, top, left + x, bottom), largest)
        yield from _divide(ink, Part(left + x, top, right, bottom), largest)
    elif y is not None:
        yield from _divide(ink, Part(left, top, right, top + y), largest)
        yield from _divide(ink, Part(left, top + y, right, bottom), largest)
    else:
        yield part


def _best_cut(ink: bytes, least: int, widest: int, uneven: int) -> int | None:
    """Find the middle of a wide space that is not far from the middle of the part."""
    size = len(ink)
    spaces = [
        (
            min(end - start, widest) - uneven * abs((start + end) / 2 / size - 0.5),
            (start + end) // 2,
        )
        for start, end in _spaces(ink)
        if end - start >= least and _LEAST_SIDE <= (start + end) // 2 <= size - _LEAST_SIDE
    ]
    return max(spaces)[1] if spaces else None


def _spaces(ink: bytes) -> Iterator[tuple[int, int]]:
    start = None
    for index, value in enumerate(ink):
        if value > _EMPTY:
            if start is not None:
                yield start, index
            start = None
        elif start is None:
            start = index
    if start is not None:
        yield start, len(ink)
