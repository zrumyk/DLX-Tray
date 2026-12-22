"""Edit saved preferences and verify provider credentials."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QRegularExpression, Slot
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from dlx_tray import config
from dlx_tray.config import Settings
from dlx_tray.contracts.cloud_v1 import MeResponse
from dlx_tray.core.models import Formality
from dlx_tray.ui.settings_controller import Credentials, SettingsController


class SettingsDialog(QDialog):
    def __init__(
        self,
        settings: Settings,
        api_key: str | None,
        *,
        key_overridden: bool,
        save: Callable[[Settings, str | None], str | None],
        check_key: Callable[[str], None],
        cloud_token: str | None = None,
        cloud_token_overridden: bool = False,
        check_cloud_token: Callable[[str, str], MeResponse] | None = None,
        clear_cache: Callable[[], None] | None = None,
        autostart_registered: bool | None = None,
        set_autostart: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Settings"))
        self.controller = controller = SettingsController(
            settings,
            Credentials(api_key, key_overridden, cloud_token, cloud_token_overridden),
            save=save,
            check_key=check_key,
            check_cloud_token=check_cloud_token,
            clear_cache=clear_cache,
            autostart_registered=autostart_registered,
            set_autostart=set_autostart,
            parent=self,
        )

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.dlx_mode = QComboBox()
        self.dlx_mode.addItem(self.tr("DLX with DeepL API fallback"), "dlx_with_deepl_fallback")
        self.dlx_mode.addItem(self.tr("Official DeepL API only"), "official_only")
        self.dlx_mode.addItem(self.tr("DLX only"), "dlx_only")
        self.dlx_mode.setCurrentIndex(self.dlx_mode.findData(settings.dlx_mode))
        self._add(form, self.tr("&DLX mode backend"), self.dlx_mode, "dlx_mode")

        cloud_group = QGroupBox(
            self.tr("Cloud AI") if config.AI_AVAILABLE else self.tr("Cloud AI · Coming soon")
        )
        # Saving keeps the URL and token shown in the disabled fields.
        cloud_group.setEnabled(config.AI_AVAILABLE)
        cloud_form = QFormLayout(cloud_group)
        form.addRow(cloud_group)
        self.cloud_url = QLineEdit(str(settings.cloud_url) if settings.cloud_url else "")
        self._add(cloud_form, self.tr("Cloud AI server &URL"), self.cloud_url, "cloud_url")
        self.cloud_token = QLineEdit()
        self.cloud_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.cloud_token.setAccessibleName(self.tr("Cloud AI token"))
        if cloud_token_overridden:
            self.cloud_token.setPlaceholderText(self.tr("Provided by DLX_CLOUD_API_TOKEN"))
            self.cloud_token.setReadOnly(True)
        elif cloud_token is not None:
            self.cloud_token.setText(cloud_token)
        self.test_cloud_button = QPushButton(self.tr("Test Cloud AI token"))
        self.test_cloud_button.setAutoDefault(False)
        self.test_cloud_button.clicked.connect(controller.check_cloud)
        cloud_row = QHBoxLayout()
        cloud_row.addWidget(self.cloud_token)
        cloud_row.addWidget(self.test_cloud_button)
        cloud_label = QLabel(self.tr("Cloud AI &token"))
        cloud_label.setBuddy(self.cloud_token)
        cloud_form.addRow(cloud_label, cloud_row)
        self.cloud_status = QLabel()
        self.cloud_status.setWordWrap(True)
        cloud_form.addRow("", self.cloud_status)

        self.chunk_size = QSpinBox()
        self.chunk_size.setRange(200, 1500)
        self.chunk_size.setValue(settings.chunk_size)
        self._add(form, self.tr("&Chunk size (UTF-16 units)"), self.chunk_size, "chunk_size")

        self.delay = QDoubleSpinBox()
        self.delay.setDecimals(3)
        self.delay.setRange(0, 10)
        self.delay.setSingleStep(0.5)
        self.delay.setValue(settings.request_delay)
        self._add(form, self.tr("&Delay between requests (s)"), self.delay, "request_delay")

        self.dlx_concurrency = QSpinBox()
        self.dlx_concurrency.setRange(1, 2)
        self.dlx_concurrency.setValue(settings.dlx_concurrency)
        self._add(
            form, self.tr("Concurrent DLX &requests"), self.dlx_concurrency, "dlx_concurrency"
        )

        self.retries = self._integer_field(settings.retries)
        self._add(form, self.tr("&Retries after the first attempt"), self.retries, "retries")

        self.formality = QComboBox()
        for label, value in (
            (self.tr("Default"), Formality.DEFAULT),
            (self.tr("More formal"), Formality.MORE),
            (self.tr("Less formal"), Formality.LESS),
            (self.tr("Prefer more formal"), Formality.PREFER_MORE),
            (self.tr("Prefer less formal"), Formality.PREFER_LESS),
        ):
            self.formality.addItem(label, value.value)
        self.formality.setCurrentIndex(self.formality.findData(settings.formality.value))
        self._add(form, self.tr("&Formality"), self.formality, "formality")
        form.addRow("", QLabel(self.tr("Formality applies to the official DeepL API only.")))

        self.theme = QComboBox()
        self.theme.addItem(self.tr("Follow Windows"), "system")
        self.theme.addItem(self.tr("Light"), "light")
        self.theme.addItem(self.tr("Dark"), "dark")
        self.theme.setCurrentIndex(self.theme.findData(settings.theme))
        self._add(form, self.tr("&Theme"), self.theme, "theme")

        self.ui_language = QComboBox()
        self.ui_language.addItem(self.tr("English"), "en")
        self.ui_language.addItem(self.tr("Ukrainian"), "uk")
        self.ui_language.setCurrentIndex(self.ui_language.findData(settings.ui_language))
        self._add(form, self.tr("Interface &language"), self.ui_language, "ui_language")
        form.addRow("", QLabel(self.tr("Restart DLX Tray to apply the interface language.")))

        self.selection_hotkey = QLineEdit(settings.selection_hotkey)
        self._add(form, self.tr("Selection &hotkey"), self.selection_hotkey, "selection_hotkey")
        shortcut_help = QLabel(
            self.tr(
                "Use Ctrl+C,C (copy twice), Ctrl+Shift plus a letter, or leave blank to disable."
            )
        )
        shortcut_help.setWordWrap(True)
        form.addRow("", shortcut_help)

        self.autostart = QCheckBox(self.tr("Start DLX Tray when I sign in to Windows"), self)
        self.autostart.setVisible(set_autostart is not None)
        self.autostart.setEnabled(autostart_registered is not None)
        self.autostart.setChecked(bool(autostart_registered))
        if set_autostart is not None:
            if autostart_registered is None:
                self.autostart.setToolTip(self.tr("Could not read Windows startup settings."))
            form.addRow(self.autostart)

        self.history_enabled = QCheckBox(self.tr("&Enable translation history"))
        self.history_enabled.setChecked(settings.history_enabled)
        self._add(form, "", self.history_enabled, "history_enabled")
        self.history_limit = self._integer_field(settings.history_limit)
        self._add(form, self.tr("&History entry limit"), self.history_limit, "history_limit")

        self.cache_enabled = QCheckBox(self.tr("Enable translation c&ache"))
        self.cache_enabled.setChecked(settings.cache_enabled)
        self._add(form, "", self.cache_enabled, "cache_enabled")
        self.clear_cache_button = QPushButton(self.tr("Clear translation cache"))
        self.clear_cache_button.setAutoDefault(False)
        self.clear_cache_button.clicked.connect(self._confirm_cache_clear)
        form.addRow("", self.clear_cache_button)

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setAccessibleName(self.tr("DeepL API key"))
        self.api_key.setMaxLength(32767)
        if key_overridden:
            self.api_key.setPlaceholderText(self.tr("Provided by DLX_DEEPL_API_KEY"))
            self.api_key.setReadOnly(True)
        elif api_key is not None:
            self.api_key.setText(api_key)
        self.test_button = QPushButton(self.tr("&Test key"))
        self.test_button.setAutoDefault(False)
        self.test_button.clicked.connect(controller.check_key)
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key)
        key_row.addWidget(self.test_button)
        key_label = QLabel(self.tr("DeepL API &key"))
        key_label.setBuddy(self.api_key)
        form.addRow(key_label, key_row)
        if not key_overridden:
            form.addRow("", QLabel(self.tr("Clear the field and save to remove the stored key.")))

        self.key_status = QLabel()
        self.key_status.setWordWrap(True)
        form.addRow("", self.key_status)
        self.save_status = QLabel()
        self.save_status.setWordWrap(True)
        layout.addWidget(self.save_status)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(controller.save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        for name in (
            "cloud_url",
            "cloud_token",
            "retries",
            "history_limit",
            "selection_hotkey",
            "api_key",
        ):
            self._line(name).textChanged.connect(partial(controller.edit, name))
        for name in ("chunk_size", "dlx_concurrency"):
            box: QSpinBox = getattr(self, name)
            box.valueChanged.connect(partial(controller.edit, name))
        self.delay.valueChanged.connect(partial(controller.edit, "request_delay"))
        for name in ("dlx_mode", "theme", "ui_language", "formality"):
            combo: QComboBox = getattr(self, name)
            combo.currentIndexChanged.connect(partial(self._choose, name, combo))
        for name in ("history_enabled", "cache_enabled", "autostart"):
            check: QCheckBox = getattr(self, name)
            check.toggled.connect(partial(controller.edit, name))
        controller.changed.connect(self._show_state)
        controller.field_rejected.connect(self._focus_field)
        controller.saved.connect(self.accept)
        self._show_state()

    def _line(self, name: str) -> QLineEdit:
        field = getattr(self, name)
        assert isinstance(field, QLineEdit)
        return field

    def _choose(self, name: str, combo: QComboBox, _index: int) -> None:
        value = combo.currentData()
        self.controller.edit(name, Formality(value) if name == "formality" else value)

    @Slot(str)
    def _focus_field(self, name: str) -> None:
        self._line(name).setFocus()

    @Slot()
    def _show_state(self) -> None:
        controller = self.controller
        idle = not controller.is_busy
        self.key_status.setText(controller.key_message)
        self.cloud_status.setText(controller.cloud_message)
        self.save_status.setText(controller.message)
        limit = controller.text("history_limit")
        if self.history_limit.text() != limit:
            self.history_limit.setText(limit)
        self.history_limit.setEnabled(controller.can_edit_history_limit)
        self.formality.setEnabled(controller.can_edit_formality)
        self.api_key.setEnabled(idle)
        self.test_button.setEnabled(controller.can_check_key)
        self.cloud_url.setEnabled(idle and not controller.is_overridden("cloud_url"))
        self.cloud_token.setEnabled(idle)
        self.test_cloud_button.setEnabled(controller.can_check_cloud)
        self.clear_cache_button.setEnabled(controller.can_clear_cache)
        self.buttons.setEnabled(idle)

    def _add(self, form: QFormLayout, label: str, widget: QWidget, field: str) -> None:
        if self.controller.is_overridden(field):
            widget.setEnabled(False)
            widget.setToolTip(
                self.tr("Set by the {name} environment override.").format(
                    name=f"DLX_{field.upper()}"
                )
            )
        form.addRow(label, widget)

    def _integer_field(self, value: int) -> QLineEdit:
        field = QLineEdit(str(value))
        field.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]+"), field))
        return field

    @Slot()
    def _confirm_cache_clear(self) -> None:
        answer = QMessageBox.question(
            self,
            self.tr("Clear translation cache"),
            self.tr("Remove all cached translations?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.clear_cache()

    def done(self, result: int) -> None:
        if not self.controller.is_busy:
            super().done(result)

    def wait_for_operation(self) -> None:
        self.controller.wait()
