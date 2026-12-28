"""Show the QML window and connect it to the controllers."""

from __future__ import annotations

import logging
import os
import re
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QMetaObject,
    QObject,
    QRect,
    QStandardPaths,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QGuiApplication,
    QIcon,
    QImage,
    QKeyEvent,
    QScreen,
    QSessionManager,
    QTextCursor,
    QTextDocument,
    QWindow,
)
from PySide6.QtQml import QQmlApplicationEngine, QQmlError
from PySide6.QtQuick import QQuickItem, QQuickTextDocument, QQuickWindow
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from dlx_tray import __version__, config
from dlx_tray.contracts.ai_models import ExtractTermsResponse
from dlx_tray.core import chunker
from dlx_tray.core.diagnostics import DiagnosticProvider
from dlx_tray.core.models import (
    DEFAULT_TRANSLATION_OPTIONS,
    Formality,
    GlossaryEntry,
    Language,
    TranslationAnnotations,
    TranslationOptions,
)
from dlx_tray.core.pipeline import FailureAction, TranslationJob
from dlx_tray.fileio.translation import FILE_SUFFIXES, SourceFile
from dlx_tray.providers.base import AiTranslator
from dlx_tray.providers.gemini import GeminiTranslator
from dlx_tray.providers.gemini_usage import GeminiLimits
from dlx_tray.services.history import HistoryEntry, Translation
from dlx_tray.services.ocr import Recognition
from dlx_tray.services.restore import Mode
from dlx_tray.ui import motion
from dlx_tray.ui.ai_prices import AiPrices, Content
from dlx_tray.ui.ai_problem import (
    Action,
    Problem,
    action_label,
    describe_problem,
    missing_key,
    unreadable_key,
)
from dlx_tray.ui.ai_tools import AiTools
from dlx_tray.ui.ai_work import AiWork
from dlx_tray.ui.automatic_translation import AutomaticTranslation
from dlx_tray.ui.backup_controller import Backups
from dlx_tray.ui.failure_text import describe_failure
from dlx_tray.ui.file_controller import Confirmation, FileController
from dlx_tray.ui.glossaries_page import GlossariesPage
from dlx_tray.ui.glossary_controller import GlossaryController, TranslationSnapshot
from dlx_tray.ui.glossary_panel import GlossaryPanel
from dlx_tray.ui.history_page import HistoryPage, SavedPage
from dlx_tray.ui.image_translation import ImageTranslation
from dlx_tray.ui.images_page import IMAGE_SUFFIXES, ImagesPage, PictureProvider
from dlx_tray.ui.languages import language_names
from dlx_tray.ui.notes_controller import NotesController
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.philology_text import other_style
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.recovery_controller import Recovery
from dlx_tray.ui.saved_controller import SavedTranslations
from dlx_tray.ui.screen_capture import ScreenCapture
from dlx_tray.ui.screen_translation import ScreenTranslation, ScreenTranslator
from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.selection_window import SelectionWindow
from dlx_tray.ui.settings_page import MakeController, SettingsPage
from dlx_tray.ui.status_controller import StatusController
from dlx_tray.ui.term_changes import Shown, TermChanges
from dlx_tray.ui.term_hint import TermHint
from dlx_tray.ui.term_review import TermReview
from dlx_tray.ui.text_loader import IMMEDIATE_CHARS, TextLoader
from dlx_tray.ui.text_panes import attach_document
from dlx_tray.ui.translation_controller import (
    ChunkFailure,
    JobSelector,
    TranslationController,
    WorkPage,
    document_text,
)
from dlx_tray.ui.tray import TrayIcon
from dlx_tray.ui.update_controller import UpdateController
from dlx_tray.ui.window_placement import (
    Placement,
    fit_to_screen,
    read_placement,
    write_placement,
)

if TYPE_CHECKING:
    from dlx_tray.ui.window_frame import WindowFrame

log = logging.getLogger(__name__)

_MAIN = Path(__file__).with_name("qml") / "Main.qml"
_QML = re.compile(r"[A-Za-z]+\.qml")
_ICON = Path(__file__).parents[1] / "resources" / "dlx-tray.ico"
_PLACEMENT_DELAY_MS = 100
# How many file names a question has room for.
_NAMED_FILES = 6
# Windows needs a moment to draw the screen without the app.
_CAPTURE_DELAY_MS = 150


class FocusFrames(QObject):
    """Show the frame of the focused control after Tab, and hide it after a click."""

    changed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._shown = True

    @qt_property(bool, notify=changed)
    def shown(self) -> bool:
        return self._shown

    @Slot()
    def show(self) -> None:
        """For keys that move the focus in a control of several parts."""
        self._show(True)

    def _show(self, shown: bool) -> None:
        if shown is not self._shown:
            self._shown = shown
            self.changed.emit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.TouchBegin):
            self._show(False)
        elif kind == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                self._show(True)
        return False


