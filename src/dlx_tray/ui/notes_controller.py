"""Show the notes of AI for a translation, and find the place that each of them explains."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.core import chunker
from dlx_tray.core.models import PhilologicalNote, SegmentAnnotation, TranslationAnnotations
from dlx_tray.ui.philology_text import note_label
from dlx_tray.ui.qt_property import qt_property

# AI is asked to quote the explained words of the translation in these marks.
_QUOTED = re.compile("«([^«»]+)»")


def _qt_positions(text: str, places: Iterable[int]) -> dict[int, int]:
    """Qt counts UTF-16 units and one unit for every line break."""
    previous = units = 0
    positions = {}
    for place in sorted(set(places)):
        units += chunker.utf16_len(text[previous:place].replace("\r\n", "\n"))
        positions[place] = units
        previous = place
    return positions


def _quoted_place(note: PhilologicalNote, text: str, start: int, end: int) -> tuple[int, int]:
    """The words of the paragraph that a note is about, or only where the paragraph begins."""
    for quoted in _QUOTED.findall(note.text):
        place = text.find(quoted, start, end)
        # Of two equal phrases nobody can tell which one is meant.
        if place >= 0 and text.find(quoted, place + 1, end) < 0:
            return place, place + len(quoted)
    return start, start


def describe_notes(annotations: TranslationAnnotations | None) -> list[dict[str, object]]:
    """The notes of a translation as rows, with the numbers of their paragraphs."""
    if annotations is None:
        return []
    return [
        {"kind": note_label(note.kind), "text": note.text, "paragraph": number}
        for number, segment in enumerate(annotations.segments, 1)
        for note in segment.notes
    ]


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a note belongs in the result. Without a phrase both ends are the same."""

    segment: int
    start: int
    end: int


class NotesController(QObject):
    changed = Signal()
    chosen_changed = Signal()
    # The user has chosen a note in the list, and its place may be out of sight.
    place_requested = Signal(int)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.annotations: TranslationAnnotations | None = None
        self.from_history = False
        self._rows: list[dict[str, object]] = []
        self._places: list[_Place] = []
        self._source_starts: list[int] = []
        self._result_starts: list[int] = []
        self._chosen = -1

    @qt_property("QVariantList", notify=changed)
    def notes(self) -> list[dict[str, object]]:
        return self._rows

    @qt_property(bool, notify=changed)
    def is_shown(self) -> bool:
        """Whether the text has a translation that could have notes."""
        return self.annotations is not None

    @qt_property(bool, notify=changed)
    def is_saved(self) -> bool:
        """Whether the notes come from an opened history entry."""
        return self.from_history

    @qt_property(int, notify=chosen_changed)
    def chosen(self) -> int:
        """The note whose place is marked, or -1."""
        return self._chosen

    def _choose(self, index: int) -> None:
        if index != self._chosen:
            self._chosen = index
            self.chosen_changed.emit()

    @Slot(int)
    def choose(self, index: int) -> None:
        """Choose a note in the list and show its place."""
        if 0 <= index < len(self._places):
            self._choose(index)
            self.place_requested.emit(self._places[index].start)

    @Slot(int, bool)
    def inspect(self, position: int, in_source: bool) -> None:
        """Choose the note for a cursor position in the source or in the result."""
        found = self.segment_at(position, in_source=in_source)
        if found is None:
            return
        segment = found[0] - 1
        here = [index for index, place in enumerate(self._places) if place.segment == segment]
        if in_source:
            self._choose(here[0] if here else -1)
            return
        # The words under the cursor go before a note about the whole paragraph.
        self._choose(
            min(
                here,
                key=lambda index: (
                    not self._places[index].start <= position <= self._places[index].end,
                    self._places[index].start != self._places[index].end,
                ),
                default=-1,
            )
        )

    @Slot(int, int, result="QVariantList")
    def marks(self, first: int, last: int) -> list[dict[str, int]]:
        """The places of the notes in a part of the result."""
        return [
            {"note": index, "start": place.start, "end": place.end}
            for index, place in enumerate(self._places)
            if place.start <= last and place.end >= first
        ]

    @property
    def has_notes(self) -> bool:
        return bool(self._rows)

    @Slot()
    def clear(self) -> None:
        if self.annotations is None and not self.from_history:
            return
        self.annotations = None
        self.from_history = False
        self._rows, self._places = [], []
        self._choose(-1)
        self.changed.emit()

    @Slot(object, str, str, bool)
    def show(
        self, annotations: TranslationAnnotations, source: str, target: str, from_history: bool
    ) -> None:
        if not annotations.segments:
            self.clear()
            return
        self.annotations = annotations
        self.from_history = from_history
        segments = annotations.segments
        places = [(place.source_start, place.target_start) for place in segments]
        sources = _qt_positions(source, (start for start, _ in places))
        self._source_starts = [sources[start] for start, _ in places]
        ends = [start for _, start in places[1:]] + [len(target)]
        found = [
            (number, *_quoted_place(note, target, segment.target_start, end))
            for number, (segment, end) in enumerate(zip(segments, ends, strict=True))
            for note in segment.notes
        ]
        results = _qt_positions(
            target, [start for _, start in places] + [place for item in found for place in item[1:]]
        )
        self._result_starts = [results[start] for _, start in places]
        self._places = [
            _Place(number, results[start], results[end]) for number, start, end in found
        ]
        self._rows = describe_notes(annotations)
        self._choose(0 if self._rows else -1)
        self.changed.emit()

    def segment_at(self, position: int, *, in_source: bool) -> tuple[int, SegmentAnnotation] | None:
        """Return the 1-based number and details of the segment at an editor position."""
        if self.annotations is None:
            return None
        starts = self._source_starts if in_source else self._result_starts
        index = max(0, bisect_right(starts, position) - 1)
        return index + 1, self.annotations.segments[index]
