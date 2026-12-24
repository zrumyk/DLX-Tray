"""Name the glossary terms that a translation does not have."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication

from dlx_tray.core.models import MissingTerm
from dlx_tray.ui.qt_property import qt_property


class TermHint(QObject):
    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._terms: tuple[MissingTerm, ...] = ()

    def show(self, terms: Sequence[MissingTerm]) -> None:
        if tuple(terms) != self._terms:
            self._terms = tuple(terms)
            self.changed.emit()

    def _describe(self, pair: str) -> str:
        if len(self._terms) == 1:
            return self.tr("The glossary suggests: {pair}").format(pair=pair)
        return self.tr("The glossary suggests: {pair} and {count} more").format(
            pair=pair, count=len(self._terms) - 1
        )

    @qt_property(str, notify=changed)
    def text(self) -> str:
        """One line with the first term, or nothing."""
        if not self._terms:
            return ""
        return self._describe(f"{self._terms[0].source_term} → {self._terms[0].target_term}")

    @qt_property(str, notify=changed)
    def styled_text(self) -> str:
        if not self._terms:
            return ""
        source, target = escape(self._terms[0].source_term), escape(self._terms[0].target_term)
        return self._describe(f"<b>{source} → {target}</b>")

    @qt_property("QVariantList", notify=changed)
    def terms(self) -> list[dict[str, str]]:
        return [{"source": term.source_term, "target": term.target_term} for term in self._terms]

    @Slot(int)
    def copy(self, index: int) -> None:
        if 0 <= index < len(self._terms):
            QGuiApplication.clipboard().setText(self._terms[index].target_term)
