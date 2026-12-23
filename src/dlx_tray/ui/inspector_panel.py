"""Show the notes for a segment in the Widgets window."""

from PySide6.QtWidgets import QPlainTextEdit

from dlx_tray.core.models import SegmentAnnotation, StylisticRegister
from dlx_tray.ui.philology_text import describe_segment


class InspectorPanel(QPlainTextEdit):
    def __init__(self) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setAccessibleName(self.tr("Philological Inspector"))
        self.setPlaceholderText(self.tr("Select a translated segment to inspect it."))

    def show_segment(
        self, number: int, register: StylisticRegister, segment: SegmentAnnotation
    ) -> None:
        self.setPlainText(describe_segment(number, register, segment))
