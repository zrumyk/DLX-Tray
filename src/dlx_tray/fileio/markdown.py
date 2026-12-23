"""Find the texts of a Markdown document. Code, addresses, HTML and all markup stay."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterator
from functools import partial
from html import unescape

from .pieces import Pieces

_FENCE = re.compile(r"[ \t>]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*(`{3,}|~{3,})")
_MATH = re.compile(r"[ \t>]*\$\$")
# Block elements, or any tag that has the line for itself.
_HTML = re.compile(
    r"[ ]{0,3}<(?:[!?]|/?(?:address|article|aside|blockquote|body|br|center|dd|details|dialog|div"
    r"|dl|dt|fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hr|html|iframe|img|li|link|main"
    r"|menu|nav|ol|p|section|source|summary|table|tbody|td|tfoot|th|thead|tr|ul|video)(?:[\s/>]|$)"
    r"|/?[A-Za-z][^<>]*>\s*$)",
    re.IGNORECASE,
)
_RAW_HTML = re.compile(r"[ ]{0,3}<(script|style|pre|textarea)\b", re.IGNORECASE)
_DEFINITION = re.compile(r"[ \t>]*\[(?!\^)([^\]\n]+)\]:")
_NOTE = re.compile(r"[ ]{0,3}\[\^[^\]\n]+\]:[ \t]*")
_RULE = re.compile(r"[ \t>]*(?:([-*_])[ \t]*(?:\1[ \t]*){2,}|=+[ \t]*|-+[ \t]*)$")
_DELIMITER_ROW = re.compile(r"[ \t>]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_LIST_ITEM = re.compile(r"[ \t>]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$)")
# Quotes, list markers with a check box, and headings.
_PREFIX = re.compile(
    r"[ \t]*(?:>[ \t]?|(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?|\#{1,6}[ \t]+|[ \t]+)*"
)
_BLOCK_START = re.compile(r"[ \t]*(?:>|(?:[-*+]|\d{1,9}[.)])[ \t]|\#{1,6}(?:[ \t]|$))")
_LINE_PREFIX = re.compile(r"[ \t]*(?:>[ \t]?)*[ \t]*")

_ADDRESS = r"\((?:[^()\n]|\([^()\n]*\))*\)"
_INLINE = re.compile(
    rf"""
    (?P<code>(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`))
    | (?P<math>\$(?=\S)[^$\n]*[^\s$\\]\$(?!\d))
    | (?P<break>(?:[ ]{{2,}}|\\)\r?\n[ \t]*(?:>[ \t]?)*)
    | (?P<escape>\\[!-/:-@\[-`{{-~])
    | (?P<note>\[\^[^\]\n]+\])
    | (?P<end>\](?:{_ADDRESS}|\[[^\]\n]*\]))
    | (?P<auto><[A-Za-z][A-Za-z0-9+.-]*:[^<>\s]*>|<[^<>\s@]+@[^<>\s]+>)
    | (?P<tag></?[A-Za-z][^<>]*>|<!--.*?-->)
    | (?P<url>(?:https?://|www\.)[^\s<>]*[^\s<>.,;:!?'")\]*_~])
    | (?P<wiki>\[\[[^\[\]\n]*\]\]|\{{[#.:%{{][^{{}}\n]*\}}+)
    | (?P<mail>[\w.+-]{{1,64}}@[\w-]+(?:\.[\w-]+)+)
    | (?P<strike>~~)
    | (?P<mark>\*{{1,3}}|_{{1,3}})
    """,
    re.VERBOSE | re.DOTALL,
)
_SPECIAL = re.compile(r"([\\`*\[\]<>$]|~~|(?<!\w)_|_(?!\w)|&(?=\#?\w+;))")
_CODE = re.compile(r"(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
_LINK_END = re.compile(rf"\](?:{_ADDRESS}|\[[^\]\n]+\])")
_BRACKET = re.compile(r"[\\`\[\]]")
_NEXT_LINE = re.compile(r"(?:[ \t]*\r?\n[ \t]*(?:>[ \t]?)*)+")
_LINE_START = re.compile(r"(?=[#+=-])|(?<=\d)(?=[.)](?:\s|$))")


def parse_markdown(content: str) -> Pieces:
    return _Parser(content).run()


class _Parser:
    def __init__(self, content: str) -> None:
        self._lines = content.splitlines(keepends=True)
        self._pieces = Pieces()
        self._references = {
            match[1].casefold() for line in self._lines if (match := _DEFINITION.match(line))
        }

    def run(self) -> Pieces:
        index = self._front_matter()
        # Where the text of the last list item begins. Code stands four columns further.
        margin = 0
        blank = True
        while index < len(self._lines):
            line = self._lines[index]
            after_blank, blank = blank, not line.strip()
            if blank:
                self._pieces.keep(line)
                index += 1
                continue
            wide = line.expandtabs(4)
            indent = len(wide) - len(wide.lstrip())
            if after_blank and not indent:
                margin = 0
            if after_blank and indent >= margin + 4:
                self._pieces.keep(line)
                # The next line of code needs no blank line before it.
                blank = True
                index += 1
                continue
            if item := _LIST_ITEM.match(line):
                margin = len(item.group().expandtabs(4))
            index = self._block(index)
        return self._pieces

    def _front_matter(self) -> int:
        if not self._lines or self._lines[0].rstrip() not in ("---", "+++"):
            return 0
        marker = self._lines[0].rstrip()
        for index, line in enumerate(self._lines[1:], 1):
            if line.rstrip() == marker:
                self._keep(0, index + 1)
                return index + 1
        return 0

    def _keep(self, first: int, last: int) -> int:
        self._pieces.keep("".join(self._lines[first:last]))
        return last

    def _until(self, index: int, ends: re.Pattern[str]) -> int:
        """Return the line after the one that ends a block, or the end of the document."""
        for last in range(index, len(self._lines)):
            if ends.search(self._lines[last]):
                return last + 1
        return len(self._lines)

    def _block(self, index: int) -> int:
        line = self._lines[index]
        if fence := _FENCE.match(line):
            mark = fence[1]
            closing = re.compile(rf"^[ \t>]*{re.escape(mark[0])}{{{len(mark)},}}[ \t]*$", re.M)
            return self._keep(index, self._until(index + 1, closing))
        if _MATH.match(line):
            closed = line.count("$$") > 1
            end = index + 1 if closed else self._until(index + 1, re.compile(r"\$\$"))
            return self._keep(index, end)
        if raw := _RAW_HTML.match(line):
            closing = re.compile(rf"</{raw[1]}\s*>", re.IGNORECASE)
            return self._keep(index, self._until(index, closing))
        if line.lstrip().startswith("<!--"):
            return self._keep(index, self._until(index, re.compile("-->")))
        if _HTML.match(line):
            end = index
            while end < len(self._lines) and self._lines[end].strip():
                end += 1
            return self._keep(index, end)
        if _DEFINITION.match(line) or _RULE.match(line.rstrip("\r\n")):
            return self._keep(index, index + 1)
        following = self._lines[index + 1] if index + 1 < len(self._lines) else ""
        if "|" in line and "|" in following and _DELIMITER_ROW.match(following.rstrip("\r\n")):
            return self._table(index)
        return self._paragraph(index)

    def _table(self, index: int) -> int:
        self._row(self._lines[index])
        index = self._keep(index + 1, index + 2)
        while index < len(self._lines) and "|" in self._lines[index]:
            self._row(self._lines[index])
            index += 1
        return index

    def _row(self, line: str) -> None:
        start = 0
        for bar in re.finditer(r"(?<!\\)\|", line):
            self._inline(line[start : bar.start()], in_table=True)
            self._pieces.keep("|")
            start = bar.end()
        self._inline(line[start:], in_table=True)

    def _paragraph(self, index: int) -> int:
        line = self._lines[index]
        prefix = _NOTE.match(line) or _PREFIX.match(line)
        assert prefix is not None
        self._pieces.keep(prefix.group())
        text = line[prefix.end() :]
        index += 1
        if "#" in prefix.group():
            closing = re.search(r"[ \t]+#+[ \t]*(?=\r?\n?$)", text)
            end = closing.start() if closing else len(text)
            self._inline(text[:end], at_start=True)
            self._pieces.keep(text[end:])
            return index
        # The other lines of the paragraph. Their quote marks become part of the raw text.
        while index < len(self._lines) and self._continues(index):
            text += self._lines[index]
            index += 1
        self._inline(text, at_start=True)
        return index

    def _continues(self, index: int) -> bool:
        line = self._lines[index]
        content = line[_quote_length(line) :]
        return bool(content.strip()) and not (
            _BLOCK_START.match(content)
            or _FENCE.match(line)
            or _MATH.match(line)
            or _HTML.match(line)
            or _NOTE.match(line)
            or _RULE.match(line.rstrip("\r\n"))
        )

    def _inline(self, text: str, *, at_start: bool = False, in_table: bool = False) -> None:
        start = 0
        for first, last in _marks(text, self._references):
            self._text(text[start:first], at_start, in_table)
            self._pieces.keep(text[first:last])
            # A forced line break starts a line, any other mark stands inside one.
            at_start = "\n" in text[first:last]
            start = last
        self._text(text[start:], at_start, in_table)

    def _text(self, raw: str, at_start: bool, in_table: bool) -> None:
        if line := _NEXT_LINE.match(raw):
            self._pieces.keep(line.group())
            raw = raw[line.end() :]
        plain = _NEXT_LINE.sub("\n", raw)
        plain = unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", plain))
        self._pieces.add(raw, partial(_escape, at_start=at_start, in_table=in_table), plain)


def _quote_length(line: str) -> int:
    match = re.match(r"[ \t]*(?:>[ \t]?)*", line)
    return match.end() if match else 0


def _marks(text: str, references: set[str]) -> Iterator[tuple[int, int]]:
    """Find the markup inside a paragraph."""
    links = _links(text, references)
    starts = sorted(links)
    position = 0
    while True:
        match = _INLINE.search(text, position)
        following = bisect_left(starts, position)
        link = starts[following] if following < len(starts) else len(text)
        if match is None and link == len(text):
            return
        if (
            match is None
            or link < match.start()
            or (link == match.start() and match["wiki"] is None)
        ):
            yield link, links[link]
            position = links[link]
            continue
        # An escaped character belongs to its text.
        if match["escape"] is None and (match["mark"] is None or _is_emphasis(text, match)):
            yield match.span()
        position = match.end()


def _is_emphasis(text: str, match: re.Match[str]) -> bool:
    before = text[match.start() - 1 : match.start()] or " "
    after = text[match.end() : match.end() + 1] or " "
    if before.isspace() and after.isspace():
        return False
    # An underscore inside a word is part of a name.
    return "_" not in match.group() or not (before.isalnum() and after.isalnum())


def _after_ticks(text: str, start: int) -> int:
    while text.startswith("`", start):
        start += 1
    return start


def _links(text: str, references: set[str]) -> dict[int, int]:
    """Find the opening of each link, or all of a link that is named by its own text."""
    links: dict[int, int] = {}
    opened: list[int] = []
    position = 0
    while bracket := _BRACKET.search(text, position):
        start = bracket.start()
        position = bracket.end()
        match bracket.group():
            case "\\":
                position += 1
            case "`":
                code = _CODE.match(text, start)
                position = code.end() if code else _after_ticks(text, start)
            case "[":
                image = start > 0 and text[start - 1] == "!"
                opened.append(start - 1 if image else start)
            case _ if opened:
                first = opened.pop()
                label = first + (2 if text[first] == "!" else 1)
                if _LINK_END.match(text, start):
                    links[first] = label
                elif " ".join(text[label:start].split()).casefold() in references:
                    links[first] = position + 2 * text.startswith("[]", position)
    return links


def _escape(text: str, *, at_start: bool, in_table: bool) -> str:
    """Keep the letters of a translation from becoming markup."""
    text = _SPECIAL.sub(r"\\\1", text)
    if in_table:
        text = text.replace("|", r"\|")
    if at_start:
        text = _LINE_START.sub(r"\\", text, count=1) if _starts_block(text) else text
    return text


def _starts_block(text: str) -> bool:
    return bool(re.match(r"[#+=-]|\d{1,9}[.)](?:\s|$)", text))
