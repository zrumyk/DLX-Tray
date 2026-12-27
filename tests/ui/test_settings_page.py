"""Edit settings on the QML page with a real controller."""

from collections.abc import Callable
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import click, item

from dlx_tray.config import Settings
from dlx_tray.core.models import (
    AuthError,
    Formality,
    GeminiUsageError,
    ProviderUnavailableError,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.gemini_usage import PlanUsage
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
        ),
        Credentials(api_key="old", gemini_keys={"free": "token", "paid": None}),
        autostart_registered=False,
        set_autostart=autostart,
    )
    assert not item(shell, "settings_save").isEnabled()
    click(shell, "theme_dark")
    for name in ("ui_language", "dlx_mode", "formality"):
        item(shell, name).forceActiveFocus()
        QTest.keyClick(shell.window, Qt.Key.Key_Down)
    _type(shell, "selection_hotkey", "ctrl+shift+k")
    _type(shell, "capture_hotkey", "")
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
    assert settings.selection_hotkey == "Ctrl+Shift+K"
    assert settings.capture_hotkey == ""
    assert (settings.chunk_size, settings.dlx_concurrency) == (900, 1)
    assert (settings.request_delay, settings.retries, settings.history_limit) == (1.25, 0, 70)
    assert settings.history_enabled and not settings.cache_enabled
    # The Gemini fields keep what they show.
    assert item(shell, "gemini_free_key").isEnabled()
    assert settings.gemini_free_key.get_secret_value() == "token"
    assert settings.gemini_paid_key is None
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


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (None, "DeepL accepted the API key."),
        (AuthError, "DeepL rejected the API key."),
        (ProviderUnavailableError, "Could not verify the key. Check the connection and retry."),
    ],
)
def test_key_check_blocks_changes_and_exit(
    shell: Shell,
    connect: Connect,
    qtbot: QtBot,
    error: type[Exception] | None,
    message: str,
) -> None:
    release, entered = Event(), Event()

    def check(key: str) -> None:
        assert key == "test-key"
        entered.set()
        assert release.wait(timeout=5)
        if error:
            raise error("sensitive detail")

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
    assert _text(shell, "key_message") == message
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


@pytest.mark.parametrize(
    ("field", "typed", "expected"),
    [
        # A digit that would exceed the maximum is refused.
        ("chunk_size", "5000", 500),
        ("retries", "4294967297", 429496729),
        ("request_delay", "99", 9.0),
        # A number below the minimum returns to the last valid one.
        ("chunk_size", "100", 700),
        ("history_limit", "0", 50),
        ("request_delay", ".5", 0.5),
        ("request_delay", "1,255", 1.255),
    ],
)
def test_number_fields_save_what_they_show(
    shell: Shell, connect: Connect, field: str, typed: str, expected: float
) -> None:
    save = connect(Settings(chunk_size=700, history_limit=50))
    _type(shell, field, typed)
    QTest.keyClick(shell.window, Qt.Key.Key_Tab)
    assert _text(shell, field) == str(expected)
    _press(shell, "theme_dark")
    click(shell, "settings_save")
    assert getattr(save.call_args.args[0], field) == expected


def test_number_fields_step_with_the_mouse_and_the_keyboard(shell: Shell, connect: Connect) -> None:
    save = connect(Settings(chunk_size=1450, request_delay=1))
    item(shell, "chunk_size").forceActiveFocus()
    click(shell, "chunk_size_up")
    assert _text(shell, "chunk_size") == "1500"
    click(shell, "chunk_size_down")
    assert _text(shell, "chunk_size") == "1400"
    _type(shell, "request_delay", "")
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    assert _text(shell, "request_delay") == "1.5"
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    settings, _key = save.call_args.args
    assert (settings.chunk_size, settings.request_delay) == (1400, 1.5)


