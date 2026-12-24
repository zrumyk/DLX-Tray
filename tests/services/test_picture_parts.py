"""Cuts between the texts of a picture."""

import pytest
from PIL import Image, ImageDraw

from dlx_tray.services.picture_parts import Part, divide


def _paper(width: int, height: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("L", (width, height), 255)
    return image, ImageDraw.Draw(image)


def _lines(draw: ImageDraw.ImageDraw, left: int, right: int, tops: range, height: int = 24) -> None:
    for top in tops:
        draw.rectangle((left, top, right, top + height - 1), fill=0)


def _covers(parts: list[Part], image: Image.Image) -> None:
    """The parts hold every pixel once."""
    canvas = Image.new("L", image.size, 0)
    for part in parts:
        assert canvas.crop(part).getextrema() == (0, 0)
        canvas.paste(1, (part.left, part.top, part.right, part.bottom))
    assert canvas.getextrema() == (1, 1)


def _cuts_no_ink(parts: list[Part], image: Image.Image) -> None:
    for part in parts:
        for edge in (part.top, part.bottom):
            if 0 < edge < image.height:
                row = image.crop((part.left, edge - 2, part.right, edge + 2))
                assert row.getextrema()[0] == 255, part
        for edge in (part.left, part.right):
            if 0 < edge < image.width:
                column = image.crop((edge - 2, part.top, edge + 2, part.bottom))
                assert column.getextrema()[0] == 255, part


def test_lines_are_kept_whole() -> None:
    image, draw = _paper(2003, 2001)
    _lines(draw, 20, 1980, range(20, 1960, 40))
    parts = divide(image, 4)
    assert len(parts) == 4
    _covers(parts, image)
    _cuts_no_ink(parts, image)


def test_columns_without_common_rows_are_cut_between_them() -> None:
    image, draw = _paper(3000, 1600)
    _lines(draw, 20, 460, range(10, 1560, 40), height=28)
    # These lines cover the spaces of the others.
    _lines(draw, 560, 2960, range(30, 1560, 40), height=28)
    parts = divide(image, 6)
    assert len(parts) >= 4
    assert {part.left for part in parts} >= {0} and any(480 < part.left < 560 for part in parts)
    _covers(parts, image)
    _cuts_no_ink(parts, image)


def test_a_thin_border_does_not_stop_a_cut() -> None:
    image, draw = _paper(2000, 1600)
    _lines(draw, 20, 1900, range(20, 1560, 40))
    draw.line((1950, 0, 1950, 1599), fill=0, width=2)
    assert len(divide(image, 4)) == 4


def test_a_line_across_the_space_of_two_columns_is_not_cut() -> None:
    image, draw = _paper(3000, 1600)
    _lines(draw, 20, 460, range(10, 1400, 40), height=28)
    _lines(draw, 560, 2960, range(30, 1400, 40), height=28)
    # Letters of a status line, with small gaps.
    for left in range(20, 1500, 20):
        draw.rectangle((left, 1540, left + 11, 1563), fill=0)
    parts = divide(image, 6)
    assert len(parts) > 2
    _covers(parts, image)
    assert len([part for part in parts if part.top <= 1540 < part.bottom]) == 1


def test_a_space_that_follows_the_words_is_not_a_column() -> None:
    image, draw = _paper(2000, 1600)
    for left, right in ((20, 960), (990, 1900)):
        _lines(draw, left, right, range(20, 1560, 40))
    assert {(part.left, part.right) for part in divide(image, 4)} == {(0, 2000)}


@pytest.mark.parametrize("fill", [0, 255])
def test_a_picture_without_spaces_stays_whole(fill: int) -> None:
    """An empty one has nothing to share out, a dark one no place for a cut."""
    assert divide(Image.new("L", (1600, 1200), fill), 4) == [Part(0, 0, 1600, 1200)]


def test_a_picture_with_little_text_stays_whole() -> None:
    image, draw = _paper(3000, 2000)
    _lines(draw, 20, 900, range(20, 1960, 160))
    assert divide(image, 4) == [Part(0, 0, 3000, 2000)]


def test_a_small_rest_is_not_cut_off() -> None:
    image, draw = _paper(1600, 1200)
    _lines(draw, 20, 1580, range(6, 26, 40), height=10)
    draw.rectangle((0, 40, 1599, 1199), fill=0)
    assert divide(image, 4) == [Part(0, 0, 1600, 1200)]
    assert len(divide(image, 1)) == 1
