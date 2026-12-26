"""The switch between the standard translation and AI, and the choices for AI of every page."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from PySide6.QtCore import QCoreApplication, QObject, Signal, Slot

from dlx_tray import config
from dlx_tray.core.models import AnalysisTier, StylisticRegister, TranslationOptions
from dlx_tray.ui.glossary_controller import GlossaryController
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.philology_text import register_label
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController, WorkPage, document_text


def _register_uses() -> dict[StylisticRegister, str]:
    translate = QCoreApplication.translate
    return {
        StylisticRegister.NEUTRAL: translate("Philology", "Everyday texts. The cheapest style."),
        StylisticRegister.LITERARY: translate("Philology", "Stories and dialogues"),
        StylisticRegister.ACADEMIC: translate("Philology", "Papers and terms"),
        StylisticRegister.JOURNALISTIC: translate("Philology", "News and blogs"),
        StylisticRegister.OFFICIAL: translate("Philology", "Letters and documents"),
        StylisticRegister.LITERAL: translate(
            "Philology", "Close to the original. The most expensive style."
        ),
    }


class AiTools(QObject):
    """Everything here belongs to the open page: Text, Files or Images."""

    changed = Signal()
    # The open page uses another service now, by its switch or because another page has opened.
    mode_changed = Signal()

    def __init__(
        self,
        operations: Operations,
        translation: TranslationController,
        glossary: GlossaryController,
        options: Mapping[WorkPage, TranslationOptions],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self._translation = translation
        self._glossary = glossary
        self.page_options = dict(options)
        uses = _register_uses()
        self._registers = [
            {"code": register.value, "name": register_label(register), "details": uses[register]}
            for register in StylisticRegister
        ]
        operations.busy_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        translation.languages_changed.connect(self.changed)
        translation.counter_changed.connect(self.changed)
        glossary.changed.connect(self.changed)

    # Mode

    def page_opened(self, before: bool) -> None:
        """Tell the choices of another page. ``before`` is whether the last one used AI."""
        if self.ai_mode != before:
            self.mode_changed.emit()
        self.changed.emit()

    @qt_property(str, notify=changed)
    def page(self) -> str:
        """The page that all of this belongs to."""
        return self._translation.page

    @qt_property(bool, notify=changed)
    def available(self) -> bool:
        """Whether this page can use AI at all."""
        return self._offers_ai(self._translation.page)

    @staticmethod
    def _offers_ai(page: WorkPage) -> bool:
        return config.AI_AVAILABLE and (page != "images" or config.IMAGES_AI_AVAILABLE)

    @qt_property(bool)
    def offered(self) -> bool:
        """Whether any page can use AI."""
        return config.AI_AVAILABLE

    @qt_property(bool, notify=changed)
    def ai_mode(self) -> bool:
        """Whether this page translates with AI."""
        return self._translation.ai_mode

    @qt_property("QStringList", notify=changed)
    def ai_pages(self) -> list[str]:
        """The pages that translate with AI."""
        return sorted(self._translation.ai_pages)

    @Slot(bool)
    def set_ai_mode(self, enabled: bool) -> None:
        """Switch the open page. This sends nothing."""
        before = self.ai_mode
        if not self.available or not self.can_switch or enabled == before:
            # A refused change must also return the switch to the kept value.
            self.changed.emit()
            return
        self._translation.set_ai(self._translation.page, enabled)
        self.page_opened(before)
        self._translation.update_counter()

    @qt_property(bool, notify=changed)
    def can_change(self) -> bool:
        return not self._operations.is_busy

    @qt_property(bool, notify=changed)
    def can_switch(self) -> bool:
        """Whether the page can change its service. Half of a long text must not be kept."""
        return self.can_change and not self._translation.is_loading

    # Options

    @property
    def options(self) -> TranslationOptions:
        return self.page_options[self._translation.page]

    def _set(self, options: TranslationOptions) -> None:
        if self.can_change:
            self.page_options[self._translation.page] = options
        # A refused change must also return the control to the kept value.
        self.changed.emit()

    @qt_property("QVariantList")
    def registers(self) -> list[dict[str, str]]:
        return self._registers

    @qt_property(str, notify=changed)
    def register(self) -> str:
        return self.options.register.value

    @Slot(str)
    def choose_register(self, code: str) -> None:
        self._set(replace(self.options, register=StylisticRegister(code)))

    @qt_property(bool, notify=changed)
    def include_notes(self) -> bool:
        return self.options.include_notes

    @Slot(bool)
    def set_include_notes(self, enabled: bool) -> None:
        self._set(replace(self.options, include_notes=enabled))

    @qt_property(bool, notify=changed)
    def deep(self) -> bool:
        return self.options.analysis_tier is AnalysisTier.DEEP

    @Slot(bool)
    def set_deep(self, enabled: bool) -> None:
        tier = AnalysisTier.DEEP if enabled else AnalysisTier.STANDARD
        self._set(replace(self.options, analysis_tier=tier))

    @qt_property(bool, notify=changed)
    def editorial_check(self) -> bool:
        return self.options.editorial_check

    @Slot(bool)
    def set_editorial_check(self, enabled: bool) -> None:
        self._set(replace(self.options, editorial_check=enabled))

    @qt_property(int, notify=changed)
    def extras(self) -> int:
        """How many of the choices behind the last button are not the usual ones."""
        return sum((self.deep, self.editorial_check, bool(self.style_context)))

    @qt_property(str, notify=changed)
    def style_context(self) -> str:
        return self.options.style_context

    @Slot(str)
    def set_style_context(self, text: str) -> None:
        self._set(replace(self.options, style_context=text))

    # Terms of the document

    @qt_property(bool, notify=changed)
    def can_extract(self) -> bool:
        translation = self._translation
        return (
            self.can_change
            and translation.page != "images"
            and not translation.is_loading
            and translation.has_source
        )

    @Slot()
    def extract_terms(self) -> None:
        translation = self._translation
        if self.ai_mode and self.can_extract:
            self._glossary.extract(
                translation.source_file or document_text(translation.source_document),
                *translation.languages,
                deep=self.deep,
            )
