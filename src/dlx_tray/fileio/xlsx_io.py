"""Translate the text cells of a workbook in its XML parts. Formulas are never changed."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from copy import deepcopy
from itertools import pairwise
from pathlib import Path

import lxml.etree as etree

from .docx_io import sanitize_xml_text
from .office import OfficePackage, has_letters, relation_id

type Area = tuple[int, int, int, int]

_CELL = re.compile(r"\$?([A-Z]{1,3})?\$?(\d+)?")
_ADDRESS = re.compile(r"(?:https?://|www\.|mailto:)\S+|[^\s@]+@[^\s@]+\.[^\s@]+", re.IGNORECASE)
_LAST_COLUMN, _LAST_ROW = 16_384, 1_048_576
_LONGEST_CELL = 32_767
_WORD = r'"(?:[^"]|"")*[^\W\d_](?:[^"]|"")*"'
# A formula that compares with a word, or looks for one.
_COMPARES = re.compile(
    rf"(?:[=<>]\s*{_WORD}|{_WORD}\s*[=<>])"
    r"|\b(?:MATCH|LOOKUP|[VHX]LOOKUP|XMATCH|(?:COUNT|SUM|AVERAGE|MAX|MIN)IFS?|FILTER|SEARCH|FIND"
    rf"|EXACT|SUBSTITUTE|SWITCH|D(?:SUM|COUNT|COUNTA|GET))\s*\((?=[^()]*(?:\([^()]*\)[^()]*)*{_WORD})",
    re.IGNORECASE,
)


def _tag(element: etree._Element) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


class Workbook:
    def __init__(self, data: bytes) -> None:
        self._package = package = OfficePackage(data)
        self._main = package.main_part()
        related = package.related(self._main)
        self._strings_name = next(
            (
                name
                for kind, name in related.values()
                if kind == "sharedStrings" and name in package
            ),
            "",
        )
        self._strings = (
            [item for item in package.xml(self._strings_name) if _tag(item) == "si"]
            if self._strings_name
            else []
        )
        self._sheets: dict[str, str] = {}
        for sheet in package.xml(self._main).iterfind("{*}sheets/{*}sheet"):
            kind, name = related.get(relation_id(sheet), ("", ""))
            if kind == "worksheet" and name in package:
                self._sheets[name] = sheet.get("name", "")
        self._kept = self._kept_areas()
        # The same text gets the same translation everywhere, so formulas still find it.
        texts: dict[str, None] = {}
        self.compares_words = False
        for name in self._sheets:
            root = package.xml(name)
            for _, item in self._text_cells(name, root):
                texts.update(dict.fromkeys(run_text for _, run_text in _styled_texts(item)))
            self.compares_words = self.compares_words or _compares_words(root)
        self.segments = tuple(texts)

    def save(self, destination: Path, translations: tuple[str, ...]) -> None:
        if len(translations) != len(self.segments):
            raise ValueError("Invalid file translation export.")
        words = {
            source: sanitize_xml_text(text)
            for source, text in zip(self.segments, translations, strict=True)
            if source != text
        }
        changed: dict[str, etree._Element] = {}
        strings = self._package.xml(self._strings_name) if self._strings_name else None
        # New strings follow the last old one.
        old = [item for item in strings if _tag(item) == "si"] if strings is not None else []
        last = old[-1] if old else None
        added: dict[int, str] = {}
        for name in self._sheets:
            root = self._package.xml(name)
            for cell, item in self._text_cells(name, root):
                if not any(text in words for _, text in _styled_texts(item)):
                    continue
                changed[name] = root
                if cell.get("t") == "inlineStr":
                    _write(item, words)
                    continue
                index = int(cell.findtext("{*}v") or 0)
                if index not in added:
                    # A header of a table can share the old text, so that one stays.
                    copy = deepcopy(self._strings[index])
                    _write(copy, words)
                    assert last is not None
                    last.addnext(copy)
                    last = copy
                    added[index] = str(len(self._strings) + len(added))
                value = cell.find("{*}v")
                assert value is not None
                value.text = added[index]
        if added and strings is not None:
            strings.set("uniqueCount", str(len(self._strings) + len(added)))
            changed[self._strings_name] = strings
        if changed:
            changed[self._main] = self._recalculating()
        self._package.write(destination, changed)

    def _recalculating(self) -> etree._Element:
        """Let Excel refresh every result, because a formula can show a translated cell."""
        root = self._package.xml(self._main)
        settings = root.find("{*}calcPr")
        if settings is None:
            settings = etree.Element(etree.QName(etree.QName(root).namespace, "calcPr"))
            before = ("sheets", "functionGroups", "externalReferences", "definedNames")
            previous = [item for item in root if _tag(item) in before][-1]
            previous.addnext(settings)
        settings.set("fullCalcOnLoad", "1")
        return root

    def _text_cells(
        self, name: str, root: etree._Element
    ) -> Iterator[tuple[etree._Element, etree._Element]]:
        """Return each cell that may be translated with its text."""
        kept = self._kept.get(name, [])
        for cell in root.iterfind("{*}sheetData/{*}row/{*}c"):
            if cell.find("{*}f") is not None:
                continue
            if cell.get("t") == "s":
                index = int(cell.findtext("{*}v") or -1)
                item = self._strings[index] if 0 <= index < len(self._strings) else None
            else:
                item = cell.find("{*}is") if cell.get("t") == "inlineStr" else None
            if item is None or _inside(cell.get("r", ""), kept):
                continue
            yield cell, item

    def _kept_areas(self) -> dict[str, list[Area]]:
        """Find the cells whose text also stands somewhere else in the workbook."""
        package = self._package
        kept: dict[str, list[Area]] = {name: [] for name in self._sheets}
        sheets = {title.casefold(): name for name, title in self._sheets.items()}
        for name in self._sheets:
            for kind, part in package.related(name).values():
                if part not in package:
                    continue
                if kind == "table":
                    kept[name] += _table_labels(package.xml(part))
                elif kind == "pivotTable":
                    location = package.xml(part).find("{*}location")
                    if location is not None:
                        kept[name] += _areas(location.get("ref", ""))
            # The choices of a list are written in the rule itself.
            for rule in package.xml(name).iterfind("{*}dataValidations/{*}dataValidation"):
                if rule.get("type") == "list" and '"' in (rule.findtext("{*}formula1") or ""):
                    kept[name] += _areas(rule.get("sqref", ""))
        for kind, part in package.related(self._main).values():
            if kind != "pivotCacheDefinition" or part not in package:
                continue
            source = package.xml(part).find("{*}cacheSource/{*}worksheetSource")
            sheet = sheets.get(source.get("sheet", "").casefold()) if source is not None else None
            if source is not None and sheet is not None:
                # The first row names the fields.
                kept[sheet] += [
                    (left, top, right, top) for left, top, right, _ in _areas(source.get("ref", ""))
                ]
        return kept


def _table_labels(table: etree._Element) -> list[Area]:
    labels: list[Area] = []
    for left, top, right, bottom in _areas(table.get("ref", "")):
        if table.get("headerRowCount") != "0":
            labels.append((left, top, right, top))
        if table.get("totalsRowCount", "0") != "0":
            labels.append((left, bottom, right, bottom))
    return labels


def _areas(references: str) -> list[Area]:
    areas: list[Area] = []
    for reference in references.split():
        first, _, last = reference.partition(":")
        start, end = _CELL.fullmatch(first), _CELL.fullmatch(last or first)
        if start and end:
            areas.append(
                (
                    _column(start[1]) if start[1] else 1,
                    int(start[2] or 1),
                    _column(end[1]) if end[1] else _LAST_COLUMN,
                    int(end[2] or _LAST_ROW),
                )
            )
    return areas


def _column(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def _inside(reference: str, areas: list[Area]) -> bool:
    if not areas:
        return False
    return any(
        left <= column <= right and top <= row <= bottom
        for column, row, _, _ in _areas(reference)
        for left, top, right, bottom in areas
    )


def _styled_texts(item: etree._Element) -> list[tuple[list[etree._Element], str]]:
    """Return the parts of a cell in one style each, as their text elements and their text."""
    runs = [child for child in item if _tag(child) in ("r", "t")]
    parts: list[list[etree._Element]] = []
    for before, run in pairwise([None, *runs]):
        assert run is not None
        if before is not None and _style(before) == _style(run):
            parts[-1].append(run)
        else:
            parts.append([run])
    result: list[tuple[list[etree._Element], str]] = []
    for part in parts:
        elements = [run if _tag(run) == "t" else run.find("{*}t") for run in part]
        texts = [element for element in elements if element is not None]
        text = "".join(element.text or "" for element in texts)
        if has_letters(text) and not _ADDRESS.fullmatch(text.strip()):
            result.append((texts, text))
    return result


def _style(run: etree._Element) -> bytes:
    properties = run.find("{*}rPr") if _tag(run) == "r" else None
    return b"" if properties is None else etree.tostring(properties, method="c14n", exclusive=True)


def _write(item: etree._Element, words: Mapping[str, str]) -> None:
    for elements, text in _styled_texts(item):
        if text not in words:
            continue
        for element in elements[1:]:
            element.text = ""
        elements[0].text = words[text]
        elements[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    if sum(len(element.text or "") for element in item.iter("{*}t")) > _LONGEST_CELL:
        raise ValueError("A translated cell exceeds the limit of Excel.")
    # The reading aid belongs to the old text.
    for child in list(item):
        if _tag(child) in ("rPh", "phoneticPr"):
            item.remove(child)


def _compares_words(sheet: etree._Element) -> bool:
    return any(
        _tag(item) in ("f", "formula", "formula1", "formula2")
        and _COMPARES.search(item.text or "") is not None
        and not (_tag(item) == "formula1" and (item.text or "").startswith('"'))
        for item in sheet.iter()
    )
