"""Exercise startup and shutdown through the application event loop."""

import json
import logging
import re
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from itertools import pairwise
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any
from unittest.mock import ANY, Mock, call

import httpx
import pytest
import requests
import respx
from keyring.errors import KeyringError
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtNetwork import QLocalServer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot
from tests.conftest import REAL_APP_DATA_DIR
from tests.fakes.fake_dlx import FakeDLXFactory, running_fake_dlx
from tests.fakes.fake_gemini import (
    gemini_answer,
    gemini_input,
    gemini_route,
    translate_all,
)
from tests.ui.conftest import RunShell
from tests.ui.qml_view import (
    choose_file,
    click,
    click_more,
    edit_settings,
    item,
    open_page,
    result,
    translate,
    use_ai,
    write,
)

from dlx_tray import app, config
from dlx_tray.config import Settings, UiLanguage
from dlx_tray.core.chunker import paragraphs
from dlx_tray.core.models import (
    Formality,
    GlossaryEntry,
    Language,
    NoteKind,
    PhilologicalNote,
    ProviderUnavailableError,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
    TranslationResult,
)
from dlx_tray.core.retry import RequestDispatch
from dlx_tray.providers import deeplx, fallback
from dlx_tray.providers.gemini import MODEL_URL
from dlx_tray.providers.gemini_usage import GeminiUsage
from dlx_tray.services.cache import TranslationCache, translation_key
from dlx_tray.services.deeplx_process import DLXProcess
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui import dlx_server
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.settings_page import SettingsPage
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.term_model import TermModel
from dlx_tray.ui.term_review import TermReview
from dlx_tray.ui.translation_controller import document_text
from dlx_tray.ui.window_placement import read_placement


@respx.mock
def test_ai_editor_translation_applies_reviewed_terms(run_shell: RunShell, qtbot: QtBot) -> None:
    extraction = gemini_route(respx, "extract").mock(
        return_value=gemini_answer(
            {
                "document_brief": "",
                "terms": [
                    {
                        "source_term": "tide",
                        "target_term": "suggestion",
                        "category": "term",
                        "count": 2,
                    }
                ],
            }
        )
    )
    translation = gemini_route(respx, "translate").mock(
        return_value=gemini_answer(
            {"segments": [{"index": 0, "text": "translated"}, {"index": 1, "text": "second"}]}
        )
    )

    def check(shell: Shell) -> None:
        use_ai(shell)
        write(shell, "Tide" + " water" * 260 + "\n\ntide again")
        QTest.qWait(50)
        click_more(shell, "ai_extract")
        qtbot.waitUntil(lambda: shell.term_review is not None)
        assert not translation.called
        review = shell.term_review
        assert isinstance(review, TermReview)
        terms = review.terms
        assert isinstance(terms, TermModel)
        terms.edit(0, 1, "reviewed")
        QTest.qWait(50)
        click(shell, "review_translate")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert result(shell) == "translated\n\nsecond"

    settings = Settings.model_validate(
        {
            "deeplx_url": "http://127.0.0.1:1",
            "gemini_paid_key": "fixture",
            "term_extraction_budget": 40,
            "request_delay": 0,
        }
    )
    run_shell(settings, check)
    passages = gemini_input(extraction)["segments"]
    assert 0 < sum(map(len, passages)) <= 40
    assert passages[0].startswith("Tide") and passages[-1] == "tide again"
    segments = gemini_input(translation)["segments"]
    assert [segment["glossary"] for segment in segments] == [
        [{"source": "tide", "target": "reviewed"}]
    ] * 2


def test_startup_loads_the_window_icon(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(app, "QApplication", lambda _argv: qapp)
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "load", lambda *, migrate: Settings())
    monkeypatch.setattr(app, "file_logging", lambda _level: nullcontext())

    def check_icon(
        application: QApplication,
        _settings: Settings,
        _stack: ExitStack,
        _server: QLocalServer,
        *,
        start_in_tray: bool,
    ) -> int:
        assert not start_in_tray
        icon = application.windowIcon()
        assert QSize(16, 16) in icon.availableSizes()
        assert QSize(256, 256) in icon.availableSizes()
        assert not icon.pixmap(16, 16).isNull()
        return 0

    monkeypatch.setattr(app, "_run_window", check_icon)
    previous_icon = qapp.windowIcon()
    try:
        assert app.run([]) == 0
    finally:
        qapp.setWindowIcon(previous_icon)


