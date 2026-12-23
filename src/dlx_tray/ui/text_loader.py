"""Put long texts into documents without blocking the interface."""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QTextCursor, QTextDocument

# Qt Quick lays out this much text in one step without a visible pause.
IMMEDIATE_CHARS = 10_000
_SLICE_SECONDS = 0.02


@dataclass(slots=True)
class _Insertion:
    document: QTextDocument
    cursor: QTextCursor
    text: str
    # A replaced text has no undo history. A pasted one is undone in a single step.
    undoable: bool
    position: int = 0
    size: int = 8_000

    def advance(self) -> bool:
        """Insert the next slice and tell whether the text is complete."""
        started = perf_counter()
        end = min(self.position + self.size, len(self.text))
        if end < len(self.text):
            # A paragraph that grows would be laid out again with every slice.
            newline = self.text.find("\n", end)
            end = len(self.text) if newline < 0 else newline + 1
        if self.position == 0:
            self.cursor.beginEditBlock()
        else:
            self.cursor.joinPreviousEditBlock()
        self.cursor.insertText(self.text[self.position : end])
        self.cursor.endEditBlock()
        self.position = end
        spent = max(perf_counter() - started, 0.001)
        self.size = int(min(max(self.size * _SLICE_SECONDS / spent, 2_000), 60_000))
        if end < len(self.text):
            return False
        if not self.undoable:
            self.document.clearUndoRedoStacks()
        return True


class TextLoader(QObject):
    """Insert long texts slice by slice. Views must not edit a document meanwhile."""

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._insertions: list[_Insertion] = []
        self._timer = QTimer(self)
        # Painting and input events run between the slices.
        self._timer.setInterval(1)
        self._timer.timeout.connect(self._advance)

    @property
    def is_active(self) -> bool:
        return bool(self._insertions)

    def replace(self, document: QTextDocument, text: str) -> None:
        self.cancel(document)
        if len(text) <= IMMEDIATE_CHARS:
            document.setPlainText(text)
            return
        document.clear()
        self._start(_Insertion(document, QTextCursor(document), text, undoable=False))

    def insert(self, cursor: QTextCursor, text: str) -> None:
        """Replace the selection of the cursor as one undoable step."""
        self._start(_Insertion(cursor.document(), cursor, text, undoable=True))

    def cancel(self, document: QTextDocument) -> None:
        """Forget what is left for a document that gets another text or goes away."""
        self._insertions = [item for item in self._insertions if item.document is not document]
        self._update()

    def _start(self, insertion: _Insertion) -> None:
        if not insertion.advance():
            self._insertions.append(insertion)
        self._update()

    @Slot()
    def _advance(self) -> None:
        # Editing signals can start or cancel an insertion, so look the finished one up again.
        insertion = self._insertions[0]
        if insertion.advance() and insertion in self._insertions:
            self._insertions.remove(insertion)
        self._update()

    def _update(self) -> None:
        if self.is_active == self._timer.isActive():
            return
        if self.is_active:
            self._timer.start()
        else:
            self._timer.stop()
        self.changed.emit()
