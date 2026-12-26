"""Choices for AI translation that the QML tools panel shows."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray import config
from dlx_tray.core.models import AnalysisTier, StylisticRegister, TranslationOptions
from dlx_tray.ui.glossary_controller import GlossaryController
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.philology_text import register_label
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController, document_text


class AiTools(QObject):
    changed = Signal()
    mode_changed = Signal()

    def __init__(
        self,
        operations: Operations,
        translation: TranslationController,
        glossary: GlossaryController,
        options: TranslationOptions,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._operations = operations
        self._translation = translation
        self._glossary = glossary
        self.options = options
        self._inspector = False
        self._registers = [
            {"code": register.value, "name": register_label(register)}
            for register in StylisticRegister
        ]
        operations.busy_changed.connect(self.changed)
        translation.state_changed.connect(self.changed)
        translation.languages_changed.connect(self.changed)
        translation.counter_changed.connect(self.changed)
        glossary.changed.connect(self.changed)

    # Mode

    @qt_property(bool)
    def available(self) -> bool:
        return config.AI_AVAILABLE

    @qt_property(bool, notify=mode_changed)
    def ai_mode(self) -> bool:
        """Whether the Text and the Files page translate with AI."""
        return bool(self._translation.ai_pages)

    @Slot(bool)
    def set_ai_mode(self, enabled: bool) -> None:
        if not self.available or not self.can_change or enabled == self.ai_mode:
            return
        self._translation.set_ai_pages(*(("text", "files") if enabled else ()))
        self.mode_changed.emit()
        self._translation.update_counter()

    @qt_property(bool, notify=changed)
    def can_change(self) -> bool:
        return not self._operations.is_busy

    # Options

    def _set(self, options: TranslationOptions) -> None:
        if self.can_change:
            self.options = options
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

    @qt_property(str)
    def style_context(self) -> str:
        return self.options.style_context

    @Slot(str)
    def set_style_context(self, text: str) -> None:
        self._set(replace(self.options, style_context=text))

    # Notes

    @qt_property(bool, notify=changed)
    def inspector(self) -> bool:
        """Whether the notes panel is open in AI mode."""
        return self._inspector

    @Slot(bool)
    def show_inspector(self, shown: bool) -> None:
        self._inspector = shown
        self.changed.emit()

    # Glossary

    @qt_property(str, notify=changed)
    def glossary_name(self) -> str:
        """The glossary that applies to the chosen languages."""
        chosen = self._glossary.chosen_for(*self._translation.languages)
        return chosen[0].name if chosen is not None else ""

    @qt_property(bool, notify=changed)
    def can_extract(self) -> bool:
        return self.can_change and not self._translation.is_loading and self._translation.has_source

    @Slot()
    def extract_terms(self) -> None:
        translation = self._translation
        if self.ai_mode and self.can_extract:
            self._glossary.extract(
                translation.source_file or document_text(translation.source_document),
                *translation.languages,
                deep=self.deep,
            )