def test_startup_log_stays_out_of_the_user_profile(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the environment protects this path: logging_setup imports app_data_dir by name.
    monkeypatch.setattr(app, "QApplication", lambda _argv: qapp)
    monkeypatch.setattr(app, "_run_window", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(Settings, "load", lambda *, migrate: Settings())
    data_dir = config.app_data_dir()
    assert data_dir != REAL_APP_DATA_DIR
    log = data_dir / "logs" / "dlx-tray.log"
    before = log.stat().st_size if log.exists() else 0
    previous_icon = qapp.windowIcon()
    try:
        assert app.run([]) == 0
    finally:
        # With an icon, later windows on a native desktop would close to the tray.
        qapp.setWindowIcon(previous_icon)
    assert b"Starting DLX Tray" in log.read_bytes()[before:]


def test_startup_migrates_request_delay_before_opening_the_window(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(app, "QApplication", lambda _argv: qapp)
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DLX_REQUEST_DELAY", raising=False)
    path = tmp_path / "settings.json"
    path.write_text('{"request_delay": 2.5, "ui_language": "en"}', encoding="utf-8")
    observed_delays: list[float] = []

    def check_settings(
        _app: QApplication,
        settings: Settings,
        _stack: ExitStack,
        _server: QLocalServer,
        *,
        start_in_tray: bool,
    ) -> int:
        assert not start_in_tray
        observed_delays.append(settings.request_delay)
        assert json.loads(path.read_text(encoding="utf-8"))["settings_version"] == 3
        if len(observed_delays) == 1:
            settings.model_copy(update={"request_delay": 2.5}).save(changes_from=settings)
        return 0

    monkeypatch.setattr(app, "_run_window", check_settings)
    for _ in range(2):
        assert app.run([]) == 0
    assert observed_delays == [0, 2.5]


def test_copy_diagnostics_redacts_secrets_and_keeps_error_dialog_open(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source_marker = "DIAG_SOURCE_MARKER"
    translated_marker = "DIAG_TRANSLATION_MARKER"
    key_marker = "DIAG_KEY_MARKER:fx"
    token_marker = "DIAG_TOKEN_MARKER"
    query_marker = "DIAG_QUERY_MARKER"
    markers = (source_marker, translated_marker, key_marker, token_marker, query_marker)
    success = requests.Response()
    success.status_code = 200
    success._content = json.dumps(
        {"translations": [{"text": translated_marker, "detected_source_language": "en"}]}
    ).encode()
    failure = requests.Response()
    failure.status_code = 403
    failure._content = json.dumps({"message": " ".join(markers)}).encode()
    send = Mock(side_effect=[success, failure])
    monkeypatch.setattr(requests.Session, "send", send)

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    log_path = log_dir / "dlx-tray.log"
    log_prefix = "2026-11-27 10:00:00,000 INFO dlx_tray.app "
    log_path.write_text(
        "".join(f"{log_prefix}DLX stopped (pid {pid})\n" for pid in range(101))
        + f"{log_prefix}unexpected payload: {' '.join(markers)}\n",
        encoding="utf-8",
    )

    clipboard = QApplication.clipboard()
    previous_clipboard = clipboard.text()

    def copy(shell: Shell, button: str, feedback: str) -> str:
        clipboard.clear()
        click(shell, button)
        qtbot.waitUntil(lambda: clipboard.text().startswith("## DLX Tray diagnostics"))
        message = item(shell, feedback)
        qtbot.waitUntil(lambda: message.property("text") == "Diagnostics copied.")
        assert message.isVisible()
        report = clipboard.text()
        for marker in markers:
            assert marker not in report
        assert "DLX connection: external" in report
        assert "DeepL API key: set" in report
        log_lines = [line for line in report.splitlines() if line.startswith("    ")]
        assert len(log_lines) == 100
        assert log_lines[0].endswith("DLX stopped (pid 2)")
        assert log_lines[-1].endswith("[redacted]")
        return report

    def check(shell: Shell) -> None:
        write(shell, f"{source_marker} {'a' * 740}\n\n{source_marker} {'b' * 740}")
        translate(shell, qtbot)
        assert translated_marker in result(shell)

        open_page(shell, "about")
        report = copy(shell, "copy_diagnostics", "diagnostics_message")
        assert "Active provider: DeepL API" in report
        assert "HTTP 200, Retry-After unknown" in report
        assert "HTTP 429, Retry-After 9 s, DLX cache header: unknown" in report
        assert "Request pacing wait:" in report

        open_page(shell, "text")
        write(shell, source_marker)
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure))
        QTest.qWait(50)
        heading = item(shell, "failure_heading")
        assert heading.property("text") == "Translation failed in paragraph 1 of 1."
        assert "HTTP 403" in copy(shell, "failure_diagnostics", "failure_feedback")
        assert heading.isVisible()
        click(shell, "failure_cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert send.call_count == 2

    try:
        with running_fake_dlx(["ok", "429-retry-after"], token=token_marker) as server:
            monkeypatch.setenv("DLX_DEEPLX_URL", f"{server.url}?trace={query_marker}")
            monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
            monkeypatch.setenv("DLX_DEEPL_API_KEY", key_marker)
            monkeypatch.setenv("DLX_CHUNK_SIZE", "751")
            monkeypatch.setenv("DLX_REQUEST_DELAY", "0.2")
            monkeypatch.setenv("DLX_RETRIES", "0")
            # The provider of the last answer is shown, so the two parts must not race.
            monkeypatch.setenv("DLX_DLX_CONCURRENCY", "1")
            run_shell(Settings.load(env_file=None), check)
    finally:
        clipboard.setText(previous_clipboard)


def test_copy_translation_timing_after_a_cache_hit_and_retry(
    run_shell: RunShell,
    qtbot: QtBot,
) -> None:
    warm = "DIAG_WARM_PARAGRAPH"
    cold = "DIAG_COLD_PARAGRAPH"
    token = "DIAG_SCRIPTED_TOKEN"
    clipboard = QApplication.clipboard()
    previous_clipboard = clipboard.text()
    requests_sent: list[list[str]] = []

    def receive(text: list[str], step: str) -> str:
        requests_sent.append(text)
        return step

    def check(shell: Shell) -> None:
        for text in (warm, f"{warm}\n\n{cold}"):
            write(shell, text)
            translate(shell, qtbot, timeout=7000)
        assert result(shell) == f"[UK] {warm}\n\n[UK] {cold}"

        open_page(shell, "about")
        clipboard.clear()
        click(shell, "copy_diagnostics")
        qtbot.waitUntil(lambda: clipboard.text().startswith("## DLX Tray diagnostics"))
        report = clipboard.text()
        assert "Concurrency: 2 (worker limit)" in report
        assert "Effective request delay: 0.05 s" in report
        assert "Cache hits/misses (local segments, session): 1/2" in report
        retry = re.search(r"Retry waits \(session\): 1, (\d+\.\d{3}) s total elapsed", report)
        assert retry is not None and float(retry[1]) >= 1.5
        assert "- Local segment cache: hit" in report
        assert "- Local segment cache: miss" in report
        assert re.search(r"dlx, \d+\.\d{3} s, HTTP 503", report)
        assert "HTTP 200, Retry-After unknown, DLX cache header: hit" in report
        source, target = shell.selected_languages
        key = translation_key("dlx", source, target, Formality.DEFAULT, warm).hex()
        assert all(secret not in report for secret in (warm, cold, token, key))

    try:
        with running_fake_dlx(["ok", "503", "ok-cache-hit"], token=token) as server:
            server.on_request = receive
            run_shell(
                Settings.model_validate(
                    {
                        "deeplx_url": server.url,
                        "deeplx_token": token,
                        "dlx_concurrency": 2,
                        "request_delay": 0.05,
                        "retries": 1,
                    }
                ),
                check,
            )
    finally:
        clipboard.setText(previous_clipboard)
    assert requests_sent == [[warm], [cold], [cold]]


@pytest.mark.parametrize("maximized", [False, True], ids=["normal", "maximized"])
def test_window_geometry_and_languages_survive_restart(
    run_shell: RunShell,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    fixture_text: Callable[[str], str],
    maximized: bool,
) -> None:
    expected = QRect(60, 65, 700, 500)

    def change_window(shell: Shell) -> None:
        assert shell.selected_languages == (Language.AUTO, Language.UK)
        shell.window.setGeometry(expected)
        assert shell.normalGeometry() == expected
        if maximized:
            shell.window.showMaximized()
        shell.translation.choose_source(Language.DE.value)
        shell.translation.choose_target(Language.EN_GB.value)
        write(shell, fixture_text("en_article.txt"))

    def check_restored(shell: Shell) -> None:
        assert shell.selected_languages == (Language.DE, Language.EN_GB)
        assert shell.isMaximized() == maximized
        assert shell.normalGeometry() == expected
        assert not document_text(shell.translation.source_document)
        assert not result(shell)

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        run_shell(Settings.load(env_file=None), change_window)
        run_shell(Settings.load(env_file=None), check_restored)


def test_window_save_preserves_overrides_and_concurrent_settings(
    run_shell: RunShell,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
) -> None:
    initial = Settings(source_lang=Language.DE)
    initial.save()

    def change_window(shell: Shell) -> None:
        assert shell.selected_languages == (Language.FR, Language.UK)
        shell.translation.choose_source(Language.ES.value)
        shell.translation.choose_target(Language.EN_GB.value)
        concurrent = Settings.load(env_file=None)
        concurrent.theme = "dark"
        concurrent.save(changes_from=initial)

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_SOURCE_LANG", "FR")
        run_shell(Settings.load(env_file=None), change_window)

    monkeypatch.delenv("DLX_SOURCE_LANG")
    restored = Settings.load(env_file=None)
    assert restored.source_lang is Language.DE
    assert restored.target_lang is Language.EN_GB
    assert restored.theme == "dark"


def test_untouched_restored_window_keeps_concurrent_geometry(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
) -> None:
    other_window = QWidget()
    qtbot.addWidget(other_window)
    other_window.setGeometry(100_000, 100_000, 700, 500)
    other_window.setWindowState(Qt.WindowState.WindowMaximized)
    initial = Settings(window_geometry=other_window.saveGeometry().data().hex())
    initial.save()
    other_window.setWindowState(Qt.WindowState.WindowNoState)
    other_window.setGeometry(40, 50, 710, 520)
    concurrent_geometry = other_window.saveGeometry().data().hex()

    def change_languages(shell: Shell) -> None:
        window = shell.window
        assert shell.isMaximized()
        assert window.screen().availableGeometry().intersects(window.frameGeometry())
        Settings(window_geometry=concurrent_geometry).save(changes_from=initial)
        shell.translation.choose_target(Language.DE.value)

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        run_shell(Settings.load(env_file=None), change_languages)

    restored = Settings.load(env_file=None)
    assert restored.window_geometry == concurrent_geometry
    assert restored.target_lang is Language.DE


@pytest.mark.parametrize("geometry", ["not hex", "01d9d0cb", "00" * 66, 42])
def test_invalid_window_geometry_is_replaced(
    run_shell: RunShell,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
    geometry: object,
) -> None:
    (tmp_path / "settings.json").write_text(
        json.dumps({"window_geometry": geometry, "source_lang": "DE"}), encoding="utf-8"
    )
    shown: list[QRect] = []

    def check(shell: Shell) -> None:
        assert not shell.isMaximized()
        assert shell.selected_languages == (Language.DE, Language.UK)
        shown.append(shell.normalGeometry())

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        run_shell(Settings.load(env_file=None), check)

    saved = Settings.load(env_file=None).window_geometry
    assert saved is not None
    placement = read_placement(bytes.fromhex(saved))
    assert placement is not None and placement.normal == shown[0]


@pytest.mark.parametrize("fails", [False, True], ids=["ready", "unavailable"])
def test_bundled_dlx_starts_in_background(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    fails: bool,
) -> None:
    may_finish = Event()

    def start() -> None:
        assert may_finish.wait(timeout=5)
        if fails:
            raise ProviderUnavailableError("test startup failure")

    with fake_dlx([]) as server:
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        process.start.side_effect = start
        monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))
        monkeypatch.setattr(dlx_server, "RESTART_PAUSES", ())

        def check(shell: Shell) -> None:
            def press_shortcut() -> bool:
                QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
                return shell.is_busy

            button, status = item(shell, "translate"), item(shell, "status_text")
            try:
                assert status.isVisible() and status.property("text") == "Starting DLX…"
                write(shell, "Hello")
                assert not button.isEnabled() and not press_shortcut()
            finally:
                may_finish.set()

            if fails:
                qtbot.waitUntil(lambda: status.property("text") == "DLX did not start")
                assert not button.isEnabled() and not press_shortcut()
            else:
                qtbot.waitUntil(button.isEnabled)
                assert status.property("text") == "DLX ready"
                assert press_shortcut()
                qtbot.waitUntil(lambda: not shell.is_busy)
                assert result(shell) == "[UK] Hello"
                assert shell.translation.connection_status == "DLX ready"

        run_shell(Settings(), check)
        process.start.assert_called_once_with()
        process.stop.assert_called_once_with()


def test_external_dlx_skips_bundled_process(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
) -> None:
    process_factory = Mock()
    monkeypatch.setattr(app, "DLXProcess", process_factory)

    def check(shell: Shell) -> None:
        assert shell.translation.connection_status == "Using external DLX server"
        write(shell, "Hello")
        translate(shell, qtbot)
        assert result(shell) == "[UK] Hello"

    with fake_dlx([]) as server:
        settings = Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token})
        run_shell(settings, check)
    process_factory.assert_not_called()


