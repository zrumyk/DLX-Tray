"""Write the translation of a document as plain text, without its formatting."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence

import lxml.etree as etree
from docx.document import Document as WordDocument

from .markdown import CODE_LINE_END, parse_markdown
from .office import tag
from .srt import parse_srt

# Deleted text, commands of fields, and the older copy of a drawing.
_HIDDEN = {"del", "moveFrom", "instrText", "delText", "pPr", "rPr", "Fallback"}


def document_text(document: WordDocument) -> str:
    """The body with one paragraph on a line and the cells of a table between tabs.

    Headers, footers, footnotes and the numbers of lists stay away.
    """
    return "\n".join(_block_lines(document.element.body)).strip("\n")


def _block_lines(parent: etree._Element) -> Iterator[str]:
    for child in parent:
        match tag(child):
            case "p":
                yield "".join(_run_texts(child))
                for box in _text_boxes(child):
                    yield from _block_lines(box)
            case "tbl":
                yield from _table_lines(child)
            case name if name not in _HIDDEN:
                # Controls and marked changes can stand around whole paragraphs.
                yield from _block_lines(child)


def _run_texts(parent: etree._Element) -> Iterator[str]:
    for child in parent:
        match tag(child):
            case "t":
                yield child.text or ""
            # A paragraph also has tabs among its properties, which are hidden.
            case "tab":
                yield "\t"
            case "br" if any(value == "page" for value in child.attrib.values()):
                pass
            case "br" | "cr":
                yield "\n"
            case "noBreakHyphen":
                yield "-"
            case name if name not in _HIDDEN and name != "txbxContent":
                yield from _run_texts(child)


def _text_boxes(parent: etree._Element) -> Iterator[etree._Element]:
    for child in parent:
        if tag(child) == "txbxContent":
            yield child
        elif tag(child) not in _HIDDEN:
            yield from _text_boxes(child)


def _table_lines(table: etree._Element) -> Iterator[str]:
    for row in table.iter("{*}tr"):
        # The rows of a table inside a cell belong to that cell.
        if next(row.iterancestors("{*}tbl")) is not table:
            continue
        cells = [cell for cell in row.iter("{*}tc") if next(cell.iterancestors("{*}tr")) is row]
        yield "\t".join(" ".join(" ".join(_block_lines(cell)).split()) for cell in cells)


def slides_text(parts: Iterable[etree._Element]) -> str:
    """The slides with their charts and notes, with an empty line between them."""
    texts = ("\n".join(_slide_lines(part)) for part in parts)
    return "\n\n".join(filter(None, texts))


def _slide_lines(part: etree._Element) -> Iterator[str]:
    in_table: set[etree._Element] = set()
    for element in part.iter("{*}tr", "{*}p"):
        if (
            "/drawingml/" not in etree.QName(element).namespace
            or element in in_table
            or next(element.iterancestors("{*}Fallback"), None) is not None
        ):
            continue
        if tag(element) == "p":
            line = _slide_line(element)
        else:
            in_table.update(element.iter("{*}p"))
            line = "\t".join(
                " ".join(filter(None, map(_slide_line, cell.iter("{*}p"))))
                for cell in element.iterfind("{*}tc")
            )
        if line.strip():
            yield line


def _slide_line(paragraph: etree._Element) -> str:
    """The text of a paragraph. Numbers of slides and dates are fields and stay away."""
    texts = [
        " " if tag(child) == "br" else child.findtext("{*}t") or ""
        for child in paragraph
        if tag(child) in ("r", "br")
    ]
    return " ".join("".join(texts).split())


def subtitles_text(original: str, translations: Sequence[str]) -> str:
    """One subtitle on a line, and each speaker on an own one."""
    lines = parse_srt(original).as_plain_text(translations).split("\n")
    return "\n".join(filter(None, (" ".join(line.split()) for line in lines)))


def markdown_text(original: str, translations: Sequence[str]) -> str:
    """The texts, code and addresses without the marks of Markdown."""
    text = parse_markdown(original).as_plain_text(translations)
    text = "\n".join(line.rstrip(" \t") for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    return text.replace(CODE_LINE_END, "\n").rstrip("\n")
