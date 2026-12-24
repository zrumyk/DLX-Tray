"""Verify streaming, cancellation and shutdown through the window controls."""

from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import click, item, result, translate, write

from dlx_tray.config import UiLanguage
from dlx_tray.core import chunker
from dlx_tray.core.models import Formality, Language, TranslationResult
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text


def _status(shell: Shell) -> str:
    return item(shell, "status_text").property("text")


def _counter(shell: Shell) -> tuple[str, int]:
    """The shown count, and the pieces that decide whether there is something to translate."""
    return item(shell, "counter").property("text"), shell.translation._pieces


def test_history_write_failure_preserves_the_translation(
    qtbot: QtBot,
    shell: Shell,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
) -> None:
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        shell.set_dlx_connection("", TranslationJob(translator=translator, request_delay=0))
        shell.set_history(tmp_path, enabled=True, limit=2)
        write(shell, "Hello")
        translate(shell, qtbot)
    assert result(shell) == "[UK] Hello"
    assert _status(shell) == "Translation complete. Could not save to history."


class _BrokenTranslator:
    name = "broken"

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
    ) -> list[TranslationResult]:
        raise RuntimeError("private detail")


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "About → Copy diagnostics"),
        ("uk", "Про програму → Копіювати діагностику"),
    ],
)
def test_unexpected_failure_names_no_provider(
    qapp: QApplication,
    qtbot: QtBot,
    shell: Shell,
    language: UiLanguage,
    expected: str,
) -> None:
    job = TranslationJob(translator=_BrokenTranslator(), request_delay=0)
    with interface_language(qapp, language):
        shell.set_dlx_connection("", job)
        write(shell, "Hello")
        translate(shell, qtbot)
        message = _status(shell)
    assert expected in message
    assert not any(name in message for name in ("DLX", "DeepL", "AI", "private detail"))


