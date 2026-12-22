"""Browse, search and manage saved translations."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QDateTime, QLocale, Qt, Slot
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from dlx_tray.services.history import HistoryEntry, HistoryStore
from dlx_tray.ui.history_controller import HistoryController


class HistoryDialog(QDialog):
    def __init__(self, open_store: Callable[[], HistoryStore], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Translation history"))
        self.resize(760, 460)
        self.history = HistoryController(open_store, self)
        self.selected_entry: HistoryEntry | None = None

        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("Search source text and translations"))
        self.search.setAccessibleName(self.tr("Search history"))
        self.entries = QListWidget()
        self.entries.setAccessibleName(self.tr("Saved translations"))
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.open_button = QPushButton(self.tr("&Open in editors"))
        self.delete_button = QPushButton(self.tr("&Delete"))
        self.clear_button = QPushButton(self.tr("Clear &all"))
        close_button = QPushButton(self.tr("&Close"))
        for button in (self.open_button, self.delete_button, self.clear_button, close_button):
            button.setAutoDefault(False)

        actions = QHBoxLayout()
        actions.addWidget(self.open_button)
        actions.addWidget(self.delete_button)
        actions.addWidget(self.clear_button)
        actions.addStretch()
        actions.addWidget(close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.entries, 1)
        layout.addWidget(self.status)
        layout.addLayout(actions)

        self.search.textChanged.connect(self.history.search)
        self.history.loaded.connect(self._show_entries)
        self.history.changed.connect(self._update_actions)
        self.history.stopped.connect(self.reject)
        self.entries.currentRowChanged.connect(self._update_actions)
        self.entries.itemActivated.connect(self._open_entry)
        self.open_button.clicked.connect(self._open_entry)
        self.delete_button.clicked.connect(lambda: self.history.delete(self.entries.currentRow()))
        self.clear_button.clicked.connect(self._clear_entries)
        close_button.clicked.connect(self.reject)
        self.search.setFocus()
        self.history.load()

    def wait_for_history(self) -> None:
        self.history.wait()

    def reject(self) -> None:
        if self.history.stop():
            super().reject()

    @Slot()
    def _show_entries(self) -> None:
        self.entries.clear()
        locale = QLocale()
        for entry in self.history.entries:
            date_time = QDateTime.fromMSecsSinceEpoch(int(entry.created_at.timestamp() * 1000))
            timestamp = locale.toString(date_time, QLocale.FormatType.ShortFormat)
            source = " ".join(entry.source_text[:160].split())
            target = " ".join(entry.target_text[:160].split())
            if entry.file_name:
                source = self.tr("{file}: {text}").format(file=entry.file_name, text=source)
            self.entries.addItem(
                self.tr("{time} · {source_lang} → {target_lang} · {source} → {target}").format(
                    time=timestamp,
                    source_lang=entry.source_lang.value,
                    target_lang=entry.target_lang.value,
                    source=source,
                    target=target,
                )
            )

    @Slot()
    def _update_actions(self) -> None:
        history = self.history
        self.search.setEnabled(history.can_search)
        self.status.setText(history.message)
        selected = history.entry(self.entries.currentRow()) is not None
        self.open_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)
        self.clear_button.setEnabled(history.can_clear)

    @Slot()
    def _open_entry(self) -> None:
        self.selected_entry = self.history.entry(self.entries.currentRow())
        if self.selected_entry is not None:
            self.accept()

    @Slot()
    def _clear_entries(self) -> None:
        answer = QMessageBox.question(
            self,
            self.tr("Clear translation history?"),
            self.tr("Delete all saved translations, including entries outside this search?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.history.clear()
