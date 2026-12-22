"""Exercise PDF paragraph reconstruction and both translation exports."""

from pathlib import Path

import pytest
from docx import Document

from dlx_tray.core.models import NoteKind, PhilologicalNote
from dlx_tray.fileio import txt
from dlx_tray.fileio.pdf_io import (
    _document_paragraphs,
    _Line,
    _Page,
    read_pdf,
    write_pdf_translation,
)
from dlx_tray.fileio.translation import SourceFile

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SOURCE = FIXTURES / "field_notes.pdf"


def test_read_pdf_reconstructs_paragraphs_in_page_order() -> None:
    expected = []
    for page in range(1, 6):
        expected.extend(
            [
                f"Field notes {page}",
                "We walked the north trail just after sunrise. The first marker was "
                "hidden by tall grass. We cleared the path and recorded its position.",
                "The second marker stood beside a shallow creek. We took a bearing "
                "from the bridge and checked it against the map.",
                "The return route passed through a stand of birch trees.",
            ]
        )

    assert read_pdf(SOURCE) == expected


def test_read_pdf_reports_missing_text_layer() -> None:
    with pytest.raises(ValueError, match="no extractable text layer"):
        read_pdf(FIXTURES / "scanned_field_notes.pdf")


@pytest.mark.parametrize("suffix", [".docx", ".txt"])
def test_cross_page_sentence_exports_once_without_merging_structural_boundaries(
    tmp_path: Path, suffix: str
) -> None:
    source = FIXTURES / "page_continuations.pdf"
    expected = [
        "Field report",
        "We followed the river until the path turned toward the old bridge.",
        "The survey also covered",
        "i. the water level",
        "before the gates opened.",
        "The final observation concerned",
        "seasonal rainfall",
        "The team recorded three figures:",
        "one at each station.",
        "The last instrument was an altimeter, which needed calibration.",
    ]
    actual = read_pdf(source)
    assert [
        paragraph
        for paragraph in actual
        if paragraph != "Journal of field surveys" and not paragraph.isdecimal()
    ] == expected
    assert actual[:6] == [
        "Journal of field surveys",
        "Field report",
        expected[1],
        "1",
        "Journal of field surveys",
        "The survey also covered",
    ]
    assert [paragraph for paragraph in actual if paragraph.isdecimal()] == list(
        map(str, range(1, 8))
    )
    assert actual.count("Journal of field surveys") == 7
    destination = tmp_path / f"translated{suffix}"
    snapshot = SourceFile.read(source)
    snapshot.save(destination, tuple(map(str.upper, snapshot.segments)))
    assert _read_export(destination) == [text.upper() for text in actual]


def test_pdf_does_not_merge_ukrainian_list_markers_or_a_page_ending_high() -> None:
    fragments = [
        _Page(800, [_Line("Спостереження охоплювало", 72, 700, 710)]),
        _Page(800, [_Line("\u0430) перший пункт", 72, 90, 100)]),
        _Page(800, [_Line("ще один абзац", 72, 90, 100)]),
        _Page(800, [_Line("нижній регістр.", 72, 90, 100)]),
    ]
    assert _document_paragraphs(fragments) == [page.lines[0].text for page in fragments]


def test_pdf_notes_are_aligned_to_exported_paragraphs_and_skipped_in_txt(tmp_path: Path) -> None:
    docx = tmp_path / "pdf-comments.docx"
    txt = tmp_path / "pdf-comments.txt"
    notes = ((), (PhilologicalNote(NoteKind.GRAMMAR, "A note on the second paragraph."),))
    for path in (docx, txt):
        snapshot = SourceFile.read(SOURCE)
        snapshot.save(path, snapshot.segments, segment_notes=notes, include_notes_comments=True)

    reopened = Document(str(docx))
    assert [paragraph.text for paragraph in reopened.paragraphs] == read_pdf(SOURCE)
    assert [comment.text for comment in reopened.comments] == [notes[1][0].text]
    assert not reopened.paragraphs[0]._p.xpath(".//w:commentReference")
    assert reopened.paragraphs[1]._p.xpath(".//w:commentReference/@w:id") == ["0"]
    assert txt.read_text(encoding="utf-8") == "\n\n".join(read_pdf(SOURCE))


def _read_export(path: Path) -> list[str]:
    if path.suffix.lower() == ".docx":
        return [paragraph.text for paragraph in Document(str(path)).paragraphs]
    data = path.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    return data.decode("utf-8").split("\n\n")


@pytest.mark.parametrize("suffix", [".DOCX", ".txt"])
def test_pdf_exports_each_paragraph(tmp_path: Path, suffix: str) -> None:
    destination = tmp_path / f"translated{suffix}"
    snapshot = SourceFile.read(SOURCE)
    assert list(snapshot.segments) == read_pdf(SOURCE)
    translations = tuple(f"Переклад {number}" for number in range(1, 21))
    snapshot.save(destination, translations)
    assert _read_export(destination) == list(translations)


@pytest.mark.parametrize("suffix", [".docx", ".txt"])
def test_incomplete_pdf_export_keeps_existing_output(tmp_path: Path, suffix: str) -> None:
    destination = tmp_path / f"translated{suffix}"
    destination.write_bytes(b"previous output")
    snapshot = SourceFile.read(SOURCE)
    with pytest.raises(ValueError, match="Invalid file translation export"):
        snapshot.save(destination, snapshot.segments[:-1])
    assert destination.read_bytes() == b"previous output"
    assert list(tmp_path.iterdir()) == [destination]


def test_pdf_export_rejects_unsupported_format(tmp_path: Path) -> None:
    destination = tmp_path / "output.pdf"
    with pytest.raises(ValueError, match=r"\.docx or \.txt"):
        write_pdf_translation(destination, ["Text"])
    assert not destination.exists()


def test_pdf_docx_export_sanitizes_control_chars_and_read_enforces_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "sanitized.docx"
    write_pdf_translation(destination, ["First\x0cpage\x0bbreak\x00end"])
    assert [p.text for p in Document(str(destination)).paragraphs] == [
        "First\ufffdpage\ufffdbreak\ufffdend"
    ]

    monkeypatch.setattr(txt, "MAX_INPUT_FILE_BYTES", 10)
    with pytest.raises(ValueError, match="maximum supported size"):
        read_pdf(SOURCE)