@pytest.mark.parametrize("action", ["swap", "edit", "source", "target", "failed retry"])
def test_auto_detect_swap_uses_only_the_current_translation(
    qtbot: QtBot, shell: Shell, fake_dlx: FakeDLXFactory, action: str
) -> None:
    translation = shell.translation
    detected, swap = item(shell, "source_languages"), item(shell, "swap")
    with (
        fake_dlx(["ok", "401"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        shell.set_dlx_connection("", TranslationJob(translator=translator, request_delay=0))
        translation.choose_target("PT-BR")
        write(shell, "Hello")
        assert not detected.property("detected") and not swap.isEnabled()
        translate(shell, qtbot)
        assert shell.selected_languages == (Language.AUTO, Language.PT_BR)
        assert detected.property("detected") and swap.isEnabled()
        assert detected.property("sentence") == "Detected: English"

        if action == "swap":
            click(shell, "swap")
            assert shell.selected_languages == (Language.PT, Language.EN)
            assert document_text(translation.source_document) == "[PT-BR] Hello"
            assert result(shell) == "Hello"
            # The next typed character belongs at the start of the exchanged text.
            assert item(shell, "source_text").property("cursorPosition") == 0
        elif action == "edit":
            write(shell, "Bonjour")
        elif action == "source":
            translation.choose_source("FR")
            translation.choose_source("auto")
        elif action == "target":
            translation.choose_target("UK")
        else:
            click(shell, "translate")
            assert not detected.property("detected") and not swap.isEnabled()
            qtbot.waitUntil(lambda: bool(shell.failure))
            assert "DLX authentication failed (HTTP 401)." in shell.failure["reason"]
            shell.answer_failure("cancel")
            qtbot.waitUntil(lambda: not shell.is_busy)
            assert _status(shell) == "Translation cancelled."

    assert shell.selected_languages[0] == (Language.PT if action == "swap" else Language.AUTO)
    assert not detected.property("detected")
    assert swap.isEnabled() == (action == "swap")


def test_large_translation_with_loopback_server(
    qtbot: QtBot, shell: Shell, fake_dlx: FakeDLXFactory, fixture_text: Callable[[str], str]
) -> None:
    shell.translation.choose_source("UK")
    shell.translation.choose_target("EN")
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        job = TranslationJob(translator=translator, request_delay=0)
        shell.set_dlx_connection("", job)
        text = fixture_text("uk_article.txt") * 12
        assert len(text) >= 30_000
        write(shell, text)
        paragraphs = chunker.paragraphs(text)
        expected = ""
        for paragraph in paragraphs:
            for chunk in chunker.split_segment(paragraph.text, job.chunk_budget):
                expected += (f"[EN] {chunk.text}" if chunk.translatable else "") + chunk.separator
            expected += paragraph.separator
        translate(shell, qtbot)
    assert _status(shell) == "Translation complete."
    assert not item(shell, "source_languages").property("detected")
    assert shell.operations.value == len(paragraphs)
    assert result(shell) == expected


@pytest.mark.parametrize(("response", "delay"), [("429", 15), ("429-retry-after", 9)])
@pytest.mark.parametrize("language", ["en", "uk"])
def test_cancel_interrupts_retry_and_keeps_streamed_text(
    qtbot: QtBot,
    shell: Shell,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qapp: QApplication,
    response: str,
    delay: int,
    language: UiLanguage,
) -> None:
    now = 100.0
    first = "first" + "a" * 746
    second = "second" + "b" * 745
    third = "third" + "c" * 746
    monkeypatch.setattr("dlx_tray.providers.deeplx.monotonic", lambda: now)
    requests: list[list[str]] = []

    def record(texts: list[str], step: str) -> str:
        requests.append(texts)
        return step

    with (
        interface_language(qapp, language),
        fake_dlx(["ok", response]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        server.on_request = record
        job = TranslationJob(translator=translator, max_units=751, request_delay=0)
        shell.set_dlx_connection("", job)
        tr = shell.translation.tr
        progress, warning = item(shell, "progress_text"), item(shell, "status_text")
        path = tmp_path / "history.sqlite3"
        shell.set_history(path, enabled=True, limit=2)
        write(shell, f" {first}\u00a0\n\n{second}\n\n{third}")
        click(shell, "translate")
        qtbot.waitUntil(lambda: item(shell, "progress").property("value") == 1)
        countdown = (
            "Досягнуто ліміту запитів. Повторна спроба через {seconds} \u0441."
            if language == "uk"
            else "Rate limited. Retrying in {seconds} s."
        )
        qtbot.waitUntil(lambda: warning.property("text") == countdown.format(seconds=delay))
        qtbot.waitUntil(lambda: warning.property("text") == countdown.format(seconds=delay - 1))
        provider = tr("Provider: {name}").format(name="DLX")
        assert item(shell, "status_details").property("text") == provider
        assert progress.property("text") == tr(
            "Paragraphs completed {processed} of {total}"
        ).format(processed=1, total=3)
        assert shell.operations.maximum == 3
        streamed = f" [UK] {first}\u00a0\n\n"
        assert result(shell) == streamed
        assert not item(shell, "translate").isEnabled() and not item(shell, "swap").isEnabled()
        assert item(shell, "source_text").property("readOnly")

        click(shell, "cancel")
        assert shell.operations.text == shell.operations.tr("Cancelling…")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert shell.status.message == tr("Translation cancelled.")
        assert not path.exists()
        assert warning.property("text") == tr("DLX rate limit reached.")
        assert requests == [[first], [second]]
        click(shell, "copy_result")
        assert QApplication.clipboard().text() == streamed
        assert not item(shell, "source_text").property("readOnly")

        write(shell, "fresh")
        click(shell, "translate")
        local_countdown = (
            "Пауза в DLX Tray. Повторна спроба через {seconds} \u0441."
            if language == "uk"
            else "Tray cooldown. Retrying in {seconds} s."
        )
        qtbot.waitUntil(lambda: warning.property("text") == local_countdown.format(seconds=delay))
        QTest.qWait(50)
        click(shell, "cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert requests == [[first], [second]]

        now += delay
        translate(shell, qtbot)
        assert warning.property("text") == tr("Translation complete.")
        assert result(shell) == "[UK] fresh"


def test_close_waits_for_in_flight_request_without_blocking_gui(
    qtbot: QtBot,
    shell: Shell,
) -> None:
    started = Event()
    release = Event()
    calls: list[str] = []

    class BlockingTranslator:
        name = "test"

        def translate(
            self,
            texts: Sequence[str],
            source: Language,
            target: Language,
            formality: Formality = Formality.DEFAULT,
        ) -> list[TranslationResult]:
            calls.extend(texts)
            started.set()
            assert release.wait(timeout=5)
            return [TranslationResult("Translated", source, self.name)]

    shell.set_dlx_connection(
        "", TranslationJob(translator=BlockingTranslator(), max_units=5, request_delay=0)
    )
    write(shell, "first next")
    click(shell, "translate")
    try:
        qtbot.waitUntil(started.is_set)
        QTimer.singleShot(0, release.set)
        assert not shell.window.close()
        assert shell.window.isVisible()
        assert not release.is_set()
        qtbot.waitUntil(lambda: not shell.window.isVisible())
        assert result(shell) == "Translated "
        assert shell.status.message == "Translation cancelled."
        assert calls == ["first"]
    finally:
        release.set()


def test_counter_counts_utf16_units_and_translatable_chunks(shell: Shell) -> None:
    shell.set_dlx_connection("", TranslationJob(translator=_BrokenTranslator(), max_units=200))
    button = item(shell, "translate")
    # An empty sheet shows its hint and no count.
    assert _counter(shell) == ("", 0) and not button.isEnabled()
    write(shell, " \n\t")
    assert _counter(shell) == ("Characters: 3", 0) and not button.isEnabled()
    write(shell, "  " + "a" * 199 + "\U0001f600")
    assert _counter(shell) == ("Characters: 203", 2) and button.isEnabled()


def test_long_text_is_counted_after_a_pause(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    split = Mock(wraps=chunker.split_segment)
    monkeypatch.setattr(chunker, "split_segment", split)
    shell.set_dlx_connection("", TranslationJob(translator=_BrokenTranslator(), max_units=200))
    split.reset_mock()
    button = item(shell, "translate")
    write(shell, "\n\n".join(["a" * 199] * 200))
    # The text can be translated before its chunks are counted.
    assert button.isEnabled()
    assert _counter(shell) == ("Characters: 0", 0)
    cursor = QTextCursor(shell.translation.source_document)
    cursor.setPosition(1000)
    for _ in range(3):
        cursor.insertText("b")
    split.assert_not_called()
    qtbot.waitUntil(lambda: _counter(shell) == ("Characters: 40201", 201))
    write(shell, "short")
    assert _counter(shell) == ("Characters: 5", 1)
    write(shell, "\n" * 30_000)
    qtbot.waitUntil(lambda: not button.isEnabled())
    assert _counter(shell) == ("Characters: 30000", 0)


def test_translation_starts_with_the_current_total(shell: Shell, fake_dlx: FakeDLXFactory) -> None:
    release = Event()

    def receive(_texts: list[str], step: str) -> str:
        assert release.wait(5)
        return step

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = receive
        shell.set_dlx_connection("", TranslationJob(translator=translator))
        text = "\n\n".join(["a" * 1400] * 15)
        try:
            write(shell, text)
            shell.translation.update_counter()
            write(shell, f"{text}\n\nlast")
            click(shell, "translate")
            assert shell.operations.maximum == 16
            assert _counter(shell)[1] == 16
        finally:
            release.set()
            shell.stop_translation()


def test_swap_keeps_source_text_when_result_is_empty(shell: Shell) -> None:
    assert not item(shell, "swap").isEnabled()
    shell.translation.choose_source("DE")
    shell.translation.choose_target("EN-GB")
    write(shell, "Hallo")
    click(shell, "swap")
    assert shell.selected_languages == (Language.EN, Language.DE)
    assert document_text(shell.translation.source_document) == "Hallo"
    assert not result(shell)


def test_language_choices(shell: Shell) -> None:
    source = [choice["code"] for choice in shell.source_languages]
    target = [choice["code"] for choice in shell.target_languages]
    assert source[0] == Language.AUTO
    assert set(source) == {language for language in Language if language.can_be_source}
    assert set(target) == {language for language in Language if language.can_be_target}
    assert item(shell, "source_languages").property("count") == len(source)
    assert item(shell, "target_languages").property("count") == len(target)


def test_unavailable_translation_and_swap_are_disabled(shell: Shell) -> None:
    reason = "Set DLX_DEEPLX_URL to translate."
    shell.set_dlx_connection(reason)
    shell.translation.choose_source(Language.AUTO)
    write(shell, "A phrase")
    assert reason in _status(shell)
    assert not item(shell, "translate").isEnabled()
    assert not item(shell, "swap").isEnabled()
    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert not shell.is_busy


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_both_enter_keys_translate_the_exact_text(
    qtbot: QtBot, shell: Shell, fake_dlx: FakeDLXFactory, key: Qt.Key
) -> None:
    text = "  Hallo\u00a0Welt\n"
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        shell.set_dlx_connection("", TranslationJob(translator=translator, request_delay=0))
        write(shell, text)
        item(shell, "source_text").forceActiveFocus()
        qtbot.waitUntil(shell.window.isActive)
        QTest.keyClick(shell.window, key, Qt.KeyboardModifier.ControlModifier)
        assert shell.is_busy
        qtbot.waitUntil(lambda: not shell.is_busy)
    assert document_text(shell.translation.source_document) == text
    assert result(shell) == "  [UK] Hallo\u00a0Welt\n"
