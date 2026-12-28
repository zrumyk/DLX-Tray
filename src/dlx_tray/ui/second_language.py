"""Offer the second language for a text of the Text page that is already in the target one."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QObject, Qt, Signal, Slot

from dlx_tray.core.models import Language
from dlx_tray.core.second_language import second_language
from dlx_tray.ui.automatic_translation import AutomaticTranslation
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.status_controller import StatusController
from dlx_tray.ui.translation_controller import TranslationController


class SecondLanguage(QObject):
    """Say that a text needs no translation. Nothing is sent before the user asks for it."""

    changed = Signal()
    # The status may say something about an earlier text.
    _outdated = Signal()

    def __init__(
        self,
        translation: TranslationController,
        automatic: AutomaticTranslation,
        status: StatusController,
        names: Mapping[Language, str],
        translate: Callable[[], None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._translation = translation
        self._automatic = automatic
        self._status = status
        self._names = names
        self._translate = translate
        self._chosen: Callable[[], Language | None] = lambda: None
        automatic.translated.connect(self._show_outcome)
        self._shown = (self.is_offered, self.name)
        translation.state_changed.connect(self._update)
        automatic.changed.connect(self._check_outcome)
        # An edit first changes the text and then starts the pause of the translation while typing.
        self._outdated.connect(self._drop_outcome, Qt.ConnectionType.QueuedConnection)

    def set_choice(self, chosen: Callable[[], Language | None]) -> None:
        """Take the language that the user chose for such texts in the popup."""
        self._chosen = chosen
        self.changed.emit()

    @property
    def _language(self) -> Language:
        return second_language(self._translation.target_language, self._chosen())

    @qt_property(bool, notify=changed)
    def is_offered(self) -> bool:
        return self._translation.is_already_in_target

    @qt_property(str, notify=changed)
    def name(self) -> str:
        return self._names[self._language]

    @Slot()
    def translate(self) -> None:
        """Translate the text into the second language, which becomes the one of the page."""
        translation = self._translation
        if not (self.is_offered and translation.shows_text and translation.can_translate):
            return
        # Without a key the same button only leads to the settings.
        if not translation.requires_settings:
            translation.choose_target(self._language.value)
        self._translate()

    @Slot()
    def _update(self) -> None:
        """The state changes with every key, but the page must not follow each time."""
        shown = (self.is_offered, self.name)
        if shown != self._shown:
            self._shown = shown
            self.changed.emit()
        self._check_outcome()

    @Slot()
    def _check_outcome(self) -> None:
        if self._status.message and not self.is_offered:
            self._outdated.emit()

    @Slot()
    def _show_outcome(self) -> None:
        """Name the reason also after a translation while typing, which has no other outcome."""
        translation = self._translation
        offered = self.is_offered and translation.shows_text
        if offered and self._status.message == translation.already_text:
            return
        self._status.drop_outcome()
        # A message about something else stays.
        if offered and not self._status.message:
            translation.message_changed.emit(translation.outcome_text)

    @Slot()
    def _drop_outcome(self) -> None:
        """The status must not say this about another text or language."""
        translation = self._translation
        if self.is_offered or self._status.message != translation.already_text:
            return
        # Until the next answer the words stay, or a screen reader would hear them after each pause.
        if not self._automatic.expects_answer:
            self._status.drop_outcome()