def test_theme_follows_the_arrow_keys(shell: Shell, connect: Connect) -> None:
    connect()
    item(shell, "theme_system").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Right)
    assert item(shell, "theme_light").hasActiveFocus()
    assert item(shell, "theme_light").property("checked")
    QTest.keyClick(shell.window, Qt.Key.Key_Left)
    QTest.keyClick(shell.window, Qt.Key.Key_Left)
    assert item(shell, "theme_dark").property("checked")
    assert shell.settings.values["theme"] == "dark"


@pytest.mark.parametrize("registered", [False, True])
def test_autostart_only_changes_on_successful_save(
    shell: Shell, connect: Connect, registered: bool
) -> None:
    save = Mock(side_effect=["Could not save settings.", None, None])
    change = Mock(side_effect=[PermissionError, None])
    connect(save=save, autostart_registered=registered, set_autostart=change)
    assert item(shell, "autostart").property("checked") is registered
    _press(shell, "autostart")
    change.assert_not_called()
    click(shell, "settings_save")
    assert _text(shell, "settings_message") == "Could not save settings."
    change.assert_not_called()
    click(shell, "settings_save")
    change.assert_called_once_with(not registered)
    assert "Could not update Windows startup settings" in _text(shell, "settings_message")
    assert item(shell, "autostart").property("checked") is not registered
    # The preferences are stored already, so the old values are a change as well.
    _press(shell, "autostart")
    assert shell.settings.dirty and item(shell, "settings_save").isEnabled()
    _press(shell, "autostart")
    click(shell, "settings_save")
    assert change.call_count == 2
    assert not shell.settings.dirty


def test_disabling_history_discards_an_incomplete_limit(shell: Shell, connect: Connect) -> None:
    save = connect(Settings(history_limit=125))
    _type(shell, "history_limit", "")
    _press(shell, "history_enabled")
    assert not item(shell, "history_limit").isEnabled()
    click(shell, "settings_save")
    settings, _key = save.call_args.args
    assert not settings.history_enabled and settings.history_limit == 125


def test_declined_exit_asks_about_the_file_again(shell: Shell, connect: Connect) -> None:
    connect()
    click(shell, "theme_dark")
    shell.files.unsaved = True
    shell.exit_application()
    assert _text(shell, "question_text").startswith("The file translation")
    click(shell, "question_accept")
    assert _text(shell, "question_text").startswith("The changed settings")
    click(shell, "question_cancel")
    assert not shell.is_closed
    shell.exit_application()
    assert _text(shell, "question_text").startswith("The file translation")
    click(shell, "question_cancel")
    shell.files.unsaved = False


def test_a_question_during_the_check_ends_the_exit(
    shell: Shell, connect: Connect, qtbot: QtBot
) -> None:
    release = Event()
    connect(credentials=Credentials(api_key="key"), check_key=lambda _key: release.wait(timeout=5))
    try:
        _press(shell, "check_key")
        shell.exit_application()
        assert shell.is_closing
        shell._ask_to_clear_history()
        assert shell.question
    finally:
        release.set()
    qtbot.waitUntil(lambda: not shell.settings.is_busy)
    shell.answer_question(False, False)
    assert not shell.is_closed and not shell.is_closing


