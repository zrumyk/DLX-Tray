"""Documents saved as plain text keep their texts and their order, and lose the formatting."""

from pathlib import Path

import pytest
from docx import Document

from dlx_tray.fileio.translation import SourceFile

FIXTURES = Path(__file__).parents[1] / "fixtures"


def _saved(path: Path, tmp_path: Path) -> str:
    """The text file with every translation in capitals."""
    source = SourceFile.read(path)
    destination = tmp_path / "out.TXT"
    source.save(destination, tuple(text.upper() for text in source.segments))
    return destination.read_bytes().decode()


def test_word_paragraphs_and_tables(tmp_path: Path) -> None:
    document = Document()
    document.add_heading("Harbour tour")
    paragraph = document.add_paragraph("Boats leave ")
    paragraph.add_run("every hour").bold = True
    document.add_paragraph()
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip(table._cells, ("Name", "Price", "Adult\nor child", "12"), strict=True):
        cell.text = text
    document.add_paragraph("The end")
    document.sections[0].header.paragraphs[0].text = "Page of the harbour"
    path = tmp_path / "tour.docx"
    document.save(str(path))
    assert _saved(path, tmp_path) == (
        "HARBOUR TOUR\nBOATS LEAVE EVERY HOUR\n\nNAME\tPRICE\nADULT OR CHILD\t12\nTHE END"
    )


def test_slides_with_tables_charts_and_notes(tmp_path: Path) -> None:
    text = _saved(FIXTURES / "harbor_plan.pptx", tmp_path)
    slides = text.split("\n\n")
    assert slides[0].startswith("HARBOR PLAN\n") and "BOAT\tSEATS\nSEAGULL\t" in text
    source = SourceFile.read(FIXTURES / "harbor_plan.pptx")
    assert all(segment.upper() in text for segment in source.segments)


def test_subtitles_without_numbers_times_and_tags(tmp_path: Path) -> None:
    path = tmp_path / "film.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n<i>The lighthouse</i>\nis {\\an8}old.\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\n- Is it?\n- Yes, it is\n  very old.\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\n1 < 2\n",
        encoding="utf-8",
    )
    assert _saved(path, tmp_path) == (
        "THE LIGHTHOUSE IS OLD.\n- IS IT?\n- YES, IT IS VERY OLD.\n1 < 2"
    )


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("---\ntitle: x\n---\n# Harbour *tour* #\n\nText\n", "HARBOUR TOUR\n\nTEXT"),
        ("Title\n=====\n\nPart\n---\nText\n\n***\n\nEnd", "TITLE\n\nPART\n\nTEXT\n\nEND"),
        ("A **bold** and ~~old~~ [quay](https://a.example/x_y_z)", "A BOLD AND OLD QUAY"),
        ("***Bold*** end", "BOLD END"),
        ("*Lean* text", "LEAN TEXT"),
        ("See <https://b.example/a_b>, `run_me --*`", "SEE https://b.example/a_b, run_me --*"),
        ("Mail a_b@c.example or https://b.example/_x", "MAIL a_b@c.example OR https://b.example/_x"),
        ("> [!NOTE]\n> Bring a coat\n> and a hat", "BRING A COAT AND A HAT"),
        ("* One\n* [x] Two\n  1. **2024** three", "- ONE\n- [x] TWO\n  1. 2024 THREE"),
        ("| Name | Price |\n|:--|--:|\n| Child \\| baby | **0** |", "NAME\tPRICE\nCHILD | BABY\t0"),
        ("```python\ndef f(*a):\n\treturn a_b\n```\nText", "def f(*a):\n\treturn a_b\n\nTEXT"),
        ("![Map](m.png) and [ref][id]\n\n[id]: https://c.example", "MAP AND REF"),
        ("Break\\\nhere<br>and <b>there</b>", "BREAK\nHERE AND THERE"),
        ("AT&amp;T, 2 \\* 3 snake_case", "AT&T, 2 * 3 SNAKE_CASE"),
        ("Text <!-- a *note* --> end[^1]\n\n[^1]: Note", "TEXT  END[^1]\n\n[^1]: NOTE"),
        ("Text `\ufffc` end `\U000f0000`", "TEXT  END"),
    ],
)  # fmt: skip
def test_markdown_without_its_marks(tmp_path: Path, content: str, expected: str) -> None:
    path = tmp_path / "guide.md"
    path.write_bytes(content.encode())
    assert _saved(path, tmp_path) == expected


def test_marks_in_a_translation_stay(tmp_path: Path) -> None:
    path = tmp_path / "guide.md"
    path.write_bytes(b"# Text\n\n| Text |\n|---|\n")
    destination = tmp_path / "out.txt"
    SourceFile.read(path).save(destination, ("# a_b *c*", "| x | <b>"))
    assert destination.read_text("utf-8") == "# a_b *c*\n\n| x | <b>"


def test_a_workbook_has_no_plain_text(tmp_path: Path) -> None:
    source = SourceFile.read(FIXTURES / "garden.xlsx")
    assert source.output_suffixes == (".xlsx",)
    with pytest.raises(ValueError, match="Invalid"):
        source.save(tmp_path / "out.txt", source.segments)
