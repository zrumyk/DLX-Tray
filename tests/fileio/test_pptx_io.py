"""A presentation keeps everything except its translated texts."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import lxml.etree as etree
import pytest

from dlx_tray.fileio.translation import EmptyFileError, SourceFile

DECK = Path(__file__).parents[1] / "fixtures" / "harbor_plan.pptx"
TEXTS = (
    "Harbor plan",
    "Boats leave at nine",
    "Bring a warm coat",
    "Speak slowly here",
    "Numbers",
    "Boat",
    "Seats",
    "Seagull",
    "North pier",
    "South pier",
    "Visitors",
    "Harbor office",
    "Visitors by month",
)


def parts(path: Path) -> dict[str, bytes]:
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def edited(tmp_path: Path, name: str, old: str, new: str) -> Path:
    """Change one part of the deck."""
    path = tmp_path / "edited.pptx"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for part, data in parts(DECK).items():
            if part == name:
                assert old in data.decode()
                data = data.decode().replace(old, new).encode()
            archive.writestr(part, data)
    return path


def test_slides_tables_groups_notes_and_chart_titles_are_read() -> None:
    assert SourceFile.read(DECK).segments == TEXTS


def test_only_the_texts_change(tmp_path: Path) -> None:
    source = SourceFile.read(DECK)
    destination = tmp_path / "out.pptx"

    source.save(destination, tuple(text.upper() for text in TEXTS))

    before, after = parts(DECK), parts(destination)
    assert list(before) == list(after)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {
        "ppt/slides/slide1.xml",
        "ppt/slides/slide2.xml",
        "ppt/slides/slide3.xml",
        "ppt/notesSlides/notesSlide1.xml",
        "ppt/charts/chart1.xml",
    }
    assert SourceFile.read(destination).segments == tuple(text.upper() for text in TEXTS)
    # Animations, links, numbers and the field with the slide number stay.
    slides = "".join(after[f"ppt/slides/slide{index}.xml"].decode() for index in (1, 2, 3))
    for kept in ("<p:timing", "hlinkClick", ">12<", 'type="slidenum"'):
        assert kept in slides


def test_unchanged_texts_change_nothing(tmp_path: Path) -> None:
    source = SourceFile.read(DECK)

    source.save(tmp_path / "same.pptx", source.segments)

    assert parts(tmp_path / "same.pptx") == parts(DECK)
    with pytest.raises(ValueError, match="Invalid"):
        source.save(tmp_path / "short.pptx", ("one",))


def runs(*texts: str) -> str:
    return "".join(f"<a:r>{text}</a:r>" for text in texts)


@pytest.mark.parametrize(
    ("content", "segments", "result"),
    [
        # Most letters decide the style, whatever the language marks say.
        (
            runs(
                '<a:rPr b="1"/><a:t>Go</a:t>',
                '<a:rPr lang="en"/><a:t> to the </a:t>',
                '<a:rPr lang="de"/><a:t>pier</a:t>',
            ),
            ("Go to the pier",),
            '<a:r><a:rPr lang="en"/><a:t>x</a:t></a:r>',
        ),
        (
            runs("<a:t>One</a:t>") + "<a:br/>" + runs("<a:t>Two</a:t>"),
            ("One", "Two"),
            "<a:r><a:t>x</a:t></a:r><a:br/><a:r><a:t>x</a:t></a:r>",
        ),
        (
            runs('<a:rPr><!-- b --><a:hlinkMouseOver r:id="x"/></a:rPr><a:t>One</a:t>')
            + "<!-- a -->"
            + runs("<a:t> and more</a:t>"),
            ("One", " and more"),
            '<a:r><a:rPr><!-- b --><a:hlinkMouseOver r:id="x"/></a:rPr><a:t>x</a:t></a:r>'
            "<a:r><a:t>x</a:t></a:r>",
        ),
        (runs("<a:t>12:30</a:t>"), (), "<a:r><a:t>12:30</a:t></a:r>"),
    ],
)
def test_runs_are_joined_between_breaks(
    tmp_path: Path, content: str, segments: tuple[str, ...], result: str
) -> None:
    root = etree.fromstring(parts(DECK)["ppt/slides/slide1.xml"])
    first = root.find(".//{*}txBody/{*}p")
    assert first is not None
    old = etree.tostring(first, encoding="unicode")
    namespace = (
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    )
    inner = old[old.index(">") + 1 : old.rindex("</a:p>")]
    path = edited(tmp_path, "ppt/slides/slide1.xml", inner, content)

    source = SourceFile.read(path)
    assert source.segments == (*segments, *TEXTS[1:])
    source.save(tmp_path / "out.pptx", (*("x" for _ in segments), *TEXTS[1:]))

    slide = etree.fromstring(parts(tmp_path / "out.pptx")["ppt/slides/slide1.xml"])
    written = slide.find(".//{*}txBody/{*}p")
    expected = etree.fromstring(f"<a:p {namespace}>{result}</a:p>")
    assert written is not None
    # The library crashes when it writes a comment alone in this form.
    assert [
        etree.tostring(item, method="c14n", exclusive=True) for item in written.iterfind("*")
    ] == [etree.tostring(item, method="c14n", exclusive=True) for item in expected.iterfind("*")]


def test_an_empty_or_damaged_presentation_is_refused(tmp_path: Path) -> None:
    empty = edited(tmp_path, "_rels/.rels", 'officeDocument"', 'other"')
    with pytest.raises(ValueError, match="no document"):
        SourceFile.read(empty)
    broken = tmp_path / "broken.pptx"
    broken.write_bytes(b"no archive")
    with pytest.raises(ValueError):
        SourceFile.read(broken)


def test_a_presentation_without_words_is_empty(tmp_path: Path) -> None:
    text = parts(DECK)["ppt/presentation.xml"].decode()
    start, end = text.index("<p:sldIdLst>"), text.index("</p:sldIdLst>")
    path = edited(tmp_path, "ppt/presentation.xml", text[start + len("<p:sldIdLst>") : end], "")
    with pytest.raises(EmptyFileError):
        SourceFile.read(path)


def test_what_stays_in_a_presentation_is_counted(tmp_path: Path) -> None:
    path = tmp_path / "deck.pptx"
    relations = "ppt/slides/_rels/slide1.xml.rels"
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    more = "".join(
        f'<Relationship Id="x{number}" Type="{kind}/{name}" Target="../extra/{name}.xml"/>'
        for number, name in enumerate(("diagramData", "chartEx"))
    )
    with ZipFile(DECK) as source, ZipFile(path, "w") as copy:
        for name in source.namelist():
            data = source.read(name)
            if name == relations:
                data = data.replace(b"</Relationships>", f"{more}</Relationships>".encode())
            copy.writestr(name, data)
        for name in ("diagramData", "chartEx"):
            copy.writestr(f"ppt/extra/{name}.xml", "<x/>")
    before, left = dict(SourceFile.read(DECK).left), dict(SourceFile.read(path).left)
    assert left == {**before, "diagrams": 1, "charts": 1} and before["comments"] >= 1
