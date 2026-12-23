"""Exercise startup and shutdown through the application event loop."""

import json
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
from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QShortcut, QTextCursor
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
)
from pytestqt.qtbot import QtBot
from tests.conftest import REAL_APP_DATA_DIR
from tests.fakes.fake_dlx import FakeDLXFactory, running_fake_dlx

from dlx_tray import app, config, secrets
from dlx_tray.config import Settings, Theme, UiLanguage
from dlx_tray.core.chunker import paragraphs
from dlx_tray.core.models import (
    AnalysisTier,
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
from dlx_tray.services.cache import TranslationCache, translation_key
from dlx_tray.services.deeplx_process import DLXProcess
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.about_dialog import AboutDialog
from dlx_tray.ui.error_dialog import ErrorDialog
from dlx_tray.ui.glossary_dialog import DocumentTermReview
from dlx_tray.ui.history_dialog import HistoryDialog
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.main_window import MainWindow
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.selection_popup import SelectionPopup
from dlx_tray.ui.settings_dialog import SettingsDialog


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Mock:
    vault = Mock()
    vault.get_password.return_value = None
    monkeypatch.setattr(secrets, "_credential_manager", lambda: nullcontext(vault))
    return vault


@pytest.fixture
def run_window(
    qapp: QApplication, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, vault: Mock, tmp_path: Path
) -> Callable[[Settings, Callable[[MainWindow, QLabel], None]], None]:
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    for name in ("DLX_SOURCE_LANG", "DLX_TARGET_LANG", "DLX_WINDOW_GEOMETRY", "DLX_THEME"):
        monkeypatch.delenv(name, raising=False)

    def run(settings: Settings, check: Callable[[MainWindow, QLabel], None]) -> None:
        windows: list[MainWindow] = []

        class StartupWindow(MainWindow):
            def show(self) -> None:
                windows.append(self)
                qtbot.addWidget(self)
                super().show()

        monkeypatch.setattr(app, "MainWindow", StartupWindow)

        def check_and_close() -> None:
            window = windows[0]
            try:
                status = window.findChild(QLabel, "dlx_status")
                assert status is not None
                assert status.isVisible()
                check(window, status)
            finally:
                if window.isVisible():
                    window.close()

        QTimer.singleShot(0, check_and_close)
        with ExitStack() as stack:
            assert app._run_window(qapp, settings, stack) == 0

    return run


def test_selection_translates_in_a_popup_and_keeps_main_window_text(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    hotkey = SelectionHotkey()
    monkeypatch.setattr(app, "SelectionHotkey", lambda _window: hotkey)

    def check(window: MainWindow, _status: QLabel) -> None:
        window.source_editor.setPlainText("Main window draft")
        hotkey.selection_ready.emit("Text from another application")
        popup = window.findChild(SelectionPopup)
        assert popup is not None and popup.isVisible()
        qtbot.waitUntil(popup.copy_button.isEnabled)
        assert popup.preview.toPlainText() == "[UK] Text from another application"
        assert window.source_editor.toPlainText() == "Main window draft"
        assert not window.result_editor.toPlainText()
        assert HistoryStore(tmp_path / "history.sqlite3", 500).search("another application")
        with qtbot.waitSignal(popup.finished):
            popup.close()

    with fake_dlx(["ok"]) as server:
        run_window(
            Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token}),
            check,
        )


@pytest.mark.usefixtures("ai_available")
@respx.mock
def test_ai_editor_translation_applies_reviewed_terms(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None], qtbot: QtBot
) -> None:
    extraction = respx.post("https://cloud.example/v1/extract-terms").respond(
        json={
            "terms": [
                {"source_term": "tide", "target_term": "suggestion", "category": "term", "count": 2}
            ]
        }
    )
    translation = respx.post("https://cloud.example/v1/translate").respond(
        json={"segments": [{"index": 0, "text": "translated"}, {"index": 1, "text": "second"}]}
    )

    def check(window: MainWindow, _status: QLabel) -> None:
        window.ai_button.click()
        text = "Tide" + " water" * 260 + "\n\ntide again"
        window.source_editor.setPlainText(text)
        assert window.extract_terms_action.isEnabled()
        window.extract_terms_action.trigger()

        def review_open() -> bool:
            dialog = window.findChild(DocumentTermReview)
            return dialog is not None and dialog.isVisible()

        qtbot.waitUntil(review_open)
        dialog = window.findChild(DocumentTermReview)
        assert dialog is not None and not translation.called
        table = dialog.findChild(QTableWidget)
        assert table is not None
        equivalent = table.item(0, 1)
        assert equivalent is not None
        equivalent.setText("reviewed")
        dialog.accept()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "translated\n\nsecond"

    settings = Settings.model_validate(
        {
            "deeplx_url": "http://127.0.0.1:1",
            "cloud_url": "https://cloud.example",
            "cloud_api_token": "fixture",
            "term_extraction_budget": 40,
            "request_delay": 0,
        }
    )
    run_window(settings, check)
    passages = json.loads(extraction.calls.last.request.content)["segments"]
    assert 0 < sum(map(len, passages)) <= 40
    assert passages[0].startswith("Tide") and passages[-1] == "tide again"
    assert json.loads(translation.calls.last.request.content)["glossary"] == [
        {"source_term": "tide", "target_term": "reviewed", "priority": 0}
    ]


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
        qml: bool,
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
        qml: bool,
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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def copy(dialog: AboutDialog | ErrorDialog) -> str:
        clipboard.clear()
        dialog.diagnostics_button.click()
        qtbot.waitUntil(lambda: clipboard.text().startswith("## DLX Tray diagnostics"))
        assert QApplication.activeModalWidget() is dialog
        assert dialog.diagnostics_feedback.text() == "Diagnostics copied."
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

    def check(window: MainWindow, _status: QLabel) -> None:
        source_text = f"{source_marker} {'a' * 740}\n\n{source_marker} {'b' * 740}"
        window.source_editor.setPlainText(source_text)
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert translated_marker in window.result_editor.toPlainText()

        def check_about() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, AboutDialog)
            try:
                report = copy(dialog)
                assert "Active provider: DeepL API" in report
                assert "HTTP 200, Retry-After unknown" in report
                assert "HTTP 429, Retry-After 9 s, DLX cache header: unknown" in report
                assert "Request pacing wait:" in report
            finally:
                dialog.reject()

        QTimer.singleShot(0, check_about)
        window.about_action.trigger()

        window.source_editor.setPlainText(source_marker)
        window.translate_button.click()
        qtbot.waitUntil(lambda: isinstance(QApplication.activeModalWidget(), ErrorDialog))
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, ErrorDialog)
        assert dialog.heading.text() == "Translation failed in paragraph 1 of 1."
        assert "HTTP 403" in copy(dialog)
        dialog.cancel_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert send.call_count == 2

    try:
        with running_fake_dlx(["ok", "429-retry-after"], token=token_marker) as server:
            monkeypatch.setenv("DLX_DEEPLX_URL", f"{server.url}?trace={query_marker}")
            monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
            monkeypatch.setenv("DLX_DEEPL_API_KEY", key_marker)
            monkeypatch.setenv("DLX_CHUNK_SIZE", "751")
            monkeypatch.setenv("DLX_REQUEST_DELAY", "0.2")
            monkeypatch.setenv("DLX_RETRIES", "0")
            run_window(Settings.load(env_file=None), check)
    finally:
        clipboard.setText(previous_clipboard)