@pytest.mark.parametrize(
    ("status", "language", "reason"),
    [
        (401, "en", "DLX authentication failed (HTTP 401). Check the DLX access token."),
        (
            401,
            "uk",
            "Не вдалося пройти автентифікацію DLX (HTTP 401). Перевірте токен доступу DLX.",  # noqa: RUF001
        ),
        (403, "en", "DLX returned HTTP 403. The server or an upstream service denied access."),
        (
            403,
            "uk",
            "DLX повернув HTTP 403. Доступ заборонив сервер DLX або "  # noqa: RUF001
            "сервіс, до якого він звертається.",
        ),
    ],
)
def test_dlx_access_failure_reason(
    run_shell: RunShell,
    qtbot: QtBot,
    qapp: QApplication,
    fake_dlx: FakeDLXFactory,
    status: int,
    language: UiLanguage,
    reason: str,
) -> None:
    def check(shell: Shell) -> None:
        write(shell, "Hello")
        qtbot.waitUntil(item(shell, "translate").isEnabled)
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure))
        assert item(shell, "failure_reason").property("text") == reason
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)

    with fake_dlx(["403"]) as server, interface_language(qapp, language):
        settings = Settings.model_validate(
            {
                "deeplx_url": server.url,
                "deeplx_token": "wrong" if status == 401 else server.token,
                "ui_language": language,
            }
        )
        run_shell(settings, check)


@pytest.mark.parametrize(
    ("language", "countdown", "offer_text"),
    [
        ("en", "Rate limited. Retrying in {seconds} s.", "Add DeepL API key…"),
        (
            "uk",
            "Досягнуто ліміту запитів. Повторна спроба через {seconds} \u0441.",
            "Додати ключ DeepL API…",
        ),
    ],
)
def test_first_file_request_rate_limit_offers_key_settings(
    run_shell: RunShell,
    qtbot: QtBot,
    qapp: QApplication,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
    language: UiLanguage,
    countdown: str,
    offer_text: str,
) -> None:
    source = tmp_path / "large.txt"
    blocks = [f"{index:02d}" + "a" * 1498 for index in range(40)]
    source.write_text("".join(blocks), encoding="utf-8")
    requests: list[list[str]] = []

    def record(texts: list[str], step: str) -> str:
        requests.append(texts)
        return step

    def check(shell: Shell) -> None:
        open_page(shell, "files")
        choose_file(shell, "open_dialog", source)
        qtbot.waitUntil(lambda: shell.translation.can_translate)
        QTest.qWait(50)
        status, offer = item(shell, "status_text"), item(shell, "add_api_key")
        click(shell, "file_translate")
        qtbot.waitUntil(lambda: status.property("text") == countdown.format(seconds=9))
        assert not offer.isVisible()
        assert requests == [[blocks[0]]]
        click(shell, "cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert requests == [[blocks[0]]]
        assert not shell.dialog_open
        assert offer.isVisible() and offer.property("text") == offer_text
        QTest.qWait(50)
        click(shell, "add_api_key")
        assert item(shell, "api_key").hasActiveFocus()
        assert not offer.isVisible()

    with fake_dlx(["429-retry-after"]) as server, interface_language(qapp, language):
        server.on_request = record
        settings = Settings.model_validate(
            {
                "deeplx_url": server.url,
                "deeplx_token": server.token,
                "chunk_size": 1500,
                "request_delay": 0,
                "dlx_concurrency": 2,
                "ui_language": language,
            }
        )
        run_shell(settings, check)


@pytest.mark.parametrize("startup_fails", [False, True], ids=["runtime-429", "startup-failure"])
@pytest.mark.parametrize("key_source", ["environment", "dotenv", "vault"])
def test_uses_official_api_when_dlx_is_unavailable(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    startup_fails: bool,
    tmp_path: Path,
    key_source: str,
    vault: Mock,
) -> None:
    official = Mock(spec=app.DeepLOfficialTranslator)
    official.name = "deepl"
    allow_response = Event()

    def translate(*_args: object, dispatch: RequestDispatch) -> list[TranslationResult]:
        dispatch.on_start()
        if not allow_response.wait(5):
            raise TimeoutError("Test did not release the official provider")
        return [TranslationResult("Привіт", Language.EN, "deepl")]

    official.translate.side_effect = translate
    official_factory = Mock(return_value=official)
    monkeypatch.setattr(app, "DeepLOfficialTranslator", official_factory)
    monkeypatch.delenv("DLX_DEEPL_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    vault.get_password.return_value = "stored-key:fx"
    if key_source != "vault":
        env_file.write_text("DLX_DEEPL_API_KEY=dotenv-key:fx\n", encoding="utf-8")
    if key_source == "environment":
        monkeypatch.setenv("DLX_DEEPL_API_KEY", "env-key:fx")

    def check(shell: Shell) -> None:
        write(shell, "Hello")
        qtbot.waitUntil(item(shell, "translate").isEnabled)
        translation = shell.translation
        click(shell, "translate")
        try:
            qtbot.waitUntil(lambda: translation.provider_text == "Provider: DeepL API")
            details = item(shell, "status_details")
            assert details.isVisible() and "Provider: DeepL API" in details.property("text")
            assert not translation._retry_timer.isActive()
            assert translation.retry_text == ("" if startup_fails else "DLX rate limit reached.")
        finally:
            allow_response.set()
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert result(shell) == "Привіт"
        assert not item(shell, "add_api_key").isVisible()
        assert translation.connection_status == (
            "DLX did not start" if startup_fails else "Using external DLX server"
        )
        official.close.assert_not_called()

    with fake_dlx(["429"]) as server:
        if startup_fails:
            process = Mock(spec=DLXProcess)
            process.start.side_effect = ProviderUnavailableError("test startup failure")
            monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))
            monkeypatch.setattr(dlx_server, "RESTART_PAUSES", ())
            monkeypatch.delenv("DLX_DEEPLX_URL", raising=False)
        else:
            monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
            monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        settings = Settings.load(tmp_path / "settings.json", env_file=env_file)
        run_shell(settings, check)

    expected_lookups = [call("DLX Tray", "deepl_api_key")] if key_source == "vault" else []
    assert vault.get_password.call_args_list == [
        *expected_lookups,
        call("DLX Tray Gemini free", "gemini_free_key"),
        call("DLX Tray Gemini paid", "gemini_paid_key"),
    ]
    expected_keys = {
        "environment": "env-key:fx",
        "dotenv": "dotenv-key:fx",
        "vault": "stored-key:fx",
    }
    official_factory.assert_called_once_with(expected_keys[key_source], diagnostics=ANY)
    official.translate.assert_called_once_with(
        ["Hello"], Language.AUTO, Language.UK, Formality.DEFAULT, dispatch=ANY
    )
    official.close.assert_called_once_with()


