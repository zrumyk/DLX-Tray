"""Find where a translation can stand in a picture, and in which colours (ADR-079).

The picture and the text stay in memory. Neither may reach the log.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import takewhile
from statistics import median
from typing import TYPE_CHECKING, Protocol

from dlx_tray.services.ocr import Fragment, space_between

if TYPE_CHECKING:
    from PIL import Image

type Colour = tuple[int, int, int]

_BORDER = 3
_SAME_COLOUR = 10
# Letters cover less than this share of a plain background.
_PLAIN_SHARE = 0.45
_LONGEST_PITCH = 1.75
# Narrower than a usual column of text, in heights of its letters.
_SHORT_LINE = 14
_LOOSE_PITCH = 1.6
_CONTINUES = frozenset(",-\u2013\u2014\u3001\u060c")
_ITEM = re.compile(r"(?:[-\u2013\u2014\u2022\u00b7\u25aa\u25e6*+\u203a]|\(?(?:\d{1,3}|\w)[.)])\s")


@dataclass(frozen=True, slots=True)
class Extent:
    """The drawn part of a text with letters of one pixel. `top` is above the baseline."""

    width: float
    height: float
    top: float


class Metrics(Protocol):
    """Measures the font of the translation."""

    def extent(self, text: str) -> Extent: ...

    def coverage(self, text: str, width: int, height: int, bold: bool) -> float:
        """The share of ink when the text fills this box."""
        ...


@dataclass(frozen=True, slots=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass(frozen=True)
class Place:
    """One paragraph of the picture."""

    lines: tuple[Fragment, ...]
    background: Colour
    ink: Colour
    # The background has one colour, so the old text can be painted over.
    plain: bool
    size: float
    bold: bool
    # From the top of the picture to the line that the first letters stand on.
    baseline: float

    @cached_property
    def text(self) -> str:
        text = self.lines[0].text
        for line in self.lines[1:]:
            text += space_between(text, line.text) + line.text
        return " ".join(text.split())

    @cached_property
    def box(self) -> Box:
        return _box(self.lines)

    @property
    def doubtful(self) -> bool:
        return any(line.doubtful for line in self.lines)


@dataclass(frozen=True, slots=True)
class Room:
    box: Box
    centred: bool = False


def _box(lines: Sequence[Fragment]) -> Box:
    return Box(
        round(min(line.left for line in lines)),
        round(min(line.top for line in lines)),
        round(max(line.right for line in lines)),
        round(max(line.bottom for line in lines)),
    )


def find_places(image: Image.Image, fragments: Sequence[Fragment], metrics: Metrics) -> list[Place]:
    """Describe every paragraph of an RGB picture."""
    return [describe(image, lines, metrics) for lines in group_paragraphs(fragments, metrics)]


def group_paragraphs(fragments: Sequence[Fragment], metrics: Metrics) -> list[list[Fragment]]:
    """Join the lines that follow each other in the same size and at the same edge."""

    def size(fragment: Fragment) -> float:
        return fragment.width / max(metrics.extent(fragment.text).width, 0.01)

    groups: list[list[Fragment]] = []
    for line in sorted(fragments, key=lambda item: (round(item.top / 6), item.left)):
        for group in groups:
            if _continues(group, line, size(group[-1]), size(line)):
                group.append(line)
                break
        else:
            groups.append([line])
    return [part for group in groups for part in _divide(group, size(group[0]))]


def _continues(group: list[Fragment], line: Fragment, last_size: float, size: float) -> bool:
    last = group[-1]
    pitch = (line.top + line.bottom - last.top - last.bottom) / 2
    if not 0.6 * last_size < pitch < _LONGEST_PITCH * max(last_size, size):
        return False
    if not 0.78 < size / last_size < 1.28:
        return False
    left = min(item.left for item in group)
    right = max(item.right for item in group)
    offsets = (
        line.left - left,
        line.right - right if line.right_to_left else line.left - left,
        (line.left + line.right - last.left - last.right) / 2,
    )
    # The other lines of a list entry begin under its text and not under its mark.
    hangs = _ITEM.match(group[0].text) and 0 < line.left - left < 3 * last_size
    if min(map(abs, offsets)) > 0.8 * last_size and not hangs:
        return False
    # The next word would have fitted, so the line ended on purpose.
    widest = max(right, line.right) - min(left, line.left)
    return widest - last.width <= line.first_word + last_size


def _divide(lines: list[Fragment], size: float) -> list[list[Fragment]]:
    """Separate the entries of a list or a menu, which look like the lines of a paragraph."""
    if len(lines) < 2:
        return [lines]
    marked = [bool(_ITEM.match(line.text)) for line in lines]
    # One number inside a text can be a date.
    if marked[0] or sum(marked) > 1:
        starts = marked
    elif _is_menu(lines, size):
        starts = [True] * len(lines)
    else:
        return [lines]
    groups: list[list[Fragment]] = []
    for line, begins in zip(lines, starts, strict=True):
        if begins or not groups:
            groups.append([line])
        else:
            groups[-1].append(line)
    return groups


def _is_menu(lines: list[Fragment], size: float) -> bool:
    if max(line.width for line in lines) >= _SHORT_LINE * size:
        return False
    first = [next(filter(str.isalnum, line.text), "") for line in lines]
    if any(letter.islower() for letter in first) or any(
        line.text[-1:] in _CONTINUES for line in lines[:-1]
    ):
        return False
    pitch = (lines[-1].top - lines[0].top) / (len(lines) - 1)
    if pitch >= _LOOSE_PITCH * size:
        return True
    # Some scripts have no capitals, so a tight column of them is more likely a text.
    has_capitals = all(letter.isupper() or letter.isdigit() for letter in first)
    return has_capitals and all(len(line.text.split()) <= 2 for line in lines)


def _distance(one: Colour, other: Colour) -> int:
    return max(abs(a - b) for a, b in zip(one, other, strict=True))


def describe(image: Image.Image, fragments: Sequence[Fragment], metrics: Metrics) -> Place:
    """Find the size and the colours of a paragraph in an RGB picture."""
    lines = tuple(fragments)
    box = _box(lines)
    crop = image.crop(
        (
            max(0, box.left - _BORDER),
            max(0, box.top - _BORDER),
            min(image.width, box.right + _BORDER),
            min(image.height, box.bottom + _BORDER),
        )
    )
    background, ink, plain = _colours(crop)
    extents = [metrics.extent(line.text) for line in lines]
    # The height alone is misled by a border in the box, and the width by another font.
    size = median(
        min(line.height / max(extent.height, 0.01), 1.12 * line.width / max(extent.width, 0.01))
        for line, extent in zip(lines, extents, strict=True)
    )
    first = extents[0]
    return Place(
        lines,
        background,
        ink,
        plain,
        size,
        plain and _is_bold(image, lines, background, metrics),
        lines[0].bottom - (first.height + first.top) * size,
    )


def _colours(crop: Image.Image) -> tuple[Colour, Colour, bool]:
    """Return the background, the colour of the letters and whether the background is plain."""
    counted: list[tuple[int, Colour]] = []
    for count, value in crop.getcolors(crop.width * crop.height) or ():
        assert isinstance(value, tuple)
        counted.append((count, (int(value[0]), int(value[1]), int(value[2]))))
    background = max(counted)[1]
    near = sum(count for count, colour in counted if _distance(colour, background) <= 12)
    plain = near > _PLAIN_SHARE * crop.width * crop.height
    farthest = max(_distance(colour, background) for _, colour in counted)
    letters = [item for item in counted if _distance(item[1], background) > 0.6 * farthest]
    if not letters:
        return background, background, plain
    # Each channel apart, so that the coloured edges of ClearType do no harm.
    total = sum(count for count, _ in letters)
    ink: list[int] = []
    for channel, base in enumerate(background):
        average = sum(count * colour[channel] for count, colour in letters) / total
        values = sorted(
            ((colour[channel], count) for count, colour in letters), reverse=average > base
        )
        seen = 0
        for value, count in values:
            seen += count
            if seen >= 0.12 * total:
                ink.append(value)
                break
    return background, (ink[0], ink[1], ink[2]), plain


def _is_bold(
    image: Image.Image, lines: tuple[Fragment, ...], background: Colour, metrics: Metrics
) -> bool:
    """Bold letters cover more of their line than regular ones."""
    from PIL import Image, ImageChops

    line = max(lines, key=lambda item: item.width)
    box = _box((line,))
    crop = image.crop((box.left, box.top, box.right, box.bottom))
    if not crop.width or not crop.height:
        return False
    difference = ImageChops.difference(crop, Image.new("RGB", crop.size, background)).convert("L")
    histogram = difference.histogram()
    strongest = max((value for value, count in enumerate(histogram) if count), default=0)
    if not strongest:
        return False
    ink = sum(value * count for value, count in enumerate(histogram)) / strongest
    share = ink / (crop.width * crop.height)
    regular, bold = (metrics.coverage(line.text, *crop.size, weight) for weight in (False, True))
    return abs(share - bold) < abs(share - regular)


class FreeSpace:
    """Measures how far the background of a paragraph goes before something else begins."""

    def __init__(self, image: Image.Image) -> None:
        from PIL import Image

        self._image = image
        self._taken = Image.new("L", image.size, 0)

    def take(self, box: Box) -> None:
        self._taken.paste(255, (box.left, box.top, box.right, box.bottom))

    def around(self, place: Place) -> Room:
        """Return the place with the free space to its right and below, or around a label."""
        box = place.box
        if not place.plain or not box.width or not box.height:
            return Room(box)
        width, height = self._image.size
        gap = max(4, round(place.size * 0.45))
        # The box of the engine can miss the edge of a letter.
        edge = max(2, round(place.size * 0.15))
        right = self._free((box.right + edge, box.top, width, box.bottom), place, columns=True)
        left = self._free((0, box.top, box.left - edge, box.bottom), place, columns=True, back=True)
        # A button or a cell has a border on both sides.
        enclosed = left < box.left - edge and right < width - box.right - edge
        centred = (
            len(place.lines) == 1
            and enclosed
            and abs(left - right) <= max(3, 0.12 * (left + right))
            and left + right < 6 * box.width
        )
        first = box.left - (max(0, left - gap) if centred else 0)
        last = box.right + max(0, right - gap)
        down = self._free((first, box.bottom + edge, last, height), place, columns=False)
        return Room(Box(first, box.top, last, box.bottom + max(0, down - gap)), centred)

    def _free(
        self, area: tuple[int, int, int, int], place: Place, *, columns: bool, back: bool = False
    ) -> int:
        """Count the free columns or rows from the start of an area, or from its end."""
        from PIL import Image, ImageChops

        if area[2] <= area[0] or area[3] <= area[1]:
            return 0
        crop = self._image.crop(area)
        difference = ImageChops.difference(crop, Image.new("RGB", crop.size, place.background))
        used = ImageChops.lighter(*(channel.point(_USED) for channel in difference.split()[:2]))
        used = ImageChops.lighter(used, difference.getchannel(2).point(_USED))
        used = ImageChops.lighter(used, self._taken.crop(area))
        if columns:
            used = used.transpose(Image.Transpose.TRANSPOSE)
        data = used.tobytes()
        length, count = used.size
        empty = bytes(length)
        order = range(count - 1, -1, -1) if back else range(count)
        return sum(
            1
            for _ in takewhile(
                lambda index: data[index * length : (index + 1) * length] == empty, order
            )
        )


_USED = [255 if value > _SAME_COLOUR else 0 for value in range(256)]
