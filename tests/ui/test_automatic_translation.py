"""Translate while the user types, with a scripted DLX server."""

import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import perf_counter
from unittest.mock import Mock

import pytest
import requests as http
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory
from tests.ui.conftest import RunShell
from tests.ui.qml_view import (
    choose_file,
    click,
    edit_settings,
    item,
    open_page,
    press_keys,
    result,
    write,
)

from dlx_tray.config import Settings
from dlx_tray.core.models import GlossaryEntry, Language, RateLimitedError
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.cache import TranslationCache
from dlx_tray.services.glossary import Glossary
from dlx_tray.services.history import HistoryEntry, HistoryStore
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text

type Connect = Callable[..., Typing]


class Typing:
    """A shell with the option on, its server and the requests that arrived."""

    def __init__(self, shell: Shell, server: FakeDLX, dlx: DeeplxTranslator) -> None:
        self.shell = shell
        self.server = server
        self.dlx = dlx
        self.requests: list[list[str]] = []
        self.held = Event()
        self.held.set()
        server.on_request = self._receive

    def _receive(self, texts: list[str], step: str) -> str:
        self.requests.append(texts)
        self.held.wait(10)
        return step

    @property
    def state(self) -> str:
        return self.shell.automatic.state


@pytest.fixture
def connect(shell: Shell, fake_dlx: FakeDLXFactory, tmp_path: Path) -> Iterator[Connect]:
    with ExitStack() as stack:

        def start(*steps: str, cache: bool = False, pause: int = 60) -> Typing:
            server = stack.enter_context(fake_dlx(steps))
            dlx = stack.enter_context(DeeplxTranslator(server.url, server.token))
            typing = Typing(shell, server, dlx)
            stack.callback(shell.automatic.wait)
            stack.callback(typing.held.set)
            store = TranslationCache(tmp_path / "cache.db") if cache else None
            shell.automatic._typing.setInterval(pause)
            shell.set_history(tmp_path / "history.sqlite3", enabled=True, limit=5)
            shell.set_dlx_connection(
                "DLX ready",
                TranslationJob(
                    translator=dlx, cache=store, retry_policy=RetryPolicy(max_attempts=1)
                ),
            )
            shell.automatic.set_connection(
                SingleRequest(dlx, cache=store), cooldown_deadline=lambda: dlx.cooldown_deadline
            )
            shell.automatic.set_enabled(True)
            return typing

        yield start


def _source(shell: Shell) -> str:
    return document_text(shell.translation.source_document)


def _wait(qtbot: QtBot, typing: Typing, state: str = "current") -> None:
    qtbot.waitUntil(lambda: typing.state == state, timeout=5000)