def test_close_during_dlx_startup_joins_worker_before_stopping_process(
    run_shell: RunShell,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = Event()
    startup_finished = Event()

    def start() -> None:
        assert closed.wait(timeout=5)
        startup_finished.set()

    def stop() -> None:
        assert startup_finished.is_set()

    process = Mock(spec=DLXProcess)
    process.start.side_effect = start
    process.stop.side_effect = stop
    monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))

    def check(shell: Shell) -> None:
        try:
            assert shell.translation.connection_status == "Starting DLX…"
            assert shell.window.close() and shell.is_closed
        finally:
            closed.set()

    run_shell(Settings(), check)
    process.stop.assert_called_once_with()


def test_declining_exit_during_dlx_startup_keeps_provider_ready(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wait_for_prompt = Event()

    def start() -> None:
        assert wait_for_prompt.wait(timeout=5)

    process = Mock(spec=DLXProcess, base_url="http://127.0.0.1:1", token="")
    process.start.side_effect = start
    monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))

    def check(shell: Shell) -> None:
        assert shell.translation.connection_status == "Starting DLX…"
        shell.files.unsaved = True
        try:
            shell.exit_action.trigger()
            assert shell.question
            wait_for_prompt.set()
            qtbot.waitUntil(lambda: shell.translation.connection_status == "DLX ready")
            QTest.qWait(50)
            click(shell, "question_cancel")
            assert shell.window.isVisible() and shell.files.unsaved and not shell.is_closed
            write(shell, "Hello")
            assert item(shell, "translate").isEnabled()
        finally:
            shell.files.unsaved = False
            wait_for_prompt.set()

    run_shell(Settings(), check)
    process.stop.assert_called_once_with()


