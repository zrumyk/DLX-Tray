"""Edit saved preferences and verify credentials without depending on a view."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from functools import partial

from pydantic import AnyHttpUrl, SecretStr
from PySide6.QtCore import QObject, QThread, Signal, Slot

from dlx_tray.config import Settings
from dlx_tray.contracts.cloud_v1 import DEFAULT_CLOUD_CACHE_EPOCH, MeResponse
from dlx_tray.core.models import AuthError, CloudAuthError

log = logging.getLogger(__name__)

_PREFERENCES = (
    "dlx_mode",
    "chunk_size",
    "dlx_concurrency",
    "formality",
    "theme",
    "ui_language",
    "history_enabled",
    "cache_enabled",
    "check_updates",
)


@dataclass(frozen=True, slots=True)
class Credentials:
    """Stored or overridden secrets. An overridden one is never shown or edited."""

    api_key: str | None = field(default=None, repr=False)
    api_key_overridden: bool = False
    cloud_token: str | None = field(default=None, repr=False)
    cloud_token_overridden: bool = False


class _SettingsOperation(QThread):
    def __init__(self, operation: Callable[[], MeResponse | None], parent: QObject) -> None:
        super().__init__(parent)
        self._operation: Callable[[], MeResponse | None] | None = operation
        self.result: MeResponse | None = None
        self.error: type[Exception] | None = None

    def run(self) -> None:
        assert self._operation is not None
        try:
            self.result = self._operation()
        except Exception as exc:
            log.info("Settings operation failed (%s)", type(exc).__name__)
            self.error = type(exc)
        finally:
            self._operation = None


class SettingsController(QObject):
    """Keep the edited values until they are saved.

    `values` holds what the form shows. Fields that a user can leave incomplete are strings.
    """

    # Availability, a corrected value or a message changed.
    changed = Signal()
    # A field, named as in `values`, needs attention.
    field_rejected = Signal(str)
    saved = Signal()

    def __init__(
        self,
        settings: Settings,
        credentials: Credentials,
        *,
        save: Callable[[Settings, str | None], str | None],
        check_key: Callable[[str], None],
        check_cloud_token: Callable[[str, str], MeResponse] | None = None,
        clear_cache: Callable[[], None] | None = None,
        autostart_registered: bool | None = None,
        set_autostart: Callable[[bool], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self.credentials = credentials
        self._save = save
        self._check_key = check_key
        self._check_cloud_token = check_cloud_token
        self._checked_cloud: tuple[str, str | None] | None = None
        self._clear_cache = clear_cache
        self._autostart_registered = autostart_registered
        self._set_autostart = set_autostart
        self._operation: _SettingsOperation | None = None
        self.key_message = ""
        self.cloud_message = ""
        self.message = ""
        # The form shows three decimals. Keep a more precise saved delay unless it is edited.
        # Round ties up, as Qt does.
        delay = Decimal(str(settings.request_delay))
        self._shown_delay = float(delay.quantize(Decimal("0.001"), ROUND_HALF_UP))
        self.values: dict[str, object] = {
            **{name: getattr(settings, name) for name in _PREFERENCES},
            "request_delay": self._shown_delay,
            "retries": str(settings.retries),
            "history_limit": str(settings.history_limit),
            "selection_hotkey": settings.selection_hotkey,
            "capture_hotkey": settings.capture_hotkey,
            "cloud_url": str(settings.cloud_url) if settings.cloud_url else "",
            "api_key": "" if credentials.api_key_overridden else credentials.api_key or "",
            "cloud_token": (
                "" if credentials.cloud_token_overridden else credentials.cloud_token or ""
            ),
            "autostart": bool(autostart_registered),
        }

    def text(self, name: str) -> str:
        return str(self.values[name])

    def is_overridden(self, name: str) -> bool:
        return self._settings.is_overridden(name)

    @property
    def is_busy(self) -> bool:
        return self._operation is not None

    @property
    def has_autostart(self) -> bool:
        return self._set_autostart is not None

    @property
    def can_edit_autostart(self) -> bool:
        return self._autostart_registered is not None

    @property
    def can_edit_formality(self) -> bool:
        return (
            self._api_key is not None
            and self.values["dlx_mode"] in {"dlx_with_deepl_fallback", "official_only"}
            and not self.is_overridden("formality")
        )

    @property
    def can_edit_history_limit(self) -> bool:
        return bool(self.values["history_enabled"]) and not self.is_overridden("history_limit")

    @property
    def can_check_key(self) -> bool:
        return not self.is_busy and self._api_key is not None

    @property
    def can_check_cloud(self) -> bool:
        return (
            not self.is_busy
            and self._check_cloud_token is not None
            and bool(self.text("cloud_url").strip() and self._cloud_token)
        )

    @property
    def can_clear_cache(self) -> bool:
        return not self.is_busy and self._clear_cache is not None

    @property
    def _api_key(self) -> str | None:
        if self.credentials.api_key_overridden:
            return self.credentials.api_key
        return self.text("api_key").strip() or None

    @property
    def _cloud_token(self) -> str | None:
        if self.credentials.cloud_token_overridden:
            return self.credentials.cloud_token
        return self.text("cloud_token").strip() or None

    def edit(self, name: str, value: object) -> None:
        if self.values[name] == value:
            return
        self.values[name] = value
        if name in {"api_key", "dlx_mode"}:
            self.key_message = ""
        elif name in {"cloud_url", "cloud_token"}:
            self.cloud_message = ""
        elif name == "history_enabled" and not value and (self._number("history_limit") or 0) < 1:
            self.values["history_limit"] = str(self._settings.history_limit)
        self.changed.emit()

    def _number(self, name: str) -> int | None:
        try:
            return int(self.text(name))
        except ValueError:
            return None

    def check_key(self) -> None:
        key = self._api_key
        if key is None or self.is_busy:
            return
        self.key_message = self.tr("Checking the API key…")
        self._start(partial(self._check_key, key), self._key_checked)

    @Slot()
    def _key_checked(self) -> None:
        error = self._finish().error
        if error is None:
            self.key_message = self.tr("DeepL accepted the API key.")
        elif issubclass(error, AuthError):
            self.key_message = self.tr("DeepL rejected the API key.")
        else:
            self.key_message = self.tr("Could not verify the key. Check the connection and retry.")
        self.changed.emit()

    def check_cloud(self) -> None:
        token, check = self._cloud_token, self._check_cloud_token
        if self.is_busy or token is None or check is None:
            return
        settings = self._settings.model_copy()
        if self._set_cloud_url(settings) and settings.cloud_url is not None:
            url = str(settings.cloud_url)
            self._checked_cloud = (url, None)
            self.cloud_message = self.tr("Checking the Cloud AI token…")
            self._start(partial(check, url, token), self._cloud_checked)

    @Slot()
    def _cloud_checked(self) -> None:
        operation = self._finish()
        if account := operation.result:
            if self._checked_cloud is not None:
                self._checked_cloud = (self._checked_cloud[0], account.cache_epoch)
            self.cloud_message = self.tr(
                "Cloud AI accepted the token. {daily} characters left today "
                "and {monthly} this month."
            ).format(daily=account.daily_chars_remaining, monthly=account.monthly_chars_remaining)
        elif operation.error is not None and issubclass(operation.error, CloudAuthError):
            self.cloud_message = self.tr("Cloud AI rejected the token.")
        else:
            self.cloud_message = self.tr("Could not verify the Cloud AI token.")
        self.changed.emit()

    def clear_cache(self) -> None:
        """Remove cached translations. The view asks for confirmation first."""
        if self._clear_cache is None or self.is_busy:
            return
        self.message = self.tr("Clearing the translation cache…")
        self._start(self._clear_cache, self._cache_cleared)

    @Slot()
    def _cache_cleared(self) -> None:
        self.message = (
            self.tr("Translation cache cleared.")
            if self._finish().error is None
            else self.tr("Could not clear the translation cache.")
        )
        self.changed.emit()

    def _start(self, work: Callable[[], MeResponse | None], finished: Callable[[], None]) -> None:
        self._operation = _SettingsOperation(work, self)
        self._operation.finished.connect(finished)
        self.changed.emit()
        self._operation.start()

    def _finish(self) -> _SettingsOperation:
        operation = self._operation
        assert operation is not None
        operation.wait()
        self._operation = None
        operation.deleteLater()
        self.cloud_message = ""
        return operation

    def wait(self) -> None:
        if self._operation is not None:
            self._operation.wait()

    def _set_cloud_url(self, settings: Settings) -> bool:
        try:
            value = self.text("cloud_url").strip()
            settings.cloud_url = AnyHttpUrl(value) if value else None
        except ValueError:
            self.cloud_message = self.tr("Enter a valid Cloud AI server URL.")
            self._reject("cloud_url")
            return False
        return True

    def _reject(self, field: str) -> None:
        self.changed.emit()
        self.field_rejected.emit(field)

    def _fail(self, message: str) -> None:
        self.message = message
        self.changed.emit()

    def save(self) -> None:
        if self.is_busy:
            return
        retries, history_limit = self._number("retries"), self._number("history_limit")
        if retries is None or retries < 0 or history_limit is None or history_limit < 1:
            self._fail(
                self.tr("Enter a retry count of 0 or more and a history limit of 1 or more.")
            )
            return
        settings = self._settings.model_copy()
        if not self._set_cloud_url(settings):
            return
        if (
            self._checked_cloud is not None
            and self._checked_cloud[0] == str(settings.cloud_url)
            and self._checked_cloud[1] is not None
        ):
            settings.cloud_cache_epoch = self._checked_cloud[1]
        elif settings.cloud_url != self._settings.cloud_url:
            settings.cloud_cache_epoch = DEFAULT_CLOUD_CACHE_EPOCH
        token = self._cloud_token
        settings.cloud_api_token = SecretStr(token) if token is not None else None
        try:
            settings.selection_hotkey = self.text("selection_hotkey")
        except ValueError:
            self.message = self.tr("Enter Ctrl+C,C or Ctrl+Shift plus a letter.")
            self._reject("selection_hotkey")
            return
        try:
            settings.capture_hotkey = self.text("capture_hotkey")
        except ValueError:
            self.message = self.tr("Enter Ctrl+Shift plus a letter.")
            self._reject("capture_hotkey")
            return
        if settings.capture_hotkey and not settings.usable_capture_hotkey:
            self.message = self.tr("Choose different hotkeys for the selection and the capture.")
            self._reject("capture_hotkey")
            return
        for name in _PREFERENCES:
            setattr(settings, name, self.values[name])
        delay = self.values["request_delay"]
        if delay != self._shown_delay:
            assert isinstance(delay, float)
            settings.request_delay = delay
        settings.retries = retries
        settings.history_limit = history_limit
        if error := self._save(settings, self._api_key):
            self._fail(error)
            return
        if not self._apply_autostart():
            self._fail(self.tr("Preferences saved. Could not update Windows startup settings."))
            return
        self.saved.emit()

    def _apply_autostart(self) -> bool:
        enabled = bool(self.values["autostart"])
        if (
            self._set_autostart is None
            or self._autostart_registered is None
            or enabled == self._autostart_registered
        ):
            return True
        try:
            self._set_autostart(enabled)
        except (OSError, ValueError) as exc:
            log.warning("Could not update Windows startup settings (%s)", type(exc).__name__)
            return False
        return True
