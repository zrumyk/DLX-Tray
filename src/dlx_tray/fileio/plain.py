"""Write the translation of a document as plain text, without its formatting."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from html import unescape

import lxml.etree as etree
from docx.document import Document as WordDocument
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from .docx_io import _paragraphs
from .office import tag

# Subtitles
_TAG = re.compile(r"<[^<>\n]*>|\{[^{}\n]*\}")
_SPEAKER = re.compile(r"\s*[-\u2013\u2014]\s*\S")

# Markdown. All of this works on what stands between the translated texts, never on the texts.
_FRONT_MATTER = re.compile(
    r"\A(?:---[ \t]*\r?\n.*?^(?:---|\.\.\.)|\+\+\+[ \t]*\r?\n.*?^\+\+\+)[ \t]*(?:\r?\n|\Z)",
    re.MULTILINE | re.DOTALL,
)
# What is shown as it is, or goes away as a whole.
_WHOLE = re.compile(
    r"""
    ^[ \t>]*(?P<fence>`{3,}|~{3,})[^\r\n]*(?:\r?\n)?(?P<block>.*?)
        (?:^[ \t>]*(?P=fence)[`~]*[ \t]*$|\Z)
    | (?P<comment><!--.*?-->)
    | (?P<end>\](?:\((?:[^()]|\([^()]*\))*\)|\[[^\]\n]*\]))
    | (?P<auto><(?P<address>[A-Za-z][A-Za-z0-9+.-]*:[^<>\s]*|[^<>\s@]+@[^<>\s]+)>)
    | (?<!`)(?P<ticks>`+)(?!`)(?P<code>.+?)(?<!`)(?P=ticks)(?!`)
    | (?P<url>(?:[a-z]+://|www\.)[^\s<>|]*[^\s<>|.,;:!?'")\]*_~])
    | (?P<mail>[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+)
    | (?P<math>\$\$.+?\$\$|\$(?=\S)[^$\n]*[^\s$\\]\$(?!\d))
    | (?P<escape>\\[!-/:-@\[-`{-~])
    """,
    re.VERBOSE | re.MULTILINE | re.DOTALL,
)
_DELIMITERS = r"(?=[^\r\n]*\|)[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*"
_MARKS = [
    (re.compile(pattern, re.MULTILINE), new)
    for pattern, new in (
        # Quotes come before everything else on a line.
        (r"^(?:[ \t]{0,3}>[ \t]?)+", ""),
        # Lines that only tell how the text looks.
        (rf"^{_DELIMITERS}(?:\r?\n|\Z)", ""),
        (r"^[ \t]*\[(?!\^)[^\]\r\n]+\]:[^\r\n]*(?:\r?\n|\Z)", ""),
        (r"^[ \t]*(?:\[![A-Za-z]+\][+-]?|\[TOC\]|:{3,}[^\r\n]*)[ \t]*(?:\r?\n|\Z)", ""),
        (r"^[ \t]*(?:=+|-+|(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})[ \t]*$", ""),
        (r"<br[ \t]*/?>", " "),
        (r"</?[A-Za-z][^<>]*>", ""),
        (r"^[ \t]{0,3}#{1,6}(?:[ \t]+|$)", ""),
        (r"[ \t]+#+[ \t]*$", ""),
        (r"^[ \t]*\|[ \t]*|[ \t]*\|[ \t]*$", ""),
        (r"[ \t]*\|[ \t]*", "\t"),
        (r"^([ \t]*)[*+](?=[ \t])", r"\1-"),
        (r"[*_]+(?=\S)|(?<=\S)[*_]+|~~", ""),
        # A link without an address, but no check box and no number of a note.
        (r"!?\[(?![ xX]\]|\^)([^\[\]\n]*)\]", r"\1"),
        (r"!?\[(?![ xX]\]|\^)", ""),
        (r"\\(?=\r?\n)", ""),
    )
]
# Stands for a translated text, so that the marks know whether a line begins there.
_TEXT = "\ufffc"
# Private characters stand for the parts that no rule may change.
_FIRST_HELD = 0xF0000
_HELD = re.compile("[\U000f0000-\U0010ffff]")
_RESERVED = re.compile("[\ufffc\U000f0000-\U0010ffff]")


def document_text(document: WordDocument) -> str:
    """The body with one paragraph on a line and the cells of a table between tabs."""
    lines: list[str] = []
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            lines.append(block.text)
        else:
            lines += _table_lines(block)
    return "\n".join(lines).strip("\n")


def _table_lines(table: Table) -> Iterator[str]:
    for row in table.rows:
        cells: list[str] = []
        for element in row._tr.tc_lst:
            if element.vMerge == "continue":
                cells.append("")
                continue
            content = _Cell(element, table).iter_inner_content()
            cells.append(" ".join(" ".join(item.text for item in _paragraphs(content)).split()))
        yield "\t".join(cells)


def slides_text(parts: Iterable[etree._Element]) -> str:
    """The slides with their charts and notes, with an empty line between them."""
    texts = ("\n".join(_slide_lines(part)) for part in parts)
    return "\n\n".join(filter(None, texts))


def _slide_lines(part: etree._Element) -> Iterator[str]:
    in_table: set[etree._Element] = set()
    for element in part.iter("{*}tr", "{*}p"):
        if "/drawingml/" not in etree.QName(element).namespace or element in in_table:
            continue
        if tag(element) == "p":
            line = _line(element)
        else:
            in_table.update(element.iter("{*}p"))
            line = "\t".join(
                " ".join(filter(None, map(_line, cell.iter("{*}p"))))
                for cell in element.iterfind("{*}tc")
            )
        if line.strip():
            yield line


def _line(paragraph: etree._Element) -> str:
    """The text of a paragraph. Numbers of slides and dates are fields and stay away."""
    texts = [
        " " if tag(child) == "br" else child.findtext("{*}t") or ""
        for child in paragraph
        if tag(child) in ("r", "br")
    ]
    return " ".join("".join(texts).split())


def subtitles_text(content: str) -> str:
    """One subtitle on a line, without its number, its time and its tags."""
    from .srt import _TIMING, _begins

    lines = content.splitlines(keepends=True)
    subtitles: list[str] = []
    index = 0
    while index < len(lines):
        index += 1
        if not _TIMING.match(lines[index - 1]):
            continue
        texts: list[str] = []
        while index < len(lines) and lines[index].strip() and not _begins(lines, index):
            text = " ".join(_TAG.sub("", lines[index]).split())
            if texts and text and not _SPEAKER.match(text):
                texts[-1] += f" {text}"
            elif text:
                texts.append(text)
            index += 1
        subtitles += texts
    return "\n".join(subtitles)


def markdown_text(kept: Sequence[str], translations: Sequence[str]) -> str:
    """Put the translated texts between the kept parts without the marks of Markdown."""
    first, *others = (_RESERVED.sub("", part) for part in kept)
    content = _TEXT.join([_FRONT_MATTER.sub("", first), *others])
    held: list[str] = []

    def hold(match: re.Match[str]) -> str:
        if match["comment"] is not None or match["end"] is not None:
            return ""
        shown = match["block"] or match["address"] or match["code"]
        if match["escape"] is not None:
            shown = match["escape"][1]
        held.append(match.group() if shown is None and match["fence"] is None else shown or "")
        return chr(_FIRST_HELD + len(held) - 1)

    content = _WHOLE.sub(hold, content)
    for mark, new in _MARKS:
        content = mark.sub(new, content)
    content = unescape(content)
    content = _HELD.sub(lambda item: held[ord(item[0]) - _FIRST_HELD], content)
    texts = iter(translations)
    content = re.sub(_TEXT, lambda _: " ".join(next(texts).split()), content)
    lines = (line.rstrip() for line in content.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")