def test_copy_translation_timing_after_a_cache_hit_and_retry(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def check(window: MainWindow, _status: QLabel) -> None:
        for text in (warm, f"{warm}\n\n{cold}"):
            window.source_editor.setPlainText(text)
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled, timeout=7000)
        assert window.result_editor.toPlainText() == f"[UK] {warm}\n\n[UK] {cold}"

        def check_about() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, AboutDialog)
            try:
                clipboard.clear()
                dialog.diagnostics_button.click()
                qtbot.waitUntil(lambda: clipboard.text().startswith("## DLX Tray diagnostics"))
                report = clipboard.text()
                assert "Concurrency: 2 (worker limit)" in report
                assert "Effective request delay: 0.05 s" in report
                assert "Cache hits/misses (local segments, session): 1/2" in report
                retry = re.search(
                    r"Retry waits \(session\): 1, (\d+\.\d{3}) s total elapsed", report
                )
                assert retry is not None and float(retry[1]) >= 1.5
                assert "- Local segment cache: hit" in report
                assert "- Local segment cache: miss" in report
                assert re.search(r"dlx, \d+\.\d{3} s, HTTP 503", report)
                assert "HTTP 200, Retry-After unknown, DLX cache header: hit" in report
                source, target = window.selected_languages
                key = translation_key("dlx", source, target, Formality.DEFAULT, warm).hex()
                assert all(secret not in report for secret in (warm, cold, token, key))
            finally:
                dialog.reject()

        QTimer.singleShot(0, check_about)
        window.about_action.trigger()

    try:
        with running_fake_dlx(["ok", "503", "ok-cache-hit"], token=token) as server:
            server.on_request = receive
            run_window(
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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    fixture_text: Callable[[str], str],
    maximized: bool,
) -> None:
    expected = QRect(60, 65, 700, 400)

    def change_window(window: MainWindow, _status: QLabel) -> None:
        assert window.selected_languages == (Language.AUTO, Language.UK)
        window.setGeometry(expected)
        if maximized:
            window.showMaximized()
        window.source_languages.setCurrentIndex(window.source_languages.findData(Language.DE.value))
        window.target_languages.setCurrentIndex(
            window.target_languages.findData(Language.EN_GB.value)
        )
        window.source_editor.setPlainText(fixture_text("en_article.txt"))

    def check_restored(window: MainWindow, _status: QLabel) -> None:
        assert window.selected_languages == (Language.DE, Language.EN_GB)
        assert window.isMaximized() == maximized
        if maximized:
            window.showNormal()
        assert window.geometry() == expected
        assert window.source_editor.document().isEmpty()
        assert window.result_editor.document().isEmpty()

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        run_window(Settings.load(env_file=None), change_window)
        run_window(Settings.load(env_file=None), check_restored)


def test_window_save_preserves_overrides_and_concurrent_settings(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
) -> None:
    initial = Settings(source_lang=Language.DE)
    initial.save()

    def change_window(window: MainWindow, _status: QLabel) -> None:
        assert window.selected_languages == (Language.FR, Language.UK)
        window.source_languages.setCurrentIndex(window.source_languages.findData(Language.ES.value))
        window.target_languages.setCurrentIndex(
            window.target_languages.findData(Language.EN_GB.value)
        )
        concurrent = Settings.load(env_file=None)
        concurrent.theme = "dark"
        concurrent.save(changes_from=initial)

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_SOURCE_LANG", "FR")
        run_window(Settings.load(env_file=None), change_window)

    monkeypatch.delenv("DLX_SOURCE_LANG")
    restored = Settings.load(env_file=None)
    assert restored.source_lang is Language.DE
    assert restored.target_lang is Language.EN_GB
    assert restored.theme == "dark"


def test_untouched_restored_window_keeps_concurrent_geometry(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
) -> None:
    other_window = MainWindow()
    qtbot.addWidget(other_window)
    other_window.setGeometry(100_000, 100_000, 700, 400)
    other_window.setWindowState(Qt.WindowState.WindowMaximized)
    initial = Settings(window_geometry=other_window.saveGeometry().data().hex())
    initial.save()
    other_window.setWindowState(Qt.WindowState.WindowNoState)
    other_window.setGeometry(40, 50, 710, 420)
    concurrent_geometry = other_window.saveGeometry().data().hex()

    def change_languages(window: MainWindow, _status: QLabel) -> None:
        assert window.isMaximized()
        assert window.screen().availableGeometry().intersects(window.frameGeometry())
        Settings(window_geometry=concurrent_geometry).save(changes_from=initial)
        window.target_languages.setCurrentIndex(window.target_languages.findData(Language.DE.value))

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        run_window(Settings.load(env_file=None), change_languages)

    restored = Settings.load(env_file=None)
    assert restored.window_geometry == concurrent_geometry
    assert restored.target_lang is Language.DE


@pytest.mark.parametrize("geometry", ["not hex", "01d9d0cb", "00" * 66, 42])
def test_invalid_window_geometry_is_replaced(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
    geometry: object,
) -> None:
    (tmp_path / "settings.json").write_text(
        json.dumps({"window_geometry": geometry, "source_lang": "DE"}), encoding="utf-8"
    )
    saved_geometry: str | None = None

    def check(window: MainWindow, _status: QLabel) -> None:
        nonlocal saved_geometry
        assert not window.isMaximized()
        assert window.selected_languages == (Language.DE, Language.UK)
        saved_geometry = window.saveGeometry().data().hex()

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        run_window(Settings.load(env_file=None), check)

    assert saved_geometry is not None
    assert Settings.load(env_file=None).window_geometry == saved_geometry