class Shell(QObject):
    """The main window with its state for QML and its interface for `app.py`."""

    mode_changed = Signal()
    text_cost_changed = Signal()
    # What stopped a translation with AI, or that it has no key.
    problem_changed = Signal()
    # The choices for AI differ from those of the shown translation.
    choices_changed = Signal()
    busy_changed = Signal(bool)
    settings_requested = Signal()
    diagnostics_requested = Signal()
    diagnostics_finished = Signal(str)
    closed = Signal()
    diagnostics_changed = Signal()
    failure_changed = Signal()
    question_changed = Signal()
    dialog_changed = Signal()
    file_changed = Signal()
    animated_changed = Signal()
    review_changed = Signal()
    star_changed = Signal()
    can_update_changed = Signal()
    page_requested = Signal(str)
    # The Files page asks where to save its translation.
    save_requested = Signal()
    # A page that waited for an answer about the edited settings.
    settings_left = Signal(int)

    def __init__(
        self,
        *,
        source: Language = Language.AUTO,
        target: Language = Language.UK,
        chunk_size: int = chunker.DEFAULT_MAX_UNITS,
        formality: Formality = Formality.DEFAULT,
        ui_language: config.UiLanguage = "en",
        glossary_path: Path,
        page_options: Mapping[WorkPage, TranslationOptions] | None = None,
        translate_while_typing: bool = False,
        image_language: Language = Language.AUTO,
        screen_language: Language | None = None,
        screen_source: Language | None = None,
    ) -> None:
        super().__init__()
        self.operations = Operations(self)
        self._loader = TextLoader(self)
        self._source_text = QTextDocument(self)
        self._result_text = QTextDocument(self)
        self.translation = TranslationController(
            self.operations,
            self._source_text,
            self._result_text,
            self,
            source=source,
            target=target,
            chunk_size=chunk_size,
            formality=formality,
            loader=self._loader,
        )
        self.automatic = AutomaticTranslation(
            self.translation, self, enabled=translate_while_typing, formality=formality
        )
        self.automatic.stopped.connect(self._background_stopped)
        self.recovery = Recovery(self.operations, glossary_path.with_name("unsaved"), self)
        self.recovery.found.connect(self._offer_recovered)
        self.backups = Backups(glossary_path.parent, __version__, ui_language, self)
        self.backups.changed.connect(self._backup_changed)
        self.backups.restore_requested.connect(self._prepare_restore)
        self.backups.undo_requested.connect(self._ask_to_undo_restore)
        self.backups.restart_requested.connect(self.exit_application)
        self.backups.result_found.connect(lambda: self.page_requested.emit("settings"))
        self.dialog_changed.connect(self._offer_again, Qt.ConnectionType.QueuedConnection)
        self.files = FileController(
            self.operations,
            self.translation,
            lambda: QTextDocument(self),
            self,
            recovery=self.recovery,
        )
        self.files.save_ended.connect(self._save_ended)
        self.files.queue.discard_requested.connect(self._ask_to_discard_listed)
        self.files.changed.connect(self._allow_end)
        self.glossary = GlossaryController(self.operations, glossary_path, self)
        self.status = StatusController(self.translation, self)
        self.automatic.pause_changed.connect(self.status.show_pause)
        self.automatic.translated.connect(self.status.drop_outcome)
        self.files.message_changed.connect(self.status.show_message)
        self.files.queue.changed.connect(self._show_queue_status)
        self.translation.languages_changed.connect(self._tell_queue_languages)
        self._tell_queue_languages()
        self.glossary.message_changed.connect(self.status.show_message)
        self.glossary.changed.connect(self._glossary_changed)
        self._text_hint = TermHint(self)
        self.translation.state_changed.connect(self._update_text_hint)
        self.operations.busy_changed.connect(self.busy_changed)
        self.operations.stopped.connect(self._worker_stopped)
        self.translation.settings_requested.connect(self.settings_requested)
        self.diagnostics_finished.connect(self._show_diagnostics_message)
        self.translation.text_replaced.connect(self._show_text_start)
        self.translation.failure_raised.connect(self._show_failure)
        self.translation.failure_withdrawn.connect(self._withdraw_failure)
        self._failure: dict[str, str] = {}
        self.files.confirmation_requested.connect(self._ask_about_file)
        self.files.export_options_requested.connect(self._ask_export_options)
        self._question: dict[str, str] = {}
        self.failure_changed.connect(self.dialog_changed)
        self.question_changed.connect(self.dialog_changed)
        self.files.changed.connect(self.file_changed)
        self._answer: Callable[[bool, bool], None] | None = None
        # What the button that saves does, if it is not the end of the app.
        self._save_answer: Callable[[], None] | None = None
        self._file_dialog_open = False
        self._left_shown = False
        # The row of the list that it belongs to, or nothing for the open file.
        self._left_key = 0
        self._discard_confirmed = False
        # The same answer, but only for the exit that ends in an update.
        self._update_discards = False
        # Another dialog was open when an earlier start had left files.
        self._offer_waits = False
        self._diagnostics_message = ""
        names = language_names(ui_language)
        self._language_names = dict(names)
        self._animated = motion.animations_enabled()
        self.saved = SavedTranslations(self)
        self.saved.message_changed.connect(self.status.show_message)
        self.saved.changed.connect(self.star_changed)
        self.saved.stopped.connect(self._background_stopped)
        self.translation.state_changed.connect(self._shown_translation_changed)
        self.translation.state_changed.connect(self.text_cost_changed)
        self._savable: Translation | None = None
        self._savable_key = b""
        self.history = HistoryPage(dict(names), self.operations, self.saved, self)
        self.history.opened.connect(self._open_history_entry)
        self.history.clear_requested.connect(self._ask_to_clear_history)
        self.history.stopped.connect(self._page_stopped)
        self.saved_entries = SavedPage(dict(names), self.operations, self)
        self.saved_entries.opened.connect(self._open_saved_entry)
        self.saved_entries.delete_requested.connect(self._ask_to_delete_saved)
        self.saved_entries.stopped.connect(self._page_stopped)
        self.saved_entries.deleted.connect(self.saved.refresh)
        self.saved.stored.connect(self.saved_entries.reload)
        self.glossaries = GlossariesPage(
            glossary_path, dict(names), self.operations, self.translation, self.glossary, self
        )
        self.panel = GlossaryPanel(
            dict(names),
            self.translation,
            self.glossary,
            self.glossaries.library,
            self._types_with_terms,
            self._page_languages,
            self._page_detected,
            self,
        )
        self.automatic.changed.connect(self.panel.changed)
        self._term_changes = TermChanges(
            self._shown_text,
            partial(self.translation.set_missing_terms, self._source_text),
            self.translation.state_changed,
            self.glossary,
            self,
        )
        self._file_term_changes = TermChanges(
            lambda: self.files.shown,
            self.files.show_missing_terms,
            self.files.changed,
            self.glossary,
            self,
        )
        self.glossaries.delete_requested.connect(self._ask_to_delete_glossary)
        self.glossaries.editor_changed.connect(self.dialog_changed)
        self.settings = SettingsPage(self.operations, self)
        self.settings.clear_cache_requested.connect(self._ask_to_clear_cache)
        self.settings.stopped.connect(self._page_stopped)
        self.settings_requested.connect(self._open_settings)
        self.tools = AiTools(
            self.operations,
            self.translation,
            self.glossary,
            dict.fromkeys(("text", "files", "images"), DEFAULT_TRANSLATION_OPTIONS)
            | dict(page_options or {}),
            self,
        )
        self.tools.mode_changed.connect(self.mode_changed)
        self.prices = AiPrices(self.translation, self.tools, self._priced_content, self)
        self.prices.changed.connect(self._show_today)
        self.files.changed.connect(self.prices.changed)
        self.work = AiWork(self.translation, lambda: self.prices.paid_price, self)
        self._problem: Problem | None = None
        self._problem_page: WorkPage = "text"
        # What the user chose instead of the translation that has stopped.
        self._after_problem: Callable[[], None] | None = None
        self._shown_problem: dict[str, object] = {}
        self.mode_changed.connect(self._update_problem)
        self.translation.status_changed.connect(self._update_problem)
        # Two pages without a key have the same mode and the same status.
        self.tools.changed.connect(self._update_problem)
        self.tools.changed.connect(self.choices_changed)
        self.glossary.changed.connect(self.choices_changed)
        self.files.changed.connect(self.choices_changed)
        self.translation.state_changed.connect(self.choices_changed)
        self.glossary.settings_requested.connect(self.settings_requested)
        self.glossary.terms_extracted.connect(self._review_terms)
        self._review: TermReview | None = None
        self._waiting_review: Callable[[], None] | None = None
        self._selection: SelectionWindow | None = None
        self.review_changed.connect(self.dialog_changed)
        self.updates = UpdateController(self)
        self.updates.changed.connect(self.dialog_changed)
        self.busy_changed.connect(self.can_update_changed)
        self.settings.changed.connect(self.can_update_changed)
        self.updates.requested.connect(self._prepare_update)
        self.updates.dismissed.connect(self._update_dismissed)
        self.updates.setup_started.connect(self._exit_for_update)
        self.updates.dialog_missing.connect(self._report_missing_update_dialog)
        self.dialog_changed.connect(self._update_selection)
        self.busy_changed.connect(self._update_selection)
        self.notes = NotesController(self)
        self._source_text.contentsChanged.connect(self._source_changed)
        self.translation.annotated.connect(self._show_notes)
        self.translation.started.connect(self._translation_started)
        self.translation.sheet_changed.connect(self.notes.clear)
        self._source_languages = [
            {"code": language.value, "name": name}
            for language, name in names
            if language.can_be_source
        ]
        self._target_languages = [
            {"code": language.value, "name": name}
            for language, name in names
            if language.can_be_target
        ]
        self._pictures = PictureProvider()
        self.images = ImagesPage(
            self._source_languages, self._pictures, self, language=image_language
        )
        self.images.discard_requested.connect(self._ask_to_discard_corrections)
        self.image_result = ImageTranslation(
            self.images, self.translation, self._pictures, dict(names), self
        )
        self.image_result.saved.connect(self._show_image_saved)
        self.image_result.changed.connect(self._image_changed)
        self.image_result.changed.connect(self.choices_changed)
        self.image_result.changed.connect(self.prices.changed)
        self._image_term_changes = TermChanges(
            lambda: self.image_result.shown,
            self.image_result.show_missing_terms,
            self.image_result.changed,
            self.glossary,
            self,
        )
        self.exit_action = QAction(self.tr("E&xit"), self)
        self.exit_action.triggered.connect(self.exit_application)
        self._tray: TrayIcon | None = None
        self._selection_status = ""
        # Until the user takes the pause away or the app ends.
        self.shortcuts_paused = False
        self._dlx_returns = False
        self._close_pending = False
        self._exit_requested = False
        # A closing window waits for the work of a page.
        self._page_pending = False
        # An end that Windows or Setup wants waits for the running operation.
        self._end_pending = False
        # Saving is the first step of an exit.
        self._exit_after_save = False
        # Continues a close or an exit once the popup is gone.
        self._after_selection: Callable[[], None] | None = None
        self._closed = False

        self._focus_frames = FocusFrames(self)
        self._engine = QQmlApplicationEngine()
        self._qml_problems: deque[str] = deque(maxlen=5)
        self._engine.warnings.connect(self._keep_qml_problems)
        self._engine.addImageProvider("pictures", self._pictures)
        self.capture = ScreenCapture(self._engine, self._pictures, self)
        self.capture.changed.connect(self.dialog_changed)
        self.capture.captured.connect(self._show_capture)
        self.capture.failed.connect(self._capture_failed)
        self._capture_waits = False
        self.screen_translation = ScreenTranslation(
            self._engine,
            self._pictures,
            dict(names),
            self,
            target=screen_language,
            source=screen_source,
        )
        self.screen_translation.repeat_requested.connect(self._repeat_region)
        self._repeats_region = False
        # The languages of the view that asked for the same region again.
        self._repeated_pair: tuple[Language, Language] | None = None
        self.screen_translation.edit_requested.connect(self._edit_screen_text)
        # The shortcut translates in place, the button opens the page.
        self._capture_translates = False
        self._engine.setInitialProperties({"shell": self})
        self._engine.load(QUrl.fromLocalFile(str(_MAIN)))
        roots = self._engine.rootObjects()
        if not roots or not isinstance(roots[0], QQuickWindow):
            raise RuntimeError("Could not load the QML interface")
        self.window = roots[0]
        self.window.activeChanged.connect(self.prices.refresh_old)
        self._frame: WindowFrame | None = None
        if QGuiApplication.platformName() == "windows":
            from dlx_tray.ui.window_frame import WindowFrame

            self._frame = WindowFrame(self.window)
        self.window.installEventFilter(self._focus_frames)
        self._quick_documents: list[QQuickTextDocument] = []
        self._panes: dict[QTextDocument, QQuickItem] = {}
        self._attach(self._source_text, "source")
        self._attach(self._result_text, "result")
        self.files.show_file(False)
        self.window.activeChanged.connect(self._read_motion)
        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.setInterval(_CAPTURE_DELAY_MS)
        self._capture_timer.timeout.connect(self._start_hidden_capture)
        self._normal = self.window.geometry()
        self._placement_timer = QTimer(self)
        self._placement_timer.setSingleShot(True)
        self._placement_timer.setInterval(_PLACEMENT_DELAY_MS)
        self._placement_timer.timeout.connect(self._remember_placement)
        for moved in (
            self.window.xChanged,
            self.window.yChanged,
            self.window.widthChanged,
            self.window.heightChanged,
        ):
            moved.connect(self._placement_changed)

    def _attach(self, document: QTextDocument, name: str) -> None:
        """Show a document in a text pane."""
        pane = self.window.findChild(QQuickItem, f"{name}_pane")
        assert pane is not None
        self._quick_documents.append(attach_document(self.window, document, name))
        self._panes[document] = pane

    # Values and actions for QML

    @qt_property(str)
    def version(self) -> str:
        return __version__

    @qt_property(bool, notify=animated_changed)
    def animated(self) -> bool:
        """Whether Windows shows animations."""
        return self._animated

    @Slot()
    def _read_motion(self) -> None:
        # The setting can change while another window is in front.
        animated = motion.animations_enabled()
        if animated != self._animated:
            self._animated = animated
            self.animated_changed.emit()

    @qt_property(QObject)
    def focus_frames(self) -> QObject:
        return self._focus_frames

    @qt_property(QUrl)
    def icon_url(self) -> QUrl:
        return QUrl.fromLocalFile(str(_ICON))

    @qt_property("QVariantList")
    def source_languages(self) -> list[dict[str, str]]:
        return self._source_languages

    @qt_property("QVariantList")
    def target_languages(self) -> list[dict[str, str]]:
        return self._target_languages

    @qt_property(QObject)
    def translation_controller(self) -> QObject:
        return self.translation

    @qt_property(QObject)
    def automatic_translation(self) -> QObject:
        return self.automatic

    @qt_property(QObject)
    def status_controller(self) -> QObject:
        return self.status

    @qt_property(QObject)
    def operations_controller(self) -> QObject:
        return self.operations

    @Slot(object)
    def _show_text_start(self, document: QTextDocument) -> None:
        if document in self._panes:
            QMetaObject.invokeMethod(self._panes[document], "showStart")

    @Slot(int, int, str, result=bool)
    def insert_text(self, start: int, end: int, text: str) -> bool:
        """Replace a part of the source, unless it is short enough for the editor itself."""
        if len(text) <= IMMEDIATE_CHARS:
            return False
        cursor = QTextCursor(self._source_text)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self._loader.insert(cursor, text)
        return True

    @Slot()
    def clear_source(self) -> None:
        """Empty the text page. Undo brings the source back, also a long one."""
        if self.translation.is_loading or not self.translation.can_choose_languages:
            return
        self.finish_input()
        cursor = QTextCursor(self._source_text)
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.removeSelectedText()
        self._result_text.clear()

    @Slot()
    def finish_input(self) -> None:
        QGuiApplication.inputMethod().commit()

    @Slot(int, int, result=bool)
    def paste_text(self, start: int, end: int) -> bool:
        if self.paste_only_image():
            return True
        return self.insert_text(start, end, QGuiApplication.clipboard().text())

    @Slot()
    def translate(self) -> None:
        # Locking the editor would commit an unfinished input method text too late.
        self.finish_input()
        translation = self.translation
        if translation.requires_settings:
            self.settings_requested.emit()
        elif self.files.queue.active and self.files.is_shown:
            self._translate_queue()
        elif self.files.needs_pictures and translation.source_file is not None:
            return
        elif translation.source_file is not None:
            self.files.when_discardable(partial(self._translate, translation.source_file))
        else:
            text = document_text(self._source_text)
            if text.strip():
                self._translate(text)

    def _translate(
        self,
        content: str | SourceFile,
        document_terms: tuple[GlossaryEntry, ...] = (),
        document_brief: str = "",
    ) -> None:
        self._discard_confirmed = self._update_discards = False
        options = self._options(document_terms, document_brief)
        self.translation.translate(content, *self.translation.languages, options)

    def _options(
        self,
        document_terms: tuple[GlossaryEntry, ...] = (),
        document_brief: str = "",
        languages: tuple[Language, Language] | None = None,
        page: WorkPage | None = None,
    ) -> TranslationOptions:
        page = page or self.translation.page
        if not self.uses_ai(page):
            return self.term_options
        return replace(
            self.tools.page_options[page],
            glossary=self.glossary.terms(*(languages or self.translation.languages)),
            document_glossary=document_terms,
            document_brief=document_brief,
        )

    @Slot(int)
    def translate_again(self, key: int) -> None:
        """Try a failed file of the list once more, together with the ones that wait."""
        if self.translation.requires_settings:
            self.settings_requested.emit()
            return
        self.files.queue.wait_again(key)
        if not self.files.queue.running:
            self._translate_queue()

    @Slot()
    def _show_queue_status(self) -> None:
        queue = self.files.queue
        self.status.show_queue(queue.status, waits=queue.is_waiting)

    @Slot()
    def _tell_queue_languages(self) -> None:
        self.files.queue.set_languages(self.translation.languages)

    def _translate_queue(self) -> None:
        if not self.translation.can_start:
            return
        self._discard_confirmed = self._update_discards = False
        # Everything stays as now, although the list can wait between two files.
        languages = self.translation.languages
        make_worker = partial(
            self.translation.make_quiet_worker,
            languages=languages,
            options=self._options(),
            ai=self.ai_mode,
            status=self.translation.connection_status,
        )
        self.files.queue.start(
            make_worker,
            languages,
            (lambda: False) if self.ai_mode else lambda: self._dlx_returns,
        )

    @Slot()
    def copy_result(self) -> None:
        QGuiApplication.clipboard().setText(document_text(self._result_text))

    # Files

    @qt_property(QObject)
    def file_controller(self) -> QObject:
        return self.files

    @Slot(bool)
    def show_file(self, shown: bool) -> None:
        with self._work_page("files" if shown else "text"):
            self.files.show_file(shown)

    @Slot()
    def show_neither(self) -> None:
        with self._work_page("images"):
            self.files.show_neither()

    @contextmanager
    def _work_page(self, page: WorkPage) -> Iterator[None]:
        """Choose the service of the page before its text is counted, and the connection after."""
        before = self.ai_mode
        self.translation.page = page
        yield
        self.tools.page_opened(before)
        # The line names the service of a translation only on its own page.
        self.translation.status_changed.emit()
        self.panel.changed.emit()

    @Slot("QVariantList", result=bool)
    def can_drop(self, urls: list[QUrl]) -> bool:
        if self.are_images(urls):
            return not self.dialog_open and not self.settings.dirty
        return (
            all(url.isLocalFile() for url in urls)
            # The others are named when they are not taken.
            and any(Path(url.toLocalFile()).suffix.lower() in FILE_SUFFIXES for url in urls)
            # An image has a page of its own.
            and not any(self.are_images([url]) for url in urls)
            and not self.operations.is_busy
            and not self.files.queue.holds
            and not self.dialog_open
            # Another page would open, which asks about the edited settings.
            and not self.settings.dirty
        )

    @Slot(QUrl)
    def open_file(self, url: QUrl) -> None:
        self.files.open(Path(url.toLocalFile()))

    @Slot("QVariantList")
    def open_files(self, urls: list[QUrl]) -> None:
        self.files.open_all([Path(url.toLocalFile()) for url in urls])

    @Slot(QUrl)
    def save_all_files(self, url: QUrl) -> None:
        self.files.queue.save_all(Path(url.toLocalFile()))

    @Slot(bool, result=QUrl)
    def originals_folder(self, recovered: bool) -> QUrl:
        """Where the dialog for all files begins, because Windows would offer the one of the app."""
        file = next(iter(self.recovery.unsaved), None) if recovered else None
        folder = file.source.parent if file is not None else self.files.queue.folder
        if folder is None or not os.path.isdir(folder):  # noqa: PTH112 - never raises
            documents = QStandardPaths.StandardLocation.DocumentsLocation
            folder = Path(QStandardPaths.writableLocation(documents))
        return QUrl.fromLocalFile(str(folder))

    @Slot(int, result=QUrl)
    def listed_url(self, key: int) -> QUrl:
        return QUrl.fromLocalFile(str(self.files.queue.suggested(key)[0]))

    @Slot(int, result="QStringList")
    def listed_filters(self, key: int) -> list[str]:
        return self._filters(self.files.queue.suggested(key)[1])

    @Slot(int, QUrl, int)
    def save_listed(self, key: int, url: QUrl, selected_filter: int) -> None:
        suffixes = self.files.queue.suggested(key)[1]
        if suffixes:
            index = selected_filter if 0 <= selected_filter < len(suffixes) else 0
            self.files.queue.save_one(key, Path(url.toLocalFile()), suffixes[index])

    @Slot(object)
    def _ask_to_discard_listed(self, keys: list[int] | None) -> None:
        """Ask before rows go away, all of them without keys."""

        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.files.queue.discard(keys)

        names = self.files.unsaved_names
        if keys is None and len(names) > 1:
            self._ask(
                self.tr("Discard unsaved translations?"),
                self._list_unsaved(names),
                self.tr("Discard"),
                answer,
                save=self.tr("Save all…"),
                on_save=self.save_requested.emit,
            )
            return
        self._ask(
            self.tr("Discard file translation?"),
            self.tr("The file translation has not been saved. Discard it?"),
            self.tr("Discard"),
            answer,
        )

    @qt_property("QStringList", notify=file_changed)
    def save_filters(self) -> list[str]:
        return self._filters(self.files.output_suffixes)

    def _filters(self, suffixes: tuple[str, ...]) -> list[str]:
        filters = {
            ".docx": self.tr("Word document (*.docx)"),
            ".pdf": self.tr("PDF document (*.pdf)"),
            ".pptx": self.tr("PowerPoint presentation (*.pptx)"),
            ".xlsx": self.tr("Excel workbook (*.xlsx)"),
            ".txt": self.tr("Text file (*.txt)"),
            ".md": self.tr("Markdown document (*.md)"),
            ".markdown": self.tr("Markdown document (*.markdown)"),
            ".srt": self.tr("Subtitles (*.srt)"),
        }
        return [filters[suffix] for suffix in suffixes]

    @Slot(result=QUrl)
    def suggested_url(self) -> QUrl:
        return QUrl.fromLocalFile(str(self.files.suggested_destination))

    @Slot(QUrl, int)
    def save_file(self, url: QUrl, selected_filter: int) -> None:
        suffixes = self.files.output_suffixes
        if not suffixes:
            return
        index = selected_filter if 0 <= selected_filter < len(suffixes) else 0
        self.files.save(Path(url.toLocalFile()), suffixes[index])

    @qt_property(bool, notify=dialog_changed)
    def left_shown(self) -> bool:
        """Whether the list of what a file keeps in its language is open."""
        return self._left_shown

    @qt_property("QVariantList", notify=dialog_changed)
    def left_parts(self) -> list[dict[str, object]]:
        """What that list names, for the open file or for one of several."""
        if self._left_key:
            return self.files.queue.kept_parts(self._left_key)
        return [*self.files.left, *self.files.pictures_left]

    @Slot(int)
    def show_listed_left(self, key: int) -> None:
        self._left_key = key
        self._left_shown = True
        self.dialog_changed.emit()

    @Slot(bool)
    def show_left(self, shown: bool) -> None:
        self._left_key = 0
        self._left_shown = shown
        self.dialog_changed.emit()

    @Slot()
    def save_rejected(self) -> None:
        """The user closed the file dialog without a name, so the app stays open."""
        if self._exit_after_save:
            self._exit_after_save = False
            self._stay_open()

    @Slot()
    def close_file(self) -> None:
        self.files.close()

    # Translations that an earlier start has left

    @qt_property(QObject)
    def recovered_files(self) -> QObject:
        return self.recovery

    @Slot()
    def _offer_recovered(self) -> None:
        """Show them at once, or after the dialog that is open now."""
        self._offer_waits = self.dialog_open
        has_file = self.files.file is not None or self.files.queue.active
        if not self._offer_waits and not has_file and not self._closed:
            self.page_requested.emit("files")

    @Slot()
    def _offer_again(self) -> None:
        if self._offer_waits and not self.dialog_open:
            self._offer_recovered()

    @Slot(str, result=QUrl)
    def recovered_url(self, key: str) -> QUrl:
        file = self.recovery.file(key)
        return QUrl.fromLocalFile(str(file.source.with_name(file.name))) if file else QUrl()

    @Slot(str, QUrl)
    def save_recovered(self, key: str, url: QUrl) -> None:
        self.recovery.save(key, Path(url.toLocalFile()))

    @Slot(QUrl)
    def save_all_recovered(self, url: QUrl) -> None:
        self.recovery.save_all(Path(url.toLocalFile()))

    @Slot("QStringList")
    def ask_to_delete_recovered(self, keys: list[str]) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.recovery.delete(*keys)

        self._ask(
            self.tr("Delete the unsaved translation?")
            if len(keys) == 1
            else self.tr("Delete all unsaved translations?"),
            self.tr("There is no other copy."),
            self.tr("Delete"),
            answer,
        )

    # Images

    @qt_property(QObject)
    def images_page(self) -> QObject:
        return self.images

    @qt_property(QObject)
    def image_translation(self) -> QObject:
        return self.image_result

    @Slot()
    def attach_history(self) -> None:
        self._attach(self.history.source_document, "history_source")
        self._attach(self.history.target_document, "history_target")

    @Slot()
    def attach_saved(self) -> None:
        self._attach(self.saved_entries.source_document, "saved_source")
        self._attach(self.saved_entries.target_document, "saved_target")

    @Slot()
    def attach_images(self) -> None:
        self._attach(self.images.document, "image")
        self._attach(self.image_result.document, "image_result")

    @Slot("QVariantList", result=bool)
    def are_images(self, urls: list[QUrl]) -> bool:
        return bool(urls) and all(
            url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_SUFFIXES
            for url in urls
        )

    @Slot("QVariantList")
    def open_images(self, urls: list[QUrl]) -> None:
        self.page_requested.emit("images")
        if len(urls) == 1:
            self.images.open_file(Path(urls[0].toLocalFile()))
        else:
            self.images.show_too_many()

    @Slot(result=bool)
    def paste_only_image(self) -> bool:
        """Open the image in the clipboard, unless the clipboard also has a text."""
        content = QGuiApplication.clipboard().mimeData()
        # An app like Word offers its text also as a picture.
        if content.hasFormat("text/plain"):
            return False
        return self._open_clipboard_image()

    def _open_clipboard_image(self) -> bool:
        content = QGuiApplication.clipboard().mimeData()
        if self.are_images(content.urls()):
            self.open_images(content.urls())
            return True
        image = QGuiApplication.clipboard().image() if content.hasImage() else QImage()
        if image.isNull():
            return False
        self.page_requested.emit("images")
        self.images.open_image(image)
        return True

    @Slot()
    def paste_image(self) -> None:
        if not self._open_clipboard_image():
            self.images.show_clipboard_empty()

    @Slot()
    def capture_screen(self) -> None:
        """Capture from the button. The own window must not cover the text."""
        if self.dialog_open:
            return
        self.screen_translation.dismiss()
        self._capture_translates = False
        self._capture_waits = True
        self.dialog_changed.emit()
        # Hiding the window would play an animation and lose its place in front.
        self._show_windows(False)
        self._capture_timer.start()

    def _show_windows(self, shown: bool) -> None:
        self.window.setOpacity(shown)
        if self._selection is not None:
            self._selection.window.setOpacity(shown)

    @qt_property(bool, notify=dialog_changed)
    def capture_waits(self) -> bool:
        """Whether the window is hidden for a capture that has not started yet."""
        return self._capture_waits

    @Slot()
    def escape_pressed(self) -> None:
        """The hook takes Escape before a window gets it."""
        if self.screen_translation.choosing:
            self.screen_translation.escape()
        else:
            self.cancel_capture()

    @Slot()
    def _repeat_region(self) -> None:
        if not self.capture.can_repeat:
            self.screen_translation.show_lost_monitor()
            return
        self._repeated_pair = self.screen_translation.pair
        # The new picture must not contain the old translation.
        self.screen_translation.dismiss()
        self._capture_translates = self._repeats_region = self._capture_waits = True
        self.dialog_changed.emit()
        self._capture_timer.start()

    @Slot()
    def cancel_capture(self) -> None:
        if self._capture_waits:
            self._capture_waits = self._repeats_region = False
            self._repeated_pair = None
            self._capture_timer.stop()
            self._show_windows(True)
            self.dialog_changed.emit()
        self.capture.cancel()
        self.screen_translation.dismiss()

    @Slot()
    def _start_hidden_capture(self) -> None:
        self._capture_waits = False
        repeats, self._repeats_region = self._repeats_region, False
        if not repeats:
            self._repeated_pair = None
        try:
            if repeats:
                self.capture.capture_last()
            else:
                self.capture.start()
        finally:
            self._show_windows(True)
            self.dialog_changed.emit()

    @Slot()
    def capture_from_hotkey(self) -> None:
        """Capture whatever is on the screen, also this window."""
        if self.dialog_open or self.is_closing:
            return
        self._start_capture(waits=self.screen_translation.is_active)

    @Slot()
    def capture_from_tray(self) -> None:
        """Do what the shortcut does, also while it is paused or not set."""
        if self.is_closing or self._capture_waits or self.capture.is_active:
            return
        if self.dialog_open:
            # What waits for an answer has to be in sight.
            self.restore_from_tray()
            return
        # The menu needs a moment to go.
        self._start_capture(waits=True)

    def _start_capture(self, *, waits: bool) -> None:
        self._capture_translates = self.screen_translation.translator is not None
        self._repeated_pair = None
        if waits:
            # The new picture must not contain the last translation.
            self.screen_translation.dismiss()
            self._capture_waits = True
            self.dialog_changed.emit()
            self._capture_timer.start()
        else:
            self.capture.start()

    def set_screen_translator(self, translator: ScreenTranslator | None) -> None:
        """Without a translator the shortcut opens the Images page, like the button."""
        if translator is None:
            self.screen_translation.dismiss()
        self.screen_translation.translator = translator

    @Slot(QImage, object)
    def _edit_screen_text(self, image: QImage, known: Recognition | None) -> None:
        self._show_images(partial(self.images.open_text, image, known))

    @Slot(QImage, QScreen, QRect)
    def _show_capture(self, image: QImage, screen: QScreen, area: QRect) -> None:
        if self._capture_translates and self.screen_translation.translator is not None:
            view = self.screen_translation
            pair, self._repeated_pair = self._repeated_pair, None
            source, target = pair or (
                view.chosen_source or self.images.language,
                view.chosen_target or self.selected_languages[1],
            )
            view.start(image, screen, area, source, target)
            return
        self._show_images(partial(self.images.open_image, image))

    @Slot()
    def _capture_failed(self) -> None:
        self._show_images(self.images.show_capture_failed)

    def _show_images(self, action: Callable[[], None]) -> None:
        self.restore_from_tray()
        if self.settings.dirty:
            self._ask_to_discard_settings(partial(self._show_images, action))
            return
        self.page_requested.emit("images")
        action()

    @Slot(object)
    def _ask_to_discard_corrections(self, action: Callable[[], None]) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                action()

        self._ask(
            self.tr("Discard your corrections?"),
            self.tr("Your corrections to the recognised text will be lost."),
            self.tr("Discard"),
            answer,
        )

    @Slot()
    def translate_image(self) -> None:
        """Read the image if necessary, and translate its text. Nothing is sent before this."""
        self.finish_input()
        if not self.translation.can_start:
            return
        if self.translation.requires_settings:
            self.settings_requested.emit()
            return
        ai, status = self.ai_mode, self.translation.connection_status

        def start() -> None:
            # Until the text is read the user can choose something else for it, or open another
            # page. The choices of that page are not for this image.
            chosen = self.uses_ai("images")
            options = self._options(languages=self._image_languages, page="images")
            self.image_result.start(options, ai=chosen, status=status if chosen is ai else "")

        self.images.read(start)

    @property
    def _image_languages(self) -> tuple[Language, Language]:
        return self.images.language, self.translation.languages[1]

    @Slot(result="QStringList")
    def image_filters(self) -> list[str]:
        filters = [self.tr("PNG image (*.png)"), self.tr("JPG image (*.jpg *.jpeg)")]
        is_photo = self.image_result.suggested_path.suffix.lower() != ".png"
        return filters[::-1] if is_photo else filters

    @Slot(result=QUrl)
    def suggested_image_url(self) -> QUrl:
        return QUrl.fromLocalFile(str(self.image_result.suggested_path))

    @Slot(QUrl, int)
    def save_image(self, url: QUrl, selected_filter: int) -> None:
        path = Path(url.toLocalFile())
        kinds = [(".jpg", ".jpeg"), (".png",)]
        if "png" in self.image_filters()[0]:
            kinds.reverse()
        chosen = int(selected_filter == 1)
        wanted, suffix = kinds[chosen], path.suffix.lower()
        if suffix in wanted or (suffix in kinds[1] and not chosen):
            # A name with another known extension goes before a filter that nobody touched.
            self.image_result.save(path)
            return
        # The suggested name keeps its extension when the user takes the other filter.
        known = suffix in kinds[0]
        path = path.with_suffix(wanted[0]) if known else path.with_name(path.name + wanted[0])

        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.image_result.save(path)

        # The dialog of Windows has asked only about the name without the extension.
        if path.exists():
            text = self.tr("Replace the existing file {name}?").format(name=path.name)
            self._ask(self.tr("Replace file?"), text, self.tr("Replace"), answer)
        else:
            self.image_result.save(path)

    @Slot(bool)
    def _show_image_saved(self, saved: bool) -> None:
        self.status.show_message(
            self.tr("Translated image saved.")
            if saved
            else self.tr("Could not save the image. Check the destination and try again.")
        )

    @Slot()
    def open_image_text(self) -> None:
        """Open the text of the image with its translation on the Text page."""
        result = self.image_result.result
        if result is None or not self.translation.can_choose_languages:
            return
        self.images.keep_text()
        self.page_requested.emit("text")
        if result[4] is not None:
            # What AI has made belongs to its sheet, where typing cannot replace it.
            self.tools.set_ai_mode(True)
        self.translation.show_translation(*result)

    # History

    @qt_property(QObject)
    def history_page(self) -> QObject:
        return self.history

    @Slot(object)
    def _open_history_entry(self, entry: HistoryEntry) -> None:
        self.page_requested.emit("text")
        self.translation.show_entry(entry)

    @Slot()
    def _ask_to_clear_history(self) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.history.clear()
                if has_copies:
                    self.backups.forget_copies()

        has_copies = self.backups.has_copies
        text = self.tr(
            "Delete the whole history, including entries outside this search? "
            "Saved translations stay."
        )
        copies = self.tr(
            "The copy of the data from before the last restore goes too, so you cannot go back."
        )
        self._ask(
            self.tr("Clear translation history?"),
            f"{text} {copies}" if has_copies else text,
            self.tr("Delete all"),
            answer,
        )

    # Saved translations

    @qt_property(QObject)
    def saved_page(self) -> QObject:
        return self.saved_entries

    @Slot(object)
    def _open_saved_entry(self, entry: HistoryEntry) -> None:
        self.page_requested.emit("text")
        self.translation.show_entry(entry, saved=True)

    @Slot(object)
    def _ask_to_delete_saved(self, entry: HistoryEntry) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.saved_entries.delete_entry(entry)

        self._ask(
            self.tr("Delete saved translation?"),
            self.tr("This may be the only copy. It cannot be restored."),
            self.tr("Delete"),
            answer,
        )

    @Slot()
    def _shown_translation_changed(self) -> None:
        shown = self.translation.savable
        if shown is not self._savable:
            self._savable = shown
            self._savable_key = shown.key if shown is not None else b""
            self.star_changed.emit()

    @qt_property(bool, notify=star_changed)
    def can_star(self) -> bool:
        """Whether the shown translation of the text can be saved or removed."""
        return self._savable is not None and self.saved.can_change

    @qt_property(bool, notify=star_changed)
    def is_starred(self) -> bool:
        return self._savable is not None and self.saved.contains(self._savable_key)

    @Slot()
    def toggle_star(self) -> None:
        if self.can_star and self._savable is not None:
            self.saved.toggle(self._savable)

    # Glossaries

    @qt_property(QObject)
    def glossaries_page(self) -> QObject:
        return self.glossaries

    def _page_languages(self) -> tuple[Language, Language]:
        source, target = self.translation.languages
        return (self.images.language if self.files.is_aside else source), target

    def _page_detected(self) -> Language | None:
        if self.files.is_aside:
            return self.image_result.detected_source
        return self.translation.detected_source

    @Slot()
    def _image_changed(self) -> None:
        if self.files.is_aside:
            self.panel.changed.emit()

    def _types_with_terms(self) -> bool:
        """Whether translation while typing is on for the page with the panel."""
        return self.automatic.enabled and self.translation.shows_text

    @qt_property(QObject)
    def glossary_panel(self) -> QObject:
        return self.panel

    @qt_property(QObject)
    def term_changes(self) -> QObject:
        return self._term_changes

    @qt_property(QObject)
    def file_term_changes(self) -> QObject:
        return self._file_term_changes

    @qt_property(QObject)
    def image_term_changes(self) -> QObject:
        return self._image_term_changes

    @qt_property(str, notify=file_changed)
    def file_target(self) -> str:
        """The language of the finished translation of a file."""
        language = self.files.translated_into
        return self._language_names[language] if language is not None else ""

    def _shown_text(self) -> Shown | None:
        shown = self.translation.present(self._source_text)
        made_with = self.translation.made_with(self._source_text)
        # AI has its own glossary, so it could not repeat this translation with other terms.
        if shown is None or made_with is None or self.uses_ai("text"):
            return None
        return Shown(
            shown,
            shown.source_lang,
            shown.target_lang,
            self.translation.detected_for(self._source_text),
            made_with,
            self.translation.hinted_glossaries(self._source_text),
            lambda: (
                [part.text for part in chunker.paragraphs(shown.source_text)],
                shown.target_text,
            ),
        )

    @qt_property(QObject)
    def text_hint(self) -> QObject:
        return self._text_hint

    @qt_property(QObject)
    def ai_prices(self) -> QObject:
        return self.prices

    @qt_property(QObject)
    def ai_work(self) -> QObject:
        return self.work

    @qt_property("QVariantMap", notify=text_cost_changed)
    def text_cost(self) -> dict[str, object]:
        """The sign under a translation by AI: which key answered and what it cost."""
        shown = self.translation.present(self._source_text)
        cost = self.translation.cost_of(self._source_text)
        if cost is None and (shown is None or "cloud_ai" not in shown.provider):
            return {}
        if cost is None:
            # From the history, which keeps no money.
            return {"text": "", "brief": "", "paid": False}
        return {"text": cost.text, "brief": cost.brief, "paid": cost.is_paid}

    @Slot()
    def _update_text_hint(self) -> None:
        self._text_hint.show(self.translation.missing_terms(self._source_text))

    @Slot()
    def _glossary_changed(self) -> None:
        self.automatic.set_glossaries(self.glossary.term_glossaries)

    @Slot(str)
    def _ask_to_delete_glossary(self, name: str) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.glossaries.delete()

        self._ask(
            self.tr("Delete glossary?"),
            self.tr("Delete glossary “{name}”?").format(name=name),
            self.tr("Delete"),
            answer,
        )

    # Settings

    @qt_property(QObject)
    def settings_page(self) -> QObject:
        return self.settings

    @Slot()
    def _open_settings(self) -> None:
        """Show the settings page with the focus on a missing key or token."""
        self.page_requested.emit("settings")
        credentials = self.settings.controller.credentials
        if self.translation.ai_mode:
            if self.translation.requires_settings:
                self.settings.field_requested.emit("gemini_free_key")
        elif credentials.api_key is None:
            self.settings.field_requested.emit("api_key")

    @Slot(int, result=bool)
    def leave_settings(self, page: int) -> bool:
        """Return whether another page may open now, or ask about the edited settings first."""
        if self.settings.is_busy:
            return False
        if not self.settings.dirty:
            return True
        self._ask_to_discard_settings(partial(self.settings_left.emit, page))
        return False

    def _ask_to_discard_settings(self, action: Callable[[], None]) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.settings.discard()
                action()
            else:
                # The next close asks about the file translation again.
                self._abandon_exit()

        self._ask(
            self.tr("Discard changes?"),
            self.tr("The changed settings have not been saved. Discard them?"),
            self.tr("Discard"),
            answer,
        )

    @Slot()
    def _ask_to_clear_cache(self) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self.settings.clear_cache()

        self._ask(
            self.tr("Clear translation cache"),
            self.tr("Remove all cached translations?"),
            self.tr("Clear"),
            answer,
        )

    # Update of the app

    @qt_property(QObject)
    def update_controller(self) -> QObject:
        return self.updates

    @Slot()
    def show_update(self) -> None:
        if not self.dialog_open:
            self._qml_problems.clear()
            self.updates.offer(text_waits=bool(document_text(self._source_text).strip()))

    @qt_property(bool, notify=can_update_changed)
    def can_update(self) -> bool:
        """Whether nothing runs that an exit would interrupt."""
        return not self.operations.is_busy and not self.settings.is_busy

    @Slot()
    def _prepare_update(self) -> None:
        """Ask about unsaved work first, so that the download can end in a restart."""
        if not self.can_update:
            return
        self.updates.dismiss()
        self._when_restartable(self.updates.start)

    def _when_restartable(self, action: Callable[[], None]) -> None:
        def start() -> None:
            # The translation itself stays until the app closes, in case the work fails.
            self._update_discards = self.files.unsaved
            action()

        def ask_about_settings() -> None:
            if self.settings.dirty:
                self._ask_to_discard_settings(start)
            else:
                start()

        self.files.when_discardable(ask_about_settings)

    @Slot()
    def _update_dismissed(self) -> None:
        self._update_discards = False

    def _keep_qml_problems(self, problems: list[QQmlError]) -> None:
        # Only the places, because a description can quote a text.
        for problem in problems:
            name = problem.url().fileName()
            self._qml_problems.append(
                f"{name}:{problem.line()}" if _QML.fullmatch(name) else "other"
            )

    @Slot()
    def _report_missing_update_dialog(self) -> None:
        loader = self.window.findChild(QObject, "update_dialog")
        assert loader is not None
        item = loader.property("item")
        if item is not None:
            dialog = "without content" if item.property("visible") else "closed"
        else:
            dialog = "failed" if loader.property("source").toString() else "never asked for"
        log.warning(
            "The update dialog did not appear (stage %s, dialog %s, window %s, QML %s)",
            self.updates.stage,
            dialog,
            "shown" if self.window.isVisible() else "hidden",
            " ".join(self._qml_problems) or "fine",
        )
        # The next click loads it again.
        loader.setProperty("attempt", loader.property("attempt") + 1)
        loader.setProperty("source", QUrl())
        self.status.show_message(
            self.tr(
                "Could not show the update window. Try again. If it does not help, "
                "restart DLX Tray."
            )
        )

    @Slot()
    def _exit_for_update(self) -> None:
        # Setup already waits for the end of this process.
        self.exit_application()

    # Backup

    @qt_property(QObject)
    def backup_controller(self) -> QObject:
        return self.backups

    @Slot()
    def _backup_changed(self) -> None:
        if self.backups.stage != "work" and not (self.backups.restarts or self.updates.stage):
            # The app stays open, so the next exit has to ask about an unsaved file again.
            self._update_discards = False
        self.dialog_changed.emit()

    @Slot(str)
    def _prepare_restore(self, mode: Mode) -> None:
        """Ask about unsaved work first, because the app starts again."""
        if self.can_update:
            self._when_restartable(partial(self.backups.stage_restore, mode))
        else:
            self.status.show_message(
                self.tr("Wait until the current task ends, or cancel it, to restore the data.")
            )

    @Slot(int)
    def _ask_to_undo_restore(self, changes: int) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self._prepare_restore("undo")

        stays = self.tr("New history stays. The app starts again.")
        lost = self.tr(
            "Later changes to glossaries, saved translations or settings will be gone: {count}."
        ).format(count=changes)
        self._ask(
            self.tr("Go back to the data from before the restore?"),
            f"{lost} {stays}" if changes else stays,
            self.tr("Go back and restart"),
            answer,
        )

    # AI

    @qt_property(QObject)
    def ai_tools(self) -> QObject:
        return self.tools

    @Slot(object, object)
    def _review_terms(self, snapshot: TranslationSnapshot, response: ExtractTermsResponse) -> None:
        if self._close_pending:
            return
        if self._question:
            # Two dialogs at once would hide the question.
            self._waiting_review = partial(self._review_terms, snapshot, response)
            return
        content, source, target = snapshot

        def translate(terms: tuple[GlossaryEntry, ...], brief: str) -> None:
            in_file = isinstance(content, SourceFile)

            def start() -> None:
                self._close_review()
                # The controller works on the texts of the open page.
                self.page_requested.emit("files" if in_file else "text")
                self._translate(content, terms, brief)

            if in_file:
                self.files.when_discardable(start)
            else:
                start()

        self._review = TermReview(response, source, target, self.glossaries, translate, self)
        self._review.closed.connect(self._close_review)
        self.review_changed.emit()
        self._show_question()

    @Slot()
    def _close_review(self) -> None:
        review, self._review = self._review, None
        self.review_changed.emit()
        if review is not None:
            review.deleteLater()

    @qt_property(QObject, notify=review_changed)
    def term_review(self) -> QObject | None:
        """The extracted terms that wait for the user, or nothing."""
        return self._review

    # Notes

    @qt_property(QObject)
    def text_notes(self) -> QObject:
        return self.notes

    @Slot()
    def _translation_started(self) -> None:
        if not self.translation.in_file:
            self.notes.clear()

    @Slot(object, str, str, bool)
    def _show_notes(
        self, annotations: TranslationAnnotations, source: str, target: str, from_history: bool
    ) -> None:
        self.notes.show(annotations, source, target, from_history)

    @Slot()
    def _source_changed(self) -> None:
        # The loader still puts in the text that the notes describe.
        if not self.translation.is_loading:
            self.notes.clear()

    # Questions

    @qt_property("QVariantMap", notify=question_changed)
    def question(self) -> dict[str, str]:
        """The question that waits for an answer, or nothing."""
        return self._question

    @qt_property(bool, notify=dialog_changed)
    def dialog_open(self) -> bool:
        return (
            self._has_question
            or bool(self.updates.stage)
            or bool(self.backups.stage)
            or self._capture_waits
            or self.capture.is_active
            or self._left_shown
        )

    @property
    def _has_question(self) -> bool:
        return bool(self._failure) or self._waits_for_answer

    @property
    def _waits_for_answer(self) -> bool:
        """Whether something open in front of the window must be finished before it can close."""
        return (
            bool(self._question)
            or self._file_dialog_open
            or self.glossaries.editor is not None
            or self._review is not None
            or self.updates.stage in ("offer", "download", "error")
            or bool(self.backups.stage)
        )

    @Slot(bool)
    def set_file_dialog_open(self, is_open: bool) -> None:
        """Keep the window and the app open while a system file dialog belongs to them."""
        self._file_dialog_open = is_open
        self.dialog_changed.emit()

    def _ask(
        self,
        title: str,
        text: str,
        accept: str,
        answer: Callable[[bool, bool], None],
        *,
        option: str = "",
        save: str = "",
        on_save: Callable[[], None] | None = None,
    ) -> None:
        if self._question:
            # The new question replaces the one that an exit was waiting for.
            self._abandon_exit()
        self._question = {
            "title": title,
            "text": text,
            "accept": accept,
            "option": option,
            "save": save,
        }
        self._answer = answer
        self._save_answer = on_save
        self.question_changed.emit()
        self._show_question()

    @Slot(bool, bool)
    def answer_question(self, accepted: bool, option: bool) -> None:
        answer, self._answer = self._answer, None
        self._save_answer = None
        self._question = {}
        self.question_changed.emit()
        if answer is not None:
            answer(accepted, option)
        review, self._waiting_review = self._waiting_review, None
        if review is not None and not self._closed:
            review()

    @Slot(object, str)
    def _ask_about_file(self, question: Confirmation, name: str) -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if not accepted:
                self._abandon_exit()
            self.files.answer(accepted)

        if question is Confirmation.REPLACE:
            title = self.tr("Replace file?")
            text = self.tr("Replace the existing file {name}?").format(name=name)
            self._ask(title, text, self.tr("Replace"), answer)
        else:
            names = self.files.unsaved_names
            if len(names) > 1:
                self._ask(
                    self.tr("Discard unsaved translations?"),
                    self._list_unsaved(names),
                    self.tr("Discard"),
                    answer,
                    save=self.tr("Save all…"),
                    on_save=self.save_requested.emit,
                )
                return
            title = self.tr("Discard file translation?")
            text = self.tr("The file translation has not been saved. Discard it?")
            self._ask(title, text, self.tr("Discard"), answer)

    @Slot()
    def _ask_export_options(self) -> None:
        def answer(accepted: bool, with_notes: bool) -> None:
            if accepted:
                self.files.export(with_notes=with_notes)
            else:
                self.files.cancel_export()

        self._ask(
            self.tr("Word export options"),
            self.tr("Save the Word translation?"),
            self.tr("Save"),
            answer,
            option=self.tr("Attach philological notes as Word comments"),
        )

    @qt_property("QVariantMap", notify=failure_changed)
    def failure(self) -> dict[str, str]:
        """The question about a failed part, or nothing."""
        return self._failure

    @Slot(object)
    def _show_failure(self, failure: ChunkFailure) -> None:
        self._show_diagnostics_message("")
        if self.translation.job_cost is not None:
            self._problem = describe_problem(
                failure,
                usage=self.prices.summary(),
                limits=self.prices.limits,
                price=self._price_again(failure),
                has_paid_key=self.prices.has_paid_key,
            )
            self._problem_page = failure.page
            self._update_problem()
        else:
            self._failure = asdict(describe_failure(failure))
            self.failure_changed.emit()
        self._show_question()

    def _price_again(self, failure: ChunkFailure) -> str:
        """What another try of the failed part costs. The finished parts are not sent again."""
        lengths = {
            "text": self.translation.lengths,
            "files": self.files.lengths,
            "images": self.image_result.lengths,
        }[failure.page]
        if len(lengths) == failure.total:
            lengths = lengths[failure.number - 1 :][: failure.count]
        options = self.translation.running_options
        if options is None:
            return ""
        flex = failure.in_file and self.prices.limits.flex_files
        return self.prices.price_of(lengths, options, flex=flex)

    @Slot(str)
    def answer_failure(self, action: str) -> None:
        self._failure = {}
        self.failure_changed.emit()
        self.translation.answer_failure(FailureAction(action))

    @qt_property("QVariantMap", notify=problem_changed)
    def ai_problem(self) -> dict[str, object]:
        """What stands on the sheet of its page instead of a translation."""
        return self._shown_problem

    @Slot()
    def _update_problem(self) -> None:
        """Tell a change only once. A new list of buttons would take the focus from the old one."""
        problem, page, waits = self._problem, self._problem_page, True
        if problem is None and self.ai_mode and self.translation.requires_settings:
            problem = unreadable_key() if self.translation.key_unreadable else missing_key()
            page, waits = self.translation.page, False
        shown: dict[str, object] = {}
        if problem is not None:
            shown = {
                "page": page,
                "title": problem.title,
                "text": problem.text,
                # Whether a translation waits for the answer.
                "waits": waits,
                "actions": [
                    {"code": action, "label": action_label(action, problem)}
                    for action in problem.actions
                ],
            }
        if shown != self._shown_problem:
            self._shown_problem = shown
            self.problem_changed.emit()

    @Slot(str)
    def answer_problem(self, action: Action) -> None:
        """Answer the job that waits. Everything else first ends it, because it locks the page."""
        page, waited = self._problem_page, self._problem is not None
        self._problem = None
        self._update_problem()
        if action in ("continue", "skip", "cancel"):
            self.translation.answer_failure(FailureAction(action))
            return
        follow = partial(self._follow_problem, action, page if waited else self.translation.page)
        if waited:
            self._after_problem = follow
            self.translation.answer_failure(FailureAction.CANCEL)
        else:
            follow()

    def _follow_problem(self, action: Action, page: WorkPage) -> None:
        if self.is_closing:
            return
        if action != "standard":
            self.page_requested.emit("settings")
            fields = {
                "daily_limit": "gemini_daily_limit",
                "monthly_limit": "gemini_monthly_limit",
                "free_key": "gemini_free_key",
                "paid_key": "gemini_paid_key",
            }
            self.settings.field_requested.emit(fields[action])
            return
        self.page_requested.emit(page)
        self.tools.set_ai_mode(False)
        if page == "images" and self.translation.can_start:
            self.translate_image()
        elif page != "images" and self.translation.can_translate:
            self.translate()
        else:
            # DLX can still be starting. The user decides later, because the text can change.
            self.show_message(self.translation.unavailable_text)

    def _made_differently(
        self,
        made: TranslationOptions | None,
        page: WorkPage,
        languages: tuple[Language, Language] | None = None,
    ) -> str:
        """Say that a translation by AI was made with other choices than those of the page."""
        if made is None or not self.uses_ai(page):
            return ""
        now = self.tools.page_options[page]
        if made.register is not now.register:
            return other_style(made.register)
        if made.glossary != self.glossary.terms(*(languages or self.translation.languages)):
            return self.tr("Translated with other terms.")
        chosen = replace(
            made,
            glossary=now.glossary,
            document_glossary=(),
            document_brief="",
            # The notes of a translation can be hidden and shown again.
            include_notes=made.include_notes and now.include_notes,
        )
        return "" if chosen == now else self.tr("Translated with other choices for AI.")

    @qt_property(str, notify=choices_changed)
    def text_made_differently(self) -> str:
        return self._made_differently(self.translation.options_of(self._source_text), "text")

    @qt_property(str, notify=choices_changed)
    def file_made_differently(self) -> str:
        return self._made_differently(self.files.ai_options, "files")

    @qt_property(str, notify=choices_changed)
    def image_made_differently(self) -> str:
        made = self.image_result.made_with
        return self._made_differently(made[0], "images", made[1]) if made is not None else ""

    @Slot()
    def _withdraw_failure(self) -> None:
        if self._problem is not None:
            self.answer_problem("cancel")
            return
        self.answer_failure(FailureAction.CANCEL)

    @qt_property(str, notify=diagnostics_changed)
    def diagnostics_message(self) -> str:
        return self._diagnostics_message

    @Slot(str)
    def _show_diagnostics_message(self, message: str) -> None:
        self._diagnostics_message = message
        self.diagnostics_changed.emit()

    @Slot()
    def copy_diagnostics(self) -> None:
        self._show_diagnostics_message("")
        self.diagnostics_requested.emit()

    @Slot(result=bool)
    def close_requested(self) -> bool:
        """Decide whether the window may close now."""
        if self._closed:
            return True
        self.cancel_capture()
        if self._waits_for_answer:
            self.history.resume()
            self.saved_entries.resume()
            if self._close_pending:
                # A question opened during the cancellation, so the user has to close again.
                self._close_pending = False
                self._abandon_exit()
            return False
        if (
            not self._exit_requested
            and self._tray is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            # A question that waits for an answer must stay in sight.
            if not self._failure and self._problem is None:
                # In the tray nobody could close the list, and it turns the shortcuts off.
                self.show_left(False)
                self.window.hide()
            return False
        # Also a list that waits for DLX must not go on behind a question.
        self.files.queue.halt()
        if self.operations.is_busy:
            self._close_pending = True
            self.operations.cancel()
            return False
        self._close_pending = False
        if self._selection is not None:
            # The app would keep running without any window.
            if self._after_selection is None:
                self._after_selection = self._close_again
            self._selection.controller.close()
            return False
        if self.files.unsaved and not (self._discard_confirmed or self._update_discards):
            self._ask_to_save(self.tr("Save the translation before you exit?"))
            return False
        if self.settings.dirty and not self.settings.is_busy:
            self._ask_to_discard_settings(self._close_again)
            return False
        if not self.automatic.stop():
            self.status.show_message(self.tr("Waiting for DLX before closing…"))
            self._page_pending = True
            return False
        pages = self.settings, self.history, self.saved_entries
        if not self.saved.stop() or not all(page.stop() for page in pages):
            self._page_pending = True
            return False
        self._remember_placement()
        self.updates.stop()
        if self.files.unsaved:
            # The user has agreed to lose it.
            self.files.forget_copies()
        self._closed = True
        self.closed.emit()
        if self._exit_requested:
            self.hide_tray()
            if not self.window.isVisible():
                QApplication.quit()
        return True

    @Slot()
    def _page_stopped(self) -> None:
        # The work of a page was all that kept the window open.
        if self._page_pending and self._waits_for_answer:
            # A question opened in the meantime, so the user has to exit again.
            self._abandon_exit()
        self._page_pending = False
        self._close_again()

    @Slot()
    def _background_stopped(self) -> None:
        # Short work ends all the time, but only a closing window waits for it.
        if self._page_pending:
            self._page_stopped()

    def _close_again(self) -> None:
        if self.window.isVisible():
            self.window.close()
        else:
            self.close_requested()

    def _abandon_exit(self) -> None:
        """The app stays, so the next exit has to ask about an unsaved file again."""
        self._exit_requested = self._discard_confirmed = self._update_discards = False
        self.backups.withdraw()

    # The end of the app with an unsaved file

    def _ask_to_save(self, title: str, advice: str = "") -> None:
        def answer(accepted: bool, _option: bool) -> None:
            if accepted:
                self._discard_confirmed = True
                self.exit_application()
            else:
                self._stay_open()

        names = self.files.unsaved_names
        if len(names) > 1:
            text = self._list_unsaved(names)
        elif names:
            text = self.tr("The translated file “{name}” has not been saved.").format(name=names[0])
        else:
            text = self.tr("The file translation has not been saved.")
        self._ask(
            title,
            f"{text} {advice}".strip(),
            self.tr("Close without saving"),
            answer,
            save=self.tr("Save all…") if len(names) > 1 else self.tr("Save…"),
        )

    def _list_unsaved(self, names: list[str]) -> str:
        """Name the first files, because a question with fifty names has no room."""
        shown = names[:_NAMED_FILES]
        text = self.tr("Translated files that are not saved: {count}. {names}").format(
            count=len(names), names=", ".join(shown)
        )
        return f"{text}…" if len(shown) < len(names) else f"{text}."

    @Slot()
    def save_from_question(self) -> None:
        """The answer that keeps everything: choose a place for the files first."""
        action, self._save_answer = self._save_answer, None
        self._answer = None
        self._question = {}
        self.question_changed.emit()
        if action is None:
            self._save_and_exit()
            return
        # Whatever asked has to be started again after the files are safe.
        self.files.answer(False)
        self._abandon_exit()
        self.page_requested.emit("files")
        action()

    def _save_and_exit(self) -> None:
        self._exit_requested = False
        self._exit_after_save = True
        self.page_requested.emit("files")
        self.save_requested.emit()

    @Slot(bool)
    def _save_ended(self, written: bool) -> None:
        if not self._exit_after_save:
            return
        self._exit_after_save = False
        if written:
            self.exit_application()
        elif self.files.problem or self.files.queue.note_warns:
            advice = self.tr("The app is still open. Choose another folder or name.")
            QTimer.singleShot(
                0,
                self,
                lambda: self._ask_to_save(self.tr("Could not save the translation"), advice),
            )
        else:
            self._stay_open()

    def _stay_open(self) -> None:
        self._abandon_exit()
        self._allow_end(refused=True)
        if self.settings.dirty:
            # Saving has left the page with the edited settings.
            self.page_requested.emit("settings")

    @Slot(QSessionManager)
    def end_session(self, manager: QSessionManager) -> None:
        """Windows or Setup ends the app and does not wait, so an unsaved file has to stop them."""
        if self._closed or not self.files.unsaved or self._discard_confirmed:
            return
        if self._frame is not None:
            self._frame.block_end(self.tr("A translated file has not been saved."))
        manager.cancel()
        # Windows waits for the answer, so the question comes after it.
        QTimer.singleShot(0, self, self._ask_before_end)

    @Slot()
    def _allow_end(self, *, refused: bool = False) -> None:
        if self._frame is not None and (refused or not self.files.unsaved):
            self._frame.allow_end()

    @Slot()
    def _ask_before_end(self) -> None:
        self._end_pending = False
        if self._closed or not self.files.unsaved:
            return
        self.cancel_capture()
        self.files.queue.halt()
        if self.operations.is_busy:
            self._end_pending = True
            self.operations.cancel()
            return
        if self._selection is not None:
            if self._after_selection is None:
                self._after_selection = self._ask_before_end
            self._selection.controller.close()
            return
        self.restore_from_tray()
        if self._has_question or self._exit_after_save:
            # It has to be answered first, and then the app can be closed again.
            self.window.alert(0)
        elif self._frame is not None and self._frame.ends_for_setup:
            self._ask_to_save(
                self.tr("Setup wants to close DLX Tray"),
                self.tr("Save it, then press “Try again” in Setup."),
            )
        else:
            self._ask_to_save(
                self.tr("Windows is closing the apps"),
                self.tr("Save it, then shut down or sign out again."),
            )

    # Interface for app.py

    @property
    def ai_mode(self) -> bool:
        """Whether the page of now translates with AI."""
        return self.translation.ai_mode

    def uses_ai(self, page: WorkPage) -> bool:
        return page in self.translation.ai_pages

    @property
    def is_busy(self) -> bool:
        return self.operations.is_busy

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def is_closing(self) -> bool:
        return self._closed or self._close_pending or self._exit_requested

    @property
    def selected_languages(self) -> tuple[Language, Language]:
        return self.translation.languages

    @property
    def page_options(self) -> Mapping[WorkPage, TranslationOptions]:
        """The choices for AI on every page."""
        return self.tools.page_options

    @property
    def chosen_glossaries(self) -> tuple[int, ...]:
        return self.glossary.chosen_ids

    @property
    def term_options(self) -> TranslationOptions:
        """The chosen glossaries, for a translation outside the pages of the window."""
        return TranslationOptions(term_glossaries=self.glossary.term_glossaries)

    @property
    def diagnostic_provider(self) -> DiagnosticProvider | None:
        return self.translation.diagnostic_provider

    @property
    def diagnostic_rate_limited(self) -> bool:
        return self.translation.rate_limited

    def show_message(self, message: str) -> None:
        self.status.show_message(message)

    def set_history(self, path: Path, *, enabled: bool, limit: int) -> None:
        self.translation.set_history(path, enabled=enabled, limit=limit)
        self.backups.history_limit = limit
        self.history.set_store(path, limit, enabled=enabled)
        self.saved_entries.set_store(path)
        self.saved.set_path(path)

    def set_settings_source(self, make: MakeController) -> None:
        self.settings.set_source(make)

    def set_dlx_connection(
        self,
        status: str,
        job: TranslationJob | None = None,
        *,
        chunk_size: int | None = None,
        formality: Formality | None = None,
        requires_settings: bool = False,
        key_unreadable: bool = False,
        can_add_api_key: bool = False,
        select_job: JobSelector | None = None,
    ) -> None:
        self.translation.set_connection(
            status,
            job,
            chunk_size=chunk_size,
            formality=formality,
            requires_settings=requires_settings,
            key_unreadable=key_unreadable,
            can_add_api_key=can_add_api_key,
            select_job=select_job,
        )

    def set_dlx_returns(self, returns: bool) -> None:
        """Say whether DLX is about to answer, so that a list of files waits for it."""
        self._dlx_returns = returns
        self.files.queue.service_changed()

    def set_ai_prices(self, translator: GeminiTranslator | None, limits: GeminiLimits) -> None:
        self.prices.set_source(translator, limits)

    def _priced_content(self) -> Content:
        """What the open page would send to AI."""
        page = self.translation.page
        if page == "text":
            return Content((self.translation.lengths,))
        if page == "images":
            return Content((self.image_result.lengths,))
        files = self.files
        reads = files.translates_pictures
        if files.queue.active:
            return Content(files.queue.lengths, reads and files.queue.waits_with_pictures)
        if files.file is None:
            return Content()
        return Content((files.lengths,), reads and files.pictures > 0)

    @Slot()
    def _show_today(self) -> None:
        self.status.show_today(self.prices.status)

    def set_glossary_provider(self, cloud: AiTranslator | None, budget: int) -> None:
        self.glossary.set_provider(cloud, budget)

    def set_selection_status(self, status: str) -> None:
        self._selection_status = status

    def show_selection(self, controller: SelectionController) -> None:
        """Show the translation of a selected text until it is finished."""
        self._selection = SelectionWindow(self._engine, controller)
        self._selection.window.installEventFilter(self._focus_frames)
        # The signal can come from a handler of the window that is to be deleted.
        controller.finished.connect(self._close_selection, Qt.ConnectionType.QueuedConnection)
        self._update_selection()
        self._selection.show()

    @property
    def selection_active(self) -> bool:
        """Whether the user works in the popup."""
        return self._selection is not None and self._selection.is_active

    def raise_selection(self) -> None:
        if self._selection is not None:
            self._selection.activate()

    @Slot()
    def _update_selection(self) -> None:
        if self._selection is not None:
            # A text sent to the AI mode now would have no place to go.
            self._selection.controller.set_can_continue(
                not self.is_busy and not self.dialog_open and not self.is_closing
            )

    @Slot()
    def _close_selection(self) -> None:
        selection, self._selection = self._selection, None
        if selection is not None:
            selection.release()
            selection.controller.deleteLater()
        proceed, self._after_selection = self._after_selection, None
        if proceed is not None:
            proceed()

    def open_selection_in_ai(self, text: str) -> None:
        """Put a selected text on the Text page in AI mode, ready to be translated."""
        if self._closed or self.is_busy:
            return
        self.restore_from_tray()
        if self.dialog_open:
            return
        if self.settings.dirty:
            self._ask_to_discard_settings(partial(self.open_selection_in_ai, text))
            return
        # The page has its own switch, so it has to be open first.
        self.page_requested.emit("text")
        self.tools.set_ai_mode(True)
        self.translation.replace_text(self._source_text, text)
        self._result_text.clear()
        self.page_requested.emit("translate")
        self.translation.clear_status()
        self.status.show_message("")

    def enable_tray(self, icon: QIcon, cooldown_deadline: Callable[[], float]) -> bool:
        if not QSystemTrayIcon.isSystemTrayAvailable() or icon.isNull():
            return False
        self._tray = TrayIcon(
            icon,
            self.translation,
            self.exit_action,
            cooldown_deadline,
            lambda: self._selection_status,
            self,
        )
        self._tray.restore_requested.connect(self.restore_from_tray)
        self._tray.capture_requested.connect(self.capture_from_tray)
        self._tray.pause_requested.connect(self._pause_shortcuts)
        self._tray.update_tooltip()
        self._tray.show()
        return True

    def set_capture_shortcut(self, shortcut: str) -> None:
        self.images.set_shortcut(shortcut)
        if self._tray is not None:
            self._tray.set_capture_shortcut(shortcut)

    @Slot(bool)
    def _pause_shortcuts(self, paused: bool) -> None:
        self.shortcuts_paused = paused
        self.dialog_changed.emit()

    @property
    def shortcuts_blocked(self) -> bool:
        """Whether the shortcuts belong to other apps now."""
        return self.shortcuts_paused or self.dialog_open

    def hide_tray(self) -> None:
        if self._tray is not None:
            self._tray.stop()

    def show(self) -> None:
        # QWindow.show() would drop a restored maximized or full-screen state.
        self.window.setVisible(True)

    @Slot()
    def restore_from_tray(self) -> None:
        if self._closed:
            return
        window = self.window
        window.setWindowStates(window.windowStates() & ~Qt.WindowState.WindowMinimized)
        window.setVisible(True)
        window.raise_()
        window.requestActivate()

    def _show_question(self) -> None:
        """Bring a question into sight. While it waits, the shortcuts do nothing."""
        if (
            not self.window.isVisible()
            or self.window.windowStates() & Qt.WindowState.WindowMinimized
        ):
            self.restore_from_tray()
        self.window.alert(0)

    @Slot()
    def exit_application(self) -> None:
        if self._selection is not None:
            if not self._exit_requested:
                self._exit_requested = True
                self._after_selection = self._exit_again
                self._selection.controller.close()
            return
        if self._waits_for_answer:
            self._discard_confirmed = False
            self.restore_from_tray()
            return
        self._exit_requested = True
        # A hidden window gets no close event.
        if self.window.isVisible():
            self.window.close()
        else:
            self.close_requested()

    def _exit_again(self) -> None:
        # Something else can still wait for an answer in the window.
        self._exit_requested = False
        self.exit_application()

    @Slot()
    def _worker_stopped(self) -> None:
        follow, self._after_problem = self._after_problem, None
        if follow is not None:
            # The end of the worker is still being told to others.
            QTimer.singleShot(0, self, follow)
        if self._end_pending:
            QTimer.singleShot(0, self, self._ask_before_end)
        if self._close_pending:
            if self.window.isVisible():
                self.window.close()
            else:
                self.close_requested()

    # Placement

    @Slot()
    def _placement_changed(self) -> None:
        # Windows can report the maximized size before the maximized state.
        self._placement_timer.start()

    @Slot()
    def _remember_placement(self) -> None:
        self._placement_timer.stop()
        if self.window.windowStates() == Qt.WindowState.WindowNoState:
            self._normal = self.window.geometry()

    def normalGeometry(self) -> QRect:
        self._remember_placement()
        return self._normal

    def isMaximized(self) -> bool:
        return bool(self.window.windowStates() & Qt.WindowState.WindowMaximized)

    def isFullScreen(self) -> bool:
        return bool(self.window.windowStates() & Qt.WindowState.WindowFullScreen)

    def restoreGeometry(self, geometry: QByteArray) -> bool:
        placement = read_placement(bytes(geometry.data()))
        if placement is None:
            return False
        window: QWindow = self.window
        self._normal = fit_to_screen(placement.normal)
        window.setGeometry(self._normal)
        states = Qt.WindowState.WindowNoState
        if placement.maximized:
            states |= Qt.WindowState.WindowMaximized
        if placement.full_screen:
            states |= Qt.WindowState.WindowFullScreen
        window.setWindowStates(states)
        return True

    def saveGeometry(self) -> QByteArray:
        window = self.window
        placement = Placement(self.normalGeometry(), self.isMaximized(), self.isFullScreen())
        return QByteArray(
            write_placement(placement, window.frameGeometry(), window.geometry(), window.screen())
        )

    def stop_translation(self) -> None:
        self.operations.shut_down()
        self.recovery.wait()
        self.backups.wait()
        self.images.wait()
        self.image_result.wait()
        self.screen_translation.wait()
        self.automatic.wait()

    def release(self) -> None:
        """Destroy the QML objects before the controllers they read."""
        if self._selection is not None:
            self._selection.release()
            self._selection = None
        self._placement_timer.stop()
        self.capture.release()
        self.screen_translation.release()
        self.updates.wait()
        self.history.wait()
        self.saved_entries.wait()
        self.saved.wait()
        self.settings.controller.wait()
        self.glossaries.library.wait()
        self.glossary.wait()
        self._term_changes.wait()
        self._file_term_changes.wait()
        self._image_term_changes.wait()
        if self._frame is not None:
            self._frame.release()
        shiboken6.delete(self._engine)