@pytest.mark.parametrize("external", [False, True], ids=["bundled", "external"])
def test_official_only_without_hotkey_and_switch_to_dlx_fallback(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    vault: Mock,
    external: bool,
) -> None:
    vault.get_password.return_value = "test-key:fx"
    monkeypatch.delenv("DLX_DLX_MODE", raising=False)
    source = tmp_path / "notes.txt"
    source.write_text("File paragraph", encoding="utf-8")
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        '{"provider_mode":"official_only","selection_hotkey":""}', encoding="utf-8"
    )
    official_response = requests.Response()
    official_response.status_code = 200
    official_response._content = (
        b'{"translations":[{"text":"Official result","detected_source_language":"en"}]}'
    )
    official_send = Mock(return_value=official_response)
    monkeypatch.setattr(requests.Session, "send", official_send)
    dlx_send = Mock()
    send = httpx.Client.send

    def record_dlx(client: httpx.Client, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        dlx_send(request.method, request.url.path)
        return send(client, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", record_dlx)
    with fake_dlx([]) as server:
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        process_factory = Mock(return_value=process)
        monkeypatch.setattr(app, "DLXProcess", process_factory)
        monkeypatch.delenv("DLX_DEEPL_API_KEY", raising=False)
        monkeypatch.delenv("DLX_DEEPLX_URL", raising=False)
        if external:
            monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
            monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        settings = Settings.load(settings_path, env_file=None)
        editor_text = "Editor paragraph"
        dlx_key = translation_key(
            "dlx", settings.source_lang, settings.target_lang, settings.formality, editor_text
        )
        TranslationCache(tmp_path / "cache.db").store(
            dlx_key, TranslationResult("Cached DLX result", Language.EN, "dlx")
        )

        def check(shell: Shell) -> None:
            connection = shell.translation
            assert connection.connection_status == "Using the official DeepL API"
            write(shell, editor_text)
            translate(shell, qtbot)
            assert result(shell) == "Official result"
            open_page(shell, "files")
            choose_file(shell, "open_dialog", source)
            qtbot.waitUntil(lambda: connection.can_translate)
            QTest.qWait(50)
            translate(shell, qtbot, "file_translate")
            assert result(shell) == "Official result"
            process_factory.assert_not_called()
            dlx_send.assert_not_called()
            assert official_send.call_count == 2
            assert all(
                request.args[0].url == "https://api-free.deepl.com/v2/translate"
                for request in official_send.call_args_list
            )

            def select_fallback(page: SettingsPage) -> None:
                assert page.values["dlx_mode"] == "official_only"
                page.edit("dlx_mode", "dlx_with_deepl_fallback")

            edit_settings(shell, select_fallback)
            write(shell, "New paragraph")
            qtbot.waitUntil(lambda: connection.can_translate)
            assert connection.connection_status == (
                "Using external DLX server" if external else "DLX ready"
            )
            translate(shell, qtbot)
            assert result(shell) == "[UK] New paragraph"
            assert Settings.load(settings_path, env_file=None).dlx_mode == "dlx_with_deepl_fallback"
            dlx_send.assert_called_once_with("POST", "/translate")
            assert official_send.call_count == 2

        run_shell(settings, check)
        if external:
            process_factory.assert_not_called()
        else:
            process.start.assert_called_once_with()
            process.stop.assert_called_once_with()


def test_explicit_ai_works_in_editor_and_file_without_waiting_for_dlx(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    release_startup = Event()
    process = Mock(spec=DLXProcess)

    def wait_then_fail() -> None:
        assert release_startup.wait(10)
        raise ProviderUnavailableError("scripted startup failure")

    process.start.side_effect = wait_then_fail
    factory = Mock(return_value=process)
    monkeypatch.setattr(app, "DLXProcess", factory)
    file_path = tmp_path / "fixture.txt"
    file_path.write_text("Short file segment", encoding="utf-8")

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "mock-gemini-key"
        return translate_all(request, "AI: ")

    route = gemini_route(respx_mock, "translate").mock(side_effect=respond)

    def check(shell: Shell) -> None:
        try:
            assert shell.translation.connection_status == "Starting DLX…"
            use_ai(shell)
            source = "A" * 1501
            write(shell, source)
            translate(shell, qtbot)
            assert result(shell) == "AI: " + source
            assert shell.diagnostic_provider == "cloud_ai"

            open_page(shell, "files")
            use_ai(shell)
            choose_file(shell, "open_dialog", file_path)
            qtbot.waitUntil(lambda: shell.translation.can_translate)
            QTest.qWait(50)
            translate(shell, qtbot, "file_translate")
            assert result(shell) == "AI: Short file segment"

            hotkey.selection_ready.emit("Selection", None)
            assert shell.popup.view is not None
            popup = shell.popup.view.controller
            assert popup.message.startswith("Waiting for DLX.") and not popup.can_copy
            popup.close()
            qtbot.waitUntil(lambda: shell.popup.view is None)
            assert not release_startup.is_set()
        finally:
            release_startup.set()
            shell.files.unsaved = False

    run_shell(
        Settings.model_validate(
            {
                "gemini_paid_key": "mock-gemini-key",
            }
        ),
        check,
    )
    assert route.call_count == 2
    factory.assert_called_once_with()


def test_mode_is_session_scoped_and_preserves_philology_defaults(
    run_shell: RunShell,
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    settings = Settings(
        dlx_mode="official_only",
        selection_hotkey="",
        stylistic_register=StylisticRegister.ACADEMIC,
        style_context="fixture",
        include_notes=True,
    )
    seen: list[bool] = []

    def check(shell: Shell) -> None:
        names = ("register", "notes", "more")
        controls = [item(shell, f"ai_{name}") for name in names]
        assert not shell.ai_mode
        assert not any(control.isVisible() for control in controls)
        use_ai(shell)
        assert shell.ai_mode
        assert all(control.isVisible() for control in controls)
        assert shell.tools.register == "academic" and shell.tools.include_notes
        # It costs more, so nobody finds it on by surprise.
        assert not shell.tools.deep
        assert shell.tools.style_context == "fixture"
        click(shell, "nav_files")
        # The first start with a style for every page takes the one of the Text page.
        assert shell.tools.register == ("official" if seen else "academic")
        shell.tools.choose_register("official")
        click(shell, "nav_images")
        assert shell.tools.register == "academic"
        # The keys are for every page, also after a visit to one without AI.
        click(shell, "nav_settings")
        assert item(shell, "gemini_free_key").isEnabled()
        click(shell, "nav_text")
        if seen:
            shell.tools.choose_register("literal")
        seen.append(True)

    settings.save(path)
    run_shell(settings, check)
    assert "ai_mode" not in json.loads(path.read_text(encoding="utf-8"))
    run_shell(Settings.load(path, env_file=None), check)
    # What the Text page chose later stays there.
    kept = Settings.load(path, env_file=None)
    assert kept.stylistic_register == "literal"
    assert kept.image_style is not None and kept.image_style.style == "academic"


def test_the_switch_sends_nothing_while_typing_is_on(
    run_shell: RunShell,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock: respx.MockRouter,
) -> None:
    gemini = gemini_route(respx_mock, "translate").mock(side_effect=translate_all)
    sent: list[list[str]] = []

    def answer(texts: list[str], step: str) -> str:
        sent.append(texts)
        return step

    def check(shell: Shell) -> None:
        qtbot.waitUntil(lambda: shell.tray.selection_status == "DLX ready")
        use_ai(shell)
        write(shell, "Draft")
        use_ai(shell, False)
        # Longer than the pause in typing that starts a translation.
        qtbot.wait(1_200)
        assert not sent and shell.automatic.state == "outdated"
        write(shell, "Draft two")
        qtbot.waitUntil(lambda: result(shell) == "[UK] Draft two")

    with fake_dlx([]) as server:
        server.on_request = answer
        respx_mock.post(f"{server.url}/translate").pass_through()
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))
        run_shell(
            Settings.model_validate({"gemini_paid_key": "x", "translate_while_typing": True}), check
        )
    assert sent == [["Draft two"]] and not gemini.called


def test_disabled_ai_sends_nothing_and_keeps_saved_data(
    respx_mock: respx.MockRouter,
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    tmp_path: Path,
    vault: Mock,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "AI_AVAILABLE", False)
    path = tmp_path / "settings.json"
    preferences = {
        "settings_version": 3,
        "stylistic_register": "literary",
        "style_context": "A synthetic hint",
        "include_notes": True,
        "ui_language": "en",
    }
    # The address of the server that 3.1.0 used stands in old files.
    old = {"cloud_url": "https://cloud.example/", "cloud_cache_epoch": "0123456789ab"}
    # The careful mode is not kept any more.
    old["analysis_tier"] = "deep"
    path.write_text(json.dumps(preferences | old), encoding="utf-8")
    vault.get_password.side_effect = lambda _service, name: (
        "saved-key" if name == "gemini_free_key" else None
    )
    annotations = TranslationAnnotations(
        StylisticRegister.LITERARY,
        (
            SegmentAnnotation(
                0, 0, ("cloud_ai",), (), (PhilologicalNote(NoteKind.IDIOM, "Synthetic note"),)
            ),
        ),
    )
    history = HistoryStore(tmp_path / "history.sqlite3", 500)
    history.add(
        source_lang=Language.EN,
        target_lang=Language.UK,
        source_text="Annotated input",
        target_text="Annotated result",
        provider="cloud_ai",
        annotations=annotations,
    )
    glossary = GlossaryStore(tmp_path / "glossaries.sqlite3")
    terms = (GlossaryEntry("ledger", "register"),)
    saved = glossary.save(Glossary("Saved", Language.EN, Language.UK), terms)
    assert saved.id is not None
    outside = respx_mock.route(host__regex=r"^(?!127\.0\.0\.1$)")
    shell_of: list[Shell] = []

    def edit(page: SettingsPage) -> None:
        fields = [item(shell_of[0], name) for name in ("gemini_free_key", "check_gemini")]
        assert fields[0].property("text") == "saved-key"
        assert not any(field.isEnabled() for field in fields)
        # Checking the DeepL key must not enable the Gemini fields when it finishes.
        controller = page.controller
        controller._start(lambda: None, controller._key_checked)
        qtbot.waitUntil(lambda: not controller.is_busy)
        assert not any(field.isEnabled() for field in fields)
        controller.check_gemini()
        assert not controller.is_busy
        page.edit("retries", "1")

    def check(shell: Shell) -> None:
        def ai_is_disabled() -> bool:
            return not item(shell, "ai_switch").isVisible() and not shell.ai_mode

        shell_of.append(shell)
        assert ai_is_disabled()
        write(shell, "Hello")
        click(shell, "translate")
        assert ai_is_disabled()
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert result(shell) == "[UK] Hello"
        assert ai_is_disabled()

        hotkey.selection_ready.emit("Selected text", None)
        assert shell.popup.view is not None
        popup = shell.popup.view.controller
        assert not popup.offers_ai
        qtbot.waitUntil(lambda: popup.can_copy)
        popup.close()
        qtbot.waitUntil(lambda: shell.popup.view is None)

        edit_settings(shell, edit)
        assert ai_is_disabled()
        shell.history.opened.emit(history.search("Annotated")[0])
        assert item(shell, "notes_list").isVisible() and shell.notes.annotations == annotations

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        respx_mock.route(host="127.0.0.1").pass_through()
        run_shell(Settings.load(path, env_file=None, migrate=True), check)

    assert not outside.called
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["retries"] == 1
    assert {name: after[name] for name in preferences} == preferences
    assert not old.keys() & after.keys()
    assert not vault._set_password.called and not vault.set_password.called
    assert not vault.delete_password.called
    assert glossary.list() == (saved,) and glossary.entries(saved.id) == terms


@pytest.mark.parametrize("ai_enabled", [False, True])
def test_v2_profile_keeps_history_glossary_and_credentials_at_startup(
    run_shell: RunShell,
    tmp_path: Path,
    vault: Mock,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    ai_enabled: bool,
) -> None:
    monkeypatch.setattr(config, "AI_AVAILABLE", ai_enabled)
    path = tmp_path / "settings.json"
    path.write_text(
        '{"settings_version": 2, "provider_mode": "cloud_only", '
        '"cloud_url": "https://cloud.example/", "hybrid_dlx_threshold": 300}',
        encoding="utf-8",
    )
    vault.get_password.side_effect = ["legacy-key:fx", "free-key", "paid-key"]
    history = HistoryStore(tmp_path / "history.sqlite3", 500)
    history.add(
        source_lang=Language.EN,
        target_lang=Language.UK,
        source_text="Historical input",
        target_text="Historical result",
        provider="dlx",
    )
    glossary = GlossaryStore(tmp_path / "glossaries.sqlite3")
    terms = (GlossaryEntry("ledger", "register"),)
    saved = glossary.save(Glossary("History", Language.EN, Language.UK), terms)
    assert saved.id is not None
    cloud = gemini_route(respx_mock, "translate")

    with fake_dlx(["ok"]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        respx_mock.post(f"{server.url}/translate").pass_through()

        def check(shell: Shell) -> None:
            assert not shell.ai_mode and not item(shell, "ai_register").isVisible()
            source = "Long source " * 135
            write(shell, source)
            translate(shell, qtbot)
            assert result(shell).startswith("[UK] Long source")
            assert not cloud.called

        run_shell(Settings.load(path, env_file=None, migrate=True), check)

    (created, existing) = history.list()
    assert created.provider == "dlx" and existing.target_text == "Historical result"
    assert glossary.list() == (saved,)
    assert glossary.entries(saved.id) == terms
    assert vault.get_password.call_args_list == [
        call("DLX Tray", "deepl_api_key"),
        call("DLX Tray Gemini free", "gemini_free_key"),
        call("DLX Tray Gemini paid", "gemini_paid_key"),
    ]
    assert not vault._set_password.called and not vault.delete_password.called
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated["settings_version"] == 3 and migrated["dlx_mode"] == "dlx_with_deepl_fallback"
    assert "provider_mode" not in migrated and "hybrid_dlx_threshold" not in migrated


def test_gemini_keys_are_checked_and_stored_outside_settings_json(
    run_shell: RunShell,
    qtbot: QtBot,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    vault: Mock,
) -> None:
    vault._read_credential.return_value = None
    model = respx_mock.get(MODEL_URL).respond(200, json={"name": "models/gemini-helium"})
    translated = gemini_route(respx_mock, "translate").mock(side_effect=translate_all)

    def edit(page: SettingsPage) -> None:
        page.edit("gemini_free_key", "free-fixture")
        page.edit("gemini_paid_key", "paid-fixture")
        page.check_gemini()
        qtbot.waitUntil(lambda: "accepted the paid key" in page.gemini_message)

    def check(shell: Shell) -> None:
        use_ai(shell)
        assert shell.translation.connection_status == "Add a Gemini key in Settings"
        edit_settings(shell, edit)
        assert shell.translation.connection_status == "AI is ready"
        write(shell, "Immediately use new settings")
        translate(shell, qtbot)
        assert result(shell) == "Translated Immediately use new settings"

    run_shell(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    assert [item.request.headers["x-goog-api-key"] for item in model.calls] == [
        "free-fixture",
        "paid-fixture",
    ]
    assert translated.calls.last.request.headers["x-goog-api-key"] == "free-fixture"
    assert vault._set_password.call_args_list == [
        call("DLX Tray Gemini free", "gemini_free_key", "free-fixture"),
        call("DLX Tray Gemini paid", "gemini_paid_key", "paid-fixture"),
    ]
    assert "fixture" not in (tmp_path / "settings.json").read_text(encoding="utf-8")


def test_an_unreadable_key_is_named_and_comes_back(
    run_shell: RunShell, vault: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    stored = {"gemini_free_key": "free-fixture"}
    broken = True

    def read(_service: str, name: str) -> str | None:
        if broken and name == "gemini_free_key":
            raise KeyringError("scripted vault failure")
        return stored.get(name)

    vault.get_password.side_effect = read

    def check(shell: Shell) -> None:
        nonlocal broken
        use_ai(shell)
        assert shell.translation.connection_status == "The stored key could not be read"
        assert shell.ai_problem["title"] == "The Gemini key could not be read"
        open_page(shell, "settings")
        page = shell.settings
        assert page.gemini_message.startswith("Windows did not hand out the stored key.")
        assert item(shell, "gemini_free_key").property("placeholderText") == "Could not be read"
        assert not item(shell, "gemini_paid_key").property("placeholderText")
        # Saving something else must not remove the key.
        page.edit("history_limit", "70")
        page.save()
        assert not page.dirty and page.unreadable_keys == ["gemini_free_key"]
        vault.delete_password.assert_not_called()
        broken = False
        open_page(shell, "text")
        open_page(shell, "settings")
        assert page.gemini_message == "" and page.unreadable_keys == []
        assert page.values["gemini_free_key"] == "free-fixture"
        assert shell.translation.connection_status == "AI is ready"

    run_shell(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    assert "Keys at the start: DeepL none, free Gemini unreadable, paid Gemini none" in caplog.text
    assert "fixture" not in caplog.text


def test_a_failed_save_keeps_the_new_key_in_place_of_an_unreadable_one(
    run_shell: RunShell, vault: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault.get_password.side_effect = KeyringError("scripted vault failure")
    vault._read_credential.return_value = None

    def fail_save(*_args: object, **_kwargs: object) -> None:
        raise OSError("scripted preferences failure")

    monkeypatch.setattr(Settings, "save", fail_save)

    def edit(page: SettingsPage) -> None:
        page.edit("gemini_free_key", "new-free")
        page.save()
        assert page.message == "Could not save settings or restore the previous Gemini keys."

    def check(shell: Shell) -> None:
        assert shell.translation.connection_status == "The stored key could not be read"
        edit_settings(shell, edit, save=False)

    run_shell(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    vault._set_password.assert_called_once()
    vault.delete_password.assert_not_called()


@pytest.mark.usefixtures("dlx_process")
def test_the_same_key_twice_counts_as_paid(
    run_shell: RunShell, qtbot: QtBot, respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    gemini_route(respx_mock, "translate").mock(side_effect=translate_all)

    def check(shell: Shell) -> None:
        use_ai(shell)
        write(shell, "Source")
        translate(shell, qtbot)

    same = {"gemini_free_key": "same", "gemini_paid_key": "same"}
    run_shell(Settings.model_validate(same | {"dlx_mode": "official_only"}), check)
    found = GeminiUsage(tmp_path / "gemini-usage.sqlite3").summary({"free": "same", "paid": "same"})
    assert (found["free"].requests_month, found["paid"].requests_month) == (0, 1)


@pytest.mark.parametrize("failure", ["vault", "preferences", "restore"])
def test_failed_change_of_gemini_keys_keeps_the_previous_one(
    failure: str,
    run_shell: RunShell,
    qtbot: QtBot,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    vault: Mock,
) -> None:
    vault.get_password.side_effect = lambda _service, name: {
        "gemini_free_key": "old-free",
        "gemini_paid_key": "old-paid",
    }.get(name)
    vault._read_credential.side_effect = lambda service: {
        "UserName": f"gemini_{service.split()[-1]}_key"
    }

    def fail_save(*_args: object, **_kwargs: object) -> None:
        raise OSError("scripted preferences failure")

    def store(_service: str, _name: str, key: str) -> None:
        if key == {"vault": "new-paid", "restore": "old-free"}.get(failure):
            raise KeyringError("scripted vault failure")

    vault._set_password.side_effect = store
    expected = "Could not update the stored Gemini keys."
    if failure != "vault":
        monkeypatch.setattr(Settings, "save", fail_save)
        expected = "Could not save settings."
    if failure == "restore":
        expected = "Could not save settings or restore the previous Gemini keys."
    route = gemini_route(respx_mock, "translate").mock(side_effect=translate_all)

    def edit(page: SettingsPage) -> None:
        page.edit("gemini_free_key", "new-free")
        page.edit("gemini_paid_key", "new-paid")
        page.save()
        assert page.dirty and page.message == expected

    def check(shell: Shell) -> None:
        use_ai(shell)
        edit_settings(shell, edit, save=False)
        write(shell, "Source")
        translate(shell, qtbot)
        assert result(shell) == "Translated Source"

    run_shell(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    assert route.calls.last.request.headers["x-goog-api-key"] == "old-free"
    stored = [item.args[2] for item in vault._set_password.call_args_list]
    # Every key that was replaced goes back, also after one of them fails.
    assert stored == ["new-free", "new-paid", "old-free"] + ["old-paid"] * (failure != "vault")


def test_dlx_only_uses_bundled_connection_without_official_fallback(
    run_shell: RunShell,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    vault: Mock,
) -> None:
    vault.get_password.return_value = "test-key:fx"
    official_send = Mock()
    monkeypatch.setattr(requests.Session, "send", official_send)
    with fake_dlx([]) as server:
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))

        def check(shell: Shell) -> None:
            write(shell, "DLX only")
            qtbot.waitUntil(item(shell, "translate").isEnabled)
            assert shell.translation.job is not None
            assert isinstance(shell.translation.job.translator, deeplx.DeeplxTranslator)
            translate(shell, qtbot)
            assert result(shell) == "[UK] DLX only"

        run_shell(Settings(dlx_mode="dlx_only"), check)
        process.start.assert_called_once()
    official_send.assert_not_called()


def test_official_only_missing_key_opens_settings_before_translation(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    vault: Mock,
) -> None:
    process = Mock()
    monkeypatch.setattr(app, "DLXProcess", process)
    official_response = requests.Response()
    official_response.status_code = 200
    official_response._content = (
        b'{"translations":[{"text":"Official result","detected_source_language":"en"}]}'
    )
    official_send = Mock(return_value=official_response)
    monkeypatch.setattr(requests.Session, "send", official_send)
    vault._read_credential.return_value = None

    def check(shell: Shell) -> None:
        assert shell.translation.connection_status == "Add a DeepL API key in Settings"
        write(shell, "Editor paragraph")
        click(shell, "translate")
        QTest.qWait(50)
        assert item(shell, "api_key").hasActiveFocus()
        official_send.assert_not_called()
        shell.settings.edit("api_key", "test-key:fx")
        click(shell, "settings_save")
        assert not shell.settings.dirty
        assert shell.translation.connection_status == "Using the official DeepL API"
        official_send.assert_not_called()
        open_page(shell, "text")
        translate(shell, qtbot)
        assert result(shell) == "Official result"

    run_shell(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    vault._set_password.assert_called_once_with("DLX Tray", "deepl_api_key", "test-key:fx")
    official_send.assert_called_once()
    process.assert_not_called()


def test_history_records_prunes_searches_and_reopens_translations(
    run_shell: RunShell,
    qtbot: QtBot,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    fixture_text: Callable[[str], str],
) -> None:
    source_file = tmp_path / "notes.txt"
    file_text = fixture_text("uk_article.txt")
    source_file.write_text(file_text, encoding="utf-8", newline="")
    path = tmp_path / "history.sqlite3"

    def check(shell: Shell) -> None:
        assert not path.exists()
        for text in ("Oldest message", "Вітаю зі Львова"):
            write(shell, text)
            translate(shell, qtbot)

        open_page(shell, "files")
        choose_file(shell, "open_dialog", source_file)
        qtbot.waitUntil(lambda: shell.translation.can_translate)
        QTest.qWait(50)
        translate(shell, qtbot, "file_translate")
        saved = HistoryStore(path, 2).list()
        assert len(saved) == 2
        file_entry, text_entry = saved
        assert file_entry.file_name == source_file.name
        assert file_entry.source_text == file_text
        assert file_entry.target_text.strip() == result(shell).strip()
        assert text_entry.source_text == "Вітаю зі Львова"
        assert text_entry.target_text == "[EN] Вітаю зі Львова"
        assert text_entry.provider == "dlx"

        edit_settings(shell, lambda page: page.edit("history_enabled", False))
        shell.translation.choose_target(Language.DE.value)
        write(shell, "Do not record this")
        translate(shell, qtbot)
        assert HistoryStore(path, 2).list() == saved

        history = shell.history
        open_page(shell, "history")
        qtbot.waitUntil(lambda: history.count == 2)
        assert source_file.name in item(shell, "history_heading").property("text")
        QTest.qWait(50)
        click(shell, "history_delete")
        qtbot.waitUntil(lambda: history.count == 1)
        history.search("відсутній текст")
        qtbot.waitUntil(lambda: history.message == "No matching translations.")
        history.search(text_entry.source_text.upper())
        qtbot.waitUntil(lambda: history.count == 1)
        QTest.qWait(50)
        click(shell, "history_open")
        assert shell.selected_languages == (Language.UK, Language.EN)
        assert document_text(shell.translation.source_document) == text_entry.source_text
        assert result(shell) == text_entry.target_text
        assert HistoryStore(path, 2).list() == [text_entry]

    with fake_dlx([]) as server:
        settings = Settings.model_validate(
            {
                "deeplx_url": server.url,
                "deeplx_token": server.token,
                "history_limit": 2,
                "source_lang": Language.UK,
                "target_lang": Language.EN,
                "request_delay": 0,
            }
        )
        run_shell(settings, check)


def test_theme_applies_on_startup_and_after_saving(
    run_shell: RunShell,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    hints = qapp.styleHints()
    set_scheme = Mock()
    monkeypatch.setattr(hints, "setColorScheme", set_scheme)
    path = tmp_path / "settings.json"

    def check(shell: Shell) -> None:
        set_scheme.assert_called_once_with(Qt.ColorScheme.Light)
        edit_settings(shell, lambda page: page.edit("theme", "dark"), save=False)
        set_scheme.assert_called_once_with(Qt.ColorScheme.Light)

        edit_settings(shell, lambda page: page.edit("theme", "dark"))
        set_scheme.assert_called_with(Qt.ColorScheme.Dark)
        assert Settings.load(path, env_file=None).theme == "dark"

        edit_settings(shell, lambda page: page.edit("theme", "system"))
        assert set_scheme.call_args_list == [
            call(Qt.ColorScheme.Light),
            call(Qt.ColorScheme.Dark),
            call(Qt.ColorScheme.Unknown),
        ]
        assert Settings.load(path, env_file=None).theme == "system"

    with fake_dlx([]) as server:
        initial = Settings.model_validate(
            {"theme": "light", "deeplx_url": server.url, "deeplx_token": server.token}
        )
        run_shell(initial, check)


def test_settings_save_applies_to_next_job_and_reloads(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    fixture_text: Callable[[str], str],
    vault: Mock,
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(fallback, "monotonic", lambda: 100.0)
    vault._read_credential.return_value = None
    official = Mock(spec=app.DeepLOfficialTranslator, name="official")
    official.name = "deepl"

    def official_answer(
        texts: list[str], *_args: object, dispatch: RequestDispatch
    ) -> list[TranslationResult]:
        dispatch.on_start()
        return [TranslationResult(text, Language.EN, "deepl") for text in texts]

    official.translate.side_effect = official_answer
    rotated_official = Mock(spec=app.DeepLOfficialTranslator)
    rotated_official.name = "deepl"
    rotated_official.translate.side_effect = official.translate.side_effect
    official_factory = Mock(side_effect=[official, rotated_official])
    monkeypatch.setattr(app, "DeepLOfficialTranslator", official_factory)
    now = 100.0
    monkeypatch.setattr("dlx_tray.providers.deeplx.monotonic", lambda: now)
    monkeypatch.setattr("dlx_tray.providers.fallback.monotonic", lambda: now)
    job_factory = Mock(wraps=app.TranslationJob)
    monkeypatch.setattr(app, "TranslationJob", job_factory)
    source = paragraphs(fixture_text("en_article.txt"))[1].text[:240]
    path = tmp_path / "settings.json"

    def edit(page: SettingsPage) -> None:
        assert not page.can_edit_formality
        page.edit("api_key", "saved-key:fx")
        page.choose_formality(Formality.PREFER_MORE.value)
        page.edit("chunk_size", 200)
        page.edit("request_delay", 0)
        page.edit("dlx_concurrency", 1)
        page.edit("retries", 0)
        page.edit("theme", "dark")
        page.edit("ui_language", "uk")
        page.edit("history_limit", 125)
        page.edit("history_enabled", False)

    def check(shell: Shell) -> None:
        nonlocal now
        write(shell, source)
        assert shell.translation._pieces == 1
        edit_settings(shell, edit)
        assert shell.translation._pieces == 2
        job_arguments = job_factory.call_args.kwargs
        assert job_arguments["max_units"] == 200
        assert job_arguments["request_delay"] == 0
        assert job_arguments["concurrency"] == 1
        assert job_arguments["retry_policy"].max_attempts == 1
        translate(shell, qtbot)
        assert result(shell) == source
        official.translate.assert_called_once()
        texts, _, _, formality = official.translate.call_args.args
        assert len(texts) == 2 and all(len(text) <= 200 for text in texts)
        assert formality == Formality.PREFER_MORE

        assert "saved-key" not in path.read_text(encoding="utf-8")
        persisted = Settings.load(path, env_file=None)
        assert persisted.chunk_size == 200
        assert persisted.request_delay == 0
        assert persisted.dlx_concurrency == 1
        assert persisted.retries == 0
        assert persisted.formality == Formality.PREFER_MORE
        assert persisted.theme == "dark"
        assert persisted.ui_language == "uk"
        assert not persisted.history_enabled
        assert persisted.history_limit == 125

        def rotate(page: SettingsPage) -> None:
            assert page.values["api_key"] == "saved-key:fx"
            page.edit("api_key", "rotated-key:fx")

        edit_settings(shell, rotate)
        official.close.assert_called_once_with()
        translate(shell, qtbot)
        assert result(shell) == source
        rotated_official.translate.assert_called_once()
        assert rotated_official.translate.call_args.args[0] == texts

        def clear(page: SettingsPage) -> None:
            assert page.values["api_key"] == "rotated-key:fx"
            page.edit("api_key", "")

        edit_settings(shell, clear)
        rotated_official.close.assert_called_once_with()
        now += 15.0
        translate(shell, qtbot)
        assert result(shell).startswith("[UK]")
        official.translate.assert_called_once()

    with fake_dlx(["429"]) as server:
        settings = Settings.model_validate(
            {
                "deeplx_url": server.url,
                "deeplx_token": server.token,
                "request_delay": 2.5,
                "cache_enabled": False,
            }
        )
        run_shell(settings, check)

    assert vault._set_password.call_args_list == [
        call("DLX Tray", "deepl_api_key", "saved-key:fx"),
        call("DLX Tray", "deepl_api_key", "rotated-key:fx"),
    ]
    vault.delete_password.assert_called_once_with("DLX Tray", "deepl_api_key")
    assert official_factory.call_args_list == [
        call("saved-key:fx", diagnostics=ANY),
        call("rotated-key:fx", diagnostics=ANY),
    ]


@pytest.mark.parametrize("settings_fail", [True, False], ids=["json", "credential-manager"])
def test_settings_save_reports_storage_failures(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    settings_fail: bool,
) -> None:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    write_key = Mock(side_effect=KeyringError("store unavailable"))
    monkeypatch.setattr(app, "set_deepl_api_key", write_key)
    if settings_fail:
        monkeypatch.setattr(Settings, "save", Mock(side_effect=OSError("file unavailable")))

    def edit(page: SettingsPage) -> None:
        page.edit("chunk_size", 200)
        page.edit("api_key", "test-key")
        page.save()
        assert page.dirty
        assert page.message == (
            "Could not save settings."
            if settings_fail
            else "Preferences saved. Could not update the stored API key."
        )

    def check(shell: Shell) -> None:
        write(shell, "a" * 201)
        edit_settings(shell, edit, save=False)
        translate(shell, qtbot)

    with fake_dlx([]) as server:
        requests_sent = Mock(side_effect=lambda _texts, step: step)
        server.on_request = requests_sent
        settings = Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token})
        run_shell(settings, check)
        requests_sent.assert_called_once_with(
            ["a" * 201] if settings_fail else ["a" * 200, "a"], "ok"
        )

    if settings_fail:
        write_key.assert_not_called()
    else:
        write_key.assert_called_once_with("test-key")
        assert Settings.load(tmp_path / "settings.json", env_file=None).chunk_size == 200


def test_dlx_streams_only_the_contiguous_prefix_with_two_workers(
    run_shell: RunShell,
    qtbot: QtBot,
    fake_dlx: FakeDLXFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_started, release_first, third_started = Event(), Event(), Event()
    # Two of these exceed one request, so each paragraph is sent alone.
    first, second, third = (letter * 751 for letter in "abc")
    starts: list[float] = []
    received: list[str] = []
    delay = 0.15
    send = httpx.Client.send

    def record_start(client: httpx.Client, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        starts.append(monotonic())
        return send(client, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", record_start)

    def receive(texts: list[str], step: str) -> str:
        (text,) = texts
        received.append(text)
        if text == first:
            first_started.set()
            assert release_first.wait(5)
        elif text == third:
            third_started.set()
        return step

    def check(shell: Shell) -> None:
        write(shell, f"{first}\n\n{second}\n\n{third}")
        click(shell, "translate")
        try:
            qtbot.waitUntil(first_started.is_set)
            qtbot.waitUntil(third_started.is_set)
            assert result(shell) == ""
            assert item(shell, "progress").property("value") == 0
        finally:
            release_first.set()
        qtbot.waitUntil(item(shell, "translate").isEnabled)
        expected = f"[UK] {first}\n\n[UK] {second}\n\n[UK] {third}"
        assert result(shell) == expected
        assert shell.operations.value == shell.operations.maximum == 3

    with fake_dlx([]) as server:
        server.on_request = receive
        run_shell(
            Settings.model_validate(
                {"deeplx_url": server.url, "deeplx_token": server.token, "request_delay": delay}
            ),
            check,
        )
    assert sorted(received) == sorted([first, second, third])
    assert len(starts) == 3
    # A busy machine can delay a thread between its reserved start and this measurement.
    assert all(later - earlier >= delay - 0.05 for earlier, later in pairwise(starts))


def test_cache_reopens_and_can_be_disabled_and_cleared_from_settings(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    fixture_text: Callable[[str], str],
) -> None:
    # Two of these exceed one request, so each paragraph is sent alone.
    source = "\n\n".join(
        " ".join([piece.text] * 8)[:800].strip()
        for piece in paragraphs(fixture_text("en_article.txt"))[1:3]
    )
    now = 100.0
    monkeypatch.setattr(deeplx, "monotonic", lambda: now)

    def advance(seconds: float, cancel: Event) -> bool:
        nonlocal now
        now += seconds
        return not cancel.is_set()

    waits = Mock(side_effect=advance)
    monkeypatch.setattr(app, "event_sleep", waits)
    translated: list[str] = []

    def translated_text(shell: Shell, text: str) -> str:
        write(shell, text)
        translate(shell, qtbot)
        return result(shell)

    def cold(shell: Shell) -> None:
        translated.append(translated_text(shell, source))
        assert translated[0].startswith("[UK] ")

    with fake_dlx(["reverse", "reverse"]) as server:
        requests_sent = Mock(wraps=server.next_step)
        monkeypatch.setattr(server, "next_step", requests_sent)
        settings = Settings.model_validate(
            {"deeplx_url": server.url, "deeplx_token": server.token, "request_delay": 2.5}
        )
        run_shell(settings, cold)
        assert requests_sent.call_count == 2
        assert waits.call_count == 1

        def reopened(shell: Shell) -> None:
            assert translated_text(shell, source) == translated[0]
            assert requests_sent.call_count == 2
            assert waits.call_count == 1

            edit_settings(shell, lambda page: page.edit("cache_enabled", False))
            assert translated_text(shell, source) != translated[0]
            assert requests_sent.call_count == 4
            assert not Settings.load(tmp_path / "settings.json", env_file=None).cache_enabled
            edit_settings(shell, lambda page: page.edit("cache_enabled", True))
            assert translated_text(shell, source) == translated[0]
            assert requests_sent.call_count == 4

            def clear(page: SettingsPage) -> None:
                page.ask_to_clear_cache()
                QTest.qWait(50)
                click(shell, "question_accept")
                qtbot.waitUntil(lambda: page.message == "Translation cache cleared.")

            edit_settings(shell, clear, save=False)
            assert translated_text(shell, source) != translated[0]
            assert requests_sent.call_count == 6

        run_shell(settings, reopened)
