"""Where paragraphs stand in a picture, their colours and the free space around them."""

from dataclasses import replace

import pytest
from PIL import Image, ImageDraw, ImageFont

from dlx_tray.services.ocr import Fragment
from dlx_tray.services.placement import (
    Box,
    Extent,
    FreeSpace,
    Metrics,
    Place,
    find_places,
    group_paragraphs,
)

BLUE, WHITE, GREY = (0, 95, 184), (255, 255, 255), (240, 240, 240)


class Plain(Metrics):
    """Letters of half their size, without a real font."""

    def extent(self, text: str) -> Extent:
        return Extent(len(text) / 2, 0.75, -0.75)

    def coverage(self, text: str, width: int, height: int, bold: bool) -> float:
        return 0.9 if bold else 0.3


def line(text: str, left: float, top: float, size: float = 16) -> Fragment:
    word = len(text.split()[0]) * size / 2
    return Fragment(text, left, top, left + len(text) * size / 2, top + size * 0.75, word, 95)


def texts(*fragments: Fragment) -> list[list[str]]:
    return [[item.text for item in group] for group in group_paragraphs(fragments, Plain())]


def test_lines_of_a_paragraph_stay_together() -> None:
    first, second = line("The office opens at nine", 20, 20), line("in the morning", 20, 40)

    assert texts(second, first) == [["The office opens at nine", "in the morning"]]


def test_list_items_headings_and_columns_stand_apart() -> None:
    items = line("Warm socks", 50, 56), line("Paper map", 50, 92)
    assert len(texts(*items)) == 2
    # Close lines whose next word would have fitted are entries of a menu.
    assert len(texts(line("New", 20, 20), line("Save all of the files", 20, 40))) == 2
    assert len(texts(line("Harbour", 20, 20, 24), line("opens at nine", 20, 44))) == 2
    assert len(texts(line("left side", 20, 20), line("right side", 300, 40))) == 2


@pytest.mark.parametrize(
    "items",
    [
        ("1. Open the door", "2. Close the window", "3. Call the office"),
        ("- Milk and bread", "- Fresh apples", "- Orange juice"),
        ("Settings", "Downloads", "Bookmarks", "History"),
        (
            "- The harbour office opens at half past eight in the morning",
            "- The boats leave from the northern pier at nine in the week",
        ),
    ],
)
def test_items_of_similar_width_stand_apart(items: tuple[str, ...]) -> None:
    lines = [line(text, 20, 20 + 24 * index) for index, text in enumerate(items)]

    assert texts(*lines) == [[text] for text in items]


def test_a_loose_column_without_capitals_is_a_menu() -> None:
    items = "\u6e2f\u306e\u5730\u56f3", "\u8239\u306e\u6642\u9593"
    assert len(texts(*(line(text, 20, 20 + 27 * i) for i, text in enumerate(items)))) == 2


@pytest.mark.parametrize(
    "wrapped",
    [
        ("The small harbour office of the town of", "Seagull Bay opens at nine"),
        ("Bring your ticket", "and your coat"),
        ("Bitte beachten Sie die", "Öffnungszeiten der", "Hafenverwaltung"),
        ("\u6e2f\u306e\u4e8b\u52d9\u6240\u306f", "\u4e5d\u6642\u306b\u958b\u304f"),
        ("Der Hafen bleibt wegen des Sturms bis zum", "3. Oktober geschlossen und danach"),
        ("Please ask for the harbour master", "J. Miller at the northern pier"),
    ],
)
def test_a_wrapped_sentence_stays_together(wrapped: tuple[str, ...]) -> None:
    lines = [line(text, 20, 20 + 22 * index) for index, text in enumerate(wrapped)]

    assert len(texts(*lines)) == 1


def test_the_lines_of_a_list_entry_begin_under_its_text() -> None:
    lines = (
        line("1. The harbour office opens at nine in the morning", 20, 20),
        line("and closes at five", 42, 42),
        line("2. The boats leave from the northern pier at ten", 20, 64),
    )

    assert texts(*lines) == [[lines[0].text, lines[1].text], [lines[2].text]]


def test_centred_and_right_to_left_lines_are_joined() -> None:
    assert len(texts(line("The office opens at", 20, 20), line("nine sharp", 56, 40))) == 1
    right = [
        replace(line("abcdefghijklmnop", 100, 20), right_to_left=True),
        replace(line("abcdefgh", 164, 40), right_to_left=True),
    ]
    assert len(texts(*right)) == 1


def picture() -> Image.Image:
    """Grey paper with a line of text, a button and a border."""
    image = Image.new("RGB", (400, 200), GREY)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("segoeui.ttf", 16)
    draw.text((20, 20), "Open", (20, 20, 20), font)
    draw.rectangle((20, 100, 140, 130), BLUE)
    draw.text((62, 105), "Open", WHITE, font)
    draw.line((300, 0, 300, 199), (0, 0, 0))
    return image


def written(x: int, y: int) -> Fragment:
    """The box of "Open" at this point."""
    font = ImageFont.truetype("segoeui.ttf", 16)
    left, top, right, bottom = font.getbbox("Open")
    return Fragment("Open", x + left, y + top, x + right, y + bottom, 34, 95)


def describe(image: Image.Image, fragment: Fragment) -> Place:
    return find_places(image, [fragment], Plain())[0]


def test_colours_come_from_the_picture() -> None:
    text = describe(picture(), written(20, 20))
    assert text.background == GREY and text.plain and not text.bold
    assert max(text.ink) < 60

    button = describe(picture(), written(62, 105))
    assert button.background == BLUE and min(button.ink) > 220


def test_a_photo_is_not_plain_and_an_empty_place_does_no_harm() -> None:
    noise = Image.merge("RGB", [Image.effect_noise((200, 100), 80)] * 3)
    assert not describe(noise, Fragment("Open", 20, 20, 80, 40, 60, 95)).plain

    blank = describe(Image.new("RGB", (50, 50)), Fragment("i", 10, 10, 10, 10, 0, 95))
    assert blank.plain and not blank.bold


def test_free_space_ends_at_the_next_thing() -> None:
    image = picture()
    space = FreeSpace(image)
    text = describe(image, written(20, 20))

    room = space.around(text)
    assert not room.centred
    assert 20 <= room.box.left < 24 and 280 < room.box.right < 300 and 80 < room.box.bottom < 100

    space.take(Box(150, 20, 200, 60))
    assert space.around(text).box.right < 150


def test_a_label_keeps_the_middle_of_its_button() -> None:
    image = picture()
    button = describe(image, written(62, 105))

    room = FreeSpace(image).around(button)

    assert room.centred
    assert 20 < room.box.left < 36 and 124 < room.box.right < 141 and room.box.bottom <= 130


@pytest.mark.parametrize("box", [(0, 0, 400, 200), (0, 190, 40, 200), (380, 0, 400, 12)])
def test_places_at_the_edge_have_no_room_outside(box: tuple[int, int, int, int]) -> None:
    image = Image.new("RGB", (400, 200), GREY)

    room = FreeSpace(image).around(describe(image, Fragment("Open", *box, 34, 95))).box

    assert 0 <= room.left <= room.right <= 400 and 0 <= room.top <= room.bottom <= 200