@pytest.mark.parametrize("fails", [False, True], ids=["ready", "unavailable"])
def test_bundled_dlx_starts_in_background(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

        def check(window: MainWindow, status: QLabel) -> None:
            shortcut = window.findChild(QShortcut)
            try:
                assert status.text() == "Starting DLX…"
                window.source_editor.setPlainText("Hello")
                assert not window.translate_button.isEnabled()
                assert shortcut is not None
                assert not shortcut.isEnabled()
            finally:
                may_finish.set()

            if fails:
                qtbot.waitUntil(lambda: status.text() == "DLX unavailable")
                assert not window.translate_button.isEnabled()
                assert not shortcut.isEnabled()
            else:
                qtbot.waitUntil(window.translate_button.isEnabled)
                assert status.text() == "DLX ready"
                assert shortcut.isEnabled()
                window.translate_button.click()
                qtbot.waitUntil(window.translate_button.isEnabled)
                assert window.result_editor.toPlainText() == "[UK] Hello"
                assert status.text() == "DLX ready"
                assert status.isVisible()

        run_window(Settings(), check)
        process.start.assert_called_once_with()
        process.stop.assert_called_once_with()


def test_external_dlx_skips_bundled_process(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
) -> None:
    process_factory = Mock()
    monkeypatch.setattr(app, "DLXProcess", process_factory)

    def check(window: MainWindow, status: QLabel) -> None:
        assert status.text() == "Using external DLX server"
        window.source_editor.setPlainText("Hello")
        window.translate_button.click()
        qtbot.waitUntil(lambda: window.result_editor.toPlainText() == "[UK] Hello")
        qtbot.waitUntil(window.translate_button.isEnabled)

    with fake_dlx([]) as server:
        settings = Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token})
        run_window(settings, check)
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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    qapp: QApplication,
    fake_dlx: FakeDLXFactory,
    status: int,
    language: UiLanguage,
    reason: str,
) -> None:
    def check(window: MainWindow, _status: QLabel) -> None:
        window.source_editor.setPlainText("Hello")
        qtbot.waitUntil(window.translate_button.isEnabled)
        window.translate_button.click()
        qtbot.waitUntil(lambda: isinstance(QApplication.activeModalWidget(), ErrorDialog))
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, ErrorDialog)
        assert dialog.detail.text().splitlines()[0] == reason
        dialog.cancel_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)

    with fake_dlx(["403"]) as server, interface_language(qapp, language):
        settings = Settings.model_validate(
            {
                "deeplx_url": server.url,
                "deeplx_token": "wrong" if status == 401 else server.token,
                "ui_language": language,
            }
        )
        run_window(settings, check)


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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    qapp: QApplication,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    language: UiLanguage,
    countdown: str,
    offer_text: str,
) -> None:
    source = tmp_path / "large.txt"
    blocks = [f"{index:02d}" + "a" * 1498 for index in range(40)]
    source.write_text("".join(blocks), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), ""))
    requests: list[list[str]] = []
    opened_settings: list[bool] = []

    def record(texts: list[str], step: str) -> str:
        requests.append(texts)
        return step

    def close_key_settings() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, SettingsDialog)
        try:
            opened_settings.append(dialog.focusWidget() is dialog.api_key)
        finally:
            dialog.reject()

    def check(window: MainWindow, _status: QLabel) -> None:
        warning = window.findChild(QLabel, "rate_limit_status")
        offer = window.findChild(QPushButton, "add_api_key")
        assert warning is not None and offer is not None
        window.open_file_action.trigger()
        qtbot.waitUntil(window.translate_button.isEnabled)
        window.translate_button.click()
        qtbot.waitUntil(lambda: warning.text() == countdown.format(seconds=9))
        assert warning.isVisible() and not offer.isVisible()
        assert requests == [[blocks[0]]]
        window.cancel_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert requests == [[blocks[0]]]
        assert QApplication.activeModalWidget() is None
        assert offer.isVisible() and offer.text() == offer_text
        QTimer.singleShot(0, close_key_settings)
        offer.click()
        assert opened_settings == [True]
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
        run_window(settings, check)


@pytest.mark.parametrize("startup_fails", [False, True], ids=["runtime-429", "startup-failure"])
@pytest.mark.parametrize("key_source", ["environment", "dotenv", "vault"])
def test_uses_official_api_when_dlx_is_unavailable(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def check(window: MainWindow, status: QLabel) -> None:
        window.source_editor.setPlainText("Hello")
        qtbot.waitUntil(window.translate_button.isEnabled)
        provider = window.findChild(QLabel, "provider_status")
        warning = window.findChild(QLabel, "rate_limit_status")
        assert provider is not None and warning is not None
        window.translate_button.click()
        try:
            qtbot.waitUntil(lambda: provider.text() == "Provider: DeepL API")
            assert provider.isVisible()
            assert warning.isVisible() == (not startup_fails)
            assert not window.translation._retry_timer.isActive()
            if not startup_fails:
                assert warning.text() == "DLX rate limit reached."
        finally:
            allow_response.set()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "Привіт"
        offer = window.findChild(QPushButton, "add_api_key")
        assert offer is not None and not offer.isVisible()
        assert status.text() == (
            "DLX unavailable" if startup_fails else "Using external DLX server"
        )
        official.close.assert_not_called()

    with fake_dlx(["429"]) as server:
        if startup_fails:
            process = Mock(spec=DLXProcess)
            process.start.side_effect = ProviderUnavailableError("test startup failure")
            monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))
            monkeypatch.delenv("DLX_DEEPLX_URL", raising=False)
        else:
            monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
            monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        settings = Settings.load(tmp_path / "settings.json", env_file=env_file)
        run_window(settings, check)

    expected_lookups = [call("DLX Tray", "deepl_api_key")] if key_source == "vault" else []
    assert vault.get_password.call_args_list == [
        *expected_lookups,
        call("DLX Tray Cloud", "cloud_api_token"),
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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def check(window: MainWindow, status: QLabel) -> None:
        try:
            assert status.text() == "Starting DLX…"
            assert window.close()
        finally:
            closed.set()

    run_window(Settings(), check)
    process.stop.assert_called_once_with()


def test_declining_exit_during_dlx_startup_keeps_provider_ready(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wait_for_prompt = Event()

    def start() -> None:
        assert wait_for_prompt.wait(timeout=5)

    process = Mock(spec=DLXProcess, base_url="http://127.0.0.1:1", token="")
    process.start.side_effect = start
    monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))

    def check(window: MainWindow, status: QLabel) -> None:
        def decline(*_args: object) -> QMessageBox.StandardButton:
            wait_for_prompt.set()
            qtbot.waitUntil(lambda: status.text() == "DLX ready")
            return QMessageBox.StandardButton.No

        monkeypatch.setattr(QMessageBox, "question", decline)
        assert status.text() == "Starting DLX…"
        window.files.unsaved = True
        try:
            window.exit_action.trigger()
            assert window.isVisible() and window.files.unsaved
            window.source_editor.setPlainText("Hello")
            assert window.translate_button.isEnabled()
        finally:
            window.files.unsaved = False
            wait_for_prompt.set()

    run_window(Settings(), check)
    process.stop.assert_called_once_with()


def _edit_settings(
    window: MainWindow, edit: Callable[[SettingsDialog], None], *, save: bool = True
) -> None:
    def interact() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, SettingsDialog)
        try:
            edit(dialog)
            if save:
                dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
                assert not dialog.isVisible()
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, interact)
    window.settings_action.trigger()


