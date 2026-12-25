"""Translate the text cells of a workbook in its XML parts. Formulas are never changed."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping
from copy import deepcopy
from itertools import pairwise
from pathlib import Path

import lxml.etree as etree

from .docx_io import sanitize_xml_text
from .office import OfficePackage, has_letters, relation_id, tag

type Area = tuple[int, int, int, int]

_CELL = re.compile(r"\$?([A-Z]{1,3})?\$?(\d+)?")
_ADDRESS = re.compile(r"(?:https?://|www\.|mailto:)\S+|[^\s@]+@[^\s@]+\.[^\s@]+", re.IGNORECASE)
_LAST_COLUMN, _LAST_ROW = 16_384, 1_048_576
_LONGEST_CELL = 32_767
_WORD = r'"(?:[^"]|"")*[^\W\d_](?:[^"]|"")*"'
# A formula that compares with a word, or gives one to a function that looks for it.
_COMPARES = re.compile(rf"[=<>]\s*{_WORD}|{_WORD}\s*[=<>]|\{{[^}}]*{_WORD}")
_LOOKS = re.compile(
    r"\b(?:MATCH|LOOKUP|[VHX]LOOKUP|XMATCH|(?:COUNT|SUM|AVERAGE|MAX|MIN)IFS?|FILTER|SEARCH|FIND"
    r"|EXACT|SUBSTITUTE|SWITCH|INDIRECT|GETPIVOTDATA|D(?:SUM|COUNT|COUNTA|GET))\s*\(",
    re.IGNORECASE,
)
_HAS_WORD = re.compile(_WORD)
_SHEET_AREA = re.compile(r"(?:'((?:[^']|'')+)'|([^'!]+))!([$A-Z0-9:]+)")
# Excel writes the carriage return of a cell this way.
_RETURN = "_x000D_"


class Workbook:
    def __init__(self, data: bytes) -> None:
        self.package = package = OfficePackage(data)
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
            [item for item in package.xml(self._strings_name) if tag(item) == "si"]
            if self._strings_name
            else []
        )
        self._sheets: dict[str, str] = {}
        for sheet in package.xml(self._main).iterfind("{*}sheets/{*}sheet"):
            kind, name = related.get(relation_id(sheet), ("", ""))
            if kind == "worksheet" and name in package:
                self._sheets[name] = sheet.get("name", "")
        self._pivots: dict[str, list[Area]] = {name: [] for name in self._sheets}
        self._kept = self._kept_areas()
        roots = {name: package.xml(name) for name in self._sheets}
        self._labels = self._kept_labels(roots)
        # The same text gets the same translation everywhere, so formulas still find it.
        texts: dict[str, None] = {}
        self.compares_words = False
        for name, root in roots.items():
            for _, item in self._text_cells(name, root):
                texts.update(dict.fromkeys(run_text for _, run_text in _styled_texts(item)))
            self.compares_words = self.compares_words or _compares_words(root)
        self.segments = tuple(texts)
        self.left = self._count_left()

    def save(
        self,
        destination: Path,
        translations: tuple[str, ...],
        pictures: Mapping[str, bytes] | None = None,
    ) -> None:
        if len(translations) != len(self.segments):
            raise ValueError("Invalid file translation export.")
        words = {
            source: sanitize_xml_text(text)
            for source, text in zip(self.segments, translations, strict=True)
            if source != text
        }
        changed: dict[str, etree._Element] = {}
        strings = self.package.xml(self._strings_name) if self._strings_name else None
        # New strings follow the last old one.
        old = [item for item in strings if tag(item) == "si"] if strings is not None else []
        last = old[-1] if old else None
        added: dict[int, str] = {}
        for name in self._sheets:
            root = self.package.xml(name)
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
        self.package.write(destination, {**changed, **(pictures or {})})

    def _count_left(self) -> tuple[tuple[str, int], ...]:
        """Text boxes, charts and comments lie over the cells and stay as they are."""
        left: Counter[str] = Counter()
        for sheet in self._sheets:
            for kind, name in self.package.related(sheet).values():
                if name not in self.package:
                    continue
                if kind == "comments":
                    left["comments"] += len(list(self.package.xml(name).iter("{*}comment")))
                elif kind == "drawing":
                    drawing = self.package.xml(name)
                    # What old programs show instead of a new chart is no text of the author.
                    for fallback in list(drawing.iter("{*}Fallback")):
                        fallback.clear()
                    left["boxes"] += sum(
                        has_letters("".join(body.itertext())) for body in drawing.iter("{*}txBody")
                    )
                    left["charts"] += len(list(drawing.iter("{*}chart")))
                    left["diagrams"] += len(list(drawing.iter("{*}relIds")))
        return tuple((kind, count) for kind, count in left.items() if count)

    def _recalculating(self) -> etree._Element:
        """Let Excel refresh every result, because a formula can show a translated cell."""
        root = self.package.xml(self._main)
        settings = root.find("{*}calcPr")
        if settings is None:
            settings = etree.Element(etree.QName(etree.QName(root).namespace, "calcPr"))
            before = ("sheets", "functionGroups", "externalReferences", "definedNames")
            previous = [item for item in root if tag(item) in before][-1]
            previous.addnext(settings)
        settings.set("fullCalcOnLoad", "1")
        return root

    def _text_cells(
        self, name: str, root: etree._Element
    ) -> Iterator[tuple[etree._Element, etree._Element]]:
        """Return each cell that may be translated with its text."""
        for cell, item, kept in self._all_texts(name, root):
            if not kept and _whole_text(item).casefold() not in self._labels:
                yield cell, item

    def _all_texts(
        self, name: str, root: etree._Element
    ) -> Iterator[tuple[etree._Element, etree._Element, bool]]:
        """Return each cell with its text, and whether its place names something."""
        areas = self._kept[name]
        pivots = self._pivots[name]
        row_number = 0
        for row in root.iterfind("{*}sheetData/{*}row"):
            row_number = int(row.get("r") or row_number + 1)
            column = 0
            for cell in row.iterfind("{*}c"):
                # The position can be left out if it follows from the order.
                place = _CELL.fullmatch(cell.get("r", ""))
                column = _column(place[1]) if place and place[1] else column + 1
                # A pivot table takes its texts from its source.
                if cell.find("{*}f") is not None or _inside(column, row_number, pivots):
                    continue
                item = None
                if cell.get("t") == "s":
                    index = int(cell.findtext("{*}v") or -1)
                    item = self._strings[index] if 0 <= index < len(self._strings) else None
                elif cell.get("t") == "inlineStr":
                    item = cell.find("{*}is")
                if item is not None:
                    yield cell, item, _inside(column, row_number, areas)

    def _kept_labels(self, roots: Mapping[str, etree._Element]) -> set[str]:
        """Find texts that formulas, choices and filters expect in other cells too."""
        labels = {title.casefold() for title in self._sheets.values()}
        for name, root in roots.items():
            for _, item, kept in self._all_texts(name, root):
                if kept:
                    labels.add(_whole_text(item).casefold())
            labels.update(_choices(root))
            filters = [root]
            for kind, part in self.package.related(name).values():
                if kind == "table" and part in self.package:
                    filters.append(self.package.xml(part))
            for element in filters:
                for value in element.iterfind("{*}autoFilter/{*}filterColumn/{*}filters/{*}filter"):
                    labels.add(value.get("val", "").strip().casefold())
        return labels - {""}

    def _kept_areas(self) -> dict[str, list[Area]]:
        """Find the cells whose text also stands somewhere else in the workbook."""
        package = self.package
        kept: dict[str, list[Area]] = {name: [] for name in self._sheets}
        sheets = {title.casefold(): name for name, title in self._sheets.items()}
        names = {
            item.get("name", "").casefold(): (item.text or "").strip()
            for item in package.xml(self._main).iterfind("{*}definedNames/{*}definedName")
        }
        for name in self._sheets:
            for kind, part in package.related(name).values():
                if part not in package:
                    continue
                if kind == "table":
                    kept[name] += _table_labels(package.xml(part))
                elif kind == "pivotTable":
                    location = package.xml(part).find("{*}location")
                    if location is not None:
                        self._pivots[name] += _areas(location.get("ref", ""))
            # The choices of a list are written in the rule itself.
            for rule in package.xml(name).iterfind("{*}dataValidations/{*}dataValidation"):
                if rule.get("type") == "list" and '"' in (rule.findtext("{*}formula1") or ""):
                    kept[name] += _areas(rule.get("sqref", ""))
        for kind, part in package.related(self._main).values():
            if kind != "pivotCacheDefinition" or part not in package:
                continue
            source = package.xml(part).find("{*}cacheSource/{*}worksheetSource")
            if source is None:
                continue
            title, reference = source.get("sheet", ""), source.get("ref", "")
            if match := _SHEET_AREA.fullmatch(names.get(source.get("name", "").casefold(), "")):
                title, reference = (match[1] or match[2]).replace("''", "'"), match[3]
            if sheet := sheets.get(title.casefold()):
                # The first row names the fields.
                kept[sheet] += [
                    (left, top, right, top) for left, top, right, _ in _areas(reference)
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


def _inside(column: int, row: int, areas: list[Area]) -> bool:
    return any(
        left <= column <= right and top <= row <= bottom for left, top, right, bottom in areas
    )


def _choices(sheet: etree._Element) -> set[str]:
    """Return the entries of lists that are written in the rule itself."""
    return {
        choice.strip().casefold()
        for rule in sheet.iterfind("{*}dataValidations/{*}dataValidation")
        if rule.get("type") == "list" and (rule.findtext("{*}formula1") or "").startswith('"')
        for choice in (rule.findtext("{*}formula1") or "").strip('"').split(",")
    }


def _whole_text(item: etree._Element) -> str:
    texts = [
        element.text or ""
        for element in item.iter("{*}t")
        if tag(element.getparent()) != "rPh"  # The reading aid is no part of the text.
    ]
    return "".join(texts).strip()


def _styled_texts(item: etree._Element) -> list[tuple[list[etree._Element], str]]:
    """Return the parts of a cell in one style each, as their text elements and their text."""
    runs = [child for child in item if tag(child) in ("r", "t")]
    parts: list[list[etree._Element]] = []
    for before, run in pairwise([None, *runs]):
        assert run is not None
        if before is not None and _style(before) == _style(run):
            parts[-1].append(run)
        else:
            parts.append([run])
    result: list[tuple[list[etree._Element], str]] = []
    for part in parts:
        elements = [run if tag(run) == "t" else run.find("{*}t") for run in part]
        texts = [element for element in elements if element is not None]
        text = "".join(element.text or "" for element in texts).replace(_RETURN, "")
        if has_letters(text) and not _ADDRESS.fullmatch(text.strip()):
            result.append((texts, text))
    return result


def _style(run: etree._Element) -> bytes:
    properties = run.find("{*}rPr") if tag(run) == "r" else None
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
        if tag(child) in ("rPh", "phoneticPr"):
            item.remove(child)


def _compares_words(sheet: etree._Element) -> bool:
    """Whether a formula or a rule contains a word that it compares or looks for."""
    for item in sheet.iter():
        formula = item.text or ""
        if tag(item) not in ("f", "formula", "formula1", "formula2") or formula.startswith('"'):
            continue
        if _COMPARES.search(formula) or (_LOOKS.search(formula) and _HAS_WORD.search(formula)):
            return True
    return False
