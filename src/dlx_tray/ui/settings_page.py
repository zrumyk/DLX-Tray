"""Values and actions of the QML settings page."""

from __future__ import annotations

import sys
from collections.abc import Callable

from PySide6.QtCore import QObject, QUrl, Signal, Slot

from dlx_tray.config import MAX_IGNORED_APPS, Settings, program_name
from dlx_tray.core.models import Formality
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.settings_controller import Credentials, SettingsController

if sys.platform == "win32":
    from dlx_tray.ui._win32_hotkey import open_programs

type MakeController = Callable[[QObject], SettingsController]


def _plain_controller(parent: QObject) -> SettingsController:
    """Show default settings until the app provides the saved ones."""
    return SettingsController(
        Settings(),
        Credentials(),
        save=lambda _settings, _key: None,
        check_key=lambda _key: None,
        parent=parent,
    )


class SettingsPage(QObject):
    """Keep one set of edited values, and start a new one after saving or discarding them."""

    changed = Signal()
    usage_changed = Signal()
    # A field, named as in `values`, needs the focus.
    field_requested = Signal(str)
    clear_cache_requested = Signal()
    # The check that kept the window open has ended.
    stopped = Signal()

    def __init__(self, operations: Operations, parent: QObject) -> None:
        super().__init__(parent)
        self._operations = operations
        self._make = _plain_controller
        self._saved = False
        self._stopping = False
        self._usage = ""
        # A failed save can have stored a part of the values.
        self._save_failed = False
        self._controller: SettingsController | None = None
        self._start()
        operations.busy_changed.connect(self.changed)

    def set_source(self, make: MakeController) -> None:
        self._make = make
        self._start()

    def _start(self) -> None:
        if self._controller is not None:
            self._controller.changed.disconnect(self._controller_changed)
            self._controller.deleteLater()
        controller = self._controller = self._make(self)
        self._initial = dict(controller.values)
        self._save_failed = False
        controller.changed.connect(self._controller_changed)
        controller.field_rejected.connect(self.field_requested)
        controller.saved.connect(self._show_saved)
        self.changed.emit()

    @property
    def controller(self) -> SettingsController:
        assert self._controller is not None
        return self._controller

    @Slot()
    def _controller_changed(self) -> None:
        self._saved = False
        self.changed.emit()
        if self._stopping and not self.controller.is_busy:
            self._stopping = False
            self.stopped.emit()

    def _read_usage(self) -> None:
        usage = self.controller.usage_text()
        if usage != self._usage:
            self._usage = usage
            self.usage_changed.emit()

    @Slot()
    def _show_saved(self) -> None:
        self._saved = True
        self._start()
        self._read_usage()

    @Slot(bool)
    def show(self, visible: bool) -> None:
        # The settings and the Windows startup entry can change elsewhere.
        if visible and not self.dirty and not self.controller.is_busy:
            self._saved = False
            self._start()
        if visible:
            self._read_usage()

    def stop(self) -> bool:
        """Return whether nothing runs. Otherwise `stopped` follows."""
        self._stopping = self.controller.is_busy
        return not self._stopping

    # Values

    @qt_property("QVariantMap", notify=changed)
    def values(self) -> dict[str, object]:
        values = self.controller.values
        return {
            name: value.value if isinstance(value, Formality) else value
            for name, value in values.items()
        }

    @Slot(str, "QVariant")
    def edit(self, name: str, value: object) -> None:
        # QML passes a whole number as an integer, and the controller keeps some numbers as text.
        if isinstance(value, int | float) and not isinstance(value, bool):
            initial = self._initial[name]
            value = float(value) if isinstance(initial, float) else int(value)
            value = str(value) if isinstance(initial, str) else value
        self.controller.edit(name, value)

    @qt_property("QStringList", notify=changed)
    def ignored_apps(self) -> list[str]:
        return list(self._ignored_apps)

    @qt_property(bool, notify=changed)
    def can_add_app(self) -> bool:
        return len(self._ignored_apps) < MAX_IGNORED_APPS

    @property
    def _ignored_apps(self) -> tuple[str, ...]:
        apps = self.controller.values["ignored_apps"]
        assert isinstance(apps, tuple)
        return apps

    @Slot(result="QStringList")
    def open_programs(self) -> list[str]:
        """The programs that are open now and not in the list."""
        if sys.platform != "win32":
            return []
        return [name for name in open_programs() if name not in self._ignored_apps]

    @Slot(str)
    def add_app(self, name: str) -> None:
        if (program := program_name(name)) and program not in self._ignored_apps:
            self.controller.edit("ignored_apps", (*self._ignored_apps, program))

    @Slot(QUrl)
    def add_app_file(self, url: QUrl) -> None:
        self.add_app(url.toLocalFile())

    @Slot(str)
    def remove_app(self, name: str) -> None:
        apps = tuple(item for item in self._ignored_apps if item != name)
        self.controller.edit("ignored_apps", apps)

    @Slot(str)
    def choose_formality(self, value: str) -> None:
        self.controller.edit("formality", Formality(value))

    @qt_property("QVariantMap", notify=changed)
    def overrides(self) -> dict[str, str]:
        """Explain which fields an environment variable sets."""
        return {
            name: self.tr("Set by the {name} environment override.").format(
                name=f"DLX_{name.upper()}"
            )
            for name in self._initial
            if self.controller.is_overridden(name)
        }

    @qt_property(bool, notify=changed)
    def key_overridden(self) -> bool:
        return self.controller.credentials.api_key_overridden

    @qt_property("QStringList", notify=changed)
    def gemini_overridden(self) -> list[str]:
        """The plans whose key an environment variable sets."""
        return sorted(self.controller.credentials.gemini_overridden)

    @qt_property("QStringList", notify=changed)
    def unreadable_keys(self) -> list[str]:
        """The fields whose stored key Windows did not hand out."""
        return sorted(self.controller.credentials.unreadable)

    # State

    @qt_property(bool, notify=changed)
    def dirty(self) -> bool:
        return self._save_failed or self.controller.values != self._initial

    @qt_property(bool, notify=changed)
    def is_busy(self) -> bool:
        return self.controller.is_busy

    @property
    def _locked(self) -> bool:
        return self._operations.is_busy or self.controller.is_busy

    @qt_property(bool, notify=changed)
    def can_save(self) -> bool:
        return self.dirty and not self._locked

    @qt_property(bool, notify=changed)
    def can_check_key(self) -> bool:
        return self.controller.can_check_key and not self._locked

    @qt_property(bool, notify=changed)
    def can_check_gemini(self) -> bool:
        return self.controller.can_check_gemini and not self._locked

    @qt_property(bool, notify=changed)
    def can_clear_cache(self) -> bool:
        return self.controller.can_clear_cache and not self._locked

    @qt_property(bool, notify=changed)
    def can_edit_formality(self) -> bool:
        return self.controller.can_edit_formality

    @qt_property(bool, notify=changed)
    def can_edit_history_limit(self) -> bool:
        return self.controller.can_edit_history_limit

    @qt_property(bool, notify=changed)
    def has_autostart(self) -> bool:
        return self.controller.has_autostart

    @qt_property(bool, notify=changed)
    def can_edit_autostart(self) -> bool:
        return self.controller.can_edit_autostart

    @qt_property(str, notify=changed)
    def message(self) -> str:
        return self.tr("Settings saved.") if self._saved else self.controller.message

    @qt_property(str, notify=changed)
    def key_message(self) -> str:
        return self.controller.key_message

    @qt_property(str, notify=changed)
    def gemini_message(self) -> str:
        return self.controller.gemini_message

    @qt_property(str, notify=usage_changed)
    def gemini_usage(self) -> str:
        return self._usage

    # Actions

    @Slot()
    def save(self) -> None:
        if self.can_save:
            # A successful save starts over with the stored values.
            self._save_failed = True
            self.controller.save()
            self.changed.emit()

    @Slot()
    def discard(self) -> None:
        if not self.controller.is_busy:
            self._saved = False
            self._start()

    @Slot()
    def check_key(self) -> None:
        if self.can_check_key:
            self.controller.check_key()

    @Slot()
    def check_gemini(self) -> None:
        if self.can_check_gemini:
            self.controller.check_gemini()

    @Slot()
    def ask_to_clear_cache(self) -> None:
        if self.can_clear_cache:
            self.clear_cache_requested.emit()

    def clear_cache(self) -> None:
        if self.can_clear_cache:
            self.controller.clear_cache()
