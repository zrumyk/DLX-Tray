"""Find the philological notes for a position in the source or the result."""

from __future__ import annotations

from bisect import bisect_right

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.core import chunker
from dlx_tray.core.models import SegmentAnnotation, TranslationAnnotations
from dlx_tray.ui.philology_text import describe_segment
from dlx_tray.ui.qt_property import qt_property


def _qt_starts(text: str, starts: list[int]) -> list[int]:
    # Qt cursor offsets count UTF-16 units and normalize Windows line endings.
    previous = units = 0
    positions = []
    for start in starts:
        units += chunker.utf16_len(text[previous:start].replace("\r\n", "\n"))
        positions.append(units)
        previous = start
    return positions


class NotesController(QObject):
    changed = Signal()
    text_changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.annotations: TranslationAnnotations | None = None
        self.from_history = False
        self._source_starts: list[int] = []
        self._result_starts: list[int] = []
        self._text = ""
        self.changed.connect(self._show_first)

    @qt_property(str, notify=text_changed)
    def text(self) -> str:
        """The notes for the segment at the cursor, or nothing for a text without them."""
        return self._text

    @qt_property(bool, notify=changed)
    def is_saved(self) -> bool:
        """Whether the notes come from an opened history entry."""
        return self.from_history

    @Slot()
    def _show_first(self) -> None:
        self.inspect(0, True)

    @Slot(int, bool)
    def inspect(self, position: int, in_source: bool) -> None:
        """Show the notes for a cursor position in the source or in the result."""
        found = self.segment_at(position, in_source=in_source)
        text = ""
        if self.annotations is not None and found is not None:
            number, segment = found
            text = describe_segment(number, self.annotations.register, segment)
        if text != self._text:
            self._text = text
            self.text_changed.emit()

    @property
    def has_notes(self) -> bool:
        return self.annotations is not None and any(s.notes for s in self.annotations.segments)

    @Slot()
    def clear(self) -> None:
        self.annotations = None
        self.from_history = False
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
        self._source_starts = _qt_starts(source, [s.source_start for s in annotations.segments])
        self._result_starts = _qt_starts(target, [s.target_start for s in annotations.segments])
        self.changed.emit()

    def segment_at(self, position: int, *, in_source: bool) -> tuple[int, SegmentAnnotation] | None:
        """Return the 1-based number and details of the segment at an editor position."""
        if self.annotations is None:
            return None
        starts = self._source_starts if in_source else self._result_starts
        index = max(0, bisect_right(starts, position) - 1)
        return index + 1, self.annotations.segments[index]
