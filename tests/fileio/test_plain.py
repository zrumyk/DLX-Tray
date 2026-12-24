"""Documents saved as plain text keep their texts and their order, and lose the formatting."""

import re
from pathlib import Path
from time import perf_counter

import pytest
from docx import Document
from hypothesis import given, settings
from hypothesis import strategies as st

from dlx_tray.fileio.markdown import parse_markdown
from dlx_tray.fileio.plain import markdown_text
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
        ("Text `\ufffc` end `\U000f0000`", "TEXT \ufffc END \U000f0000"),
        ("Intro\n\n```sh``` is it.\n\nEnd", "INTRO\n\nsh IS IT.\n\nEND"),
        ("Text\n\n    <a> * __b__\n\n\n    y\n\nEnd", "TEXT\n\n    <a> * __b__\n\n\n    y\n\nEND"),
        ("- ~~~\n  a_*b*\n\n\n  c  \n  ~~~\n- End", "- a_*b*\n\n\n  c  \n\n- END"),
        ("- # Head\n- `c`", "- HEAD\n- c"),
        ("<pre>\na_b *c* &lt;\n</pre>\n\nEnd", "a_b *c* <\n\nEND"),
        ("See [[Page|Label]] and [[Other]] {{ x | f }}", "SEE Label AND Other {{ x | f }}"),
        ("[Text](a(b(c(d)))) end\n\n[id]: https://a.example\n  \"A title\"", "TEXT END"),
        ("::: tip\nText\n:::\n\nTerm\n: Meaning", "TEXT\n\nTERM\nMEANING"),
        ("Text\n\n| 10*20 | **a** *b* c |\n|--|--|", "TEXT\n\n10*20\tA B C"),
        ("Price* applies, *only today, a ~~ b", "PRICE* APPLIES, *ONLY TODAY, A ~~ B"),
        ("***Both** one* and _two_ ~~three~~", "BOTH ONE AND TWO THREE"),
        ("<!-- note --> Shown\n\nText", "Shown\n\nTEXT"),
        ("<style>a{}</style> Shown\n\nText", "Shown\n\nTEXT"),
        ("<ul><li>One</li><li>Two</li></ul>\n\nText", "One Two\n\nTEXT"),
        ("One  \n  two", "ONE\nTWO"),
        ("Soft\n**break** here\\\nforced", "SOFT BREAK HERE\nFORCED"),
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


def test_subtitles_keep_what_a_translation_says(tmp_path: Path) -> None:
    path = tmp_path / "film.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nText\n", encoding="utf-8")
    destination = tmp_path / "out.txt"
    SourceFile.read(path).save(destination, ("If 1 < 2 then 3 > 2 {really}",))
    assert destination.read_text("utf-8") == "If 1 < 2 then 3 > 2 {really}"


def test_word_keeps_changes_fields_controls_and_boxes(tmp_path: Path) -> None:
    from docx.oxml import parse_xml

    space = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def run(text: str) -> str:
        return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'

    document = Document()
    body = document.element.body
    for number, xml in enumerate(
        (
            f"<w:p {space}>{run('See ')}<w:fldSimple w:instr='REF'>{run('Figure 1')}</w:fldSimple>"
            f"<w:ins w:id='1' w:author='a'>{run(' now')}</w:ins>"
            "<w:del w:id='2' w:author='a'><w:r><w:delText>old</w:delText></w:r></w:del></w:p>",
            f"<w:sdt {space}><w:sdtContent><w:p>{run('Controlled')}</w:p></w:sdtContent></w:sdt>",
            f"<w:p {space}>{run('Beside')}<w:r><w:pict><w:txbxContent><w:p>{run('Boxed')}</w:p>"
            "</w:txbxContent></w:pict></w:r><w:r><w:br/></w:r><w:r><w:tab/></w:r></w:p>",
        )
    ):
        body.insert(number, parse_xml(xml))
    path = tmp_path / "changes.docx"
    document.save(str(path))
    source = SourceFile.read(path)
    destination = tmp_path / "out.txt"
    source.save(destination, source.segments)
    assert destination.read_text("utf-8").split("\n") == [
        "See Figure 1 now",
        "Controlled",
        "Beside",
        "\t",
        "Boxed",
    ]


def test_tables_inside_a_cell_stay_there(tmp_path: Path) -> None:
    document = Document()
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Outer"
    inner = table.cell(0, 1).add_table(rows=2, cols=1)
    inner.cell(0, 0).text, inner.cell(1, 0).text = "One", "Two"
    path = tmp_path / "nested.docx"
    document.save(str(path))
    assert _saved(path, tmp_path) == "OUTER\tONE TWO"


@given(st.text(alphabet='aB1 \n`~#>*_-+[]()!|:$<>\\\t"=.', max_size=80))
@settings(max_examples=400, deadline=None)
def test_every_translation_stands_once_and_in_order(content: str) -> None:
    pieces = parse_markdown(content)
    names = [f"\u0416{number}\u0416" for number in range(len(pieces.items))]
    text = markdown_text(content, names)
    assert re.findall("\u0416\\d+\u0416", text) == names


def test_a_long_line_of_spaces_is_quick() -> None:
    started = perf_counter()
    markdown_text("    x" + " " * 50_000 + "y\n\n|" + " " * 50_000 + "\n\nText", ["Text"])
    assert perf_counter() - started < 2


def test_a_workbook_has_no_plain_text(tmp_path: Path) -> None:
    source = SourceFile.read(FIXTURES / "garden.xlsx")
    assert source.output_suffixes == (".xlsx",)
    with pytest.raises(ValueError, match="Invalid"):
        source.save(tmp_path / "out.txt", source.segments)
