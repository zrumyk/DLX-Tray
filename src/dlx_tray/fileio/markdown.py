"""Find the texts of a Markdown document. Code, addresses, HTML and all markup stay."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import partial
from html import unescape

from .pieces import Pieces

# An opening line with a backtick after the fence is inline code.
_FENCE = re.compile(r"(`{3,}(?=[^`]*$)|~{3,})")
_MATH = re.compile(r"\$\$")
# Block elements, or any tag that has the line for itself.
_HTML = re.compile(
    r"<(?:[!?]|/?(?:address|article|aside|blockquote|body|br|center|dd|details|dialog|div"
    r"|dl|dt|fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hr|html|iframe|img|li|link"
    r"|main|menu|nav|ol|p|section|source|summary|table|tbody|td|tfoot|th|thead|tr|ul|video)"
    r"(?:[\s/>]|$)|/?[A-Za-z][^<>]*>\s*$)",
    re.IGNORECASE,
)
_RAW_HTML = re.compile(r"<(script|style|pre|textarea)\b", re.IGNORECASE)
_DEFINITION = re.compile(r"\[(?!\^)([^\]\n]+)\]:[ \t]*(\S*)")
_DEFINITION_TITLE = re.compile(r"[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^()]*\))\s*$")
_NOTE = re.compile(r"\[\^[^\]\n]+\]:[ \t]*")
_RULE = re.compile(r"(?:([-*_])[ \t]*(?:\1[ \t]*){2,}|=+[ \t]*|-+[ \t]*)$")
_HEADING = re.compile(r"\#{1,6}(?:[ \t]+|$)")
_HEADING_END = re.compile(r"[ \t]+#+[ \t]*(?=[\r\n]*$)")
_QUOTE = re.compile(r">")
_ITEM = re.compile(r"((?:[-*+]|\d{1,9}[.)]))([ \t]+(?=\S)|(?=[ \t]*[\r\n]*$))")
_CHECK_BOX = re.compile(r"\[[ xX]\][ \t]+")
# The kind of a GitHub alert, and the containers of common site generators.
_ALERT = re.compile(r"(?:\[![A-Za-z]+\][+-]?|\[TOC\]|\[\[_TOC_\]\])[ \t]*$", re.IGNORECASE)
_CONTAINER = re.compile(r":{3,}")
_ADMONITION = re.compile(r"(?:(?:!!!|\?\?\?\+?)[ \t]|===[ \t]+\")")
_TERM = re.compile(r":[ \t]+(?=\S)")
_DELIMITER_ROW = re.compile(r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_CELL_END = re.compile(r"(?<!\\)\|")

_NESTED = r"[^()\n]"
for _ in range(3):
    _NESTED = rf"(?:[^()\n]|\({_NESTED}*\))"
_TITLE = r"(?:\"[^\"]*\"|'[^']*'|\([^()]*\))"
_ADDRESS = rf"(?:\({_NESTED}*\)|\(\s*[^\s()]*\s+{_TITLE}\s*\))"
_INLINE = re.compile(
    rf"""
    (?P<code>(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`))
    | (?P<math>\$\$.+?\$\$|\$(?=\S)[^$\n]*[^\s$\\]\$(?!\d))
    | (?P<break>(?:[ ]{{2,}}|\\)(?:\r?\n|\r))
    | (?P<escape>\\[!-/:-@\[-`{{-~])
    | (?P<note>\[\^[^\]\n]+\])
    | (?P<end>\](?:{_ADDRESS}|\[[^\]\n]*\]))
    | (?P<auto><[A-Za-z][A-Za-z0-9+.-]*:[^<>\s]*>|<[^<>\s@]+@[^<>\s]+>)
    | (?P<tag></?[A-Za-z][^<>]*>|<!--.*?-->)
    | (?P<url>(?:(?:https?|ftps?|file|ssh|git)://|www\.)[^\s<>]*[^\s<>.,;:!?'")\]*_~])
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
_OWN_LINK = re.compile(r"!?\[(.*?)\](?:\[\])?$", re.DOTALL)
_TAG = re.compile(r"</?[A-Za-z][^<>]*>|<!--.*?-->", re.DOTALL)
# These divide words that would run together without them.
_DIVIDING_TAG = re.compile(r"<br\b[^<>]*>|</(?:li|td|th|tr|p|div|h[1-6]|dt|dd)\s*>", re.IGNORECASE)
_SCRIPT = re.compile(r"<(script|style)\b.*?(?:</\1\s*>|\Z)", re.IGNORECASE | re.DOTALL)
_LINE_BREAK = re.compile(r"<br\b", re.IGNORECASE)
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_LINE_START = re.compile(r"[#+=-]|\d{1,9}(?=[.)](?:\s|$))")

# Stands for the line ends of code in a plain text, whose empty lines and spaces stay.
CODE_LINE_END = "\x00"
# Nobody writes deeper quotes and lists.
_DEEPEST = 50


@dataclass(frozen=True, slots=True)
class _Line:
    # The marks of the quotes and lists around the text.
    prefix: str
    text: str
    # Where the text begins, because the width of a tab depends on it.
    column: int = 0
    # Columns of a leading tab that already belong to the marks.
    used: int = 0
    # What stays of the marks in a plain text.
    shown: str = ""

    @property
    def raw(self) -> str:
        return self.prefix + self.text

    @property
    def blank(self) -> bool:
        return not self.text.strip()

    @property
    def bare(self) -> str:
        return self.text.rstrip("\r\n")

    @property
    def _space(self) -> str:
        return self.text[: len(self.text) - len(self.text.lstrip(" \t"))]

    def _end(self, length: int) -> int:
        """The column after the first characters."""
        column = self.column
        for char in self.text[:length]:
            column += 4 - column % 4 if char == "\t" else 1
        return column

    @property
    def indent(self) -> int:
        return self._end(len(self._space)) - self.column - self.used

    @property
    def flat(self) -> _Line:
        """The line with its indentation among the marks."""
        return self.inside(len(self._space))

    @property
    def plain(self) -> str:
        """The line of a code block."""
        return self.shown + self.text

    def inside(self, length: int, shown: str | None = None) -> _Line:
        """Move the first characters to the marks."""
        moved = self.text[:length]
        return _Line(
            self.prefix + moved,
            self.text[length:],
            self._end(length),
            shown=self.shown + (moved if shown is None else shown),
        )

    def dedent(self, columns: int, *, is_mark: bool = False) -> _Line:
        target = self.column + self.used + columns
        spaces = len(self._space)
        length = 0
        while length < spaces and self._end(length + 1) <= target:
            length += 1
        line = self.inside(length, "" if is_mark else None)
        # The rest of a tab stays a part of the indentation.
        return replace(line, used=max(0, target - line.column) if length < spaces else 0)


def parse_markdown(content: str) -> Pieces:
    # Only real line ends count, and not the other separators of Unicode.
    lines = [_Line("", text) for text in re.findall(r"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+$", content)]
    pieces = Pieces()
    first = _front_matter(lines)
    pieces.keep("".join(line.raw for line in lines[:first]), "")
    references = {
        " ".join(match[1].split()).casefold()
        for line in lines
        if (match := _DEFINITION.match(line.text.lstrip("> \t")))
    }
    _Blocks(lines[first:], pieces, references).run()
    return pieces


def _front_matter(lines: list[_Line]) -> int:
    marker = lines[0].text.rstrip() if lines else ""
    ends = {"---": ("---", "..."), "+++": ("+++",)}.get(marker, ())
    return next(
        (index + 1 for index, line in enumerate(lines) if index and line.text.rstrip() in ends), 0
    )


class _Blocks:
    """The blocks of a document, or of a quote or a list entry inside it."""

    def __init__(
        self, lines: list[_Line], pieces: Pieces, references: set[str], depth: int = 0
    ) -> None:
        self._lines = lines
        self._pieces = pieces
        self._references = references
        self._depth = depth

    def run(self) -> None:
        index = 0
        while index < len(self._lines):
            index = self._block(index)

    def _keep(self, first: int, last: int, plain: str = "") -> int:
        self._pieces.keep("".join(line.raw for line in self._lines[first:last]), plain)
        return last

    def _code(self, first: int, last: int) -> str:
        """Lines that a plain text shows as they are, also their empty lines and spaces."""
        text = "".join(line.plain for line in self._lines[first:last])
        return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", CODE_LINE_END)

    def _until(self, index: int, ends: re.Pattern[str]) -> int:
        """Return the line after the one that ends a block, or the end of the document."""
        for last in range(index, len(self._lines)):
            if ends.search(self._lines[last].bare):
                return last + 1
        return len(self._lines)

    def _nested(self, lines: list[_Line]) -> None:
        nested = _Blocks(lines, self._pieces, self._references, self._depth + 1)
        if nested._depth < _DEEPEST:
            nested.run()
        else:
            nested._keep(0, len(lines), nested._code(0, len(lines)))

    def _block(self, index: int) -> int:
        # A paragraph takes its indented lines itself, so any other one is code.
        if self._lines[index].blank:
            return self._keep(index, index + 1, "\n")
        if self._lines[index].indent >= 4:
            return self._keep(index, index + 1, self._code(index, index + 1))
        line = self._lines[index].flat
        text = line.text
        if _RULE.match(line.bare):
            return self._keep(index, index + 1, "\n")
        if fence := _FENCE.match(line.bare):
            mark = fence[1]
            closing = re.compile(rf"{re.escape(mark[0])}{{{len(mark)},}}[ \t]*$")
            end = index + 1
            while end < len(self._lines) and not (
                self._lines[end].indent < 4 and closing.match(self._lines[end].flat.bare)
            ):
                end += 1
            code = self._code(index + 1, end)
            if line.shown.strip() and index + 1 < end:
                # The mark of a list stood before the fence.
                code = line.shown + code.removeprefix(self._lines[index + 1].shown)
            return self._keep(index, min(end + 1, len(self._lines)), code + "\n")
        if _MATH.match(text) and (end := self._formula_end(index)):
            return self._keep(index, end, self._code(index, end))
        if raw := _RAW_HTML.match(text):
            closing = re.compile(rf"</{raw[1]}\s*>", re.IGNORECASE)
            end = self._until(index, closing)
            return self._keep(index, end, _without_tags(self._code(index, end)))
        if text.lstrip().startswith("<!--"):
            end = self._until(index, re.compile("-->"))
            return self._keep(index, end, _without_tags(self._code(index, end)))
        if _HTML.match(line.bare):
            end = self._next_blank(index)
            return self._keep(index, end, _without_tags(self._code(index, end)))
        if _ALERT.match(line.bare) or _CONTAINER.match(text):
            return self._keep(index, index + 1)
        if _ADMONITION.match(text):
            self._keep(index, index + 1, self._code(index, index + 1))
            return self._indented(index + 1, 4, [])
        if definition := _DEFINITION.match(text):
            return self._definition(index, bool(definition[2]))
        if note := _NOTE.match(text):
            return self._indented(index + 1, 4, [line.inside(note.end())])
        if term := _TERM.match(text):
            return self._indented(index + 1, 4, [line.inside(term.end(), "")])
        if heading := _HEADING.match(text):
            self._heading(line.inside(heading.end(), ""))
            return index + 1
        if _QUOTE.match(text):
            return self._quote(index)
        if item := _ITEM.match(text):
            return self._item(index, item)
        if self._is_table(index):
            return self._table(index)
        return self._paragraph(index)

    def _formula_end(self, index: int) -> int:
        """Return the line after a formula, or nothing if it is only a text with two dollars."""
        text = self._lines[index].text.strip()
        if text.count("$$") > 1:
            return index + 1 if text.endswith("$$") else 0
        for last in range(index + 1, len(self._lines)):
            if "$$" in self._lines[last].text:
                return last + 1
        return 0

    def _next_blank(self, index: int) -> int:
        while index < len(self._lines) and not self._lines[index].blank:
            index += 1
        return index

    def _definition(self, index: int, has_address: bool) -> int:
        end = index + 1
        if not has_address and end < len(self._lines) and not self._lines[end].blank:
            end += 1
        if end < len(self._lines) and _DEFINITION_TITLE.match(self._lines[end].bare):
            end += 1
        return self._keep(index, end)

    def _heading(self, line: _Line) -> None:
        self._pieces.keep(line.prefix, line.shown)
        closing = _HEADING_END.search(line.text)
        end = closing.start() if closing else len(line.text)
        self._inline([_Line("", line.text[:end])])
        self._pieces.keep(line.text[end:], "\n" if end < len(line.text) else "")

    def _quote(self, index: int) -> int:
        lines: list[_Line] = []
        while index < len(self._lines):
            line = self._lines[index]
            if line.indent < 4 and (mark := _QUOTE.match(line.flat.text)):
                lines.append(line.flat.inside(mark.end(), "").dedent(1, is_mark=True))
            elif not self._goes_on(index, lines):
                break
            else:
                lines.append(line)
            index += 1
        self._nested(lines)
        return index

    def _goes_on(self, index: int, lines: list[_Line]) -> bool:
        """Whether a line without the marks still belongs to the last paragraph of a container."""
        if not lines or lines[-1].blank or self._starts_block(index):
            return False
        last = lines[-1].flat
        return lines[-1].indent < 4 and not (
            _FENCE.match(last.bare) or _HEADING.match(last.text) or _RULE.match(last.bare)
        )

    def _item(self, index: int, item: re.Match[str]) -> int:
        indent, line = self._lines[index].indent, self._lines[index].flat
        after = line.inside(len(item[1]), "-" if item[1] in ("*", "+") else None)
        if item[2] and after.indent <= 4:
            width = len(item[1]) + after.indent
            first = after.flat
        else:
            # Code, or an entry that begins on the next line.
            width = len(item[1]) + 1
            first = after.dedent(1)
        if box := _CHECK_BOX.match(first.text):
            first = first.inside(box.end())
        return self._indented(index + 1, indent + width, [first])

    def _indented(self, index: int, columns: int, lines: list[_Line]) -> int:
        """Take the lines that belong to a list entry or a note."""
        while index < len(self._lines):
            line = self._lines[index]
            if line.blank or line.indent >= columns:
                lines.append(line.dedent(columns))
            elif self._goes_on(index, lines):
                lines.append(line)
            else:
                break
            index += 1
        self._nested(lines)
        return index

    def _is_table(self, index: int) -> bool:
        if index + 1 >= len(self._lines):
            return False
        line, following = self._lines[index], self._lines[index + 1]
        return (
            "|" in line.text
            and "|" in following.text
            and _DELIMITER_ROW.match(following.bare) is not None
        )

    def _table(self, index: int) -> int:
        self._row(self._lines[index])
        index = self._keep(index + 1, index + 2)
        while index < len(self._lines) and not (
            self._lines[index].indent >= 4 or self._starts_block(index)
        ):
            self._row(self._lines[index])
            index += 1
        return index

    def _row(self, line: _Line) -> None:
        self._pieces.keep(line.prefix, line.shown)
        start = 0
        for bar in _CELL_END.finditer(line.text):
            self._inline([_Line("", line.text[start : bar.start()])], in_table=True)
            # The bars at both ends of a row divide nothing.
            inside = line.text[: bar.start()].strip() and line.text[bar.end() :].strip()
            self._pieces.keep("|", "\t" if inside else "")
            start = bar.end()
        self._inline([_Line("", line.text[start:])], in_table=True)

    def _starts_block(self, index: int, *, in_text: bool = False) -> bool:
        """Whether a line ends the block before it."""
        line = self._lines[index]
        if line.blank:
            return True
        if line.indent >= 4:
            return False
        line = line.flat
        item = _ITEM.match(line.text)
        return bool(
            _RULE.match(line.bare)
            or _FENCE.match(line.bare)
            or (_MATH.match(line.text) and self._formula_end(index))
            or _HTML.match(line.bare)
            or _HEADING.match(line.text)
            or _QUOTE.match(line.text)
            or _NOTE.match(line.text)
            or _TERM.match(line.text)
            or _CONTAINER.match(line.text)
            or _ADMONITION.match(line.text)
            # In a text only the number one begins a list.
            or (item and item[2] and not (in_text and item[1][:-1] not in ("", "1")))
            or self._is_table(index)
        )

    def _paragraph(self, index: int) -> int:
        lines = [self._lines[index]]
        index += 1
        while index < len(self._lines) and not self._starts_block(index, in_text=True):
            lines.append(self._lines[index])
            index += 1
        self._inline(lines, at_start=True)
        return index

    def _inline(
        self, lines: list[_Line], *, at_start: bool = False, in_table: bool = False
    ) -> None:
        text = "".join(line.text for line in lines)
        self._pieces.keep(lines[0].prefix, lines[0].shown)
        source = _Source(text, [line.prefix for line in lines[1:]])
        start = 0
        marks = list(_marks(text, self._references))
        paired = _paired(text, marks)
        for first, last, plain in marks:
            self._text(source, start, first, at_start, in_table)
            if plain is None:
                plain = "" if first in paired else text[first:last]
            self._pieces.keep(source.raw(first, last), plain)
            # A forced line break starts a line, any other mark stands inside one.
            at_start = text[last - 1 : last] in ("\n", "\r")
            start = last
        self._text(source, start, len(text), at_start, in_table)

    def _text(self, source: _Source, first: int, last: int, at_start: bool, in_table: bool) -> None:
        raw = source.text[first:last]
        begin = first + len(raw) - len(raw.lstrip())
        end = max(begin, last - (len(raw) - len(raw.rstrip())))
        # Nothing stands before the first word after a forced line break.
        space = source.space(first, begin, in_table)
        self._pieces.keep(source.raw(first, begin), "" if at_start and space == " " else space)
        self._pieces.add(
            source.raw(begin, end),
            partial(_escape, at_start=at_start, in_table=in_table),
            unescape(_ESCAPED.sub(r"\1", source.text[begin:end])),
        )
        self._pieces.keep(source.raw(end, last), source.space(end, last, in_table))


class _Source:
    """The text of a paragraph without the marks that stand before its later lines."""

    def __init__(self, text: str, prefixes: list[str]) -> None:
        self.text = text
        self._prefixes = prefixes
        ends = re.finditer(r"\r\n|\n|\r", text) if any(prefixes) else ()
        self._ends = [match.end() for match in ends]

    def space(self, first: int, last: int, in_table: bool) -> str:
        """The space between two parts in a plain text. Only a paragraph ends a line there."""
        space = self.text[first:last]
        if last == len(self.text) and ("\n" in space or "\r" in space):
            return "\n"
        # The spaces beside the bars of a table only line them up.
        is_edge = in_table and (not first or last == len(self.text))
        return " " if space and not is_edge else ""

    def raw(self, first: int, last: int) -> str:
        parts: list[str] = []
        for index in range(bisect_right(self._ends, first), bisect_right(self._ends, last)):
            if index < len(self._prefixes):
                parts += self.text[first : self._ends[index]], self._prefixes[index]
                first = self._ends[index]
        return "".join([*parts, self.text[first:last]])


def _without_tags(text: str) -> str:
    text = _TAG.sub("", _DIVIDING_TAG.sub(" ", _SCRIPT.sub("", text)))
    return unescape(text).strip(CODE_LINE_END + " ") + "\n"


def _paired(text: str, marks: list[tuple[int, int, str | None]]) -> set[int]:
    """Where the marks of emphasis have a partner. A plain text shows the others."""
    paired: set[int] = set()
    # The place of each open mark, and how many of its characters wait for a partner.
    opened: list[list[int]] = []
    for first, last, plain in marks:
        if plain is not None:
            continue
        left = last - first
        if first and not text[first - 1].isspace():
            for start in reversed(range(len(opened))):
                place, waiting = opened[start]
                if text[place] != text[first]:
                    continue
                paired |= {place, first}
                taken = min(left, waiting)
                left -= taken
                opened[start][1] -= taken
                # What was opened later is not closed any more.
                del opened[start + (opened[start][1] > 0) :]
                if not left:
                    break
        if left and last < len(text) and not text[last].isspace():
            opened.append([first, left])
    return paired


def _plain_mark(match: re.Match[str]) -> str | None:
    """What a plain text shows for something that is not translated.

    Nothing means that it depends on the partner of the mark.
    """
    text = match.group()
    if match["strike"] or match["mark"]:
        return None
    if ticks := match["ticks"]:
        code = text[len(ticks) : -len(ticks)]
        padded = code.startswith(" ") and code.endswith(" ") and bool(code.strip())
        return " ".join((code[1:-1] if padded else code).splitlines())
    if match["break"]:
        return "\n"
    if match["auto"]:
        return text[1:-1]
    if match["wiki"] and text.startswith("[["):
        return text[2:-2].rpartition("|")[2]
    if match["tag"] and _LINE_BREAK.match(text):
        return " "
    if match["end"] or match["tag"]:
        return ""
    return text


def _marks(text: str, references: set[str]) -> Iterator[tuple[int, int, str | None]]:
    """Find the markup inside a paragraph, each with what stays of it in a plain text."""
    links = _links(text, references)
    starts = iter(sorted(links))
    link = next(starts, None)
    position = 0
    match = _INLINE.search(text)
    while match is not None or link is not None:
        if match is not None and match.start() < position:
            match = _INLINE.search(text, position)
            continue
        if link is not None and link < position:
            link = next(starts, None)
            continue
        is_first = match is None or link is None or link <= match.start()
        if (
            link is not None
            and is_first
            and not (match and match["wiki"] and match.start() == link)
        ):
            # The opening of a link, or a link that is named by its own text.
            whole = text[link : links[link]]
            yield link, links[link], _OWN_LINK.sub(r"\1", whole) if "]" in whole else ""
            position = links[link]
        elif match is not None:
            # An escaped character belongs to its text.
            if match["escape"] is None and (match["mark"] is None or _is_emphasis(text, match)):
                yield *match.span(), _plain_mark(match)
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
    if at_start and (start := _LINE_START.match(text)):
        position = start.end() if start.group()[0].isdigit() else 0
        text = text[:position] + "\\" + text[position:]
    return text
