"""Tie the text of a picture to its places, and keep the ties while it is corrected."""

import pytest

from dlx_tray.services.ocr import Fragment, Recognition, TextLine
from dlx_tray.services.picture_text import Paragraph, TiedText, combine


def line(
    text: str, top: float, separator: str = "", *, left: float = 0, right: float = 300
) -> TextLine:
    return TextLine(text, left, top, right, top + 20, separator)


def fragment(text: str, top: float, *, left: float = 0, right: float = 300) -> Fragment:
    return Fragment(text, left, top + 2, right, top + 18, 20, 95)


def read(*lines: TextLine) -> Recognition:
    return Recognition("".join(item.separator + item.text for item in lines), False, lines)


def test_paragraphs_get_their_places() -> None:
    recognition = read(line("Title", 0), line("First", 40, "\n\n"), line("line", 65, " "))
    places = [[fragment("Title", 0)], [fragment("First", 40), fragment("line", 65)]]
    assert combine(recognition, places) == [Paragraph("Title", 0), Paragraph("First line", 1)]
    # Without places the text is the one of the reading.
    assert combine(recognition, []) == [Paragraph("Title"), Paragraph("First line")]


def test_a_list_is_divided_and_a_place_is_joined() -> None:
    recognition = read(
        line("1. One", 0),
        line("2. Two", 30, "\n"),
        line("goes on", 60, "\n\n"),
        line("here", 90, "\n"),
    )
    places = [
        [fragment("1. One", 0)],
        [fragment(text, top) for text, top in (("2. Two", 30), ("goes on", 60), ("here", 90))],
    ]
    assert combine(recognition, places) == [
        Paragraph("1. One", 0),
        Paragraph("2. Two goes on\nhere", 1),
    ]


def test_buttons_in_one_line_are_divided() -> None:
    recognition = read(line("Save Cancel", 0))
    save, cancel = fragment("Save", 0, right=100), fragment("Cancel", 0, left=200)
    assert combine(recognition, [[cancel], [save]]) == [
        Paragraph("Save", 1),
        Paragraph("Cancel", 0),
    ]
    # Places that miss much of the line must not shorten the text.
    recognition = read(line("Save all of the changes now Cancel", 0))
    assert combine(recognition, [[cancel], [save]]) == [
        Paragraph("Save all of the changes now Cancel")
    ]


def test_text_of_one_reading_alone_is_kept() -> None:
    recognition = read(line("Title", 0), line("doubtful", 40, "\n\n"), line("end", 60, "\n"))
    places = [[fragment("Title", 0)], [fragment("Button", 100)], [fragment("Top", -30)]]
    assert combine(recognition, places) == [
        Paragraph("Top", 2),
        Paragraph("Title", 0),
        Paragraph("doubtful\nend"),
        Paragraph("Button", 1),
    ]
    assert combine(Recognition(""), places[:1]) == [Paragraph("Title", 0)]


def test_a_button_of_the_second_reading_keeps_its_order() -> None:
    recognition = read(line("Discard", 0, left=100, right=180), line("Cancel", 0, " ", left=200))
    places = [
        [fragment("Discard", 0, left=100, right=180)],
        [fragment("Cancel", 0, left=200)],
        [fragment("Save", 1, right=80)],
    ]
    assert [item.text for item in combine(recognition, places)] == ["Save", "Discard", "Cancel"]


THREE = (Paragraph("One", 0), Paragraph("Two", 1), Paragraph("Three", 2))
TEXT = "One\n\nTwo\n\nThree"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (TEXT, [("One", 0), ("Two", 1), ("Three", 2)]),
        ("One\n\nTwo more\n\nThree", [("One", 0), ("Two more", 1), ("Three", 2)]),
        # Letters before the first one of a paragraph belong to it.
        ("One\n\nxTwo\n\nThree", [("One", 0), ("xTwo", 1), ("Three", 2)]),
        # A deleted paragraph leaves its place, with or without its empty lines.
        ("One\n\nThree", [("One", 0), ("Three", 2)]),
        ("One\n\n\n\nThree", [("One", 0), ("Three", 2)]),
        ("Two\n\nThree", [("Two", 1), ("Three", 2)]),
        ("One\n\nTwo", [("One", 0), ("Two", 1)]),
        # An added one belongs to the paragraph before it.
        ("One\n\nnew\n\nTwo\n\nThree", [("One", 0), ("new", 0), ("Two", 1), ("Three", 2)]),
        ("One\n\nTwo\n\nThree\n\nnew", [("One", 0), ("Two", 1), ("Three", 2), ("new", 2)]),
        ("OneTwo\n\nThree", [("One", 0), ("Two", 1), ("Three", 2)]),
        # A replaced border: the new text belongs to the first paragraph.
        ("One\n\nT-hree", [("One", 0), ("T-", 1), ("hree", 2)]),
        ("", []),
        ("zzz", [("zzz", None)]),
    ],
)
def test_ties_follow_the_edit(text: str, expected: list[tuple[str, int | None]]) -> None:
    tied = TiedText(THREE)
    assert tied.text == TEXT
    tied.edit(text)
    assert [(item.text, item.place) for item in tied.paragraphs()] == expected


def test_undo_brings_the_ties_back() -> None:
    tied = TiedText(THREE)
    for text in ("One\n\nThree", "One", "", "One", "One\n\nThree", TEXT):
        tied.edit(text)
    assert tied.paragraphs() == list(THREE)
    tied.edit("One\n\nThree")
    tied.edit("One!\n\nThree")
    assert tied.paragraphs() == [Paragraph("One!", 0), Paragraph("Three", 2)]


def test_text_without_a_place() -> None:
    tied = TiedText((Paragraph("One", 0), Paragraph("Two"), Paragraph("Three", 1)))
    tied.edit("One\n\nTwo and\n\nThree")
    assert tied.paragraphs() == [Paragraph("One", 0), Paragraph("Two and"), Paragraph("Three", 1)]
    assert TiedText().paragraphs() == []