def test_limits_and_use_of_the_gemini_keys(shell: Shell, connect: Connect) -> None:
    usage = {
        "free": PlanUsage(3, 41, 1_234_567, per_day=20),
        "paid": PlanUsage(5, 9, 98_000, 0.1234, 1.5),
    }
    read = Mock(side_effect=lambda: usage)
    save = connect(
        Settings(ui_language="en"),
        Credentials(gemini_keys={"free": "first", "paid": "second"}),
        gemini_usage=read,
    )
    shown = _text(shell, "gemini_usage").replace("\u00a0", " ").splitlines()
    assert shown == [
        "Free key: 3 of 20 requests today, 41 this month, 1 234 567 tokens this month.",
        "Paid key: $0.12 of $2.00 today, $1.50 of $10.00 this month, "
        "9 requests and 98 000 tokens this month.",
    ]
    _type(shell, "gemini_daily_limit", "0.5")
    _type(shell, "gemini_monthly_limit", "4")
    _type(shell, "gemini_text_pause", "0")
    _type(shell, "gemini_file_pause", "30")
    _press(shell, "gemini_flex_files")
    usage["free"] = PlanUsage(20, 58, 0, resets_at=1_798_358_400.0)
    click(shell, "settings_save")
    settings = save.call_args.args[0]
    assert (settings.gemini_daily_limit, settings.gemini_monthly_limit) == (0.5, 4)
    assert (settings.gemini_text_pause, settings.gemini_file_pause) == (0, 30)
    assert settings.gemini_flex_files
    shown = _text(shell, "gemini_usage").splitlines()
    assert "It is used up for today and works again at" in shown[1]
    assert "of $0.50 today" in shown[2] and "of $4.00 this month" in shown[2]
    read.side_effect = GeminiUsageError
    click(shell, "nav_text")
    click(shell, "nav_settings")
    assert _text(shell, "gemini_usage") == "Could not read the use of the keys."


def test_the_ignored_apps_are_edited_in_the_list(
    shell: Shell, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    programs = Mock(return_value=["game.exe", "notepad.exe"])
    monkeypatch.setattr("dlx_tray.ui.settings_page.open_programs", programs, raising=False)
    monkeypatch.setattr("dlx_tray.ui.settings_page.sys.platform", "win32")
    save = connect(Settings(ignored_apps=("game.exe",)), Credentials())
    page = shell.settings
    assert page.open_programs() == ["notepad.exe"]
    page.add_app("notepad.exe")
    page.add_app_file(QUrl.fromLocalFile("C:/Games/Second Game.EXE"))
    # Neither twice nor something that is no program.
    page.add_app("GAME.exe")
    page.add_app("notes.txt")
    assert page.ignored_apps == ["game.exe", "notepad.exe", "second game.exe"]
    chips = item(shell, "ignored_app_add").parentItem()
    assert chips is not None
    first = next(part for part in chips.childItems() if part.property("text") == "game.exe")
    first.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    assert page.ignored_apps == ["notepad.exe", "second game.exe"]
    assert item(shell, "ignored_app_add").hasActiveFocus()
    click(shell, "settings_save")
    settings, _key = save.call_args.args
    assert settings.ignored_apps == ("notepad.exe", "second game.exe")
    assert not page.dirty


def test_the_menu_offers_the_open_programs(
    shell: Shell, connect: Connect, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "dlx_tray.ui.settings_page.open_programs", lambda: ["notepad.exe"], raising=False
    )
    monkeypatch.setattr("dlx_tray.ui.settings_page.sys.platform", "win32")
    connect(Settings(), Credentials())
    _press(shell, "ignored_app_add")
    menu = shell.window.findChild(QObject, "ignored_app_menu")
    assert menu is not None
    qtbot.waitUntil(lambda: menu.property("opened"))
    assert menu.property("count") == 2
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: shell.settings.ignored_apps == ["notepad.exe"])


def test_a_long_name_of_an_app_stays_in_its_button(shell: Shell, connect: Connect) -> None:
    name = "a very long name of a program " * 8 + ".exe"
    connect(
        Settings(ignored_apps=(name, *(f"{number}.exe" for number in range(99)))), Credentials()
    )
    shell.window.resize(640, 480)
    QTest.qWait(50)
    add = item(shell, "ignored_app_add")
    assert not add.isEnabled()
    chips = add.parentItem()
    assert chips is not None
    chip = next(part for part in chips.childItems() if part.property("text") == name)
    label = chip.property("contentItem")
    assert chip.width() <= chips.width() and label.property("truncated")
    assert label.x() + label.width() <= chip.width() - 30
    chip.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    assert add.isEnabled() and add.hasActiveFocus()
