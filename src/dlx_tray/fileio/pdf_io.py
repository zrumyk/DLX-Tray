"""Reconstruct paragraphs from a PDF text layer and export their translations."""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from re import compile as re_compile
from statistics import median_low

import pdfplumber
from docx import Document

from dlx_tray.core.models import PhilologicalNote

from .docx_io import _NoteComments, _save_docx, sanitize_xml_text
from .txt import check_input_file_size, write_txt

_LIST_MARKER = re_compile(
    r"^(?:[•◦▪‣●\u2013\u2014*-]|\(?\d+(?:\.\d+)*[.)]|\(?[^\W\d_][.)]|\(?[ivxlIVXL]+[.)])\s"
)
_PAGE_NUMBER = re_compile(r"(?:page\s+)?\d+(?:\s*(?:of|/)\s*\d+)?")
_SENTENCE_END = tuple('.!?…:;»”"。！？')  # noqa: RUF001
_CONTINUATION_PUNCTUATION = ",)]"


class NoTextLayerError(ValueError):
    """The PDF contains no extractable text."""


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    left: float
    top: float
    bottom: float
    bold: bool = False

    @property
    def height(self) -> float:
        return self.bottom - self.top


@dataclass(frozen=True, slots=True)
class _Page:
    height: float
    lines: list[_Line]

    def margin_line(self, *, header: bool) -> str:
        if not self.lines:
            return ""
        line = self.lines[0 if header else -1]
        margin = line.bottom if header else self.height - line.top
        if margin > 0.1 * self.height:
            return ""
        if len(self.lines) > 1:
            gap = self.lines[1].top - line.bottom if header else line.top - self.lines[-2].bottom
            if gap < 1.5 * line.height:
                return ""
        return line.text.casefold()


def read_pdf(path: Path) -> list[str]:
    """Return reconstructed paragraphs in page order, or raise if there is no text layer."""
    check_input_file_size(path)
    pages: list[_Page] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            lines = [
                _Line(
                    text,
                    line["x0"],
                    line["top"],
                    line["bottom"],
                    all("bold" in char.get("fontname", "").lower() for char in line["chars"]),
                )
                for line in page.extract_text_lines()
                if (text := line["text"].strip())
            ]
            pages.append(_Page(page.height, lines))
            page.close()

    paragraphs = _document_paragraphs(pages)
    if not paragraphs:
        raise NoTextLayerError("The PDF has no extractable text layer.")
    return paragraphs


def _document_paragraphs(pages: list[_Page]) -> list[str]:
    headers = Counter(page.margin_line(header=True) for page in pages)
    footers = Counter(page.margin_line(header=False) for page in pages)
    paragraphs: list[str] = []
    previous: tuple[int, _Line] | None = None
    for page in pages:
        lines = page.lines
        header = page.margin_line(header=True)
        footer = page.margin_line(header=False)
        has_header = bool(header and (headers[header] > 1 or _PAGE_NUMBER.fullmatch(header)))
        has_footer = bool(footer and (footers[footer] > 1 or _PAGE_NUMBER.fullmatch(footer))) and (
            not has_header or len(lines) > 1
        )
        body = lines[int(has_header) : len(lines) - int(has_footer)]
        if has_header:
            paragraphs.append(lines[0].text)

        next_previous: tuple[int, _Line] | None = None
        if body:
            current = _page_paragraphs(body)
            position = len(paragraphs) + len(current) - 1
            if (
                previous is not None
                and body[0].top <= 0.3 * page.height
                and _continues(previous[1], body[0])
            ):
                continuation = current.pop(0)
                separator = "" if continuation[0] in _CONTINUATION_PUNCTUATION else " "
                paragraphs[previous[0]] += separator + continuation
                position = len(paragraphs) + len(current) - 1 if current else previous[0]
            paragraphs.extend(current)
            last = body[-1]
            if (
                last.bottom >= 0.7 * page.height
                and not last.bold
                and not _LIST_MARKER.match(paragraphs[position])
            ):
                next_previous = position, last
        previous = next_previous

        if has_footer:
            paragraphs.append(lines[-1].text)
    return paragraphs


def _continues(previous: _Line, current: _Line) -> bool:
    height = min(previous.height, current.height)
    return (
        height > 0
        and not previous.text.endswith(_SENTENCE_END)
        and not current.bold
        and not _LIST_MARKER.match(current.text)
        and (current.text[0].islower() or current.text[0] in _CONTINUATION_PUNCTUATION)
        and abs(previous.height - current.height) <= 0.2 * height
        and abs(previous.left - current.left) <= 0.5 * height
    )


def _page_paragraphs(lines: list[_Line]) -> list[str]:
    if not lines:
        return []

    # Same-size, aligned lines give an estimate of regular spacing, including double spacing.
    # Ignore larger gaps and use the lower median to limit the influence of paragraph breaks.
    gaps: list[float] = []
    for previous, current in pairwise(lines):
        height = min(previous.height, current.height)
        gap = current.top - previous.bottom
        if (
            0 <= gap <= 1.25 * height
            and height > 0
            and abs(current.left - previous.left) <= 0.5 * height
            and abs(current.height - previous.height) <= 0.35 * height
        ):
            gaps.append(gap / height)
    gap_limit = max(0.6, median_low(gaps) + 0.25) if len(gaps) >= 2 else 0.6

    paragraphs: list[str] = []
    paragraph = [lines[0].text]
    for previous, current in pairwise(lines):
        height = min(previous.height, current.height)
        # An inward shift can start a paragraph. Its following line may return to the margin.
        if (
            current.top - previous.bottom > gap_limit * height
            or current.left - previous.left > 0.5 * height
            or abs(current.height - previous.height) > 0.35 * height
            or _LIST_MARKER.match(current.text)
            or current.bold != previous.bold
        ):
            paragraphs.append(" ".join(paragraph))
            paragraph.clear()
        paragraph.append(current.text)
    paragraphs.append(" ".join(paragraph))
    return paragraphs


def translate_pdf(
    source: Path,
    destination: Path,
    translate: Callable[[str], str],
    *,
    segment_notes: Sequence[tuple[PhilologicalNote, ...]] = (),
    include_notes_comments: bool = False,
) -> None:
    """Translate each paragraph with a synchronous callback and atomically save DOCX or TXT."""
    suffix = destination.suffix.lower()
    if suffix not in {".docx", ".txt"}:
        raise ValueError("PDF translations must be saved as .docx or .txt.")

    write_pdf_translation(
        destination,
        [translate(paragraph) for paragraph in read_pdf(source)],
        segment_notes=segment_notes,
        include_notes_comments=include_notes_comments,
    )


def write_pdf_translation(
    destination: Path,
    paragraphs: Sequence[str],
    *,
    segment_notes: Sequence[tuple[PhilologicalNote, ...]] = (),
    include_notes_comments: bool = False,
) -> None:
    """Export already translated PDF paragraphs to DOCX or TXT."""
    suffix = destination.suffix.lower()
    if suffix == ".txt":
        write_txt(destination, "\n\n".join(paragraphs))
        return
    if suffix != ".docx":
        raise ValueError("PDF translations must be saved as .docx or .txt.")

    document = Document()
    comments = _NoteComments(document, segment_notes) if include_notes_comments else None
    for text in paragraphs:
        paragraph = document.add_paragraph()
        run = paragraph.add_run(sanitize_xml_text(text))
        if comments is not None:
            comments.attach(run._r, run._r)
    _save_docx(document, destination)
