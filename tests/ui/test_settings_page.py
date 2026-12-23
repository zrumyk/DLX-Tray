"""Edit settings on the QML page with a real controller."""

from collections.abc import Callable
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from pydantic import AnyHttpUrl
from PySide6.QtCore import QObject, Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import click, item

from dlx_tray.config import Settings
from dlx_tray.core.models import Formality
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.ui.settings_controller import Credentials, SettingsController
from dlx_tray.ui.shell import Shell

type Connect = Callable[..., Mock]


@pytest.fixture
def connect(shell: Shell) -> Connect:
    """Give the page settings that a successful save replaces."""

    def set_source(
        settings: Settings | None = None, credentials: Credentials | None = None, **options: object
    ) -> Mock:
        current = [settings or Settings()]

        def store(updated: Settings, _key: str | None) -> None:
            current[0] = updated

        save = Mock(side_effect=store)
        arguments = {"save": save, "check_key": Mock(), **options}

        def make(parent: QObject) -> SettingsController:
            return SettingsController(
                current[0],
                credentials or Credentials(),
                parent=parent,
                **arguments,  # type: ignore[arg-type]
            )

        shell.set_settings_source(make)
        click(shell, "nav_settings")
        # The new page needs a frame to put its fields in place.
        QTest.qWait(50)
        return save

    return set_source


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def _press(shell: Shell, name: str) -> None:
    """Click a control that the focus scrolls into the view."""
    item(shell, name).forceActiveFocus()
    click(shell, name)


def _type(shell: Shell, name: str, text: str) -> None:
    field = item(shell, name)
    field.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(shell.window, Qt.Key.Key_Delete)
    for letter in text:
        shift = Qt.KeyboardModifier.ShiftModifier
        modifier = shift if letter.isupper() else Qt.KeyboardModifier.NoModifier
        QTest.keyClick(shell.window, Qt.Key(ord(letter.upper())), modifier)


def test_every_setting_is_saved(shell: Shell, connect: Connect) -> None:
    autostart = Mock()
    save = connect(
        Settings(
            ui_language="en",
            dlx_mode="dlx_with_deepl_fallback",
            cloud_url=AnyHttpUrl("https://a.example"),
        ),
        Credentials(api_key="old", cloud_token="token"),
        autostart_registered=False,
        set_autostart=autostart,
    )
    assert not item(shell, "settings_save").isEnabled()
    click(shell, "theme_dark")
    for name in ("ui_language", "dlx_mode", "formality"):
        item(shell, name).forceActiveFocus()
        QTest.keyClick(shell.window, Qt.Key.Key_Down)
    _type(shell, "selection_hotkey", "ctrl+shift+y")
    _type(shell, "api_key", "new")
    _type(shell, "chunk_size", "900")
    _type(shell, "request_delay", "1.25")
    _type(shell, "dlx_concurrency", "1")
    _type(shell, "retries", "0")
    _type(shell, "history_limit", "70")
    for name in ("autostart", "cache_enabled"):
        _press(shell, name)
    assert _text(shell, "settings_message") == "There are unsaved changes"
    click(shell, "settings_save")
    settings, key = save.call_args.args
    assert key == "new"
    assert (settings.theme, settings.ui_language) == ("dark", "uk")
    assert (settings.dlx_mode, settings.formality) == ("official_only", Formality.MORE)
    assert settings.selection_hotkey == "Ctrl+Shift+Y"
    assert (settings.chunk_size, settings.dlx_concurrency) == (900, 1)
    assert (settings.request_delay, settings.retries, settings.history_limit) == (1.25, 0, 70)
    assert settings.history_enabled and not settings.cache_enabled
    # The disabled Cloud AI fields keep what they show.
    assert not item(shell, "cloud_url").isEnabled()
    assert str(settings.cloud_url) == "https://a.example/"
    assert settings.cloud_api_token.get_secret_value() == "token"
    autostart.assert_called_once_with(True)
    assert _text(shell, "settings_message") == "Settings saved."
    assert not shell.settings.dirty and not item(shell, "settings_save").isEnabled()


def test_leaving_with_changes_asks_first(
    shell: Shell, connect: Connect, qtbot: QtBot, tmp_path: Path
) -> None:
    save = connect()
    click(shell, "theme_light")
    # A dropped file would open another page.
    assert not shell.can_drop([])
    click(shell, "nav_text")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    assert _text(shell, "question_text").startswith("The changed settings have not been saved.")
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert item(shell, "theme_light").isVisible() and shell.settings.dirty
    shell.exit_application()
    assert shell.question
    click(shell, "question_cancel")
    assert not shell.is_closed and not shell._exit_requested

    click(shell, "nav_text")
    click(shell, "question_accept")
    assert item(shell, "source_text").isVisible() and not shell.settings.dirty
    click(shell, "nav_settings")
    assert item(shell, "theme_system").property("checked")
    click(shell, "theme_light")
    click(shell, "settings_discard")
    assert item(shell, "theme_system").property("checked")
    click(shell, "theme_light")
    shell.exit_application()
    click(shell, "question_accept")
    assert shell.is_closed
    save.assert_not_called()


