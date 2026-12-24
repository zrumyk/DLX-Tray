"""Tie the text of a picture to its places, and keep the ties while it is corrected."""

import re
from dataclasses import replace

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
        # The user has joined two paragraphs, also in the middle of a word.
        ("OneTwo\n\nThree", [("OneTwo", 0), ("Three", 2)]),
        ("One Two\n\nThree", [("One Two", 0), ("Three", 2)]),
        ("One\nTwo\n\nThree", [("One\nTwo", 0), ("Three", 2)]),
        ("One\n\nT-hree", [("One", 0), ("T-hree", 1)]),
        ("", []),
        ("zzz", [("zzz", None)]),
    ],
)
def test_ties_follow_the_edit(text: str, expected: list[tuple[str, int | None]]) -> None:
    tied = TiedText(THREE)
    assert tied.text == TEXT
    tied.edit(text)
    paragraphs = tied.paragraphs()
    assert [(item.text, item.place) for item in paragraphs] == expected
    # What is sent is what the editor shows.
    assert "\n\n".join(item.text for item in paragraphs) == re.sub(r"\n{2,}", "\n\n", text).strip()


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


def test_joined_places_are_named() -> None:
    tied = TiedText(THREE)
    tied.edit("One Two\n\nThree")
    assert [item.joined for item in tied.paragraphs()] == [(1,), ()]
    # The place of a deleted paragraph is not joined to another one.
    tied.edit("One\n\nThree")
    assert [item.joined for item in tied.paragraphs()] == [(), ()]


def test_the_only_place_keeps_a_new_text() -> None:
    tied = TiedText((Paragraph("Hello world", 0),))
    tied.edit("Something else")
    assert tied.paragraphs() == [Paragraph("Something else", 0)]


def test_a_line_that_was_cut_off_gets_its_rest() -> None:
    recognition = read(line("Boats wait", 0, right=100))
    assert combine(recognition, [[fragment("Boats wait here at the pier", 0)]]) == [
        Paragraph("Boats wait here at the pier", 0)
    ]


def test_an_unsure_line_keeps_the_order_of_the_text() -> None:
    recognition = read(
        line("aaa", 0), line("bbb with much more text here", 30, " "), line("ccc", 60, " ")
    )
    left = [
        fragment("aaa", 0, right=100),
        fragment("bbb", 30, right=100),
        fragment("ccc", 60, right=100),
    ]
    right = [fragment("more", 30, left=200)]
    assert combine(recognition, [left, right]) == [
        Paragraph("aaa bbb with much more text here ccc")
    ]


def test_right_to_left_places_keep_their_order() -> None:
    recognition = read(line("\u0623\u0628 \u062a\u062b", 0))
    first = replace(fragment("\u0623\u0628", 0, left=200), right_to_left=True)
    second = replace(fragment("\u062a\u062b", 0, right=100), right_to_left=True)
    assert [item.place for item in combine(recognition, [[second], [first]])] == [1, 0]


@pytest.mark.parametrize("left", ["One\n\nTwo", "One"])
def test_text_after_a_deleted_end_does_not_contain_it(left: str) -> None:
    tied = TiedText(THREE)
    tied.edit(left)
    tied.edit(left + "!")
    assert [item.joined for item in tied.paragraphs()] == [()] * (left.count("\n\n") + 1)
    # An undone deletion makes the paragraph one that can be joined again.
    tied.edit("One\n\nTwo\n\nThree")
    tied.edit("One\n\nTwo Three")
    assert [item.joined for item in tied.paragraphs()] == [(), (2,)]


def test_a_deleted_paragraph_that_is_written_anew_can_be_joined() -> None:
    tied = TiedText(THREE)
    tied.edit("One\n\nTwo\n\n")
    tied.edit("One\n\nTwo\n\nNew")
    assert tied.paragraphs()[2] == Paragraph("New", 2)
    tied.edit("One\n\nTwo New")
    assert [item.joined for item in tied.paragraphs()] == [(), (2,)]


def test_two_halves_of_a_row_are_not_doubled() -> None:
    recognition = read(line("Boats wait", 0, right=100), line("at the pier", 0, " ", left=110))
    whole = fragment("Boats wait at the pier", 0)
    assert [item.text for item in combine(recognition, [[whole]])] == ["Boats wait at the pier"]


def test_an_unsure_line_unties_everything_that_its_places_share() -> None:
    recognition = read(
        line("row one with much more text here", 0),
        line("two more", 30, " "),
        line("three", 60, " "),
    )
    first = [fragment("row", 0, right=100), fragment("two", 30, right=100)]
    second = [fragment("more", 30, left=200), fragment("three", 60, left=200)]
    third = [fragment("one", 0, left=200)]
    paragraphs = combine(recognition, [first, second, third])
    assert paragraphs == [Paragraph("row one with much more text here two more three")]


def test_a_text_without_paragraphs_can_be_edited() -> None:
    tied = TiedText()
    tied.edit("New")
    assert tied.paragraphs() == [Paragraph("New")]