@pytest.mark.parametrize("external", [False, True], ids=["bundled", "external"])
def test_official_only_without_hotkey_and_switch_to_dlx_fallback(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

        def check(window: MainWindow, status: QLabel) -> None:
            def translate(expected: str) -> None:
                assert window.translate_button.isEnabled()
                window.translate_button.click()
                assert not window.settings_action.isEnabled()
                qtbot.waitUntil(window.settings_action.isEnabled)
                assert window.result_editor.toPlainText() == expected

            assert status.text() == "Using the official DeepL API"
            window.source_editor.setPlainText(editor_text)
            translate("Official result")
            monkeypatch.setattr(
                "PySide6.QtWidgets.QFileDialog.getOpenFileName", lambda *_: (str(source), "")
            )
            window.open_file_action.trigger()
            qtbot.waitUntil(window.translate_button.isEnabled)
            translate("Official result")
            process_factory.assert_not_called()
            dlx_send.assert_not_called()
            assert official_send.call_count == 2
            assert all(
                request.args[0].url == "https://api-free.deepl.com/v2/translate"
                for request in official_send.call_args_list
            )

            def select_fallback(dialog: SettingsDialog) -> None:
                assert dialog.dlx_mode.currentData() == "official_only"
                dialog.dlx_mode.setCurrentIndex(dialog.dlx_mode.findData("dlx_with_deepl_fallback"))

            monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
            window.close_file_action.trigger()
            _edit_settings(window, select_fallback)
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert status.text() == ("Using external DLX server" if external else "DLX ready")
            window.source_editor.setPlainText("New paragraph")
            translate("[UK] New paragraph")
            assert Settings.load(settings_path, env_file=None).dlx_mode == "dlx_with_deepl_fallback"
            dlx_send.assert_called_once_with("POST", "/translate")
            assert official_send.call_count == 2

        run_window(settings, check)
        if external:
            process_factory.assert_not_called()
        else:
            process.start.assert_called_once_with()
            process.stop.assert_called_once_with()


@pytest.mark.usefixtures("ai_available")
@pytest.mark.parametrize("action", ["translate_button", "extract_terms_button"])
def test_unconfigured_ai_opens_cloud_settings(
    action: str,
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post("https://cloud.example/v1/translate")

    def check(window: MainWindow, status: QLabel) -> None:
        window.ai_button.click()
        assert status.text() == "Add a Cloud AI server URL and token in Settings"
        window.source_editor.setPlainText("Do not dispatch this source")
        button = getattr(window, action)
        assert button.isEnabled()

        def dismiss() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, SettingsDialog)
            try:
                assert dialog.focusWidget() is dialog.cloud_token
                assert dialog.dlx_mode.currentData() == "official_only"
            finally:
                dialog.reject()

        QTimer.singleShot(0, dismiss)
        button.click()
        assert window.ai_mode

    run_window(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    assert not route.called


@pytest.mark.usefixtures("ai_available")
def test_explicit_ai_works_in_editor_and_file_without_waiting_for_dlx(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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
    hotkey = SelectionHotkey()
    monkeypatch.setattr(app, "SelectionHotkey", lambda _window: hotkey)
    file_path = tmp_path / "fixture.txt"
    file_path.write_text("Short file segment", encoding="utf-8")

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer mock-cloud-token"
        return httpx.Response(
            200,
            json={
                "segments": [
                    {"index": item["index"], "text": "Cloud: " + item["text"]}
                    for item in payload["segments"]
                ]
            },
        )

    route = respx_mock.post("https://cloud.example/v1/translate").mock(side_effect=respond)

    def check(window: MainWindow, status: QLabel) -> None:
        try:
            assert status.text() == "Starting DLX…"
            window.ai_button.click()
            source = "A" * 1501
            window.source_editor.setPlainText(source)
            assert window.translate_button.isEnabled()
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.result_editor.toPlainText() == "Cloud: " + source
            assert window.diagnostic_provider == "cloud_ai"

            window.files.open(file_path)
            qtbot.waitUntil(
                lambda: window.files.file is not None and window.translate_button.isEnabled()
            )
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.result_editor.toPlainText() == "Cloud: Short file segment"

            hotkey.selection_ready.emit("Selection")
            popup = window.findChild(SelectionPopup)
            assert popup is not None
            assert popup._status.text() == "Starting DLX…"
            assert not popup.copy_button.isEnabled()
            with qtbot.waitSignal(popup.finished):
                popup.reject()
            assert not release_startup.is_set()
        finally:
            release_startup.set()
            window.files.unsaved = False

    run_window(
        Settings.model_validate(
            {
                "cloud_url": "https://cloud.example",
                "cloud_api_token": "mock-cloud-token",
            }
        ),
        check,
    )
    assert route.call_count == 2
    factory.assert_called_once_with()


@pytest.mark.usefixtures("ai_available")
def test_mode_is_session_scoped_and_preserves_philology_defaults(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    settings = Settings(
        dlx_mode="official_only",
        selection_hotkey="",
        stylistic_register=StylisticRegister.ACADEMIC,
        analysis_tier=AnalysisTier.DEEP,
        style_context="fixture",
        include_notes=True,
    )

    def check(window: MainWindow, _status: QLabel) -> None:
        controls = (
            window.register_picker,
            window.glossary_selector,
            window.notes_toggle,
            window.deep_toggle,
            window.context_hint,
            window.extract_terms_button,
            window.inspector_toggle,
        )
        assert window.dlx_button.isChecked() and not window.ai_mode
        assert not any(control.isVisible() for control in controls)
        window.ai_button.click()
        assert window.ai_mode and not window.dlx_button.isChecked()
        assert all(control.isVisible() for control in controls)
        assert window.register_picker.currentData() == "academic"
        assert window.notes_toggle.isChecked() and window.deep_toggle.isChecked()
        assert window.context_hint.text() == "fixture"
        window.dlx_button.click()
        assert not any(control.isVisible() for control in controls)
        window.ai_button.click()

    settings.save(path)
    run_window(settings, check)
    assert "ai_mode" not in json.loads(path.read_text(encoding="utf-8"))
    run_window(Settings.load(path, env_file=None), check)


def test_disabled_ai_sends_nothing_and_keeps_saved_data(
    respx_mock: respx.MockRouter,
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    tmp_path: Path,
    vault: Mock,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not config.AI_AVAILABLE
    path = tmp_path / "settings.json"
    preferences = {
        "settings_version": 3,
        "cloud_url": "https://cloud.example/",
        "cloud_cache_epoch": "0123456789ab",
        "stylistic_register": "literary",
        "analysis_tier": "deep",
        "style_context": "A synthetic hint",
        "include_notes": True,
        "ui_language": "en",
    }
    path.write_text(json.dumps(preferences), encoding="utf-8")
    vault.get_password.side_effect = lambda _service, name: (
        "saved-cloud-token" if name == "cloud_api_token" else None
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
    cloud = respx_mock.route(host="cloud.example")
    hotkey = SelectionHotkey()
    monkeypatch.setattr(app, "SelectionHotkey", lambda _window: hotkey)

    def save_settings() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, SettingsDialog)
        try:
            assert dialog.cloud_url.text() == "https://cloud.example/"
            for control in (dialog.cloud_url, dialog.cloud_token, dialog.test_cloud_button):
                assert not control.isEnabled()
            # Checking the DeepL key re-enables the Cloud fields when it finishes.
            controller = dialog.controller
            controller._start(lambda: None, controller._key_checked)
            qtbot.waitUntil(lambda: not controller.is_busy)
            assert not dialog.cloud_url.isEnabled() and not dialog.test_cloud_button.isEnabled()
            controller.check_cloud()
            assert not controller.is_busy
            dialog.retries.setText("1")
        finally:
            dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()

    def open_annotated_entry() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, HistoryDialog)
        dialog.selected_entry = history.search("Annotated")[0]
        dialog.accept()

    def check(window: MainWindow, _status: QLabel) -> None:
        def ai_is_disabled() -> bool:
            window.ai_button.click()
            return (
                window.ai_button.isVisible()
                and not window.ai_button.isEnabled()
                and not window.ai_mode
            )

        assert window.ai_button.text() == "AI · Coming soon"
        assert ai_is_disabled()
        window.source_editor.setPlainText("Hello")
        window.translate_button.click()
        assert ai_is_disabled()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "[UK] Hello"
        assert ai_is_disabled()

        hotkey.selection_ready.emit("Selected text")
        popup = window.findChild(SelectionPopup)
        assert popup is not None and not popup.open_in_ai_button.isVisible()
        qtbot.waitUntil(popup.copy_button.isEnabled)
        with qtbot.waitSignal(popup.finished):
            popup.close()

        QTimer.singleShot(0, save_settings)
        window.settings_action.trigger()
        assert ai_is_disabled()
        QTimer.singleShot(0, open_annotated_entry)
        window.history_action.trigger()
        assert window.inspector_toggle.isVisible() and window.notes.annotations == annotations

    with fake_dlx([]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        respx_mock.route(host="127.0.0.1").pass_through()
        run_window(Settings.load(path, env_file=None, migrate=True), check)

    assert not cloud.called
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["retries"] == 1
    assert {name: after[name] for name in preferences} == preferences
    assert not vault._set_password.called and not vault.set_password.called
    assert not vault.delete_password.called
    assert glossary.list() == (saved,) and glossary.entries(saved.id) == terms


@pytest.mark.parametrize("ai_enabled", [False, True])
def test_v2_profile_keeps_history_glossary_and_credentials_at_startup(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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
    vault.get_password.side_effect = ["legacy-key:fx", "legacy-cloud-token"]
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
    cloud = respx_mock.post("https://cloud.example/v1/translate")

    with fake_dlx(["ok"]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        respx_mock.post(f"{server.url}/translate").pass_through()

        def check(window: MainWindow, _status: QLabel) -> None:
            assert window.dlx_button.isChecked() and not window.register_picker.isVisible()
            source = "Long source " * 135
            window.source_editor.setPlainText(source)
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.result_editor.toPlainText().startswith("[UK] Long source")
            assert not cloud.called

        run_window(Settings.load(path, env_file=None, migrate=True), check)

    (created, existing) = history.list()
    assert created.provider == "dlx" and existing.target_text == "Historical result"
    assert glossary.list() == (saved,)
    assert glossary.entries(saved.id) == terms
    assert vault.get_password.call_args_list == [
        call("DLX Tray", "deepl_api_key"),
        call("DLX Tray Cloud", "cloud_api_token"),
    ]
    assert not vault._set_password.called and not vault.delete_password.called
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated["settings_version"] == 3 and migrated["dlx_mode"] == "dlx_with_deepl_fallback"
    assert "provider_mode" not in migrated and "hybrid_dlx_threshold" not in migrated


@pytest.mark.usefixtures("ai_available")
def test_inspector_follows_both_editors_and_reopens_history_annotations(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    route = respx_mock.post("https://cloud.example/v1/translate").respond(
        json={
            "segments": [
                {
                    "index": 0,
                    "text": "🎓\r\nFirst",
                    "notes": [{"kind": "alternative", "text": "First alternative"}],
                },
                {
                    "index": 1,
                    "text": "Другий",
                    "notes": [
                        {"kind": "idiom", "text": "Second idiom"},
                        {"kind": "grammar", "text": "Second grammar"},
                    ],
                },
            ]
        },
    )

    def check(window: MainWindow, _status: QLabel) -> None:
        window.ai_button.click()
        window.source_editor.setPlainText("🌿 First\n\nSecond")
        window.register_picker.setCurrentIndex(window.register_picker.findData("academic"))
        window.notes_toggle.setChecked(True)
        window.deep_toggle.setChecked(True)
        window.context_hint.setText("  1800s   narrative ")
        window.translate_button.click()
        assert not window.notes_toggle.isEnabled() and not window.dlx_button.isEnabled()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.inspector.isVisible()
        request = json.loads(route.calls.last.request.content)
        assert request["register"] == "academic" and request["analysis_tier"] == "deep"
        assert request["include_notes"] and request["style_context"] == "1800s narrative"

        source = window.source_editor.textCursor()
        source.movePosition(QTextCursor.MoveOperation.End)
        window.source_editor.setTextCursor(source)
        panel = window.inspector.toPlainText()
        assert "Second idiom" in panel and "Second grammar" in panel
        assert "Register: Academic" in panel and "Provider: Cloud AI" in panel
        result = window.result_editor.textCursor()
        result.movePosition(QTextCursor.MoveOperation.End)
        window.result_editor.setTextCursor(result)
        assert "Second grammar" in window.inspector.toPlainText()
        result.movePosition(QTextCursor.MoveOperation.Start)
        window.result_editor.setTextCursor(result)
        assert "First alternative" in window.inspector.toPlainText()
        assert "Second grammar" not in window.inspector.toPlainText()

        window.dlx_button.click()
        assert not window.inspector.isVisible() and not window.inspector_toggle.isVisible()
        window.source_editor.setPlainText("New draft")
        assert not window.inspector.toPlainText()
        (entry,) = HistoryStore(tmp_path / "history.sqlite3", 10).list()
        assert entry.annotations is not None and len(entry.annotations.segments) == 2

        def reopen() -> None:
            dialog = window.findChild(HistoryDialog)
            assert dialog is not None
            qtbot.waitUntil(lambda: dialog.entries.count() == 1)
            dialog.entries.setCurrentRow(0)
            qtbot.waitUntil(dialog.open_button.isEnabled)
            dialog.open_button.click()

        QTimer.singleShot(0, reopen)
        window.history_action.trigger()
        assert not window.ai_mode and window.inspector_toggle.isVisible()
        assert "First alternative" in window.inspector.toPlainText()

    run_window(
        Settings.model_validate(
            {
                "dlx_mode": "official_only",
                "selection_hotkey": "",
                "cloud_url": "https://cloud.example",
                "cloud_api_token": "test-token",
            }
        ),
        check,
    )


@pytest.mark.usefixtures("ai_available")
@pytest.mark.parametrize("size", [20, 800])
@pytest.mark.parametrize("step", ["ok", "429-retry-after-15", "503"])
def test_selection_in_ai_mode_uses_only_dlx(
    size: int,
    step: str,
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    respx_mock: respx.MockRouter,
    vault: Mock,
) -> None:
    hotkey = SelectionHotkey()
    monkeypatch.setattr(app, "SelectionHotkey", lambda _window: hotkey)
    cloud = respx_mock.post("https://cloud.example/v1/translate")
    official_send = Mock()
    monkeypatch.setattr(requests.Session, "send", official_send)
    vault.get_password.return_value = "fixture:fx"
    captured = "🌿" * size
    with fake_dlx([step]) as server:
        respx_mock.post(f"{server.url}/translate").pass_through()
        dlx = Mock(side_effect=lambda _texts, step: step)
        server.on_request = dlx
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        factory = Mock(return_value=process)
        monkeypatch.setattr(app, "DLXProcess", factory)

        def check(window: MainWindow, _status: QLabel) -> None:
            assert not window.ai_mode
            qtbot.waitUntil(lambda: process.start.called)
            window.ai_button.click()
            window.source_editor.setPlainText("Keep this draft")
            qtbot.waitUntil(lambda: window._selection_status == "DLX ready")
            hotkey.selection_ready.emit(captured)
            popup = window.findChild(SelectionPopup)
            assert popup is not None
            if step == "ok":
                qtbot.waitUntil(popup.copy_button.isEnabled)
                assert popup.preview.toPlainText().replace("[UK] ", "") == captured
                assert dlx.call_count == (1 if size == 20 else 2)
            else:
                expected = (
                    "DLX is rate-limited." if step.startswith("429") else "DLX is unavailable."
                )
                qtbot.waitUntil(lambda: popup._status.text().startswith(expected))
                if step.startswith("429"):
                    assert re.search(r"Try again in (14|15) s", popup._status.text())
            assert not cloud.called
            official_send.assert_not_called()
            assert window.ai_mode and window.source_editor.toPlainText() == "Keep this draft"
            with qtbot.waitSignal(popup.finished):
                popup.reject()

        run_window(
            Settings.model_validate(
                {
                    "dlx_mode": "official_only",
                    "cloud_url": "https://cloud.example",
                    "cloud_api_token": "token",
                    "dlx_concurrency": 1,
                    "retries": 0,
                }
            ),
            check,
        )
        factory.assert_called_once_with()
        process.stop.assert_called_once_with()


@pytest.mark.usefixtures("ai_available")
def test_open_selection_in_ai_confirms_unsaved_file_and_waits_for_translate(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    hotkey = SelectionHotkey()
    monkeypatch.setattr(app, "SelectionHotkey", lambda _window: hotkey)
    cloud = respx_mock.post("https://cloud.example/v1/translate").respond(
        json={"segments": [{"index": 0, "text": "AI result"}]}
    )
    path = tmp_path / "fixture.txt"
    path.write_text("File source", encoding="utf-8")
    confirm = Mock(side_effect=[QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, "question", confirm)
    with fake_dlx(["ok", "503", "ok"]) as server:
        respx_mock.post(f"{server.url}/translate").pass_through()

        def check(window: MainWindow, _status: QLabel) -> None:
            window.files.open(path)
            qtbot.waitUntil(window.translate_button.isEnabled)
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.files.unsaved

            def handoff() -> None:
                hotkey.selection_ready.emit("Selected source")
                popups = window.findChildren(SelectionPopup)
                (popup,) = [dialog for dialog in popups if dialog.isVisible()]
                assert popup.open_in_ai_button.isVisible()
                qtbot.waitUntil(lambda: popup._thread is None)
                with qtbot.waitSignal(popup.finished):
                    popup.open_in_ai_button.click()

            handoff()
            assert window.files.unsaved and window.files.file is not None and not window.ai_mode
            handoff()
            assert confirm.call_count == 2
            assert window.files.file is None and window.ai_mode and window.notes_toggle.isChecked()
            assert window.source_editor.toPlainText() == "Selected source"
            assert window.result_editor.toPlainText() == ""
            assert window.focusWidget() is window.translate_button
            assert not cloud.called
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.result_editor.toPlainText() == "AI result"

        run_window(
            Settings.model_validate(
                {
                    "deeplx_url": server.url,
                    "deeplx_token": server.token,
                    "cloud_url": "https://cloud.example",
                    "cloud_api_token": "token",
                    "retries": 0,
                }
            ),
            check,
        )
    assert cloud.call_count == 1
    assert json.loads(cloud.calls.last.request.content)["include_notes"] is True


@pytest.mark.usefixtures("ai_available")
def test_cloud_settings_verify_and_store_token_outside_settings_json(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    vault: Mock,
) -> None:
    vault._read_credential.return_value = None
    route = respx_mock.get("https://cloud.example/v1/me").respond(
        200,
        json={
            "label": "test account",
            "allow_deep_tier": True,
            "daily_chars_remaining": 100,
            "monthly_chars_remaining": 1000,
            "cache_epoch": "0123456789ab",
        },
    )
    translated = respx_mock.post("https://cloud.example/v1/translate").respond(
        json={"segments": [{"index": 0, "text": "Translated after save"}]},
        headers={"X-Cloud-Cache-Epoch": "abcdef987654"},
    )

    def edit(dialog: SettingsDialog) -> None:
        dialog.cloud_url.setText("https://cloud.example")
        dialog.cloud_token.setText("cloud-vault-fixture")
        assert dialog.cloud_token.echoMode() == dialog.cloud_token.EchoMode.Password
        dialog.test_cloud_button.click()
        qtbot.waitUntil(
            lambda: (
                dialog.cloud_status.text()
                == "Cloud AI accepted the token. 100 characters left today and 1000 this month."
            )
        )

    def check(window: MainWindow, status: QLabel) -> None:
        window.ai_button.click()
        _edit_settings(window, edit)
        assert status.text() == "Using Cloud AI"
        assert (
            Settings.load(tmp_path / "settings.json", env_file=None).cloud_cache_epoch
            == "0123456789ab"
        )
        window.source_editor.setPlainText("Immediately use new settings")
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "Translated after save"
        qtbot.waitUntil(
            lambda: (
                Settings.load(tmp_path / "settings.json", env_file=None).cloud_cache_epoch
                == "abcdef987654"
            )
        )

    run_window(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    assert route.calls.last.request.headers["Authorization"] == "Bearer cloud-vault-fixture"
    assert not route.calls.last.request.content
    assert translated.calls.last.request.headers["Authorization"] == "Bearer cloud-vault-fixture"
    vault._set_password.assert_called_once_with(
        "DLX Tray Cloud", "cloud_api_token", "cloud-vault-fixture"
    )
    saved = (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert "cloud-vault-fixture" not in saved
    assert "hybrid_dlx_threshold" not in json.loads(saved)
    assert json.loads(saved)["cloud_cache_epoch"] == "abcdef987654"


@pytest.mark.usefixtures("ai_available")
def test_same_url_token_verification_refreshes_existing_cache_epoch(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    vault: Mock,
) -> None:
    old_epoch, new_epoch = "0123456789ab", "abcdef987654"
    vault.get_password.side_effect = lambda _service, name: (
        "before" if name == "cloud_api_token" else None
    )
    vault._read_credential.return_value = {"UserName": "cloud_api_token"}
    settings = Settings.model_validate(
        {
            "dlx_mode": "official_only",
            "selection_hotkey": "",
            "cloud_url": "https://cloud.example",
            "cloud_cache_epoch": old_epoch,
        }
    )
    path = tmp_path / "settings.json"
    settings.save(path)
    me = respx_mock.get("https://cloud.example/v1/me").respond(
        json={
            "label": "Example account",
            "allow_deep_tier": False,
            "daily_chars_remaining": 100,
            "monthly_chars_remaining": 500,
            "cache_epoch": new_epoch,
        }
    )
    route = respx_mock.post("https://cloud.example/v1/translate").mock(
        side_effect=[
            httpx.Response(
                200,
                json={"segments": [{"index": 0, "text": "Earlier"}]},
                headers={"X-Cloud-Cache-Epoch": old_epoch},
            ),
            httpx.Response(
                200,
                json={"segments": [{"index": 0, "text": "Refreshed"}]},
                headers={"X-Cloud-Cache-Epoch": new_epoch},
            ),
        ]
    )

    def edit(dialog: SettingsDialog) -> None:
        dialog.cloud_token.setText("after")
        dialog.test_cloud_button.click()
        qtbot.waitUntil(lambda: "accepted the token" in dialog.cloud_status.text())

    def check(window: MainWindow, _status: QLabel) -> None:
        window.ai_button.click()
        window.source_editor.setPlainText("Existing cached source")
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "Earlier"
        _edit_settings(window, edit)
        assert Settings.load(path, env_file=None).cloud_cache_epoch == new_epoch
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "Refreshed"

    run_window(settings, check)
    assert me.calls.last.request.headers["Authorization"] == "Bearer after"
    assert [call.request.headers["Authorization"] for call in route.calls] == [
        "Bearer before",
        "Bearer after",
    ]


@pytest.mark.usefixtures("ai_available")
@pytest.mark.parametrize("failure", ["vault", "preferences"])
def test_failed_cloud_rotation_keeps_previous_endpoint_and_token(
    failure: str,
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    vault: Mock,
) -> None:
    def get_password(_service: str, username: str) -> str | None:
        return "old-token" if username == "cloud_api_token" else None

    vault.get_password.side_effect = get_password
    vault._read_credential.return_value = {"UserName": "cloud_api_token"}
    settings = Settings.model_validate(
        {
            "dlx_mode": "official_only",
            "selection_hotkey": "",
            "cloud_url": "https://original.example",
        }
    )
    path = tmp_path / "settings.json"
    settings.save(path)

    if failure == "vault":
        vault._set_password.side_effect = KeyringError("scripted vault failure")
        expected = "Could not update the stored Cloud AI token."
    else:

        def fail_save(*_args: object, **_kwargs: object) -> None:
            raise OSError("scripted preferences failure")

        monkeypatch.setattr(Settings, "save", fail_save)
        expected = "Could not save settings."
    route = respx_mock.post("https://original.example/v1/translate").respond(
        200, json={"segments": [{"index": 0, "text": "Translated"}]}
    )

    def edit(dialog: SettingsDialog) -> None:
        dialog.cloud_url.setText("https://replacement.example")
        dialog.cloud_token.setText("replacement-token")
        dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
        assert dialog.isVisible()
        assert dialog.save_status.text() == expected

    def check(window: MainWindow, _status: QLabel) -> None:
        window.ai_button.click()
        _edit_settings(window, edit, save=False)
        window.source_editor.setPlainText("Source")
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "Translated"

    run_window(settings, check)
    assert route.calls.last.request.headers["Authorization"] == "Bearer old-token"
    assert json.loads(path.read_text(encoding="utf-8"))["cloud_url"] == "https://original.example/"
    attempted = [call("DLX Tray Cloud", "cloud_api_token", "replacement-token")]
    if failure == "preferences":
        attempted.append(call("DLX Tray Cloud", "cloud_api_token", "old-token"))
    assert vault._set_password.call_args_list == attempted


def test_dlx_only_uses_bundled_connection_without_official_fallback(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

        def check(window: MainWindow, _status: QLabel) -> None:
            window.source_editor.setPlainText("DLX only")
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.translation.job is not None
            assert isinstance(window.translation.job.translator, deeplx.DeeplxTranslator)
            window.translate_button.click()
            qtbot.waitUntil(window.translate_button.isEnabled)
            assert window.result_editor.toPlainText() == "[UK] DLX only"

        run_window(Settings(dlx_mode="dlx_only"), check)
        process.start.assert_called_once()
    official_send.assert_not_called()


def test_official_only_missing_key_opens_settings_before_translation(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def check(window: MainWindow, status: QLabel) -> None:
        assert status.text() == "Add a DeepL API key in Settings"
        window.source_editor.setPlainText("Editor paragraph")
        assert window.translate_button.isEnabled()

        def enter_key() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, SettingsDialog)
            try:
                assert dialog.focusWidget() is dialog.api_key
                official_send.assert_not_called()
                dialog.api_key.setText("test-key:fx")
                dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
                assert not dialog.isVisible()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, enter_key)
        window.translate_button.click()
        assert status.text() == "Using the official DeepL API"
        official_send.assert_not_called()
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        assert window.result_editor.toPlainText() == "Official result"

    run_window(Settings(dlx_mode="official_only", selection_hotkey=""), check)
    vault._set_password.assert_called_once_with("DLX Tray", "deepl_api_key", "test-key:fx")
    official_send.assert_called_once()
    process.assert_not_called()


def test_history_records_prunes_searches_and_reopens_translations(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
    qtbot: QtBot,
    tmp_path: Path,
    fake_dlx: FakeDLXFactory,
    fixture_text: Callable[[str], str],
) -> None:
    source_file = tmp_path / "notes.txt"
    file_text = fixture_text("uk_article.txt")
    source_file.write_text(file_text, encoding="utf-8", newline="")
    path = tmp_path / "history.sqlite3"

    def check(window: MainWindow, _status: QLabel) -> None:
        def translate() -> None:
            assert window.translate_button.isEnabled()
            window.translate_button.click()
            qtbot.waitUntil(window.history_action.isEnabled)

        assert not path.exists()
        for text in ("Oldest message", "Вітаю зі Львова"):
            window.source_editor.setPlainText(text)
            translate()

        window.files.open(source_file)
        qtbot.waitUntil(window.translate_button.isEnabled)
        translate()
        saved = HistoryStore(path, 2).list()
        assert len(saved) == 2
        file_entry, text_entry = saved
        assert file_entry.file_name == source_file.name
        assert file_entry.source_text == file_text
        assert file_entry.target_text.strip() == window.result_editor.toPlainText().strip()
        assert text_entry.source_text == "Вітаю зі Львова"
        assert text_entry.target_text == "[EN] Вітаю зі Львова"
        assert text_entry.provider == "dlx"

        window.files.unsaved = False
        window.close_file_action.trigger()
        _edit_settings(window, lambda dialog: dialog.history_enabled.setChecked(False))
        window.target_languages.setCurrentIndex(window.target_languages.findData(Language.DE.value))
        window.source_editor.setPlainText("Do not record this")
        translate()
        assert HistoryStore(path, 2).list() == saved

        def browse() -> None:
            dialog = window.findChild(HistoryDialog)
            assert dialog is not None
            try:
                qtbot.waitUntil(lambda: dialog.entries.count() == 2)
                assert source_file.name in dialog.entries.item(0).text()
                dialog.entries.setCurrentRow(0)
                dialog.delete_button.click()
                qtbot.waitUntil(lambda: dialog.entries.count() == 1)
                dialog.search.setText("відсутній текст")
                qtbot.waitUntil(lambda: dialog.status.text() == "No matching translations.")
                dialog.search.setText(text_entry.source_text.upper())
                qtbot.waitUntil(lambda: dialog.entries.count() == 1)
                dialog.entries.setCurrentRow(0)
                dialog.open_button.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, browse)
        window.history_action.trigger()
        assert window.selected_languages == (Language.UK, Language.EN)
        assert window.source_editor.toPlainText() == text_entry.source_text
        assert window.result_editor.toPlainText() == text_entry.target_text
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
        run_window(settings, check)


def test_theme_applies_on_startup_and_after_saving(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def select_theme(dialog: SettingsDialog, theme: Theme) -> None:
        dialog.theme.setCurrentIndex(dialog.theme.findData(theme))

    def check(window: MainWindow, _status: QLabel) -> None:
        set_scheme.assert_called_once_with(Qt.ColorScheme.Light)
        _edit_settings(window, lambda dialog: select_theme(dialog, "dark"), save=False)
        set_scheme.assert_called_once_with(Qt.ColorScheme.Light)

        _edit_settings(window, lambda dialog: select_theme(dialog, "dark"))
        set_scheme.assert_called_with(Qt.ColorScheme.Dark)
        assert Settings.load(path, env_file=None).theme == "dark"

        _edit_settings(window, lambda dialog: select_theme(dialog, "system"))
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
        run_window(initial, check)


def test_settings_save_applies_to_next_job_and_reloads(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def translate(
        texts: list[str], *_args: object, dispatch: RequestDispatch
    ) -> list[TranslationResult]:
        dispatch.on_start()
        return [TranslationResult(text, Language.EN, "deepl") for text in texts]

    official.translate.side_effect = translate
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

    def edit(dialog: SettingsDialog) -> None:
        assert not dialog.formality.isEnabled()
        dialog.api_key.setText("saved-key:fx")
        dialog.formality.setCurrentIndex(dialog.formality.findData(Formality.PREFER_MORE.value))
        dialog.chunk_size.setValue(200)
        dialog.delay.setValue(0)
        dialog.dlx_concurrency.setValue(1)
        dialog.retries.setText("0")
        dialog.theme.setCurrentIndex(dialog.theme.findData("dark"))
        dialog.ui_language.setCurrentIndex(dialog.ui_language.findData("uk"))
        dialog.history_limit.setText("125")
        dialog.history_enabled.setChecked(False)

    def check(window: MainWindow, status: QLabel) -> None:
        nonlocal now
        window.source_editor.setPlainText(source)
        assert "1 chunks" in window.counter.text()
        _edit_settings(window, edit)
        assert "2 chunks" in window.counter.text()
        job_arguments = job_factory.call_args.kwargs
        assert job_arguments["max_units"] == 200
        assert job_arguments["request_delay"] == 0
        assert job_arguments["concurrency"] == 1
        assert job_arguments["retry_policy"].max_attempts == 1
        window.translate_button.click()
        assert not window.settings_action.isEnabled()
        qtbot.waitUntil(window.settings_action.isEnabled)
        assert window.result_editor.toPlainText() == source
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

        def rotate(dialog: SettingsDialog) -> None:
            assert dialog.api_key.text() == "saved-key:fx"
            dialog.api_key.setText("rotated-key:fx")

        _edit_settings(window, rotate)
        official.close.assert_called_once_with()
        window.translate_button.click()
        qtbot.waitUntil(window.settings_action.isEnabled)
        assert window.result_editor.toPlainText() == source
        rotated_official.translate.assert_called_once()
        assert rotated_official.translate.call_args.args[0] == texts

        def clear(dialog: SettingsDialog) -> None:
            assert dialog.api_key.text() == "rotated-key:fx"
            dialog.api_key.clear()

        _edit_settings(window, clear)
        rotated_official.close.assert_called_once_with()
        now += 15.0
        window.translate_button.click()
        qtbot.waitUntil(window.settings_action.isEnabled)
        assert window.result_editor.toPlainText().startswith("[UK]")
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
        run_window(settings, check)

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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def edit(dialog: SettingsDialog) -> None:
        dialog.chunk_size.setValue(200)
        dialog.api_key.setText("test-key")
        dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
        assert dialog.isVisible()
        assert dialog.save_status.text() == (
            "Could not save settings."
            if settings_fail
            else "Preferences saved. Could not update the stored API key."
        )

    def check(window: MainWindow, status: QLabel) -> None:
        window.source_editor.setPlainText("a" * 201)
        _edit_settings(window, edit, save=False)
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)

    with fake_dlx([]) as server:
        requests_sent = Mock(side_effect=lambda _texts, step: step)
        server.on_request = requests_sent
        settings = Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token})
        run_window(settings, check)
        requests_sent.assert_called_once_with(
            ["a" * 201] if settings_fail else ["a" * 200, "a"], "ok"
        )

    if settings_fail:
        write_key.assert_not_called()
    else:
        write_key.assert_called_once_with("test-key")
        assert Settings.load(tmp_path / "settings.json", env_file=None).chunk_size == 200


def test_dlx_streams_only_the_contiguous_prefix_with_two_workers(
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def check(window: MainWindow, _status: QLabel) -> None:
        window.source_editor.setPlainText(f"{first}\n\n{second}\n\n{third}")
        window.translate_button.click()
        try:
            qtbot.waitUntil(first_started.is_set)
            qtbot.waitUntil(third_started.is_set)
            assert window.result_editor.toPlainText() == ""
            assert window.progress_bar.value() == 0
        finally:
            release_first.set()
        qtbot.waitUntil(window.translate_button.isEnabled)
        expected = f"[UK] {first}\n\n[UK] {second}\n\n[UK] {third}"
        assert window.result_editor.toPlainText() == expected
        assert window.progress_bar.value() == window.progress_bar.maximum() == 3

    with fake_dlx([]) as server:
        server.on_request = receive
        run_window(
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
    run_window: Callable[[Settings, Callable[[MainWindow, QLabel], None]], None],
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

    def translate(window: MainWindow, text: str) -> str:
        window.source_editor.setPlainText(text)
        window.translate_button.click()
        qtbot.waitUntil(window.translate_button.isEnabled)
        return window.result_editor.toPlainText()

    def cold(window: MainWindow, _status: QLabel) -> None:
        translated.append(translate(window, source))
        assert translated[0].startswith("[UK] ")

    with fake_dlx(["reverse", "reverse"]) as server:
        requests_sent = Mock(wraps=server.next_step)
        monkeypatch.setattr(server, "next_step", requests_sent)
        settings = Settings.model_validate(
            {"deeplx_url": server.url, "deeplx_token": server.token, "request_delay": 2.5}
        )
        run_window(settings, cold)
        assert requests_sent.call_count == 2
        assert waits.call_count == 1

        def reopened(window: MainWindow, _status: QLabel) -> None:
            assert translate(window, source) == translated[0]
            assert requests_sent.call_count == 2
            assert waits.call_count == 1

            _edit_settings(window, lambda dialog: dialog.cache_enabled.setChecked(False))
            assert translate(window, source) != translated[0]
            assert requests_sent.call_count == 4
            assert not Settings.load(tmp_path / "settings.json", env_file=None).cache_enabled
            _edit_settings(window, lambda dialog: dialog.cache_enabled.setChecked(True))
            assert translate(window, source) == translated[0]
            assert requests_sent.call_count == 4

            monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)

            def clear(dialog: SettingsDialog) -> None:
                dialog.clear_cache_button.click()
                qtbot.waitUntil(dialog.clear_cache_button.isEnabled)
                assert dialog.save_status.text() == "Translation cache cleared."

            _edit_settings(window, clear, save=False)
            assert translate(window, source) != translated[0]
            assert requests_sent.call_count == 6

        run_window(settings, reopened)
