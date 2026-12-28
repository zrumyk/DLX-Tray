"""Keep the popup of a selected text from its first text until it is gone."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlEngine

from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.saved_controller import SavedTranslations
from dlx_tray.ui.selection_controller import FinishedSelection, SelectionController
from dlx_tray.ui.selection_window import SelectionWindow
from dlx_tray.ui.text_insertion import Insertion
from dlx_tray.ui.workers import SelectionWorker

if TYPE_CHECKING:
    from dlx_tray.ui._win32_hotkey import Source


@dataclass(frozen=True)
class PopupService:
    """What the app knows about the translation of a selected text."""

    # Nothing while DLX is away.
    make_job: Callable[[], TranslationJob | None]
    # Nothing while the user keeps no history.
    open_history: Callable[[], Callable[[], HistoryStore] | None]
    status: Callable[[], str]
    cooldown_deadline: Callable[[], float]
    can_open_in_ai: Callable[[], bool]
    dlx_comes_back: Callable[[], bool]
    # The language that the user chose in the popup. Nothing while it follows the Text page.
    own_language: Callable[[], Language | None]
    second_language: Callable[[], Language | None]


class SelectionPopup(QObject):
    """One popup at a time. A new text goes into the open one."""

    # The user chose a language for the popup, or none to follow the Text page again.
    own_chosen = Signal(object)
    # The user chose another language for texts that are already in the target language.
    second_chosen = Signal(object)
    # The popup is gone, and its text goes on in AI mode.
    ai_requested = Signal(str)
    # The Text page is to take a finished translation, and then calls taken().
    text_requested = Signal(object)
    # The translation is to replace the text in the window that it came from. Whoever does that
    # calls insertion_ended() then.
    insert_requested = Signal(str, object)
    # The popup has closed before the translation was taken.
    insert_cancelled = Signal()

    def __init__(
        self,
        engine: QQmlEngine,
        event_filter: QObject,
        languages: Sequence[dict[str, str]],
        saved: SavedTranslations,
        page_language: Callable[[], Language],
        can_continue: Callable[[], bool],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.view: SelectionWindow | None = None
        self._engine = engine
        self._event_filter = event_filter
        self._languages = languages
        self._saved = saved
        # The target language of the Text page.
        self._page_language = page_language
        # Whether the main window could take the text now.
        self._can_continue = can_continue
        self._service: PopupService | None = None
        # The translation that is being inserted.
        self._inserting: FinishedSelection | None = None
        # Continues a close or an exit once the popup is gone.
        self._after: Callable[[], None] | None = None

    def set_service(self, service: PopupService) -> None:
        self._service = service

    def translate(self, text: str, source: Source | None = None) -> None:
        """Translate a selected text, unless the user works in the popup or in a system dialog.

        Without the window that it came from, the translation cannot be inserted.
        """
        service = self._service
        if service is None or (self.view is not None and self.view.is_active):
            return
        if QGuiApplication.modalWindow() is not None:
            return
        own, second = service.own_language(), service.second_language()
        if self.view is not None:
            if self.view.controller.translate(text, own, second, source):
                self.view.activate()
            return
        controller = SelectionController(
            self._make_worker,
            service.status,
            self._languages,
            self,
            saved=self._saved,
            page_language=self._page_language,
            cooldown_deadline=service.cooldown_deadline,
            can_open_in_ai=service.can_open_in_ai,
            dlx_comes_back=service.dlx_comes_back,
        )
        controller.own_chosen.connect(self.own_chosen)
        controller.second_chosen.connect(self.second_chosen)
        controller.translate(text, own, second, source)
        self.show(controller)

    def _make_worker(
        self, text: str, target: Language, second: Language | None
    ) -> SelectionWorker | None:
        assert self._service is not None
        job = self._service.make_job()
        if job is None:
            return None
        return SelectionWorker(job, text, target, second, self._service.open_history())

    def show(self, controller: SelectionController) -> None:
        """Show the translation of a selected text until it is finished."""
        self.view = SelectionWindow(self._engine, controller)
        self.view.window.installEventFilter(self._event_filter)
        controller.text_requested.connect(self.text_requested)
        controller.insert_requested.connect(self._insert)
        # The signal can come from a handler of the window that is to be deleted.
        controller.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.update_continuation()
        self.view.show()

    def service_changed(self) -> None:
        """DLX or a key has come or gone."""
        if self.view is not None:
            self.view.controller.service_changed()

    @Slot()
    def page_language_changed(self) -> None:
        """The button back to the Text page names its language."""
        if self.view is not None:
            self.view.controller.changed.emit()

    @Slot()
    def update_continuation(self) -> None:
        if self.view is not None:
            # A text sent to the AI mode now would have no place to go.
            self.view.controller.set_can_continue(self._can_continue())

    def set_shown(self, shown: bool) -> None:
        """Make the popup invisible for a moment, without an animation."""
        if self.view is not None:
            self.view.window.setOpacity(shown)

    @Slot(str, object)
    def _insert(self, text: str, source: Source) -> None:
        assert self.view is not None
        self._inserting = self.view.controller.selection
        self.insert_requested.emit(text, source)

    @Slot(object)
    def insertion_ended(self, result: Insertion) -> None:
        """Close the popup if the translation was taken, or tell in it why not."""
        selection, self._inserting = self._inserting, None
        if self.view is None:
            return
        controller = self.view.controller
        # Another translation can be there by now.
        is_shown = selection is not None and controller.selection is selection
        controller.insertion_ended(result if is_shown else None)
        if is_shown and result is Insertion.TAKEN:
            controller.close()

    # The end

    def taken(self, selection: FinishedSelection) -> None:
        """The Text page shows the translation now. A popup that shows another one stays."""
        if self.view is not None and self.view.controller.selection is selection:
            self.view.controller.close()

    def close_before(self, proceed: Callable[[], None], *, replace: bool = False) -> bool:
        """Close an open popup and then go on. Return False if there is none to wait for.

        The first one that waits goes on, unless a later one replaces it.
        """
        if self.view is None:
            return False
        if self._after is None or replace:
            self._after = proceed
        self.view.controller.close()
        return True

    @Slot(bool)
    def _finished(self, open_in_ai: bool) -> None:
        view, self.view = self.view, None
        if self._inserting is not None:
            self.insert_cancelled.emit()
        text = ""
        if view is not None:
            text = view.controller.text
            view.release()
            view.controller.deleteLater()
        proceed, self._after = self._after, None
        if proceed is not None:
            proceed()
        if open_in_ai and view is not None:
            self.ai_requested.emit(text)

    def stop_workers(self) -> None:
        if self.view is not None:
            self.view.controller.stop_workers()

    def release(self) -> None:
        """Destroy the QML objects before the engine."""
        if self.view is not None:
            self.view.release()
            self.view = None
