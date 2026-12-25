"""Translate the slides, notes and chart titles of a presentation in its XML parts."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import lxml.etree as etree

from .docx_io import sanitize_xml_text
from .office import OfficePackage, has_letters, relation_id, tag
from .txt import write_txt


class Presentation:
    # Only a workbook has formulas.
    compares_words = False

    def __init__(self, data: bytes) -> None:
        self.package = OfficePackage(data)
        self._parts = tuple(self._text_parts())
        segments: list[str] = []

        def collect(text: str) -> str:
            segments.append(text)
            return text

        self._translate(collect)
        self.segments = tuple(segments)
        self.left = self._count_left()

    def save(
        self,
        destination: Path,
        translations: tuple[str, ...],
        pictures: Mapping[str, bytes] | None = None,
    ) -> None:
        if len(translations) != len(self.segments):
            raise ValueError("Invalid file translation export.")
        remaining = iter(translations)
        changed = self._translate(lambda _text: next(remaining))
        if destination.suffix.lower() == ".txt":
            from .plain import slides_text

            slides = (changed.get(name, self.package.xml(name)) for name in self._parts)
            write_txt(destination, slides_text(slides))
        else:
            self.package.write(destination, {**changed, **(pictures or {})})

    def _count_left(self) -> tuple[tuple[str, int], ...]:
        """SmartArt, new charts and comments have parts of their own, which stay as they are."""
        left: Counter[str] = Counter()
        for name in self._parts:
            for kind, target in self.package.related(name).values():
                if target not in self.package:
                    continue
                if kind == "diagramData":
                    left["diagrams"] += 1
                elif kind == "chartEx":
                    left["charts"] += 1
                elif kind == "comments":
                    left["comments"] += len(list(self.package.xml(target).iter("{*}cm")))
        return tuple((kind, count) for kind, count in left.items() if count)

    def _text_parts(self) -> Iterator[str]:
        """Follow the order of the slides, each with its charts and its notes."""
        package = self.package
        main = package.main_part()
        slides = package.related(main)
        seen: set[str] = set()
        for item in package.xml(main).iterfind("{*}sldIdLst/{*}sldId"):
            kind, slide = slides.get(relation_id(item), ("", ""))
            if kind != "slide" or slide not in package or slide in seen:
                continue
            seen.add(slide)
            yield slide
            related = package.related(slide).values()
            for wanted in ("chart", "notesSlide"):
                for kind, name in related:
                    if kind == wanted and name in package and name not in seen:
                        seen.add(name)
                        yield name

    def _translate(self, translate: Callable[[str], str]) -> dict[str, etree._Element]:
        changed: dict[str, etree._Element] = {}
        for name in self._parts:
            root = self.package.xml(name)
            # Every paragraph has to be visited, so no lazy any().
            results = [_translate_paragraph(item, translate) for item in _paragraphs(root)]
            if any(results):
                changed[name] = root
        return changed


def _paragraphs(root: etree._Element) -> list[etree._Element]:
    # Only DrawingML has paragraphs with runs here.
    return [item for item in root.iter("{*}p") if "/drawingml/" in etree.QName(item).namespace]


def _translate_paragraph(paragraph: etree._Element, translate: Callable[[str], str]) -> bool:
    """Translate the runs between line breaks, fields, formulas and the ends of links."""
    changed = False
    group: list[etree._Element] = []
    link: bytes | None = None
    for child in [*paragraph, None]:
        is_run = child is not None and tag(child) == "r"
        target = _link(child) if child is not None and is_run else None
        if group and (not is_run or target != link):
            changed = _translate_runs(paragraph, group, translate) or changed
            group = []
        if child is not None and is_run:
            group.append(child)
            link = target
    return changed


def _link(run: etree._Element) -> bytes | None:
    links = [*run.iterfind("{*}rPr/{*}hlinkClick"), *run.iterfind("{*}rPr/{*}hlinkMouseOver")]
    return b"".join(etree.tostring(link, method="c14n", exclusive=True) for link in links) or None


def _text(run: etree._Element) -> str:
    return run.findtext("{*}t") or ""


def _translate_runs(
    paragraph: etree._Element, runs: list[etree._Element], translate: Callable[[str], str]
) -> bool:
    source = "".join(map(_text, runs))
    if not has_letters(source):
        return False
    translation = translate(source)
    if translation == source:
        return False
    kept = _dominant(runs)
    text = kept.find("{*}t")
    assert text is not None
    # A line break inside a run is not allowed.
    text.text = sanitize_xml_text(" ".join(translation.splitlines()))
    for run in runs:
        if run is not kept:
            paragraph.remove(run)
    return True


def _dominant(runs: list[etree._Element]) -> etree._Element:
    """Return the first run in the style of most letters, as the Word export does."""
    weights: Counter[bytes] = Counter()
    first: dict[bytes, etree._Element] = {}
    for run in runs:
        properties = run.find("{*}rPr")
        style = b""
        if properties is not None:
            # Spelling marks and languages are no style.
            style = etree.tostring(
                etree.Element(
                    "style",
                    {
                        str(name): str(value)
                        for name, value in properties.attrib.items()
                        if name not in ("lang", "altLang", "dirty", "err", "smtClean", "noProof")
                    },
                )
            ) + b"".join(
                etree.tostring(item, method="c14n", exclusive=True)
                for item in properties
                if tag(item)
            )
        weights[style] += sum(not char.isspace() for char in _text(run))
        if run.find("{*}t") is not None:
            first.setdefault(style, run)
    return first[max(first, key=weights.__getitem__)]
