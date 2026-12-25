"""Visit every text of a Word document, and count what has to stay as it is."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator
from copy import deepcopy
from typing import TYPE_CHECKING, Protocol

import lxml.etree as etree
from docx.opc.part import XmlPart
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tc
from docx.oxml.text.run import CT_R

if TYPE_CHECKING:
    from docx.document import Document as WordDocument
    from docx.opc.part import Part

type Translate = Callable[[str], str]

_TEXT_CHILDREN = {
    qn(f"w:{tag}")
    for tag in ("rPr", "t", "tab", "cr", "noBreakHyphen", "softHyphen", "lastRenderedPageBreak")
}
# Marks around a text that change nothing about it. Insertions and moved texts stay marked.
_WRAPPERS = {
    qn(f"w:{tag}") for tag in ("hyperlink", "ins", "moveTo", "smartTag", "customXml", "bdo", "dir")
}
_CONTROL, _CONTROL_CONTENT = qn("w:sdt"), qn("w:sdtContent")
_BOX = qn("w:txbxContent")
_MARKUP = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
# Charts and SmartArt have parts of their own.
_PICTURES_WITH_TEXT = {
    "{http://schemas.openxmlformats.org/drawingml/2006/chart}chart": "charts",
    "{http://schemas.microsoft.com/office/drawing/2014/chartex}chart": "charts",
    "{http://schemas.openxmlformats.org/drawingml/2006/diagram}relIds": "diagrams",
}
_WORD_ART = "{urn:schemas-microsoft-com:vml}textpath"
# A result that the user has typed. Word writes the result of any other field again.
_TYPED_FIELDS = {"HYPERLINK", "FORMTEXT"}
_HIDDEN_MARKS = {qn(f"w:{name}") for name in ("del", "fldSimple", "moveFrom", "txbxContent")}
# The text of these controls is one of their choices.
_CHOICES = ("dropDownList", "comboBox", "date", "showingPlcHdr")


class Anchors(Protocol):
    def attach(self, first: etree._Element, last: etree._Element) -> None: ...


class _AtBox:
    """A comment cannot stand inside a text box, so it goes to the run that holds the box."""

    def __init__(self, anchors: Anchors, run: etree._Element) -> None:
        self._anchors = anchors
        self._run = run

    def attach(self, first: etree._Element, last: etree._Element) -> None:
        self._anchors.attach(self._run, self._run)


def is_text_child(node: etree._Element) -> bool:
    if node.tag == qn("w:br"):
        return node.get(qn("w:type"), "textWrapping") == "textWrapping" and node.get(
            qn("w:clear")
        ) in (None, "none")
    return node.tag in _TEXT_CHILDREN


def is_text_run(element: etree._Element) -> bool:
    return isinstance(element, CT_R) and all(map(is_text_child, element))


def _has_letters(element: etree._Element) -> bool:
    return any(any(map(str.isalpha, text.text or "")) for text in element.iter(qn("w:t")))


class _Field:
    """Follows a field through the runs, also over the ends of paragraphs."""

    def __init__(self, unclosed: set[etree._Element]) -> None:
        # Nobody would see where the result of such a field ends, so its text is an ordinary one.
        self._unclosed = unclosed
        self._depth = 0
        self._command = ""
        self._has_result = False
        self._has_letters = False

    @property
    def is_closed(self) -> bool:
        """Whether a text here belongs to Word and not to the author."""
        return self._depth > 1 or (self._depth == 1 and not self.is_typed)

    @property
    def is_typed(self) -> bool:
        return self._has_result and is_typed_field(self._command)

    @property
    def is_inside(self) -> bool:
        return self._depth > 0

    def read(self, element: etree._Element) -> int:
        """Pass one part of a run. Return how many fields with words end there."""
        if element.tag == qn("w:instrText"):
            if self._depth == 1 and not self._has_result:
                self._command += element.text or ""
        elif element.tag == qn("w:t"):
            self._has_letters |= self.is_closed and any(map(str.isalpha, element.text or ""))
        elif element.tag == qn("w:fldChar"):
            match element.get(qn("w:fldCharType")):
                case "begin" if element not in self._unclosed:
                    self._depth += 1
                    if self._depth == 1:
                        self._command, self._has_result, self._has_letters = "", False, False
                case "separate" if self._depth == 1:
                    self._has_result = True
                case "end" if self._depth:
                    self._depth -= 1
                    return int(not self._depth and self._has_letters)
        return 0


def is_typed_field(command: str) -> bool:
    name = re.match(r"\s*([A-Za-z]*)", command)
    return name is not None and name[1].upper() in _TYPED_FIELDS


def _field_marks(root: etree._Element) -> Iterator[etree._Element]:
    """The marks of the fields of one story, without the ones in deleted text and in boxes."""
    for mark in root.iter(qn("w:fldChar"), qn("w:instrText")):
        for ancestor in mark.iterancestors():
            if ancestor is root:
                yield mark
                break
            if ancestor.tag in _HIDDEN_MARKS:
                break


def _unclosed_fields(root: etree._Element) -> set[etree._Element]:
    """The beginnings of fields whose end is missing, for example because it was deleted."""
    begun: list[etree._Element] = []
    for mark in _field_marks(root):
        kind = mark.get(qn("w:fldCharType"))
        if kind == "begin":
            begun.append(mark)
        elif kind == "end" and begun:
            begun.pop()
    return set(begun)


class TextWalker:
    """Hand the texts of one story over in their order."""

    def __init__(
        self,
        translate_runs: Callable[[etree._Element, list[CT_R], Translate, Anchors | None], bool],
        translate: Translate,
        anchors: Anchors | None = None,
        *,
        first_try: Callable[[etree._Element], bool] | None = None,
        left: Counter[str] | None = None,
    ) -> None:
        self._translate_runs = translate_runs
        self._translate = translate
        self._anchors = anchors
        # Takes a whole paragraph if it can.
        self._first_try = first_try
        self.left: Counter[str] = Counter() if left is None else left
        self._field = _Field(set())
        self.changed = False

    def story(self, root: etree._Element) -> None:
        """Visit a text that has its own fields, such as the body, a note or a box."""
        self._field = _Field(_unclosed_fields(root))
        self.blocks(root)

    def blocks(self, parent: etree._Element) -> None:
        for child in list(parent):
            if child.tag == qn("w:p"):
                self._paragraph(child)
            elif child.tag == qn("w:tbl"):
                self._rows(child)
            elif child.tag == qn("w:altChunk"):
                self.left["other"] += 1
            else:
                self._inside(child, self.blocks)

    def _inside(self, element: etree._Element, visit: Callable[[etree._Element], None]) -> None:
        """Go into a control or a mark that can stand around blocks, rows, cells and runs."""
        if element.tag == _CONTROL:
            self._control(element, visit)
        elif element.tag in _WRAPPERS:
            visit(element)
        elif element.tag == f"{_MARKUP}AlternateContent":
            # The other versions are for programs that do not know the first one.
            first = element.find(f"{_MARKUP}Choice")
            if first is not None:
                visit(first)
        elif element.tag not in (qn("w:del"), qn("w:moveFrom")):
            self._read_fields(element)

    def _control(self, control: etree._Element, visit: Callable[[etree._Element], None]) -> None:
        content = control.find(_CONTROL_CONTENT)
        if content is None:
            return
        properties = control.find(qn("w:sdtPr"))
        names = [etree.QName(item).localname for item in control.iterfind(qn("w:sdtPr") + "/*")]
        if "checkbox" in names:
            return
        if any(name in names for name in _CHOICES):
            self.left["choices"] += _has_letters(content)
            self._read_fields(content)
            return
        before, self.changed = self.changed, False
        visit(content)
        if self.changed and properties is not None:
            # Word would write the text of the bound property over the translation.
            for binding in list(properties.iterfind("{*}dataBinding")):
                properties.remove(binding)
        self.changed |= before

    def _rows(self, table: etree._Element) -> None:
        for child in list(table):
            if child.tag == qn("w:tr"):
                self._cells(child)
            else:
                self._inside(child, self._rows)

    def _cells(self, row: etree._Element) -> None:
        for child in list(row):
            if isinstance(child, CT_Tc):
                # The visible text of merged cells stands in the first one.
                if child.vMerge != "continue":
                    self.blocks(child)
            else:
                self._inside(child, self._cells)

    def _paragraph(self, paragraph: etree._Element) -> None:
        # The marks of the spelling would divide sentences, and the translation needs new ones.
        for mark in list(paragraph.iter(qn("w:proofErr"))):
            parent = mark.getparent()
            assert parent is not None
            parent.remove(mark)
        if self._first_try is not None and not self._field.is_inside and self._first_try(paragraph):
            self.changed = True
            return
        self._inline(paragraph)

    def _inline(self, container: etree._Element) -> None:
        runs: list[CT_R] = []

        def flush() -> None:
            if runs:
                self.changed |= self._translate_runs(
                    container, runs.copy(), self._translate, self._anchors
                )
                runs.clear()

        for child in [part for original in list(container) for part in _parts(original)]:
            if isinstance(child, CT_R) and is_text_run(child) and not self._field.is_closed:
                runs.append(child)
                continue
            flush()
            if isinstance(child, CT_R):
                self._special_run(child)
            elif child.tag == qn("w:fldSimple"):
                if is_typed_field(child.get(qn("w:instr"), "")) and not self._field.is_closed:
                    self._inline(child)
                else:
                    self.left["fields"] += _has_letters(child) and not self._field.is_closed
            elif child.tag in (f"{_MATH}oMath", f"{_MATH}oMathPara"):
                self.left["formulas"] += len(list(child.iter(f"{_MATH}oMath")))
            else:
                self._inside(child, self._inline)
        flush()

    def _special_run(self, run: CT_R) -> None:
        """A run with a mark, a drawing or a part of a field."""
        anchors = _AtBox(self._anchors, run) if self._anchors is not None else None
        for child in list(run):
            self.left["fields"] += self._field.read(child)
            if child.tag == qn("w:fldChar"):
                self.left["choices"] += any(map(_is_choice, child.iter(qn("w:listEntry"))))
            if child.tag == qn("w:ruby"):
                self.left["other"] += 1
            elif child.tag not in (qn("w:t"), qn("w:rPr"), qn("w:instrText")):
                self._drawing(child, self._translate, anchors, self.left)

    def _read_fields(self, element: etree._Element) -> None:
        """A wrapper that is not visited can still hold one end of a field."""
        for mark in _field_marks(element):
            self.left["fields"] += self._field.read(mark)

    def _drawing(
        self,
        element: etree._Element,
        translate: Translate,
        anchors: Anchors | None,
        left: Counter[str],
    ) -> None:
        if element.tag == _BOX:
            box = TextWalker(self._translate_runs, translate, anchors, left=left)
            box.story(element)
            self.changed |= box.changed
        elif element.tag == f"{_MARKUP}AlternateContent":
            self._two_drawings(element, translate, anchors, left)
        elif element.tag in _PICTURES_WITH_TEXT:
            left[_PICTURES_WITH_TEXT[element.tag]] += 1
        elif element.tag == _WORD_ART:
            left["other"] += any(map(str.isalpha, element.get("string", "")))
        else:
            for child in list(element):
                self._drawing(child, translate, anchors, left)

    def _two_drawings(
        self,
        element: etree._Element,
        translate: Translate,
        anchors: Anchors | None,
        left: Counter[str],
    ) -> None:
        """Word keeps the same drawing once more for old programs."""
        known: list[tuple[str, str]] = []

        def remember(text: str) -> str:
            translation = translate(text)
            known.append((text, translation))
            return translation

        def repeat(text: str) -> str:
            # A text of its own stays, because nobody would see where it comes from.
            for index, (source, translation) in enumerate(known):
                if source == text:
                    del known[: index + 1]
                    return translation
            return text

        for child in list(element):
            is_first = child.tag == f"{_MARKUP}Choice" and not known
            if not is_first and child.tag != f"{_MARKUP}Fallback":
                continue
            for part in list(child):
                if is_first:
                    self._drawing(part, remember, anchors, left)
                else:
                    self._drawing(part, repeat, None, Counter())


def _parts(child: etree._Element) -> list[etree._Element]:
    """Divide a run that has words beside a page break, a drawing or the mark of a note."""
    if not isinstance(child, CT_R) or is_text_run(child) or not _own_letters(child):
        return [child]
    properties = child.rPr
    parts: list[etree._Element] = []
    is_text: bool | None = None
    for item in list(child):
        if item is properties:
            continue
        if is_text is not is_text_child(item):
            is_text = is_text_child(item)
            part = child.makeelement(child.tag, dict(child.attrib), child.nsmap)
            if properties is not None:
                part.append(deepcopy(properties))
            parts.append(part)
        parts[-1].append(item)
    for part in parts:
        child.addprevious(part)
    parent = child.getparent()
    assert parent is not None
    parent.remove(child)
    return parts


def _own_letters(run: CT_R) -> bool:
    return any(any(map(str.isalpha, text.text or "")) for text in run.iterchildren(qn("w:t")))


def _is_choice(entry: etree._Element) -> bool:
    return any(map(str.isalpha, entry.get(qn("w:val"), "")))


def note_parts(document: WordDocument) -> Iterator[tuple[Part, etree._Element]]:
    """The footnotes, then the endnotes. `python-docx` keeps them as bytes."""
    for kind in ("footnotes", "endnotes"):
        for relation in document.part.rels.values():
            if relation.is_external or not relation.reltype.endswith(f"/{kind}"):
                continue
            part = relation.target_part
            if not isinstance(part, XmlPart):
                yield part, parse_xml(part.blob)


def comment_count(document: WordDocument) -> int:
    """How many comments have words. They belong to the reviewers, so they stay."""
    for relation in document.part.rels.values():
        if not relation.is_external and relation.reltype.endswith("/comments"):
            root = parse_xml(relation.target_part.blob)
            return sum(map(_has_letters, root.iterchildren(qn("w:comment"))))
    return 0