def test_key_check_blocks_changes_and_exit(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    release, entered = Event(), Event()

    def check(key: str) -> None:
        assert key == "test-key"
        entered.set()
        assert release.wait(timeout=5)

    connect(check_key=check)
    assert not item(shell, "check_key").isEnabled() and not item(shell, "formality").isEnabled()
    _type(shell, "api_key", "test-key")
    assert item(shell, "formality").isEnabled()
    assert _text(shell, "api_key") == "test-key"
    assert item(shell, "api_key").property("displayText") != "test-key"
    try:
        _press(shell, "check_key")
        qtbot.waitUntil(entered.is_set)
        for name in ("settings_save", "settings_discard", "api_key", "check_key", "clear_cache"):
            assert not item(shell, name).isEnabled()
        click(shell, "nav_text")
        assert item(shell, "api_key").isVisible()
    finally:
        release.set()
    qtbot.waitUntil(item(shell, "settings_save").isEnabled)
    assert _text(shell, "key_message") == "DeepL accepted the API key."
    _type(shell, "api_key", "other")
    assert not _text(shell, "key_message")


def test_exit_waits_for_a_running_check(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    release = Event()
    connect(credentials=Credentials(api_key="key"), check_key=lambda _key: release.wait(timeout=5))
    try:
        _press(shell, "check_key")
        shell.exit_application()
        assert not shell.is_closed
    finally:
        release.set()
    qtbot.waitUntil(lambda: shell.is_closed)


def test_overrides_and_invalid_values(
    shell: Shell, connect: Connect, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DLX_CHUNK_SIZE", "1500")
    save = connect(
        Settings.load(tmp_path / "settings.json", env_file=None),
        Credentials(api_key="override-key", api_key_overridden=True),
    )
    assert not item(shell, "chunk_size").isEnabled()
    assert (
        shell.settings.overrides["chunk_size"] == "Set by the DLX_CHUNK_SIZE environment override."
    )
    assert item(shell, "api_key").property("readOnly") and not _text(shell, "api_key")
    assert item(shell, "check_key").isEnabled()
    _type(shell, "selection_hotkey", "ctrl+y")
    _press(shell, "settings_save")
    save.assert_not_called()
    assert _text(shell, "settings_message") == "Enter Ctrl+C,C or Ctrl+Shift plus a letter."
    assert item(shell, "selection_hotkey").hasActiveFocus()
    # An empty number returns to the last valid one.
    _type(shell, "retries", "")
    _type(shell, "selection_hotkey", "")
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    settings, key = save.call_args.args
    assert (settings.retries, settings.selection_hotkey, key) == (3, "", "override-key")
    assert settings.is_overridden("chunk_size")


def test_cache_is_cleared_after_a_question(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    clear = Mock()
    connect(clear_cache=clear)
    _press(shell, "clear_cache")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    clear.assert_not_called()
    click(shell, "clear_cache")
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: _text(shell, "settings_message") == "Translation cache cleared.")
    clear.assert_called_once()
    # The history limit belongs to the history.
    _press(shell, "history_enabled")
    assert not item(shell, "history_limit").isEnabled()


def test_missing_key_opens_the_page_at_its_field(shell: Shell, connect: Connect) -> None:
    connect()
    click(shell, "nav_text")
    shell.settings_requested.emit()
    key = item(shell, "api_key")
    assert key.isVisible() and key.hasActiveFocus()
    view = item(shell, "settings_view")
    top = key.mapToItem(view, 0, 0).y()
    assert 0 <= top <= view.height() - key.height()


def test_changes_are_locked_during_a_translation(
    shell: Shell, connect: Connect, qtbot: QtBot, fake_dlx: FakeDLXFactory
) -> None:
    connect(credentials=Credentials(api_key="key"), clear_cache=Mock())
    release = Event()

    def wait(_texts: list[str], step: str) -> str:
        assert release.wait(timeout=5)
        return step

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = wait
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=translator))
        click(shell, "nav_text")
        shell.translation.replace_text(shell.translation.source_document, "Text")
        try:
            click(shell, "translate")
            click(shell, "nav_settings")
            click(shell, "theme_dark")
            assert shell.is_busy
            for name in ("settings_save", "check_key", "clear_cache"):
                assert not item(shell, name).isEnabled()
        finally:
            release.set()
        qtbot.waitUntil(lambda: not shell.is_busy)
    assert item(shell, "settings_save").isEnabled()
