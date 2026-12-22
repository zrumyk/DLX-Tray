"""Collect translation input and display the result."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from math import ceil
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QCollator,
    QEvent,
    QLocale,
    QRegularExpression,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFocusEvent,
    QIcon,
    QKeySequence,
    QRegularExpressionValidator,
    QShortcut,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextDocumentLayout,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from dlx_tray import APP_NAME, __version__, config
from dlx_tray.contracts.cloud_v1 import EXTRACT_TERMS_MAX_UNITS, ExtractTermsResponse
from dlx_tray.core import chunker
from dlx_tray.core.diagnostics import DiagnosticProvider
from dlx_tray.core.models import (
    DEFAULT_TRANSLATION_OPTIONS,
    AnalysisTier,
    CloudAuthError,
    CloudQuotaExceededError,
    Formality,
    GlossaryEntry,
    Language,
    LocalCooldownError,
    PhilologicalNote,
    RateLimitedError,
    StylisticRegister,
    TranslationAnnotations,
    TranslationError,
    TranslationOptions,
)
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.fileio.pdf_io import NoTextLayerError
from dlx_tray.fileio.translation import (
    FILE_SUFFIXES,
    EmptyFileError,
    SourceFile,
    SourceOverwriteError,
)
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.providers.deepl_official import PROVIDER_NAME as DEEPL_NAME
from dlx_tray.providers.deeplx import PROVIDER_NAME as DLX_NAME
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.about_dialog import AboutDialog
from dlx_tray.ui.error_dialog import ErrorDialog
from dlx_tray.ui.glossary_dialog import DocumentTermReview, GlossaryManager, GlossarySelection
from dlx_tray.ui.history_dialog import HistoryDialog
from dlx_tray.ui.inspector_panel import InspectorPanel, register_label
from dlx_tray.ui.selection_popup import SelectionPopup
from dlx_tray.ui.workers import FileIOWorker, FileJobResult, TermExtractionWorker, TranslationWorker

if TYPE_CHECKING:
    from dlx_tray.config import UiLanguage

type JobSelector = Callable[[TranslationOptions], TranslationJob | None]
type TranslationSnapshot = tuple[str | SourceFile, Language, Language]


# Splitting this much ordinary text takes a few milliseconds. Many tiny paragraphs take longer.
_IMMEDIATE_COUNT_CHARS = 10_000
_COUNT_DELAY_MS = 200


def _editor_text(editor: QPlainTextEdit) -> str:
    # QTextDocument.toPlainText() turns non-breaking spaces into ordinary spaces.
    return editor.document().toRawText().replace("\u2029", "\n")


class _TextEditor(QPlainTextEdit):
    focused = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._text_document: QTextDocument | None = None

    def show_file_preview(self) -> None:
        # Reparent the text document so Qt keeps its contents and undo history.
        self._text_document = self.document()
        self._text_document.setParent(self.window())
        preview = QTextDocument(self)
        preview.setDocumentLayout(QPlainTextDocumentLayout(preview))
        self.setDocument(preview)

    def restore_text_document(self) -> None:
        document = self._text_document
        assert document is not None
        self.setDocument(document)
        document.setParent(self)
        self._text_document = None

    # File drops belong to the window. Ordinary text drops keep the editor's behavior.
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.ignore()
        else:
            super().dragEnterEvent(event)

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self.focused.emit()


class MainWindow(QMainWindow):
    mode_changed = Signal()
    busy_changed = Signal(bool)
    translation_requested = Signal(str, object, object)
    settings_requested = Signal()
    diagnostics_requested = Signal()
    diagnostics_finished = Signal(str)
    closed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        source: Language = Language.AUTO,
        target: Language = Language.UK,
        chunk_size: int = chunker.DEFAULT_MAX_UNITS,
        translation_job: TranslationJob | None = None,
        formality: Formality = Formality.DEFAULT,
        translation_unavailable_reason: str | None = None,
        ui_language: UiLanguage = "en",
        glossary_path: Path | None = None,
        philology_options: TranslationOptions = DEFAULT_TRANSLATION_OPTIONS,
    ) -> None:
        super().__init__(parent)
        file_menu = self.menuBar().addMenu(self.tr("&File"))
        self.open_file_action = file_menu.addAction(self.tr("&Open file…"))
        self.open_file_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_file_action.triggered.connect(self._choose_file)
        self.save_file_action = file_menu.addAction(self.tr("&Save translation…"))
        self.save_file_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_file_action.triggered.connect(self._choose_destination)
        self.close_file_action = file_menu.addAction(self.tr("&Close file"))
        self.close_file_action.triggered.connect(self._close_file)
        file_menu.addSeparator()
        self.exit_action = file_menu.addAction(self.tr("E&xit"))
        self.exit_action.triggered.connect(self.exit_application)
        self.history_action = self.menuBar().addAction(self.tr("&History…"))
        self.history_action.triggered.connect(self._show_history)
        glossary_menu = self.menuBar().addMenu(self.tr("&Glossaries"))
        glossary_menu.menuAction().setVisible(glossary_path is not None)
        self.manage_glossaries_action = glossary_menu.addAction(self.tr("Manage glossaries…"))
        self.manage_glossaries_action.triggered.connect(self._manage_glossaries)
        self.clear_glossary_action = glossary_menu.addAction(self.tr("Clear glossary selection"))
        self.clear_glossary_action.triggered.connect(self._clear_glossary)
        self.extract_terms_action = glossary_menu.addAction(self.tr("Extract document terms…"))
        self.extract_terms_action.triggered.connect(self._extract_terms)
        self.settings_action = self.menuBar().addAction(self.tr("&Settings…"))
        self.settings_action.triggered.connect(self.settings_requested)
        help_menu = self.menuBar().addMenu(self.tr("Hel&p"))
        self.about_action = help_menu.addAction(self.tr("&About DLX Tray…"))
        self.about_action.triggered.connect(self._show_about)
        self._chunk_size = translation_job.chunk_budget if translation_job else chunk_size
        self._job = translation_job
        self._select_job: JobSelector | None = None
        self._glossary_path = glossary_path
        self._active_glossary: GlossarySelection | None = None
        self._term_cloud: CloudAiTranslator | None = None
        self._term_budget = EXTRACT_TERMS_MAX_UNITS
        self._term_snapshot: TranslationSnapshot | None = None
        self._term_result: ExtractTermsResponse | None = None
        self._formality = formality
        self._history_path: Path | None = None
        self._history_enabled = False
        self._history_limit = 1
        self._translation_unavailable_reason = translation_unavailable_reason
        self._translation_requires_settings = False
        self._can_add_api_key = False
        self._thread: QThread | None = None
        self._worker: TranslationWorker | FileIOWorker | TermExtractionWorker | None = None
        self._file: SourceFile | None = None
        self._file_translations: tuple[str, ...] | None = None
        self._file_hyperlink_budget = 0
        self._file_notes: tuple[tuple[PhilologicalNote, ...], ...] = ()
        self._annotations: TranslationAnnotations | None = None
        self._history_annotations = False
        self._source_starts: list[int] = []
        self._result_starts: list[int] = []
        self._inspect_source = True
        self._file_unsaved = False
        self._error_dialog: ErrorDialog | None = None
        self._detected_source: Language | None = None
        self._last_provider: DiagnosticProvider | None = None
        self._close_pending = False
        self._exit_requested = False
        self._closed = False
        self._tray: QSystemTrayIcon | None = None
        self._selection_status = ""
        self._tray_timer = QTimer(self)
        self._rendered_chars = 0
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.setAcceptDrops(True)
        self.resize(1100, 700)

        central = QWidget(self)
        layout = QGridLayout(central)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)
        layout.setRowStretch(2, 1)
        self.setCentralWidget(central)

        self.source_languages = QComboBox()
        self.source_languages.setAccessibleName(self.tr("Source language"))
        self.target_languages = QComboBox()
        self.target_languages.setAccessibleName(self.tr("Target language"))
        self._populate_languages(source, target, ui_language)
        self.detected_language = QLabel()
        self.detected_language.hide()

        self.swap_button = QPushButton(self.tr("Swap"))
        self.swap_button.setAccessibleName(self.tr("Swap languages and texts"))
        self.source_editor = _TextEditor()
        self.source_editor.setAccessibleName(self.tr("Source text"))
        self.source_editor.setPlaceholderText(self.tr("Enter text to translate"))
        self.result_editor = _TextEditor()
        self.result_editor.setAccessibleName(self.tr("Translation result"))
        self.result_editor.setPlaceholderText(self.tr("Translation"))
        self.result_editor.setReadOnly(True)
        self.counter = QLabel()
        self._counter_timer = QTimer(self)
        self._counter_timer.setSingleShot(True)
        self._counter_timer.setInterval(_COUNT_DELAY_MS)
        self._counter_timer.timeout.connect(self._update_counter)
        self.copy_button = QPushButton(self.tr("Copy result"))
        self.translate_button = QPushButton(self.tr("Translate"))
        self.translate_button.setToolTip(
            translation_unavailable_reason or self.tr("Translate (Ctrl+Enter)")
        )
        if translation_unavailable_reason:
            self.statusBar().showMessage(translation_unavailable_reason)
        self._dlx_status = QLabel()
        self._dlx_status.setObjectName("dlx_status")
        self._dlx_status.hide()
        self.statusBar().addPermanentWidget(self._dlx_status)
        self._provider_status = QLabel()
        self._provider_status.setObjectName("provider_status")
        self._provider_status.hide()
        self.statusBar().addPermanentWidget(self._provider_status)
        self._rate_limit_status = QLabel()
        self._rate_limit_status.setObjectName("rate_limit_status")
        self._rate_limit_status.hide()
        self.statusBar().addPermanentWidget(self._rate_limit_status)
        self._add_api_key_button = QPushButton(self.tr("Add DeepL API key…"))
        self._add_api_key_button.setObjectName("add_api_key")
        self._add_api_key_button.hide()
        self._add_api_key_button.clicked.connect(self._open_key_settings)
        self.statusBar().addPermanentWidget(self._add_api_key_button)
        self._dlx_rate_limited = False
        self._retry_waits: dict[int, tuple[float, type[TranslationError]]] = {}
        self._retry_timer = QTimer(self)
        self._retry_timer.setInterval(100)
        self._retry_timer.timeout.connect(self._update_retry_status)

        languages = QHBoxLayout()
        source_controls = QHBoxLayout()
        source_controls.addWidget(self.source_languages, 1)
        source_controls.addWidget(self.detected_language)
        languages.addLayout(source_controls, 1)
        languages.addWidget(self.swap_button)
        languages.addWidget(self.target_languages, 1)
        layout.addLayout(languages, 0, 0, 1, 2)

        self.register_picker = QComboBox()
        for register in StylisticRegister:
            self.register_picker.addItem(register_label(register), register.value)
        self.register_picker.setCurrentIndex(
            self.register_picker.findData(philology_options.register.value)
        )
        register_label_widget = QLabel(self.tr("&Register"))
        register_label_widget.setBuddy(self.register_picker)
        self.glossary_selector = QPushButton()
        self.glossary_selector.setAccessibleName(self.tr("Glossary"))
        self.glossary_selector.setMaximumWidth(230)
        self.glossary_selector.clicked.connect(self._manage_glossaries)
        self.notes_toggle = QCheckBox(self.tr("Philological notes"))
        self.notes_toggle.setChecked(philology_options.include_notes)
        self.deep_toggle = QCheckBox(self.tr("Deep analysis"))
        self.deep_toggle.setChecked(philology_options.analysis_tier is AnalysisTier.DEEP)
        self.editorial_toggle = QCheckBox(self.tr("Editorial check"))
        self.editorial_toggle.setToolTip(
            self.tr("Check for translation defects using extra AI quota.")
        )
        self.context_hint = QLineEdit(philology_options.style_context)
        self.context_hint.setValidator(
            QRegularExpressionValidator(QRegularExpression(r".{0,200}"), self.context_hint)
        )
        self.context_hint.setAccessibleName(self.tr("Context hint"))
        self.context_hint.setPlaceholderText(self.tr("Context hint"))
        self.inspector_toggle = QPushButton(self.tr("Inspector"))
        self.inspector_toggle.setCheckable(True)
        self.dlx_button = QPushButton(self.tr("DLX"))
        self.ai_button = QPushButton(
            self.tr("AI") if config.AI_AVAILABLE else self.tr("AI · Coming soon")
        )
        modes = QButtonGroup(self)
        mode_controls = QHBoxLayout()
        mode_controls.setSpacing(0)
        for button in (self.dlx_button, self.ai_button):
            button.setCheckable(True)
            modes.addButton(button)
            mode_controls.addWidget(button)
        self.dlx_button.setChecked(True)
        self.ai_button.toggled.connect(self._update_mode)

        self.extract_terms_button = QPushButton(self.tr("Extract terms…"))
        self.extract_terms_button.clicked.connect(self._extract_terms)
        self._ai_choices = QWidget()
        choices = QHBoxLayout(self._ai_choices)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.addWidget(register_label_widget)
        choices.addWidget(self.register_picker)
        choices.addWidget(self.glossary_selector)
        choices.addWidget(self.extract_terms_button)
        top = QHBoxLayout()
        top.addLayout(mode_controls)
        top.addWidget(self._ai_choices)
        top.addStretch()
        top.addWidget(self.inspector_toggle)
        self._ai_analysis = QWidget()
        analysis = QHBoxLayout(self._ai_analysis)
        analysis.setContentsMargins(0, 0, 0, 0)
        analysis.addWidget(self.notes_toggle)
        analysis.addWidget(self.deep_toggle)
        analysis.addWidget(self.editorial_toggle)
        analysis.addWidget(self.context_hint, 1)
        toolbar = QVBoxLayout()
        toolbar.addLayout(top)
        toolbar.addWidget(self._ai_analysis)
        layout.addLayout(toolbar, 1, 0, 1, 2)

        self.inspector = InspectorPanel()
        editors = QSplitter()
        editors.setChildrenCollapsible(False)
        editors.addWidget(self.source_editor)
        editors.addWidget(self.result_editor)
        editors.addWidget(self.inspector)
        editors.setStretchFactor(0, 2)
        editors.setStretchFactor(1, 2)
        editors.setStretchFactor(2, 1)
        self.inspector.hide()
        self.inspector_toggle.toggled.connect(self.inspector.setVisible)
        self.inspector_toggle.toggled.connect(self._update_inspector)
        layout.addWidget(editors, 2, 0, 1, 2)

        source_actions = QHBoxLayout()
        source_actions.addWidget(self.counter)
        source_actions.addStretch()
        source_actions.addWidget(self.translate_button)
        layout.addLayout(source_actions, 3, 0)
        layout.addWidget(self.copy_button, 3, 1, alignment=Qt.AlignmentFlag.AlignRight)

        self._progress_row = QWidget()
        progress_layout = QHBoxLayout(self._progress_row)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        self.progress_label = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName(self.tr("Translation progress"))
        self.progress_bar.setTextVisible(False)
        self.cancel_button = QPushButton(self.tr("Cancel"))
        progress_layout.addWidget(self.progress_label)
        progress_layout.addWidget(self.progress_bar, 1)
        progress_layout.addWidget(self.cancel_button)
        layout.addWidget(self._progress_row, 4, 0, 1, 2)
        self._progress_row.hide()

        self._translate_shortcut = QShortcut(self)
        self._translate_shortcut.setKeys([QKeySequence("Ctrl+Return"), QKeySequence("Ctrl+Enter")])
        self._translate_shortcut.setAutoRepeat(False)
        self._translate_shortcut.activated.connect(self.translate_button.click)
        self.translate_button.clicked.connect(self._request_translation)
        self.translation_requested.connect(self._start_translation)
        self.cancel_button.clicked.connect(self._cancel_translation)
        self.copy_button.clicked.connect(self._copy_result)
        self.swap_button.clicked.connect(self._swap)
        self.source_editor.textChanged.connect(self._schedule_counter)
        self.source_editor.textChanged.connect(self._clear_detected_source)
        self.source_editor.textChanged.connect(self._clear_inspector)
        self.source_editor.cursorPositionChanged.connect(partial(self._inspect_cursor, True))
        self.result_editor.cursorPositionChanged.connect(partial(self._inspect_cursor, False))
        self.source_editor.selectionChanged.connect(partial(self._inspect_cursor, True))
        self.result_editor.selectionChanged.connect(partial(self._inspect_cursor, False))
        self.source_editor.focused.connect(partial(self._inspect_cursor, True))
        self.result_editor.focused.connect(partial(self._inspect_cursor, False))
        self.result_editor.textChanged.connect(self._update_copy)
        self.source_languages.currentIndexChanged.connect(self._clear_detected_source)
        self.target_languages.currentIndexChanged.connect(self._clear_detected_source)
        self.source_languages.currentIndexChanged.connect(self._update_glossary_actions)
        self.target_languages.currentIndexChanged.connect(self._update_glossary_actions)
        self._update_mode()
        self._update_copy()
        self._set_input_locked(False)
        self.source_editor.setFocus()

    @property
    def ai_mode(self) -> bool:
        return self.ai_button.isChecked()

    @property
    def is_busy(self) -> bool:
        return self._thread is not None

    @Slot()
    def _update_mode(self) -> None:
        self._ai_choices.setVisible(self.ai_mode)
        self._ai_analysis.setVisible(self.ai_mode)
        self._update_inspector_visibility()
        self._provider_status.hide()
        self._reset_retry_status()
        self.mode_changed.emit()
        self._update_counter()

    def open_selection_in_ai(self, text: str) -> None:
        if self._closed or self.is_busy:
            return
        self.restore_from_tray()
        if self._file is not None:
            self._close_file()
            if self._file is not None:
                return
        self.ai_button.setChecked(True)
        self.notes_toggle.setChecked(True)
        self.source_editor.setPlainText(text)
        self.result_editor.clear()
        self._provider_status.hide()
        self._reset_retry_status()
        self.statusBar().clearMessage()
        self.translate_button.setFocus()

    def _update_inspector_visibility(self) -> None:
        visible = self.ai_mode or self._history_annotations
        if not visible:
            self.inspector_toggle.setChecked(False)
        self.inspector_toggle.setVisible(visible)

    @property
    def philology_options(self) -> TranslationOptions:
        return TranslationOptions(
            register=StylisticRegister(self.register_picker.currentData()),
            analysis_tier=AnalysisTier.DEEP
            if self.deep_toggle.isChecked()
            else AnalysisTier.STANDARD,
            style_context=self.context_hint.text(),
            include_notes=self.notes_toggle.isChecked(),
            editorial_check=self.editorial_toggle.isChecked(),
        )

    def _clear_inspector(self) -> None:
        self._annotations = None
        self._history_annotations = False
        self._update_inspector_visibility()
        self.inspector.clear()

    def _set_annotations(
        self,
        annotations: TranslationAnnotations | None,
        source: str,
        target: str,
        *,
        from_history: bool = False,
    ) -> None:
        if annotations is None or not annotations.segments:
            self._clear_inspector()
            return
        self._annotations = annotations
        self._history_annotations = from_history
        self._update_inspector_visibility()
        self._source_starts = self._qt_starts(
            source, [s.source_start for s in annotations.segments]
        )
        self._result_starts = self._qt_starts(
            target, [s.target_start for s in annotations.segments]
        )
        self._inspect_source = True
        if not self.inspector_toggle.isHidden() and any(s.notes for s in annotations.segments):
            self.inspector_toggle.setChecked(True)
        self._update_inspector()

    @staticmethod
    def _qt_starts(text: str, starts: list[int]) -> list[int]:
        # Qt cursor offsets count UTF-16 units and normalize Windows line endings.
        previous = units = 0
        positions = []
        for start in starts:
            units += chunker.utf16_len(text[previous:start].replace("\r\n", "\n"))
            positions.append(units)
            previous = start
        return positions

    def _inspect_cursor(self, source: bool) -> None:
        self._inspect_source = source
        self._update_inspector()

    def _update_inspector(self) -> None:
        annotations = self._annotations
        if annotations is None or self.inspector.isHidden():
            return
        if self._inspect_source:
            editor, starts = self.source_editor, self._source_starts
        else:
            editor, starts = self.result_editor, self._result_starts
        index = max(0, bisect_right(starts, editor.textCursor().selectionStart()) - 1)
        self.inspector.show_segment(index + 1, annotations.register, annotations.segments[index])

    def set_history(self, path: Path, *, enabled: bool, limit: int) -> None:
        self._history_path = path
        self._history_enabled = enabled
        self._history_limit = limit
        self.history_action.setEnabled(self._thread is None)

    @Slot()
    def _show_about(self) -> None:
        dialog = AboutDialog(self)
        dialog.diagnostics_requested.connect(self.diagnostics_requested)
        self.diagnostics_finished.connect(dialog.diagnostics_feedback.setText)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    @property
    def diagnostic_provider(self) -> DiagnosticProvider | None:
        return None if self._provider_status.isHidden() else self._last_provider

    @property
    def diagnostic_rate_limited(self) -> bool:
        return self._dlx_rate_limited

    @property
    def is_closed(self) -> bool:
        return self._closed

    def enable_tray(self, icon: QIcon, cooldown_deadline: Callable[[], float]) -> bool:
        if not QSystemTrayIcon.isSystemTrayAvailable() or icon.isNull():
            return False
        tray = QSystemTrayIcon(icon, self)
        menu = QMenu(self)
        menu.addAction(self.tr("Show DLX Tray"), self.restore_from_tray)
        menu.addSeparator()
        menu.addAction(self.exit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        self._tray = tray

        def update_tooltip() -> None:
            cooldown = cooldown_deadline() - monotonic()
            wait = (
                self.tr("DLX cooldown: {seconds} s").format(seconds=ceil(cooldown))
                if cooldown > 0
                else self._rate_limit_status.text()
            )
            provider = self._provider_status.text() if not self._provider_status.isHidden() else ""
            status = self._dlx_status.text()
            selection = (
                self.tr("Selection hotkey: {status}").format(status=self._selection_status)
                if self._selection_status and self._selection_status != status
                else ""
            )
            tooltip = "\n".join(filter(None, (APP_NAME, wait, provider, status, selection)))
            if tray.toolTip() != tooltip:
                tray.setToolTip(tooltip)

        self._tray_timer.timeout.connect(update_tooltip)
        self._tray_timer.start(1000)
        update_tooltip()
        tray.show()
        return True

    def hide_tray(self) -> None:
        self._tray_timer.stop()
        if self._tray is not None:
            self._tray.hide()

    @Slot(QSystemTrayIcon.ActivationReason)
    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_from_tray()

    @Slot()
    def restore_from_tray(self) -> None:
        if self._closed:
            return
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        active = QApplication.activeModalWidget() or self
        active.raise_()
        active.activateWindow()

    @Slot()
    def exit_application(self) -> None:
        modal = QApplication.activeModalWidget()
        if isinstance(modal, SelectionPopup):
            if not self._exit_requested:
                self._exit_requested = True
                modal.finished.connect(self.exit_application, Qt.ConnectionType.QueuedConnection)
                modal.reject()
            return
        if modal is not None and modal is not self._error_dialog:
            self.restore_from_tray()
            return
        self._exit_requested = True
        self.close()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and self._tray is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            # Qt can finish showing the minimized window after this event.
            QTimer.singleShot(0, self, self._hide_minimized_window)

    def _hide_minimized_window(self) -> None:
        if self.isMinimized():
            self.hide()

    @Slot()
    def _show_history(self) -> None:
        if self._history_path is None or self._thread is not None:
            return
        dialog = HistoryDialog(partial(HistoryStore, self._history_path, self._history_limit), self)
        try:
            dialog.exec()
            entry = dialog.selected_entry
        finally:
            dialog.wait_for_history()
            dialog.deleteLater()
        if entry is None:
            return
        if self._file is not None:
            self._close_file()
            if self._file is not None:
                return
        source_index = self.source_languages.findData(entry.source_lang.value)
        if source_index == -1:
            source_index = self.source_languages.findData(Language.AUTO.value)
        target_index = self.target_languages.findData(entry.target_lang.value)
        self.source_languages.setCurrentIndex(source_index)
        if target_index != -1:
            self.target_languages.setCurrentIndex(target_index)
        self.source_editor.setPlainText(entry.source_text)
        self.result_editor.setPlainText(entry.target_text)
        self._set_annotations(
            entry.annotations, entry.source_text, entry.target_text, from_history=True
        )
        self._provider_status.hide()
        self._reset_retry_status()
        self.statusBar().showMessage(self.tr("Opened translation from history."))
        self.source_editor.setFocus()

    @Slot()
    def _choose_file(self) -> None:
        if self._thread is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, self.tr("Open file"), "", self.tr("Supported files (*.txt *.docx *.pdf)")
        )
        if filename:
            self._open_file(Path(filename))

    def _drop_path(self, event: QDropEvent) -> Path | None:
        if self._thread is not None or not event.possibleActions() & Qt.DropAction.CopyAction:
            return None
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            path = Path(urls[0].toLocalFile())
            if path.suffix.lower() in FILE_SUFFIXES:
                return path
        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        self.dragMoveEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._drop_path(event) is None:
            event.ignore()
        else:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        path = self._drop_path(event)
        if path is None:
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self._open_file(path)

    def _open_file(self, path: Path) -> None:
        if not self._confirm_discard_file_translation():
            return
        worker = FileIOWorker(partial(SourceFile.read, path))
        worker.finished.connect(self._show_opened_file)
        worker.failed.connect(self._show_open_failure)
        self._start_file_operation(worker, self.tr("Opening file…"))

    @Slot(object)
    def _show_opened_file(self, source: SourceFile) -> None:
        if self._close_pending:
            return
        first_file = self._file is None
        self._file = source
        self._file_translations = None
        self._file_notes = ()
        self._clear_inspector()
        self._file_unsaved = False
        if first_file:
            self.source_editor.show_file_preview()
            self.result_editor.show_file_preview()
        self.setWindowTitle(f"{source.path.name} — {APP_NAME} {__version__}")
        self.source_editor.setPlainText(source.assemble(source.segments))
        self.result_editor.clear()
        self._provider_status.hide()
        self._reset_retry_status()
        self.statusBar().clearMessage()

    @Slot(object)
    def _show_open_failure(self, error: type[Exception]) -> None:
        if issubclass(error, NoTextLayerError):
            message = self.tr("This PDF has no extractable text layer.")
        elif issubclass(error, EmptyFileError):
            message = self.tr("The file contains no text to translate.")
        else:
            message = self.tr("Could not open the file. Check its format and access permissions.")
        self.statusBar().showMessage(message)

    @Slot()
    def _close_file(self) -> None:
        if self._thread is not None or self._file is None:
            return
        if not self._confirm_discard_file_translation():
            return
        self._file = None
        self._file_translations = None
        self._file_notes = ()
        self._clear_inspector()
        self._file_unsaved = False
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.source_editor.restore_text_document()
        self.result_editor.restore_text_document()
        self._update_counter()
        self._update_copy()
        self._clear_detected_source()
        self._provider_status.hide()
        self._reset_retry_status()
        self.statusBar().clearMessage()
        self._set_input_locked(False)
        self.source_editor.setFocus()

    @Slot()
    def _choose_destination(self) -> None:
        source = self._file
        translations = self._file_translations
        if self._thread is not None or source is None or translations is None:
            return
        filters = {".docx": self.tr("Word document (*.docx)"), ".txt": self.tr("Text file (*.txt)")}
        suffixes = source.output_suffixes
        default = source.path.with_name(
            self.tr("{name}-translated{extension}").format(
                name=source.path.stem, extension=suffixes[0]
            )
        )
        filename, selected = QFileDialog.getSaveFileName(
            self,
            self.tr("Save translation"),
            str(default),
            ";;".join(filters[suffix] for suffix in suffixes),
        )
        if not filename:
            return
        destination = Path(filename)
        if not destination.suffix:
            extension = next(
                (suffix for suffix in suffixes if filters[suffix] == selected), suffixes[0]
            )
            destination = destination.with_suffix(extension)
            # The native dialog confirmed the entered path, before the extension was appended.
            if destination.exists() and not self._confirm_replace(destination):
                return
        if destination.suffix.lower() not in suffixes:
            self.statusBar().showMessage(
                self.tr("Choose a supported file extension ({extensions}).").format(
                    extensions=", ".join(suffixes)
                )
            )
            return

        operation: Callable[[], None] = partial(
            source.save, destination, translations, hyperlink_budget=self._file_hyperlink_budget
        )
        if destination.suffix.lower() == ".docx" and any(self._file_notes):
            options = QMessageBox(self)
            options.setWindowTitle(self.tr("Word export options"))
            options.setText(self.tr("Save the Word translation?"))
            options.setStandardButtons(
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel
            )
            comments = QCheckBox(self.tr("Attach philological notes as Word comments"))
            options.setCheckBox(comments)
            if options.exec() != QMessageBox.StandardButton.Save:
                return
            if comments.isChecked():
                operation = partial(
                    source.save,
                    destination,
                    translations,
                    segment_notes=self._file_notes,
                    include_notes_comments=True,
                    hyperlink_budget=self._file_hyperlink_budget,
                )
        worker = FileIOWorker(operation)
        worker.finished.connect(self._show_saved_file)
        worker.failed.connect(self._show_save_failure)
        self._start_file_operation(worker, self.tr("Saving translation…"))

    def _confirm_replace(self, path: Path) -> bool:
        answer = QMessageBox.question(
            self,
            self.tr("Replace file?"),
            self.tr("Replace the existing file {name}?").format(name=path.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_discard_file_translation(self) -> bool:
        if not self._file_unsaved:
            return True
        answer = QMessageBox.question(
            self,
            self.tr("Discard file translation?"),
            self.tr("The file translation has not been saved. Discard it?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    @Slot()
    def _show_saved_file(self) -> None:
        self._file_unsaved = False
        self.statusBar().showMessage(self.tr("Translation saved."))

    @Slot(object)
    def _show_save_failure(self, error: type[Exception]) -> None:
        self.statusBar().showMessage(
            self.tr("Choose a different name to keep the original file.")
            if issubclass(error, SourceOverwriteError)
            else self.tr("Could not save the translation. Check the destination and try again.")
        )

    def _start_file_operation(self, worker: FileIOWorker, label: str) -> None:
        self.statusBar().clearMessage()
        self.progress_bar.setRange(0, 0)
        self.progress_label.setText(label)
        self.cancel_button.hide()
        self._progress_row.show()
        self._start_worker(worker)

    def set_dlx_connection(
        self,
        status: str,
        job: TranslationJob | None = None,
        *,
        chunk_size: int | None = None,
        formality: Formality | None = None,
        requires_settings: bool = False,
        can_add_api_key: bool = False,
        select_job: JobSelector | None = None,
    ) -> None:
        """Show the startup outcome and enable translation when a job is available."""
        self._job = job
        self._select_job = select_job
        self._translation_requires_settings = requires_settings
        self._can_add_api_key = can_add_api_key
        if not can_add_api_key:
            self._add_api_key_button.hide()
        self._translation_unavailable_reason = status if job is None else None
        self._dlx_status.setText(status)
        self._dlx_status.show()
        self.translate_button.setToolTip(
            self._translation_unavailable_reason or self.tr("Translate (Ctrl+Enter)")
        )
        if job is not None:
            self._chunk_size = job.chunk_budget
        elif chunk_size is not None:
            self._chunk_size = chunk_size
        if formality is not None:
            self._formality = formality
        self._update_counter()

    def set_selection_status(self, status: str) -> None:
        self._selection_status = status

    def set_glossary_provider(self, cloud: CloudAiTranslator | None, budget: int) -> None:
        self._term_cloud = cloud
        self._term_budget = budget
        self._update_glossary_actions()

    def _update_glossary_actions(self) -> None:
        idle = self._thread is None
        available = idle and self.ai_mode
        for control in (
            self.register_picker,
            self.notes_toggle,
            self.deep_toggle,
            self.editorial_toggle,
            self.context_hint,
        ):
            control.setEnabled(available)
        self.manage_glossaries_action.setEnabled(idle)
        active = self._active_glossary
        self.glossary_selector.setEnabled(available and self._glossary_path is not None)
        selection = (
            self.tr("Glossary: {name}").format(name=active[0].name)
            if active is not None and active[0].supports(*self.selected_languages)
            else self.tr("Choose glossary…")
        )
        self.glossary_selector.setText(selection)
        self.glossary_selector.setToolTip(selection)
        self.clear_glossary_action.setEnabled(idle and active is not None)
        self.clear_glossary_action.setText(
            self.tr("Clear glossary selection ({name})").format(name=active[0].name)
            if active is not None
            else self.tr("Clear glossary selection")
        )
        can_extract = available and self._glossary_path is not None and self._has_source()
        self.extract_terms_action.setVisible(self.ai_mode)
        self.extract_terms_action.setEnabled(can_extract)
        self.extract_terms_button.setEnabled(can_extract)

    def _clear_glossary(self) -> None:
        self._active_glossary = None
        self._update_glossary_actions()

    @Slot(int, object)
    def _glossary_changed(self, glossary_id: int, selection: GlossarySelection | None) -> None:
        if self._active_glossary is not None and self._active_glossary[0].id == glossary_id:
            self._active_glossary = selection
            self._update_glossary_actions()

    def _manage_glossaries(self) -> None:
        if self._glossary_path is None or self._thread is not None:
            return
        active_id = self._active_glossary[0].id if self._active_glossary is not None else None
        dialog = GlossaryManager(
            self._glossary_path,
            *self.selected_languages,
            self,
            can_apply=self.ai_mode,
            active_id=active_id,
        )
        dialog.glossary_changed.connect(self._glossary_changed)

        def finished() -> None:
            if dialog.selection is not None:
                self._active_glossary = dialog.selection
                self._update_glossary_actions()
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def _extract_terms(self) -> None:
        if not self.ai_mode or self._glossary_path is None or self.is_busy:
            return
        if self._term_cloud is None:
            self.settings_requested.emit()
            return
        content = self._file if self._file is not None else _editor_text(self.source_editor)
        if isinstance(content, str) and not content.strip():
            return
        source, target = self.selected_languages
        self._term_snapshot = (content, source, target)
        worker = TermExtractionWorker(
            self._term_cloud,
            content,
            source,
            target,
            self._term_budget,
            thinking_level="medium" if self.deep_toggle.isChecked() else "low",
        )
        worker.finished.connect(self._term_extracted)
        worker.failed.connect(self._term_extraction_failed)
        self.statusBar().clearMessage()
        self.progress_bar.setRange(0, 0)
        self.progress_label.setText(self.tr("Extracting document terms…"))
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()
        self._progress_row.show()
        self._start_worker(worker)

    @Slot(object)
    def _term_extracted(self, response: ExtractTermsResponse | None) -> None:
        self._term_result = response

    @Slot(object)
    def _term_extraction_failed(self, error: type[Exception]) -> None:
        if self._term_snapshot is None:
            return
        if issubclass(error, CloudAuthError):
            message = self.tr("Cloud AI rejected the token. Check it in Settings.")
        elif issubclass(error, CloudQuotaExceededError):
            message = self.tr("The Cloud AI quota has been reached.")
        else:
            message = self.tr("Could not extract document terms.")
        self.statusBar().showMessage(message)

    def _review_terms(self, snapshot: TranslationSnapshot, response: ExtractTermsResponse) -> None:
        assert self._glossary_path is not None
        content, source, target = snapshot
        dialog = DocumentTermReview(
            response.terms,
            self._glossary_path,
            source,
            target,
            self,
            document_brief=response.document_brief,
        )
        dialog.glossary_changed.connect(self._glossary_changed)

        def finished(code: int) -> None:
            entries, brief = dialog.approved, dialog.approved_brief
            dialog.deleteLater()
            if code != DocumentTermReview.DialogCode.Accepted or self._closed:
                return
            if isinstance(content, SourceFile) and not self._confirm_discard_file_translation():
                return
            self._translate(content, source, target, document_terms=entries, document_brief=brief)

        dialog.finished.connect(finished)
        dialog.open()

    def _populate_languages(
        self, source: Language, target: Language, ui_language: UiLanguage
    ) -> None:
        names = {
            Language.AR: self.tr("Arabic"),
            Language.BG: self.tr("Bulgarian"),
            Language.CS: self.tr("Czech"),
            Language.DA: self.tr("Danish"),
            Language.DE: self.tr("German"),
            Language.EL: self.tr("Greek"),
            Language.EN: self.tr("English"),
            Language.EN_GB: self.tr("English (British)"),
            Language.EN_US: self.tr("English (American)"),
            Language.ES: self.tr("Spanish"),
            Language.ET: self.tr("Estonian"),
            Language.FI: self.tr("Finnish"),
            Language.FR: self.tr("French"),
            Language.HU: self.tr("Hungarian"),
            Language.ID: self.tr("Indonesian"),
            Language.IT: self.tr("Italian"),
            Language.JA: self.tr("Japanese"),
            Language.KO: self.tr("Korean"),
            Language.LT: self.tr("Lithuanian"),
            Language.LV: self.tr("Latvian"),
            Language.NB: self.tr("Norwegian Bokmål"),
            Language.NL: self.tr("Dutch"),
            Language.PL: self.tr("Polish"),
            Language.PT: self.tr("Portuguese"),
            Language.PT_BR: self.tr("Portuguese (Brazilian)"),
            Language.PT_PT: self.tr("Portuguese (European)"),
            Language.RO: self.tr("Romanian"),
            Language.RU: self.tr("Russian"),
            Language.SK: self.tr("Slovak"),
            Language.SL: self.tr("Slovenian"),
            Language.SV: self.tr("Swedish"),
            Language.TR: self.tr("Turkish"),
            Language.UK: self.tr("Ukrainian"),
            Language.ZH: self.tr("Chinese"),
            Language.ZH_HANS: self.tr("Chinese (Simplified)"),
            Language.ZH_HANT: self.tr("Chinese (Traditional)"),
        }
        collator = QCollator(QLocale(ui_language))
        self.source_languages.addItem(self.tr("Auto-detect"), Language.AUTO.value)
        for language, name in sorted(names.items(), key=lambda item: collator.sortKey(item[1])):
            if language.can_be_source:
                self.source_languages.addItem(name, language.value)
            self.target_languages.addItem(name, language.value)
        self.source_languages.setCurrentIndex(self.source_languages.findData(source.value))
        self.target_languages.setCurrentIndex(self.target_languages.findData(target.value))

    def _schedule_counter(self) -> None:
        """Count a short text at once and a long one after a pause in editing."""
        if self.source_editor.document().characterCount() <= _IMMEDIATE_COUNT_CHARS:
            self._update_counter()
        else:
            self._counter_timer.start()
            self._update_translate()

    def _has_source(self) -> bool:
        # A long text waiting to be counted is treated as translatable until then.
        return self._file is not None or self._progress_total > 0 or self._counter_timer.isActive()

    def _update_counter(self) -> None:
        self._counter_timer.stop()
        if self._file is not None:
            self.counter.setText(self.tr("File translation"))
            self.counter.setToolTip("")
            self._update_translate()
            return
        self.counter.setToolTip(self.tr("Characters are counted in UTF-16 code units."))
        text = _editor_text(self.source_editor)
        chars = chunker.utf16_len(text)
        official = self._job is not None and self._job.translator.name == DEEPL_NAME
        if self.ai_mode or official:
            self._progress_total = sum(
                bool(segment.text.strip()) for segment in chunker.paragraphs(text)
            )
            if official:
                label = self.tr("{chars} characters · Segments: {segments}")
                self.counter.setText(label.format(chars=chars, segments=self._progress_total))
            else:
                label = self.tr("{chars} characters · Paragraphs: {paragraphs}")
                self.counter.setText(label.format(chars=chars, paragraphs=self._progress_total))
        else:
            self._progress_total = sum(
                chunk.translatable
                for paragraph in chunker.paragraphs(text)
                for chunk in chunker.split_segment(paragraph.text, self._chunk_size)
            )
            label = self.tr("{chars} characters · {chunks} chunks")
            self.counter.setText(label.format(chars=chars, chunks=self._progress_total))
        self._update_translate()

    def _update_translate(self) -> None:
        enabled = (
            (self._translation_unavailable_reason is None or self._translation_requires_settings)
            and self._thread is None
            and self._has_source()
        )
        self.translate_button.setEnabled(enabled)
        self._translate_shortcut.setEnabled(enabled)
        self._update_glossary_actions()

    def _update_copy(self) -> None:
        self.copy_button.setEnabled(not self.result_editor.document().isEmpty())

    def _update_swap(self) -> None:
        explicit_source = self.source_languages.currentData() != Language.AUTO.value
        enabled = explicit_source or self._detected_source is not None
        self.swap_button.setEnabled(enabled and self._thread is None and self._file is None)
        self.swap_button.setToolTip(
            self.tr("Close the file to swap languages and texts.")
            if self._file is not None
            else (
                self.tr("Swap languages and texts")
                if enabled
                else self.tr("Translate to detect the source language, or choose it to swap.")
            )
        )

    def _clear_detected_source(self) -> None:
        self._detected_source = None
        self.detected_language.hide()
        self._update_swap()

    def _swap(self) -> None:
        source = self.source_languages.currentData()
        if source == Language.AUTO.value:
            if self._detected_source is None:
                return
            source = self._detected_source.value
        target = self.target_languages.currentData().partition("-")[0]
        self.source_languages.setCurrentIndex(self.source_languages.findData(target))
        self.target_languages.setCurrentIndex(self.target_languages.findData(source))
        if not self.result_editor.document().isEmpty():
            source_text = _editor_text(self.source_editor)
            self.source_editor.setPlainText(_editor_text(self.result_editor))
            self.result_editor.setPlainText(source_text)

    @property
    def selected_languages(self) -> tuple[Language, Language]:
        return (
            Language(self.source_languages.currentData()),
            Language(self.target_languages.currentData()),
        )

    def _request_translation(self) -> None:
        if self._translation_requires_settings:
            self.settings_requested.emit()
            return
        if self._file is not None:
            if self._confirm_discard_file_translation():
                self._translate(self._file, *self.selected_languages)
        else:
            self.translation_requested.emit(
                _editor_text(self.source_editor), *self.selected_languages
            )

    @Slot(str, object, object)
    def _start_translation(self, text: str, source: Language, target: Language) -> None:
        if self._file is None and text.strip():
            self._translate(text, source, target)

    def _translate(
        self,
        content: str | SourceFile,
        source: Language,
        target: Language,
        *,
        document_terms: tuple[GlossaryEntry, ...] = (),
        document_brief: str = "",
    ) -> None:
        if self._thread is not None:
            return
        if self._counter_timer.isActive():
            self._update_counter()
        active = self._active_glossary
        saved_terms = (
            active[1]
            if self.ai_mode and active is not None and active[0].supports(source, target)
            else ()
        )
        options = replace(
            self.philology_options if self.ai_mode else DEFAULT_TRANSLATION_OPTIONS,
            glossary=saved_terms,
            document_glossary=document_terms,
            document_brief=document_brief,
        )
        if self._select_job is not None:
            job = self._select_job(options)
        else:
            job = self._job
            if job is not None and self.ai_mode:
                job = replace(job, default_options=options)
        if job is None:
            return

        open_history = (
            partial(HistoryStore, self._history_path, self._history_limit)
            if self._history_path is not None and self._history_enabled
            else None
        )
        worker = TranslationWorker(job, content, source, target, self._formality, open_history)
        worker.progress.connect(self._show_progress)
        worker.provider_changed.connect(self._show_provider)
        worker.dlx_rate_limited.connect(self._show_dlx_rate_limit)
        worker.retry_wait_started.connect(self._start_retry_wait)
        worker.retry_wait_finished.connect(self._finish_retry_wait)
        worker.chunk_failed.connect(self._show_chunk_failure)
        worker.finished.connect(self._show_finished)
        worker.failed.connect(self._show_failure)
        worker.history_saving.connect(self._show_history_saving)
        worker.history_save_failed.connect(self._show_history_save_failure)
        self._file_translations = None
        self._file_notes = ()
        self._file_unsaved = False
        self._clear_inspector()
        self._rendered_chars = 0
        self._clear_detected_source()
        self.result_editor.clear()
        self.statusBar().clearMessage()
        self._provider_status.hide()
        self._reset_retry_status()
        self.progress_bar.setRange(0, 0 if self._file is not None else self._progress_total)
        self.progress_bar.setValue(0)
        self.progress_label.setText(
            self.tr("Preparing file translation…")
            if self._file is not None
            else self.tr("Starting translation…")
        )
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()
        self._progress_row.show()
        self._start_worker(worker)

    def _start_worker(
        self, worker: TranslationWorker | FileIOWorker | TermExtractionWorker
    ) -> None:
        thread = QThread(self)
        self._thread = thread
        self._worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._worker_stopped)
        self._set_input_locked(True)
        thread.start()

    def _set_input_locked(self, locked: bool) -> None:
        self.dlx_button.setEnabled(not locked)
        self.ai_button.setEnabled(not locked and config.AI_AVAILABLE)
        self.settings_action.setEnabled(not locked)
        self._add_api_key_button.setEnabled(not locked)
        self.history_action.setEnabled(not locked and self._history_path is not None)
        self.open_file_action.setEnabled(not locked)
        self.close_file_action.setEnabled(not locked and self._file is not None)
        self.save_file_action.setEnabled(not locked and self._file_translations is not None)
        self.source_editor.setReadOnly(locked or self._file is not None)
        self.source_languages.setEnabled(not locked)
        self.target_languages.setEnabled(not locked)
        self._update_glossary_actions()
        self._update_translate()
        self._update_swap()
        self.busy_changed.emit(locked)

    @Slot(int, int, str)
    def _show_progress(self, processed: int, total: int, text: str) -> None:
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(processed)
        if self.cancel_button.isEnabled():
            label = (
                self.tr("File translation · Segments completed {processed} of {total}")
                if self._file is not None
                else self.tr("Paragraphs completed {processed} of {total}")
            )
            self.progress_label.setText(label.format(processed=processed, total=total))
        self._append_result(text)

    @Slot(str)
    def _show_provider(self, provider: str) -> None:
        if provider == DLX_NAME:
            self._last_provider = DLX_NAME
        elif provider == DEEPL_NAME:
            self._last_provider = DEEPL_NAME
        elif provider == "cloud_ai":
            self._last_provider = "cloud_ai"
        else:
            self._last_provider = None
        names = {DLX_NAME: "DLX", DEEPL_NAME: self.tr("DeepL API"), "cloud_ai": self.tr("Cloud AI")}
        self._provider_status.setText(
            self.tr("Provider: {name}").format(name=names.get(provider, provider))
        )
        self._provider_status.show()

    @Slot()
    def _show_dlx_rate_limit(self) -> None:
        if self.cancel_button.isEnabled():
            self._dlx_rate_limited = True
            self._update_retry_status()

    @Slot(object, float, object)
    def _start_retry_wait(
        self, caller: int, deadline: float, error_type: type[TranslationError]
    ) -> None:
        if self.cancel_button.isEnabled():
            self._retry_waits[caller] = (deadline, error_type)
            self._update_retry_status()

    @Slot(object)
    def _finish_retry_wait(self, caller: int) -> None:
        self._retry_waits.pop(caller, None)
        self._update_retry_status()

    @Slot()
    def _update_retry_status(self) -> None:
        now = monotonic()
        self._retry_waits = {
            caller: wait for caller, wait in self._retry_waits.items() if wait[0] > now
        }
        if self._retry_waits:
            # Show the next retry when two request threads are waiting.
            deadline, error_type = min(self._retry_waits.values(), key=lambda wait: wait[0])
            if issubclass(error_type, LocalCooldownError):
                warning = self.tr("Tray cooldown. Retrying in {seconds} s.")
            elif issubclass(error_type, RateLimitedError):
                warning = self.tr("Rate limited. Retrying in {seconds} s.")
            else:
                warning = self.tr("Retrying in {seconds} s.")
            warning = warning.format(seconds=ceil(deadline - now))
            if not self._retry_timer.isActive():
                self._retry_timer.start()
        else:
            self._retry_timer.stop()
            warning = self.tr("DLX rate limit reached.") if self._dlx_rate_limited else ""
        self._rate_limit_status.setText(warning)
        self._rate_limit_status.setVisible(bool(warning))

    def _reset_retry_status(self) -> None:
        self._dlx_rate_limited = False
        self._add_api_key_button.hide()
        self._retry_waits.clear()
        self._update_retry_status()

    @Slot()
    def _open_key_settings(self) -> None:
        self._add_api_key_button.hide()
        self.settings_requested.emit()

    def _append_result(self, text: str) -> None:
        if len(text) > self._rendered_chars:
            cursor = QTextCursor(self.result_editor.document())
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText(text[self._rendered_chars :])
            self._rendered_chars = len(text)

    @Slot(object)
    def _show_finished(self, result: JobResult | FileJobResult) -> None:
        source_preview = _editor_text(self.source_editor)
        if isinstance(result, FileJobResult):
            self._file_translations = result.translations
            self._file_hyperlink_budget = result.hyperlink_budget
            self._file_unsaved = result.translations is not None
            source = self._file
            if source is not None:
                rendered_source = result.source_preview or source.assemble(source.segments)
                if rendered_source != source_preview:
                    self.source_editor.setPlainText(rendered_source)
                source_preview = rendered_source
            result = result.preview
            self._file_notes = result.segment_notes
        self._append_result(result.text)
        if result.annotations is not None and not result.cancelled:
            self._set_annotations(result.annotations, source_preview, result.text)
        detected = result.detected_source
        if (
            not result.cancelled
            and self.source_languages.currentData() == Language.AUTO.value
            and detected is not None
            and detected.can_be_target
        ):
            self._detected_source = detected
            index = self.target_languages.findData(detected.value)
            label = self.tr("Detected: {language}")
            self.detected_language.setText(
                label.format(language=self.target_languages.itemText(index))
            )
            self.detected_language.show()
        self.statusBar().showMessage(
            self.tr("Translation cancelled.")
            if result.cancelled
            else self.tr("Translation complete.")
        )

    @Slot()
    def _show_failure(self) -> None:
        # Provider errors reach the user through ErrorDialog. This one can come from any mode.
        self.statusBar().showMessage(
            self.tr(
                "Translation failed unexpectedly. "
                "Report it from Help → About DLX Tray → Copy diagnostics."
            )
        )

    @Slot()
    def _show_history_saving(self) -> None:
        self.cancel_button.setEnabled(False)
        self.progress_label.setText(self.tr("Saving translation to history…"))

    @Slot()
    def _show_history_save_failure(self) -> None:
        self.statusBar().showMessage(self.tr("Translation complete. Could not save to history."))

    @Slot(object, int)
    def _show_chunk_failure(self, error: TranslationError, paragraphs: int) -> None:
        if not isinstance(self._worker, TranslationWorker) or not self.cancel_button.isEnabled():
            return
        dialog = ErrorDialog(
            self.progress_bar.value() + 1,
            self.progress_bar.maximum(),
            error,
            self,
            location="segment" if self._file is not None else "paragraph",
            count=paragraphs,
        )
        self._error_dialog = dialog
        dialog.diagnostics_requested.connect(self.diagnostics_requested)
        self.diagnostics_finished.connect(dialog.diagnostics_feedback.setText)
        dialog.finished.connect(self._answer_chunk_failure)
        dialog.show()

    @Slot()
    def _answer_chunk_failure(self) -> None:
        dialog = self._error_dialog
        assert dialog is not None and isinstance(self._worker, TranslationWorker)
        self._error_dialog = None
        self._worker.answer_failure(dialog.action)
        dialog.deleteLater()

    @Slot()
    def _cancel_translation(self) -> None:
        if isinstance(self._worker, TermExtractionWorker):
            self._term_snapshot = None
            self._worker.cancel()
            self.cancel_button.setEnabled(False)
            self.progress_label.setText(self.tr("Cancelling…"))
            return
        if isinstance(self._worker, TranslationWorker) and self._worker.cancel():
            self.cancel_button.setEnabled(False)
            self._retry_waits.clear()
            self._update_retry_status()
            self.progress_label.setText(self.tr("Cancelling…"))
            if self._error_dialog is not None:
                self._error_dialog.reject()

    @Slot()
    def _worker_stopped(self) -> None:
        thread = self._thread
        assert thread is not None
        if (
            isinstance(self._worker, TranslationWorker)
            and self._dlx_rate_limited
            and self._can_add_api_key
            and not self._close_pending
        ):
            self._add_api_key_button.show()
        thread.wait()
        thread.deleteLater()
        self._thread = None
        self._worker = None
        self._progress_row.hide()
        self._retry_waits.clear()
        self._update_retry_status()
        self._set_input_locked(False)
        snapshot, response = self._term_snapshot, self._term_result
        self._term_snapshot = self._term_result = None
        if self._close_pending:
            self.close()
        elif snapshot is not None and response is not None:
            self._review_terms(snapshot, response)

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            not self._exit_requested
            and self._tray is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            self.hide()
            event.ignore()
            return
        if self._thread is not None:
            self._close_pending = True
            self._cancel_translation()
            event.ignore()
            return
        self._close_pending = False
        if self._file_unsaved and not self.isVisible():
            self.restore_from_tray()
        if not self._confirm_discard_file_translation():
            self._exit_requested = False
            event.ignore()
            return
        super().closeEvent(event)
        self._closed = True
        self.closed.emit()
        if self._exit_requested:
            self.hide_tray()
            if not self.isVisible():
                QApplication.quit()

    def stop_translation(self) -> None:
        """Join an active translation or file worker after the event loop exits."""
        if self._thread is not None:
            self._cancel_translation()
            self._thread.quit()
            self._thread.wait()

    def _copy_result(self) -> None:
        QApplication.clipboard().setText(_editor_text(self.result_editor))
