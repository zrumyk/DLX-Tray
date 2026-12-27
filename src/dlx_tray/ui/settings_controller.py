"""Edit saved preferences and verify credentials without depending on a view."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from functools import partial

from pydantic import SecretStr
from PySide6.QtCore import QObject, QThread, Signal, Slot

from dlx_tray.config import Settings
from dlx_tray.core.models import AuthError, TranslationError
from dlx_tray.providers.gemini_usage import PlanUsage
from dlx_tray.secrets import GEMINI_PLANS, GeminiPlan
from dlx_tray.ui.failure_text import clock_time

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
    "gemini_daily_limit",
    "gemini_monthly_limit",
    "gemini_text_pause",
    "gemini_file_pause",
    "gemini_flex_files",
)


@dataclass(frozen=True, slots=True)
class Credentials:
    """Stored or overridden secrets. An overridden one is never shown or edited."""

    api_key: str | None = field(default=None, repr=False)
    api_key_overridden: bool = False
    gemini_keys: Mapping[GeminiPlan, str | None] = field(
        default_factory=lambda: dict.fromkeys(GEMINI_PLANS), repr=False
    )
    gemini_overridden: frozenset[GeminiPlan] = frozenset()
    # The fields whose stored key Windows did not hand out. It must not look like a missing one.
    unreadable: frozenset[str] = frozenset()


class _SettingsOperation(QThread):
    def __init__(self, operation: Callable[[], object], parent: QObject) -> None:
        super().__init__(parent)
        self._operation: Callable[[], object] | None = operation
        self.result: object = None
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


def _grouped(number: int) -> str:
    return f"{number:,}".replace(",", "\u00a0")


def _check_all(
    check: Callable[[str], None], keys: Mapping[GeminiPlan, str]
) -> dict[GeminiPlan, int]:
    """Return 0 for an accepted key, 1 for a rejected one and 2 if nobody knows."""
    results: dict[GeminiPlan, int] = {}
    for plan, key in keys.items():
        try:
            check(key)
        except AuthError:
            results[plan] = 1
        except Exception as exc:
            # A missing certificate file, for example, is no error of the provider.
            log.info("Settings operation failed (%s)", type(exc).__name__)
            results[plan] = 2
        else:
            results[plan] = 0
    return results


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
        check_gemini_key: Callable[[str], None] | None = None,
        gemini_usage: Callable[[], Mapping[GeminiPlan, PlanUsage]] | None = None,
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
        self._check_gemini_key = check_gemini_key
        self._clear_cache = clear_cache
        self._gemini_usage = gemini_usage
        self._autostart_registered = autostart_registered
        self._set_autostart = set_autostart
        self._operation: _SettingsOperation | None = None
        unreadable = self.tr(
            "Windows did not hand out the stored key. Open Settings again later, "
            "or enter the key again."
        )
        self.key_message = unreadable if "api_key" in credentials.unreadable else ""
        # It stays until somebody enters a key.
        self._gemini_note = unreadable if credentials.unreadable - {"api_key"} else ""
        self.gemini_message = self._gemini_note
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
            "ignored_apps": settings.ignored_apps,
            "api_key": "" if credentials.api_key_overridden else credentials.api_key or "",
            **{
                f"gemini_{plan}_key": ""
                if plan in credentials.gemini_overridden
                else credentials.gemini_keys[plan] or ""
                for plan in GEMINI_PLANS
            },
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
    def can_check_gemini(self) -> bool:
        return (
            not self.is_busy
            and self._check_gemini_key is not None
            and any(self._gemini_keys.values())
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
    def _gemini_keys(self) -> dict[GeminiPlan, str | None]:
        return {
            plan: self.credentials.gemini_keys[plan]
            if plan in self.credentials.gemini_overridden
            else self.text(f"gemini_{plan}_key").strip() or None
            for plan in GEMINI_PLANS
        }

    def edit(self, name: str, value: object) -> None:
        if self.values[name] == value:
            return
        self.values[name] = value
        if name == "api_key" or (
            name == "dlx_mode" and "api_key" not in self.credentials.unreadable
        ):
            self.key_message = ""
        elif name in {"gemini_free_key", "gemini_paid_key"}:
            self.gemini_message = self._gemini_note = ""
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

    def check_gemini(self) -> None:
        check = self._check_gemini_key
        keys: dict[GeminiPlan, str] = {
            plan: key for plan, key in self._gemini_keys.items() if key is not None
        }
        if self.is_busy or check is None or not keys:
            return
        self.gemini_message = self.tr("Checking the Gemini keys…")
        self._start(partial(_check_all, check, keys), self._gemini_checked)

    @Slot()
    def _gemini_checked(self) -> None:
        results = self._finish().result
        assert isinstance(results, dict)
        texts = {
            "free": (
                self.tr("Google accepted the free key."),
                self.tr("Google rejected the free key."),
                self.tr("Could not verify the free key."),
            ),
            "paid": (
                self.tr("Google accepted the paid key."),
                self.tr("Google rejected the paid key."),
                self.tr("Could not verify the paid key."),
            ),
        }
        self.gemini_message = "\n".join(texts[plan][result] for plan, result in results.items())
        self.changed.emit()

    def usage_text(self) -> str:
        """Describe what each stored key has done."""
        keys = self.credentials.gemini_keys
        if self._gemini_usage is None or not any(keys.values()):
            return ""
        try:
            usage = self._gemini_usage()
        except TranslationError:
            return self.tr("Could not read the use of the keys.")
        lines = []
        if keys["free"] is not None:
            free = usage["free"]
            lines.append(
                self.tr(
                    "Free key: {today} of {limit} requests today, {month} this month, "
                    "{tokens} tokens this month."
                ).format(
                    today=free.requests_today,
                    limit=free.per_day,
                    month=free.requests_month,
                    tokens=_grouped(free.tokens_month),
                )
            )
            if free.resets_at is not None:
                lines.append(
                    self.tr("It is used up for today and works again at {time}.").format(
                        time=clock_time(free.resets_at)
                    )
                )
        if keys["paid"] is not None:
            paid = usage["paid"]
            lines.append(
                self.tr(
                    "Paid key: ${usd_today} of ${day} today, ${usd_month} of ${month} this month, "
                    "{requests} requests and {tokens} tokens this month."
                ).format(
                    usd_today=f"{paid.usd_today:.2f}",
                    day=f"{self._settings.gemini_daily_limit:.2f}",
                    usd_month=f"{paid.usd_month:.2f}",
                    month=f"{self._settings.gemini_monthly_limit:.2f}",
                    requests=paid.requests_month,
                    tokens=_grouped(paid.tokens_month),
                )
            )
        return "\n".join(lines)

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

    def _start(self, work: Callable[[], object], finished: Callable[[], None]) -> None:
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
        self.gemini_message = self._gemini_note
        return operation

    def wait(self) -> None:
        if self._operation is not None:
            self._operation.wait()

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
        keys = self._gemini_keys
        # Keys that were equal before must not keep the user from saving something else.
        edited = keys != dict(self.credentials.gemini_keys)
        if edited and keys["free"] is not None and keys["free"] == keys["paid"]:
            self.gemini_message = self.tr(
                "The free and the paid key must come from two different Google projects."
            )
            self._reject("gemini_paid_key")
            return
        for plan, key in keys.items():
            setattr(settings, f"gemini_{plan}_key", SecretStr(key) if key is not None else None)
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
        apps = self.values["ignored_apps"]
        assert isinstance(apps, tuple)
        settings.ignored_apps = apps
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
