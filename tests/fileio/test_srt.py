"""SRT subtitles keep their numbers, times, tags and lines."""

import re
from pathlib import Path

import pytest

from dlx_tray.fileio.srt import wrap_lines
from dlx_tray.fileio.translation import EmptyFileError, SourceFile

SUBTITLES = (
    "1\r\n00:00:01,000 --> 00:00:03,500\r\nThe harbour opens\r\nat half past eight.\r\n\r\n"
    "2\r\n00:00:04,000 --> 00:00:06,000 X1:10 X2:20\r\n{\\an8}<i>Bring your ticket.</i>\r\n\r\n"
    "3\r\n00:00:07,000 --> 00:00:08,000\r\n- Is it open?\r\n- Not yet.\r\n\r\n\r\n"
    "4\r\n00:00:09,000 --> 00:00:10,000\r\n\u266a 1999 \u266a\r\n\r\n"
    "5\r\n00:00:11,000 --> 00:00:12,000\r\n\r\n"
)


def source(tmp_path: Path, content: str) -> SourceFile:
    path = tmp_path / "film.srt"
    path.write_bytes(content.encode())
    return SourceFile.read(path)


def test_texts_are_found_and_the_file_survives_a_round_trip(tmp_path: Path) -> None:
    file = source(tmp_path, SUBTITLES)

    assert file.segments == (
        "The harbour opens at half past eight.",
        "Bring your ticket.",
        "Is it open?",
        "Not yet.",
    )
    file.save(tmp_path / "same.srt", file.segments)
    assert (tmp_path / "same.srt").read_bytes() == SUBTITLES.encode()


def test_a_translation_changes_only_the_texts(tmp_path: Path) -> None:
    file = source(tmp_path, SUBTITLES)
    words = "Hafen macht um halb neun auf.", "Fahrkarte\nmitbringen.", "Offen?", "Noch nicht."

    file.save(tmp_path / "out.srt", words)

    result = (tmp_path / "out.srt").read_bytes().decode()
    assert "\r\nHafen macht um\r\nhalb neun auf.\r\n\r\n2\r\n" in result
    assert "{\\an8}<i>Fahrkarte mitbringen.</i>\r\n" in result
    assert "\r\n- Offen?\r\n- Noch nicht.\r\n" in result
    kept = re.compile(r"^(?:\d+|.*-->.*|)\r$", re.MULTILINE)
    assert kept.findall(result) == kept.findall(SUBTITLES)
    assert "\n" not in result.replace("\r\n", "")


@pytest.mark.parametrize(
    ("text", "count", "expected"),
    [
        ("one", 2, "one"),
        ("one two", 3, "one\ntwo"),
        ("a bb ccc dddd", 2, "a bb ccc\ndddd"),
        ("incomprehensibilities is a", 3, "incomprehensibilities\nis\na"),
    ],
)
def test_lines_are_divided_evenly(text: str, count: int, expected: str) -> None:
    assert wrap_lines(text, count, "\n") == expected


def test_subtitles_without_a_blank_line_between_them_stay_apart(tmp_path: Path) -> None:
    time = "00:00:01,000 --> 00:00:02,000\n"
    content = f"1\n{time}Hello there\n2\n{time}In 1999\n1999\n{time}Third\n"

    file = source(tmp_path, content)

    assert file.segments == ("Hello there", "In 1999", "Third")
    assert file.assemble(file.segments) == content


def test_a_file_without_subtitles_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no subtitles"):
        source(tmp_path, "Just a letter.\n")
    with pytest.raises(EmptyFileError):
        source(tmp_path, "1\n00:00:01,000 --> 00:00:03,500\n...\n")