def test_option_is_off_and_sends_nothing(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    option = item(shell, "translate_while_typing")
    assert not option.property("checked") and option.isEnabled()
    typing = connect()
    assert option.property("checked")
    click(shell, "translate_while_typing")
    assert not shell.automatic.enabled and not option.property("checked")
    write(shell, "hello")
    qtbot.wait(200)
    assert typing.requests == [] and shell.automatic.note == ""


def test_fast_typing_sends_one_request_after_the_pause(
    shell: Shell, connect: Connect, qtbot: QtBot, tmp_path: Path
) -> None:
    typing = connect(pause=400)
    # A file was translated before, and the line still has to name DLX for this text.
    shell.translation.running_page = "files"
    press_keys(shell, "one two")
    assert typing.requests == []
    _wait(qtbot, typing)
    assert typing.requests == [["one two"]]
    assert result(shell) == "[UK] one two"
    assert shell.translation.detected_source == Language.EN and shell.translation.can_swap
    assert item(shell, "typing_state").property("note") == "The translation matches the text"
    assert shell.status.details == "Provider: DLX"
    # Only the button records history.
    store = HistoryStore(tmp_path / "history.sqlite3", 5)
    assert store.list() == []
    click(shell, "translate")
    assert item(shell, "cancel").isVisible()
    assert not item(shell, "translate_while_typing").isEnabled()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert len(store.list()) == 1 and typing.state == "current"


def test_answer_to_an_earlier_text_never_appears(
    shell: Shell, connect: Connect, qtbot: QtBot
) -> None:
    typing = connect()
    shown: list[str] = []
    shell.translation.result_document.contentsChanged.connect(lambda: shown.append(result(shell)))
    typing.held.clear()
    press_keys(shell, "one")
    qtbot.waitUntil(lambda: len(typing.requests) == 1)
    assert typing.state == "translating"
    source = item(shell, "source_text")
    # The text stays editable, and a second request waits for the first.
    assert not source.property("readOnly") and not shell.is_busy
    press_keys(shell, " two")
    qtbot.wait(200)
    press_keys(shell, " x")
    qtbot.wait(200)
    assert len(typing.requests) == 1
    typing.held.set()
    _wait(qtbot, typing)
    assert typing.requests == [["one"], ["one two x"]]
    assert set(shown) == {"[UK] one two x"}


def test_previous_translation_is_muted_until_the_next_one(
    shell: Shell, connect: Connect, qtbot: QtBot
) -> None:
    typing = connect()
    write(shell, "one")
    _wait(qtbot, typing)
    pane = item(shell, "result_pane")
    assert not pane.property("outdated")
    typing.held.clear()
    press_keys(shell, "x")
    assert result(shell) == "[UK] one" and pane.property("outdated")
    # The original text needs no second request.
    QTest.keyClick(shell.window, Qt.Key.Key_Backspace)
    _wait(qtbot, typing)
    assert not pane.property("outdated") and typing.requests == [["one"]]
    write(shell, "")
    assert result(shell) == "" and shell.automatic.note == ""


@pytest.mark.parametrize("action", ["entry", "swap", "off", "button", "mode"])
def test_other_actions_drop_the_running_answer(
    shell: Shell, connect: Connect, qtbot: QtBot, action: str
) -> None:
    typing = connect()
    shell.translation.choose_source("EN")
    write(shell, "one")
    _wait(qtbot, typing)
    typing.held.clear()
    press_keys(shell, "x")
    qtbot.waitUntil(lambda: len(typing.requests) == 2)
    if action == "entry":
        entry = HistoryEntry(
            id=1,
            created_at=datetime.now(UTC),
            source_lang=Language.DE,
            target_lang=Language.EN_GB,
            source_text="Ja",
            target_text="Yes",
            provider="dlx",
        )
        shell._open_history_entry(entry)
        expected = "Yes"
    elif action == "swap":
        # The swapped texts do not match, so they are translated again.
        shell.translation.swap()
        expected = "[EN] [UK] one"
    elif action == "off":
        shell.automatic.set_enabled(False)
        expected = "[UK] one"
    elif action == "mode":
        shell.automatic.set_connection(None, unavailable="Official")
        assert item(shell, "typing_state").property("note") == "Official"
        assert not item(shell, "translate_while_typing").isEnabled()
        expected = "[UK] one"
    else:
        shell.translate()
        expected = f"[UK] {_source(shell)}"
    typing.held.set()
    qtbot.waitUntil(lambda: shell.automatic.stop() if action == "off" else not shell.is_busy)
    qtbot.waitUntil(lambda: shell.automatic._request is None)
    qtbot.wait(200)
    qtbot.waitUntil(lambda: result(shell) == expected)
    assert len(typing.requests) == (3 if action in ("swap", "button") else 2)
    if action == "entry":
        assert typing.state == "current"


def test_language_change_translates_again(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect()
    write(shell, "one")
    _wait(qtbot, typing)
    shell.translation.choose_target("DE")
    assert typing.state == ""
    _wait(qtbot, typing)
    assert result(shell) == "[DE] one"
    shell.translation.choose_target("UK")
    _wait(qtbot, typing)
    assert result(shell) == "[UK] one" and len(typing.requests) == 3


def test_long_text_is_left_to_the_button(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect()
    for text in ("word " * 301, "word " * 3000):
        write(shell, text)
        _wait(qtbot, typing, "too_long")
        assert item(shell, "translate").isEnabled()
    assert typing.requests == []


def _soon(typing: Typing, seconds: float = 0.4) -> None:
    """Shorten the cooldowns of the client."""
    typing.dlx._next_cooldown = seconds


def test_cooldown_pauses_then_stops_after_a_second_limit(
    shell: Shell, connect: Connect, qtbot: QtBot
) -> None:
    typing = connect("429", "429", "429", "ok")
    said: list[str] = []
    shell.automatic.announced.connect(said.append)
    _soon(typing)
    write(shell, "one")
    _wait(qtbot, typing, "paused")
    assert shell.status.text == "DLX cooldown: 1 s" and shell.status.tone == "wait"
    assert shell.failure == {}
    # Typing during the cooldown sends nothing and keeps the countdown in sight.
    press_keys(shell, "x")
    assert typing.state == "paused"
    qtbot.wait(150)
    assert len(typing.requests) == 1 and typing.state == "paused"
    # An edited text is tried once more after its own limit.
    _wait(qtbot, typing, "stopped")
    assert typing.requests == [["one"], [_source(shell)], [_source(shell)]]
    assert shell.status.text == "DLX ready"
    typing.dlx._blocked_until = 0.0
    qtbot.wait(400)
    assert len(typing.requests) == 3 and typing.state == "stopped"
    press_keys(shell, "x")
    _wait(qtbot, typing)
    assert result(shell) == f"[UK] {_source(shell)}" and len(typing.requests) == 4
    assert sum("Stopped" in text for text in said) == 1


def test_cooldown_of_another_request_is_no_second_limit(
    shell: Shell, connect: Connect, qtbot: QtBot
) -> None:
    typing = connect("ok", "429", "429", "ok", cache=True)
    write(shell, "known")
    _wait(qtbot, typing)
    _soon(typing, 1.0)
    with pytest.raises(RateLimitedError):
        typing.dlx.translate(["other"], Language.AUTO, Language.UK)
    write(shell, "new")
    _wait(qtbot, typing, "paused")
    # The cache still answers during the cooldown.
    write(shell, "known")
    _wait(qtbot, typing)
    assert result(shell) == "[UK] known"
    write(shell, "new")
    _wait(qtbot, typing, "paused")
    assert len(typing.requests) == 2
    # The first limit of this text comes only now, so it is tried again.
    qtbot.waitUntil(lambda: len(typing.requests) == 3, timeout=5000)
    typing.dlx._blocked_until = 0.0
    _wait(qtbot, typing)
    assert typing.requests[2:] == [["new"], ["new"]]


def test_problem_is_announced_once(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect()
    said: list[str] = []
    shell.automatic.announced.connect(said.append)
    for number in range(3):
        write(shell, f"{number} " + "word " * 301)
        qtbot.wait(150)
        assert typing.state == "too_long"
    assert len(said) == 1
    write(shell, "one")
    _wait(qtbot, typing)
    write(shell, "word " * 301)
    _wait(qtbot, typing, "too_long")
    assert len(said) == 2


@pytest.mark.parametrize("action", ["cancel", "skip"])
def test_unfinished_manual_translation_does_not_match(
    shell: Shell, connect: Connect, qtbot: QtBot, action: str
) -> None:
    typing = connect("503", pause=500)
    write(shell, "one")
    shell.translate()
    qtbot.waitUntil(lambda: bool(shell.failure))
    shell.answer_failure(action)
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert typing.state == "outdated"
    assert item(shell, "typing_state").property("note") == "Change the text or press Translate."
    outcome = shell.status.text
    write(shell, "two")
    _wait(qtbot, typing)
    # The outcome of the earlier translation must not contradict the new one.
    assert outcome.startswith("Translation c") and shell.status.text == "DLX ready"
    write(shell, "three")
    shell.show_message("Could not save settings.")
    _wait(qtbot, typing)
    assert shell.status.text == "Could not save settings."
    write(shell, "  ")
    qtbot.waitUntil(lambda: not shell.automatic._typing.isActive())
    assert shell.automatic.note == ""


def test_override_locks_the_option(
    run_shell: RunShell, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DLX_TRANSLATE_WHILE_TYPING", "true")

    def check(shell: Shell) -> None:
        option = item(shell, "translate_while_typing")
        assert option.property("checked") and not option.isEnabled()
        assert "DLX_TRANSLATE_WHILE_TYPING" in shell.automatic.locked

    monkeypatch.setenv("DLX_DEEPLX_URL", "http://127.0.0.1:9")
    run_shell(Settings.load(tmp_path / "settings.json", env_file=None), check)


def test_failure_opens_no_dialog(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect("503")
    write(shell, "one")
    _wait(qtbot, typing, "failed")
    assert shell.failure == {} and len(typing.requests) == 1
    press_keys(shell, "x")
    _wait(qtbot, typing)
    assert result(shell) == f"[UK] {_source(shell)}"


def test_answer_reaches_the_text_page_behind_a_file(
    shell: Shell, connect: Connect, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("File paragraph", encoding="utf-8")
    typing = connect()
    typing.held.clear()
    write(shell, "one")
    qtbot.waitUntil(lambda: len(typing.requests) == 1)
    open_page(shell, "files")
    choose_file(shell, "open_dialog", path)
    qtbot.waitUntil(lambda: shell.translation.in_file)
    typing.held.set()
    qtbot.waitUntil(lambda: shell.automatic._request is None)
    assert result(shell) == ""
    # A language chosen on this page concerns the text once it is in sight.
    shell.translation.choose_target("DE")
    qtbot.wait(200)
    assert len(typing.requests) == 1
    open_page(shell, "text")
    _wait(qtbot, typing)
    assert result(shell) == "[DE] one"
    assert shell.translation.detected_source == Language.EN


def test_text_waits_for_the_connection(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect()
    request = shell.automatic._make_request
    shell.automatic.set_connection(None)
    write(shell, "one")
    qtbot.wait(200)
    assert typing.requests == [] and shell.automatic.available
    shell.automatic.set_connection(request)
    _wait(qtbot, typing)


def test_closing_waits_for_the_request(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect()
    typing.held.clear()
    write(shell, "one")
    qtbot.waitUntil(lambda: len(typing.requests) == 1)
    shell.window.close()
    assert not shell.is_closed and shell.status.text == "Waiting for DLX before closing…"
    # A text typed while the window waits is not sent any more.
    write(shell, "two")
    qtbot.wait(150)
    typing.held.set()
    qtbot.waitUntil(lambda: shell.is_closed)
    qtbot.wait(150)
    assert result(shell) == "" and typing.requests == [["one"]]


# Tracing for the coverage costs a third more time. The CI runs this again without it.
@pytest.mark.skipif("coverage" in sys.modules, reason="timing is meaningless under coverage")
def test_typing_performance_with_the_option_on(
    shell: Shell, connect: Connect, qtbot: QtBot
) -> None:
    typing = connect()
    shell.translation.replace_text(
        shell.translation.source_document, ("word " * 200 + "\n\n") * 500
    )
    qtbot.waitUntil(lambda: not shell.translation.is_loading, timeout=20_000)
    item(shell, "source_text").setProperty("cursorPosition", 1000)
    elapsed: list[float] = []
    for _ in range(11):
        started = perf_counter()
        press_keys(shell, "x")
        elapsed.append(perf_counter() - started)
    assert sorted(elapsed)[5] < 0.01, elapsed
    assert typing.state == "too_long" and typing.requests == []


def test_app_uses_only_dlx_and_remembers_the_option(
    run_shell: RunShell,
    qtbot: QtBot,
    fake_dlx: FakeDLXFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    vault: Mock,
) -> None:
    vault.get_password.return_value = "test-key:fx"
    official = Mock(side_effect=AssertionError("The official API must not be used"))
    monkeypatch.setattr(http.Session, "send", official)
    path = tmp_path / "settings.json"

    with fake_dlx(["503", "ok"]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)

        def check(shell: Shell) -> None:
            assert not shell.automatic.enabled
            click(shell, "translate_while_typing")
            assert Settings.load(path, env_file=None).translate_while_typing
            write(shell, "one")
            qtbot.waitUntil(lambda: shell.automatic.state == "failed")
            # The click took the focus from the text.
            write(shell, "again")
            qtbot.waitUntil(lambda: shell.automatic.state == "current")
            assert result(shell) == f"[UK] {_source(shell)}"
            edit_settings(shell, lambda page: page.edit("dlx_mode", "official_only"))
            option = item(shell, "translate_while_typing")
            assert not option.isEnabled() and not option.property("checked")
            assert "official DeepL API" in item(shell, "typing_state").property("note")
            write(shell, "two")
            qtbot.wait(1000)
            assert result(shell) == "[UK] again"
            edit_settings(shell, lambda page: page.edit("dlx_mode", "dlx_only"))
            assert option.property("checked")
            # The text typed meanwhile is translated once the mode is back.
            qtbot.waitUntil(lambda: result(shell) == "[UK] two")

        run_shell(Settings.load(path, env_file=None), check)
    official.assert_not_called()
    assert HistoryStore(tmp_path / "history.sqlite3", 5).list() == []
    assert Settings.load(path, env_file=None).translate_while_typing


def test_terms_that_do_not_fit_are_reported(shell: Shell, connect: Connect, qtbot: QtBot) -> None:
    typing = connect()
    shell.translation.choose_source("EN")
    entries = (GlossaryEntry("pier", "p" * 300),)
    glossary = Glossary("Long", Language.EN, Language.UK, id=1)
    shell.glossary.use((glossary, entries))
    write(shell, "\n\n".join(f"Pier {number}." for number in range(8)))
    _wait(qtbot, typing, "too_long")
    assert typing.requests == []
    shell.glossary.stop_using(glossary)
    write(shell, "Pier 1.")
    _wait(qtbot, typing)
    assert typing.requests == [["Pier 1."]]
