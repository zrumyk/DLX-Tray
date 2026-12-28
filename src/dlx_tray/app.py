"""Application bootstrap: creates QApplication, wires services, shows the main window."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from pathlib import Path

from keyring.errors import KeyringError
from pydantic_settings import SettingsError
from PySide6.QtCore import QByteArray, QCoreApplication, QObject, QRect, Qt, QThread
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication

from dlx_tray import APP_NAME, __version__, config
from dlx_tray.config import PageStyle, Settings
from dlx_tray.core.diagnostics import DiagnosticTimeline, DLXConnection
from dlx_tray.core.models import (
    DEFAULT_TRANSLATION_OPTIONS,
    Formality,
    Language,
    TranslationOptions,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy, event_sleep
from dlx_tray.core.single_flight import SingleFlight
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.logging_setup import file_logging
from dlx_tray.providers.base import BlockTranslator, Translator
from dlx_tray.providers.deepl_official import DeepLOfficialTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.fallback import FallbackTranslator
from dlx_tray.providers.gemini import GeminiTranslator, check_gemini_key
from dlx_tray.providers.gemini_usage import GeminiLimits, GeminiUsage
from dlx_tray.secrets import (
    GEMINI_PLANS,
    GeminiPlan,
    delete_deepl_api_key,
    get_deepl_api_key,
    get_gemini_key,
    set_deepl_api_key,
    set_gemini_key,
)
from dlx_tray.services import autostart
from dlx_tray.services.cache import TranslationCache
from dlx_tray.services.deeplx_process import DLXProcess, resolve_binary, resolve_lock_file
from dlx_tray.services.diagnostics import markdown_report
from dlx_tray.services.history import HistoryStore
from dlx_tray.services.restore import MixedDataError, carry_out
from dlx_tray.services.updates import Updates
from dlx_tray.ui.capture_hotkey import CaptureHotkey
from dlx_tray.ui.dlx_server import DlxServer
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.screen_translation import ScreenTranslator
from dlx_tray.ui.selection_controller import SelectionController, second_language
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.settings_controller import Credentials, SettingsController
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.single_instance import single_instance
from dlx_tray.ui.system_message import show_error, show_warning
from dlx_tray.ui.theme import apply_theme
from dlx_tray.ui.translation_controller import WorkPage
from dlx_tray.ui.workers import SelectionWorker, TranslationWorker

log = logging.getLogger(__name__)

# Qt's geometry format v3 has used at least 66 bytes since Qt 5.12.
_MIN_WINDOW_GEOMETRY_BYTES = 66
# The app ends to start again. Qt never returns it.
_RESTART = -1000


def _window_placement(window: Shell) -> tuple[QRect, bool, bool]:
    return window.normalGeometry(), window.isMaximized(), window.isFullScreen()


class _DiagnosticsExport(QThread):
    def __init__(self, collect: Callable[[], str]) -> None:
        super().__init__()
        self._collect = collect
        self.report: str | None = None

    def run(self) -> None:
        try:
            self.report = self._collect()
        except Exception as exc:
            log.warning("Could not collect diagnostics (%s)", type(exc).__name__)


def _check_deepl_api_key(key: str) -> None:
    official = DeepLOfficialTranslator(key, timeout=5.0)
    try:
        official.check_key()
    finally:
        official.close()


def _run_window(
    app: QApplication,
    settings: Settings,
    stack: ExitStack,
    server: QLocalServer | None = None,
    *,
    start_in_tray: bool = False,
) -> int:
    apply_theme(app, settings.theme)
    data_dir = config.app_data_dir()
    text_style = PageStyle(
        style=settings.stylistic_register,
        style_context=settings.style_context,
        include_notes=settings.include_notes,
    )
    page_options: dict[WorkPage, TranslationOptions] = {
        "text": text_style.options,
        "files": (settings.file_style or text_style).options,
        "images": (settings.image_style or text_style).options,
    }
    window = Shell(
        source=settings.source_lang,
        target=settings.target_lang,
        chunk_size=settings.chunk_size,
        formality=settings.formality,
        ui_language=settings.ui_language,
        glossary_path=data_dir / "glossaries.sqlite3",
        page_options=page_options,
        translate_while_typing=settings.translate_while_typing,
        image_language=settings.image_lang,
        screen_language=settings.screen_lang,
        screen_source=settings.screen_source_lang,
    )
    history_path = data_dir / "history.sqlite3"
    cache = TranslationCache(history_path.with_name("cache.db"))
    flights = SingleFlight()
    window.set_history(history_path, enabled=settings.history_enabled, limit=settings.history_limit)
    geometry_restored = False
    if settings.window_geometry:
        try:
            geometry = bytes.fromhex(settings.window_geometry)
        except ValueError:
            log.warning("Invalid saved window geometry encoding")
        else:
            if len(geometry) >= _MIN_WINDOW_GEOMETRY_BYTES:
                geometry_restored = window.restoreGeometry(QByteArray(geometry))
            if not geometry_restored:
                log.warning("Qt could not restore the saved window geometry")

    diagnostics = DiagnosticTimeline()
    export: _DiagnosticsExport | None = None
    override = settings.deepl_api_key
    override_key = (override.get_secret_value().strip() or None) if override else None
    # The fields of Settings whose stored key Windows did not hand out.
    unreadable: set[str] = set()

    def stored(field: str, read: Callable[[], str | None]) -> str | None:
        try:
            key = read()
        except KeyringError:
            unreadable.add(field)
            return None
        unreadable.discard(field)
        return key

    api_key = stored("api_key", partial(get_deepl_api_key, override_key))
    official = DeepLOfficialTranslator(api_key, diagnostics=diagnostics) if api_key else None
    gemini_overrides: dict[GeminiPlan, str | None] = {
        plan: (value.get_secret_value().strip() or None) if value else None
        for plan, value in settings.gemini_keys.items()
    }
    gemini_keys: dict[GeminiPlan, str | None] = {
        plan: stored(f"gemini_{plan}_key", partial(get_gemini_key, plan, gemini_overrides[plan]))
        for plan in GEMINI_PLANS
    }

    def log_keys(when: str) -> None:
        log.info(
            "Keys %s: DeepL %s, free Gemini %s, paid Gemini %s",
            when,
            *(
                "found" if key else "unreadable" if field in unreadable else "none"
                for field, key in (
                    ("api_key", api_key),
                    ("gemini_free_key", gemini_keys["free"]),
                    ("gemini_paid_key", gemini_keys["paid"]),
                )
            ),
        )

    log_keys("at the start")

    gemini_usage = GeminiUsage(data_dir / "gemini-usage.sqlite3")

    def gemini_limits() -> GeminiLimits:
        return GeminiLimits(
            settings.gemini_daily_limit,
            settings.gemini_monthly_limit,
            settings.gemini_text_pause,
            settings.gemini_file_pause,
            settings.gemini_flex_files,
        )

    def make_gemini() -> GeminiTranslator | None:
        if not config.AI_AVAILABLE or not any(gemini_keys.values()):
            return None
        keys = dict(gemini_keys)
        if keys["free"] == keys["paid"]:
            # The same key twice, for example from the environment. It must not count as free.
            keys["free"] = None
        return GeminiTranslator(keys, gemini_usage, gemini_limits(), diagnostics=diagnostics)

    gemini = make_gemini()
    dlx: DeeplxTranslator | None = None
    job: TranslationJob | None = None
    dlx_status = QCoreApplication.translate("Startup", "Starting DLX…")
    dlx_connection: DLXConnection | None = None
    bundled: DlxServer | None = None

    def uses_dlx() -> bool:
        return settings.dlx_mode != "official_only" or bool(settings.selection_hotkey)

    def cooldown_deadline() -> float:
        return dlx.cooldown_deadline if dlx is not None and uses_dlx() else 0.0

    def running_dlx() -> DeeplxTranslator | None:
        return dlx if dlx_connection in ("ready", "external") else None

    def dlx_comes_back() -> bool:
        return dlx_connection in ("starting", "checking", "hung", "restarting")

    def status_outside_window() -> str:
        """The status for a popup, which has no button to start DLX."""
        if dlx_connection == "unavailable":
            return QCoreApplication.translate(
                "Startup", "DLX did not start. Start it in the main window."
            )
        return dlx_status

    tray_available = window.enable_tray(app.windowIcon(), cooldown_deadline)
    hotkey = SelectionHotkey(window)
    window.dialog_changed.connect(lambda: hotkey.set_paused(window.shortcuts_blocked))
    capture_hotkey = CaptureHotkey(window)
    capture_hotkey.requested.connect(window.capture_from_hotkey)
    capture_hotkey.cancelled.connect(window.escape_pressed)
    capture_hotkey.repeated.connect(window.capture.select_last)
    capture_hotkey.accepted.connect(window.capture.select_monitor)
    window.dialog_changed.connect(lambda: capture_hotkey.set_paused(window.shortcuts_blocked))
    window.dialog_changed.connect(
        lambda: capture_hotkey.set_capturing(window.capture_waits or window.capture.is_active)
    )
    window.screen_translation.active_changed.connect(
        lambda: capture_hotkey.set_showing(window.screen_translation.is_active)
    )
    window.closed.connect(capture_hotkey.stop)
    window.files.queue.set_cooldown(cooldown_deadline)
    app.commitDataRequest.connect(window.end_session, Qt.ConnectionType.DirectConnection)
    window.recovery.load()
    popup: SelectionController | None = None

    def configure_hotkey() -> None:
        if app.platformName() == "windows" and not hotkey.configure(settings.selection_hotkey):
            window.show_message(
                QCoreApplication.translate("Startup", "Could not enable the selection hotkey.")
            )

    def configure_capture_hotkey() -> None:
        shortcut = settings.usable_capture_hotkey
        if app.platformName() == "windows" and not capture_hotkey.configure(shortcut):
            shortcut = ""
            window.show_message(
                QCoreApplication.translate("Startup", "Could not enable the screen capture hotkey.")
            )
        window.set_capture_shortcut(shortcut)

    def set_ignored_apps() -> None:
        hotkey.set_ignored(settings.ignored_apps)
        capture_hotkey.set_ignored(settings.ignored_apps)

    def make_popup_worker(
        text: str, source: Language, target: Language, *, attempts: int | None = None
    ) -> TranslationWorker | None:
        """Translate a short text with DLX, outside the pages of the window."""
        translator = running_dlx()
        if translator is None:
            return None
        job = make_job(translator, window.term_options)
        if attempts is not None:
            job = replace(job, retry_policy=RetryPolicy(max_attempts=attempts))
        return TranslationWorker(job, text, source, target, Formality.DEFAULT, open_history())

    def make_selection_worker(
        text: str, target: Language, second: Language | None
    ) -> SelectionWorker | None:
        translator = running_dlx()
        if translator is None:
            return None
        job = make_job(translator, window.term_options)
        return SelectionWorker(job, text, target, second, open_history())

    def open_history() -> Callable[[], HistoryStore] | None:
        if not settings.history_enabled:
            return None
        return partial(HistoryStore, history_path, settings.history_limit)

    def configure_screen_translation() -> None:
        # The text goes only to DLX, so the official mode keeps the review on the Images page.
        window.set_screen_translator(
            ScreenTranslator(
                # A rate limit is waited for once. Then the user decides.
                partial(make_popup_worker, attempts=2),
                status_outside_window,
                cooldown_deadline,
                lambda: window.operations.is_busy,
            )
            if settings.dlx_mode != "official_only"
            else None
        )

    def translate_selection(text: str) -> None:
        nonlocal popup
        if window.is_closing or window.dialog_open or window.selection_active:
            return
        if QGuiApplication.modalWindow() is not None:
            return
        target = window.selected_languages[1]
        second = second_language(target, settings.second_lang)
        if popup is not None:
            if popup.translate(text, target, second):
                window.raise_selection()
            return
        popup = SelectionController(
            make_selection_worker,
            status_outside_window,
            window.target_languages,
            window,
            cooldown_deadline=cooldown_deadline,
            can_open_in_ai=lambda: gemini is not None,
        )
        popup.second_chosen.connect(partial(save_language, "second_lang"))
        popup.translate(text, target, second)
        window.show_selection(popup)
        # The shell closes its window first.
        popup.finished.connect(popup_closed, Qt.ConnectionType.QueuedConnection)

    def popup_closed(open_in_ai: bool) -> None:
        nonlocal popup
        assert popup is not None
        text, popup = popup.text, None
        if open_in_ai:
            window.open_selection_in_ai(text)

    hotkey.selection_ready.connect(translate_selection)
    window.closed.connect(hotkey.stop)

    def activate_window() -> None:
        assert server is not None
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            socket.abort()
            socket.deleteLater()
        window.restore_from_tray()

    if server is not None:
        server.newConnection.connect(activate_window)
        window.closed.connect(server.close)

    def copy_diagnostics() -> None:
        nonlocal export
        if export is not None:
            return
        collect = partial(
            markdown_report,
            binary=resolve_binary(),
            dlx_lock=resolve_lock_file(),
            log_path=config.app_data_dir() / "logs" / "dlx-tray.log",
            provider=window.diagnostic_provider,
            dlx_status=(dlx_connection or "starting") if uses_dlx() else "disabled",
            rate_limited=window.diagnostic_rate_limited,
            key_state="set" if api_key else "unreadable" if "api_key" in unreadable else "not set",
            chunk_size=settings.chunk_size,
            request_delay=settings.request_delay,
            concurrency=job.effective_concurrency if job is not None else None,
            retries=settings.retries,
            timeline=diagnostics.snapshot(),
        )

        def finish_export() -> None:
            nonlocal export
            assert export is not None
            if export.report is None:
                message = QCoreApplication.translate("Diagnostics", "Could not copy diagnostics.")
            else:
                app.clipboard().setText(export.report)
                message = QCoreApplication.translate("Diagnostics", "Diagnostics copied.")
            window.diagnostics_finished.emit(message)
            export.deleteLater()
            export = None

        export = _DiagnosticsExport(collect)
        export.finished.connect(finish_export, Qt.ConnectionType.QueuedConnection)
        export.start()

    window.diagnostics_requested.connect(copy_diagnostics)

    def close_official() -> None:
        if official is not None:
            official.close()

    stack.callback(close_official)

    def select_job(options: TranslationOptions, ai: bool) -> TranslationJob | None:
        translator: Translator | BlockTranslator | None
        if ai:
            translator = gemini
        elif settings.dlx_mode == "official_only":
            translator = official
        elif dlx_comes_back():
            # A short failure of DLX must not use the quota of the user's key.
            translator = None
        elif settings.dlx_mode == "dlx_only":
            translator = running_dlx()
        elif (server := running_dlx()) is not None and official is not None:
            translator = FallbackTranslator(server, official)
        else:
            translator = running_dlx() or official
        return make_job(translator, options) if translator is not None else None

    def make_job(
        translator: Translator | BlockTranslator,
        options: TranslationOptions = DEFAULT_TRANSLATION_OPTIONS,
    ) -> TranslationJob:
        uses_ai_blocks = isinstance(translator, BlockTranslator)
        return TranslationJob(
            translator=translator,
            max_units=settings.chunk_size if not uses_ai_blocks else None,
            request_delay=settings.request_delay,
            concurrency=settings.dlx_concurrency,
            retry_policy=RetryPolicy(max_attempts=settings.max_attempts),
            sleep=event_sleep,
            cache=cache if settings.cache_enabled else None,
            flights=flights,
            diagnostics=diagnostics,
            default_options=options
            if uses_ai_blocks
            else TranslationOptions(term_glossaries=options.term_glossaries),
        )

    def refresh_job(*, by_switch: bool = False) -> None:
        nonlocal job
        requires_settings = False
        key_unreadable = bool(
            unreadable - {"api_key"} if window.ai_mode else unreadable & {"api_key"}
        )
        no_key = QCoreApplication.translate("Startup", "The stored key could not be read")
        if not window.ai_mode and settings.dlx_mode == "official_only":
            requires_settings = official is None
            status = (
                (
                    no_key
                    if key_unreadable
                    else QCoreApplication.translate("Startup", "Add a DeepL API key in Settings")
                )
                if requires_settings
                else QCoreApplication.translate("Startup", "Using the official DeepL API")
            )
        elif window.ai_mode:
            requires_settings = gemini is None
            status = (
                (
                    no_key
                    if key_unreadable
                    else QCoreApplication.translate("Startup", "Add a Gemini key in Settings")
                )
                if requires_settings
                else QCoreApplication.translate("Startup", "AI is ready")
            )
        else:
            status = dlx_status
        job = select_job(DEFAULT_TRANSLATION_OPTIONS, window.ai_mode)
        window.translation.set_dlx_status(dlx_status)
        window.status.offer_dlx_start(
            dlx_connection == "unavailable" and uses_dlx() and not window.ai_mode
        )
        window.set_dlx_connection(
            status,
            job,
            chunk_size=settings.chunk_size,
            formality=settings.formality,
            requires_settings=requires_settings,
            key_unreadable=key_unreadable,
            can_add_api_key=(
                not window.ai_mode
                and settings.dlx_mode == "dlx_with_deepl_fallback"
                and running_dlx() is not None
                and api_key is None
                and not key_unreadable
            ),
            select_job=select_job,
        )
        unavailable = ""
        # Only the Text page has this option, whichever page is open.
        if window.uses_ai("text"):
            unavailable = QCoreApplication.translate("Startup", "Not available in AI mode.")
        elif settings.dlx_mode == "official_only":
            unavailable = QCoreApplication.translate(
                "Startup", "Works only through DLX. The official DeepL API is selected now."
            )
        # Never a fallback provider, which could spend the quota of the user's key.
        server = running_dlx()
        window.automatic.set_connection(
            SingleRequest(
                server,
                settings.chunk_size,
                settings.request_delay,
                cache if settings.cache_enabled else None,
                diagnostics,
            )
            if server is not None and not unavailable
            else None,
            unavailable=unavailable,
            cooldown_deadline=cooldown_deadline,
            formality=settings.formality,
            by_switch=by_switch,
        )
        window.set_glossary_provider(gemini, settings.term_extraction_budget)
        window.set_ai_prices(gemini, gemini_limits())
        window.set_selection_status(dlx_status if settings.selection_hotkey else "")
        if popup is not None:
            # A Gemini key can have come or gone.
            popup.changed.emit()
        window.set_dlx_returns(settings.dlx_mode != "official_only" and dlx_comes_back())

    window.mode_changed.connect(partial(refresh_job, by_switch=True))

    def save_typing_option(enabled: bool) -> None:
        # Turning it off must last even if Windows ends the app.
        updated = settings.model_copy(update={"translate_while_typing": enabled})
        try:
            updated.save(changes_from=settings)
        except (OSError, ValueError) as exc:
            log.warning("Could not save the typing option (%s)", type(exc).__name__)
            window.show_message(QCoreApplication.translate("Startup", "Could not save settings."))
        settings.translate_while_typing = enabled

    window.automatic.switched.connect(save_typing_option)

    def save_glossary_choice() -> None:
        # Like the typing option, the choice must last even if Windows ends the app.
        chosen, paused = window.chosen_glossaries, window.glossary.paused
        if (chosen, paused) == (settings.chosen_glossaries, settings.glossaries_paused):
            return
        updated = settings.model_copy(
            update={"chosen_glossaries": chosen, "glossaries_paused": paused}
        )
        try:
            updated.save(changes_from=settings)
        except (OSError, ValueError) as exc:
            log.warning("Could not save the chosen glossaries (%s)", type(exc).__name__)
            window.show_message(QCoreApplication.translate("Startup", "Could not save settings."))
        settings.chosen_glossaries, settings.glossaries_paused = chosen, paused

    window.glossary.choice_changed.connect(save_glossary_choice)

    def save_language(name: str, language: Language) -> None:
        updated = settings.model_copy(update={name: language})
        try:
            updated.save(changes_from=settings)
        except (OSError, ValueError) as exc:
            log.warning("Could not save a language (%s)", type(exc).__name__)
            window.show_message(QCoreApplication.translate("Startup", "Could not save settings."))
        setattr(settings, name, language)

    window.screen_translation.target_chosen.connect(partial(save_language, "screen_lang"))
    window.screen_translation.source_chosen.connect(partial(save_language, "screen_source_lang"))
    window.glossary.restore(settings.chosen_glossaries, paused=settings.glossaries_paused)
    if settings.is_overridden("translate_while_typing"):
        window.automatic.lock(
            QCoreApplication.translate(
                "SettingsPage", "Set by the {name} environment override."
            ).format(name="DLX_TRANSLATE_WHILE_TYPING")
        )

    def save_preferences(updated: Settings, key: str | None) -> str | None:
        nonlocal settings, official, api_key, gemini, gemini_keys
        new_keys: dict[GeminiPlan, str | None] = {
            plan: gemini_keys[plan]
            if gemini_overrides[plan]
            else (value.get_secret_value() if value else None)
            for plan, value in updated.gemini_keys.items()
        }
        changed_keys: list[GeminiPlan] = [
            plan for plan in GEMINI_PLANS if new_keys[plan] != gemini_keys[plan]
        ]
        for index, plan in enumerate(changed_keys):
            try:
                set_gemini_key(plan, new_keys[plan])
            except KeyringError:
                log.warning("Could not update the stored Gemini keys")
                if not restore_gemini_keys(changed_keys[:index]):
                    return QCoreApplication.translate(
                        "SettingsDialog",
                        "Could not save settings or restore the previous Gemini keys.",
                    )
                return QCoreApplication.translate(
                    "SettingsDialog", "Could not update the stored Gemini keys."
                )
        try:
            updated.save(changes_from=settings)
        except (OSError, ValueError) as exc:
            log.warning("Could not save settings (%s)", type(exc).__name__)
            if not restore_gemini_keys(changed_keys):
                return QCoreApplication.translate(
                    "SettingsDialog",
                    "Could not save settings or restore the previous Gemini keys.",
                )
            return QCoreApplication.translate("SettingsDialog", "Could not save settings.")

        if updated.theme != settings.theme:
            apply_theme(app, updated.theme)
        shortcut_changed = updated.selection_hotkey != settings.selection_hotkey
        capture_changed = updated.usable_capture_hotkey != settings.usable_capture_hotkey
        settings = updated
        set_ignored_apps()
        if changed_keys:
            gemini_keys = new_keys
            unreadable.difference_update(f"gemini_{plan}_key" for plan in changed_keys)
        gemini = make_gemini()
        if shortcut_changed:
            configure_hotkey()
        if capture_changed:
            configure_capture_hotkey()
        configure_screen_translation()
        window.set_history(
            history_path, enabled=settings.history_enabled, limit=settings.history_limit
        )
        error = None
        if override_key is None and key != api_key:
            try:
                if key is None:
                    delete_deepl_api_key()
                else:
                    set_deepl_api_key(key)
            except KeyringError:
                log.warning("Could not update the stored DeepL API key")
                error = QCoreApplication.translate(
                    "SettingsDialog", "Preferences saved. Could not update the stored API key."
                )
            else:
                close_official()
                api_key = key
                unreadable.discard("api_key")
                official = (
                    DeepLOfficialTranslator(key, diagnostics=diagnostics)
                    if key is not None
                    else None
                )
        window.updates.set_automatic(settings.check_updates)
        start_dlx_if_needed()
        refresh_job()
        return error

    def restore_gemini_keys(plans: Sequence[GeminiPlan]) -> bool:
        """Put back every earlier key that the vault takes, and return whether all are back."""
        restored = True
        for plan in plans:
            if f"gemini_{plan}_key" in unreadable:
                # Nobody knows the earlier key. The new one is better than none.
                restored = False
                continue
            try:
                set_gemini_key(plan, gemini_keys[plan])
            except KeyringError:
                log.warning("Could not restore the previous Gemini keys")
                restored = False
        return restored

    def read_autostart() -> bool | None:
        if autostart.is_supported():
            try:
                return autostart.is_registered()
            except OSError as exc:
                log.warning("Could not read Windows startup settings (%s)", type(exc).__name__)
        return None

    def read_keys_again() -> None:
        nonlocal api_key, official, gemini, gemini_keys
        if not unreadable or window.operations.is_busy:
            return
        before = set(unreadable)
        if "api_key" in before and (api_key := stored("api_key", get_deepl_api_key)):
            official = DeepLOfficialTranslator(api_key, diagnostics=diagnostics)
        gemini_keys = {
            plan: stored(f"gemini_{plan}_key", partial(get_gemini_key, plan))
            if f"gemini_{plan}_key" in before
            else gemini_keys[plan]
            for plan in GEMINI_PLANS
        }
        if unreadable != before:
            log_keys("after another try")
            gemini = make_gemini()
            refresh_job()

    def make_settings(parent: QObject) -> SettingsController:
        read_keys_again()
        return SettingsController(
            settings,
            Credentials(
                api_key=api_key,
                api_key_overridden=override_key is not None,
                gemini_keys=gemini_keys,
                gemini_overridden=frozenset(
                    plan for plan in GEMINI_PLANS if gemini_overrides[plan] is not None
                ),
                unreadable=frozenset(unreadable),
            ),
            save=save_preferences,
            check_key=_check_deepl_api_key,
            check_gemini_key=check_gemini_key if config.AI_AVAILABLE else None,
            gemini_usage=(lambda: gemini_usage.summary(gemini_keys))
            if config.AI_AVAILABLE
            else None,
            clear_cache=cache.clear,
            autostart_registered=read_autostart(),
            set_autostart=autostart.set_registered if autostart.is_supported() else None,
            parent=parent,
        )

    window.set_settings_source(make_settings)
    window.backups.load(lacks_key=api_key is None and "api_key" not in unreadable)
    window.updates.set_source(
        Updates(
            data_dir / "updates.json",
            address=str(settings.update_url) if settings.update_url is not None else None,
        ),
        language=settings.ui_language,
        automatic=settings.check_updates,
    )

    def start_dlx_if_needed() -> None:
        nonlocal bundled, dlx, dlx_connection, dlx_status
        if not uses_dlx() or dlx_connection not in (None, "disabled"):
            return
        if settings.deeplx_url is not None:
            token = (
                settings.deeplx_token.get_secret_value().strip() if settings.deeplx_token else ""
            )
            dlx = stack.enter_context(
                DeeplxTranslator(str(settings.deeplx_url), token, diagnostics=diagnostics)
            )
            dlx_status = QCoreApplication.translate("Startup", "Using external DLX server")
            dlx_connection = "external"
            return

        if bundled is None:
            process = DLXProcess()
            stack.callback(process.stop)
            bundled = DlxServer(process, uses_dlx, window)
            window.closed.connect(bundled.close)
            window.status.dlx_start_requested.connect(bundled.start)
            bundled.changed.connect(server_changed)
        bundled.start()

    def server_changed() -> None:
        nonlocal dlx, dlx_connection, dlx_status
        assert bundled is not None
        state = bundled.state
        if state == "ready":
            address = bundled.process.base_url, bundled.process.token
            if dlx is None:
                dlx = stack.enter_context(
                    DeeplxTranslator(
                        *address, diagnostics=diagnostics, on_no_answer=bundled.no_answer.emit
                    )
                )
            else:
                # Everything that keeps the translator goes on with the new server.
                dlx.use_server(*address)
        dlx_connection = "disabled" if state == "off" else state
        dlx_status = {
            "starting": QCoreApplication.translate("Startup", "Starting DLX…"),
            "ready": QCoreApplication.translate("Startup", "DLX ready"),
            "checking": QCoreApplication.translate("Startup", "DLX does not answer. Checking it…"),
            "hung": QCoreApplication.translate("Startup", "DLX hung. Starting it again…"),
            "restarting": QCoreApplication.translate("Startup", "DLX stopped. Starting it again…")
            if dlx is not None
            else QCoreApplication.translate("Startup", "DLX did not start. Trying again…"),
        }.get(state, QCoreApplication.translate("Startup", "DLX did not start"))
        refresh_job()

    try:
        start_dlx_if_needed()
        refresh_job()
        if not start_in_tray or not tray_available:
            window.show()
        elif window.backups.stage:
            # Its message would turn the shortcuts off without a word.
            window.restore_from_tray()
        set_ignored_apps()
        configure_hotkey()
        configure_capture_hotkey()
        configure_screen_translation()
        initial_placement = _window_placement(window)
        if server is not None and server.hasPendingConnections():
            activate_window()
        result = app.exec()
    finally:
        hotkey.stop()
        capture_hotkey.stop()
        if popup is not None:
            popup.stop_workers()
        window.hide_tray()
        if server is not None:
            server.close()
            server.newConnection.disconnect(activate_window)
        # Keep the providers alive until their workers have stopped.
        window.stop_translation()
        if bundled is not None:
            bundled.wait()
        if export is not None:
            export.wait()

    updated = settings.model_copy()
    updated.source_lang, updated.target_lang = window.selected_languages
    updated.image_lang = window.images.language
    styles = {page: PageStyle.of(options) for page, options in window.page_options.items()}
    updated.stylistic_register = styles["text"].style
    updated.style_context = styles["text"].style_context
    updated.include_notes = styles["text"].include_notes
    # From now on the pages go their own ways, also if nobody has changed one of them.
    updated.file_style, updated.image_style = styles["files"], styles["images"]
    if not geometry_restored or _window_placement(window) != initial_placement:
        updated.window_geometry = window.saveGeometry().data().hex()
    if updated != settings:
        try:
            updated.save(changes_from=settings)
        except (OSError, ValueError) as exc:
            log.warning("Could not save window preferences (%s)", type(exc).__name__)
    restarts = window.backups.restarts
    window.release()
    return _RESTART if restarts else result


def run(argv: list[str]) -> int:
    start_in_tray = autostart.ARGUMENT in argv[1:]
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_NAME)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("resources") / "dlx-tray.ico")))

    with ExitStack() as stack:
        try:
            server = stack.enter_context(
                single_instance(config.app_data_dir(), activate=not start_in_tray)
            )
        except OSError as exc:
            log.warning("Could not initialize single-instance control: %s", type(exc).__name__)
            with interface_language(app, _saved_language()):
                show_error(
                    QCoreApplication.translate(
                        "Startup",
                        "Could not open DLX Tray. Check whether it is already running.",
                    ),
                )
            return 1
        if server is None:
            return 0
        result = _run_primary(app, stack, server, start_in_tray=start_in_tray)
    if result != _RESTART:
        return result
    # The profile is free now, so the next start can exchange its files.
    try:
        autostart.start_again()
    except OSError as exc:
        # The restore waits for the next start, whoever does it.
        log.warning("Could not start again (%s)", type(exc).__name__)
        with interface_language(app, _saved_language()):
            show_error(
                QCoreApplication.translate(
                    "Startup",
                    "DLX Tray could not start again. Open it yourself to finish the restore.",
                ),
            )
        return 1
    return 0


def _saved_language() -> config.UiLanguage:
    try:
        return Settings.load().ui_language
    except (OSError, ValueError, SettingsError):
        return config.system_ui_language()


def _run_primary(
    app: QApplication, stack: ExitStack, server: QLocalServer, *, start_in_tray: bool
) -> int:
    try:
        carry_out(config.app_data_dir())
    except MixedDataError:
        with interface_language(app, _saved_language()):
            show_error(
                QCoreApplication.translate(
                    "Startup",
                    "Could not put your data back after a restore, because another program holds a "
                    "file. Restart the computer and open DLX Tray again.",
                ),
            )
        return 1
    try:
        settings = Settings.load(migrate=True)
    except (OSError, ValueError, SettingsError):
        show_error(
            QCoreApplication.translate(
                "Startup",
                "Could not load settings. Check settings.json and the DLX environment overrides.",
            ),
        )
        return 1

    log_opened = True
    try:
        stack.enter_context(file_logging(settings.log_level))
    except OSError:
        log_opened = False
    stack.enter_context(interface_language(app, settings.ui_language))
    if not log_opened:
        show_warning(
            QCoreApplication.translate("Startup", "Could not open the application log."),
        )
    log.info("Starting DLX Tray %s", __version__)
    if settings.migration_error is not None:
        log.warning("Could not persist settings migration (%s)", settings.migration_error)
    return _run_window(app, settings, stack, server, start_in_tray=start_in_tray)
