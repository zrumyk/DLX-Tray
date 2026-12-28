"""Offer the second language on the Text page for a text that needs no translation."""

from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from threading import Event
from typing import Any, cast
from unittest.mock import Mock

import httpx
import pytest
import respx
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.fakes.fake_gemini import gemini_answer, gemini_client, gemini_input, gemini_route
from tests.ui.conftest import RunShell
from tests.ui.qml_view import click, item, open_page, result, use_ai, write

from dlx_tray.config import Settings, UiLanguage
from dlx_tray.core.models import Formality, Language, RateLimitedError, TranslationResult
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.gemini_usage import GeminiLimits
from dlx_tray.services.cache import TranslationCache
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell

TEXT = "Гавань порожня."
ALREADY = "The text is already in the target language."
BUTTON = "translate_into_second"


class Echo:
    """Give a text back as it is if it is already in the target language."""

    name = "dlx"

    def __init__(self, detected: Language | None = Language.UK, *, rewrites: bool = False) -> None:
        self.detected = detected
        self.rewrites = rewrites
        self.asked: list[tuple[str, Language, Language]] = []
        self.held = Event()
        self.held.set()

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
        **_options: object,
    ) -> list[TranslationResult]:
        self.asked += [(text, source, target) for text in texts]
        self.held.wait(10)
        same = not self.rewrites and target.base is (self.detected or Language.UK)
        return [
            TranslationResult(text if same else f"[{target}] {text}", self.detected, self.name)
            for text in texts
        ]

    @property
    def targets(self) -> list[Language]:
        return [target for _text, _source, target in self.asked]


type Translate = Callable[..., Echo]


@pytest.fixture
def translate(shell: Shell, qtbot: QtBot) -> Iterator[Translate]:
    """Translate a text with the button, and wait for its end."""

    def translate(translator: Echo | None = None, text: str = TEXT) -> Echo:
        translator = translator or Echo()
        job = TranslationJob(translator=translator, request_delay=0)
        shell.set_dlx_connection("DLX ready", job)
        write(shell, text)
        click(shell, "translate")
        qtbot.waitUntil(lambda: not shell.is_busy)
        return translator

    yield translate
    shell.automatic.wait()


def _offered(shell: Shell) -> bool:
    return item(shell, "second_note").isVisible()


def _spoken(shell: Shell) -> str:
    """The whole name of the button, which a narrow window shortens."""
    face = QAccessible.queryAccessibleInterface(item(shell, BUTTON))
    return face.text(QAccessible.Text.Name)


def test_one_button_translates_into_the_second_language(
    shell: Shell, translate: Translate, qtbot: QtBot, tmp_path: Path
) -> None:
    shell.set_history(tmp_path / "history.sqlite3", enabled=True, limit=5)
    assert not _offered(shell)
    echo = translate()
    assert _offered(shell) and shell.status.text == ALREADY and result(shell) == TEXT
    qtbot.wait(100)
    # Nothing is sent before the click.
    assert echo.targets == [Language.UK] and shell.translation.target_code == "UK"
    echo.held.clear()
    click(shell, BUTTON)
    assert shell.is_busy and not _offered(shell)
    assert shell.translation.target_code == "EN-US"
    echo.held.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert echo.targets == [Language.UK, Language.EN_US]
    assert result(shell) == f"[EN-US] {TEXT}" and shell.status.text == "Translation complete."
    assert not _offered(shell)
    targets = [entry.target_lang for entry in HistoryStore(tmp_path / "history.sqlite3", 5).list()]
    assert targets == [Language.EN_US, Language.UK]


@pytest.mark.parametrize(
    ("target", "detected", "rewrites", "second"),
    [
        (Language.UK, None, False, "English (American)"),
        (Language.UK, Language.EN, False, ""),
        # Another spelling of English is still English, and the offer is never English.
        (Language.EN_US, Language.EN, True, "Ukrainian"),
        (Language.EN_GB, Language.EN, False, "Ukrainian"),
        (Language.PT_BR, Language.PT, False, "English (American)"),
        (Language.PT_BR, Language.PT, True, ""),
        (Language.PT_PT, Language.PT, True, ""),
        (Language.ZH_HANT, Language.ZH, False, "English (American)"),
        (Language.ZH_HANS, Language.ZH, True, ""),
    ],
)
def test_regional_variants(
    shell: Shell,
    translate: Translate,
    target: Language,
    detected: Language | None,
    rewrites: bool,
    second: str,
) -> None:
    shell.translation.choose_target(target.value)
    translate(Echo(detected, rewrites=rewrites))
    assert _offered(shell) is bool(second)
    assert shell.status.text == (ALREADY if second else "Translation complete.")
    if second:
        assert _spoken(shell) == f"Translate into {second}"


def test_a_chosen_source_language_counts_like_a_detected_one(
    shell: Shell, translate: Translate, qtbot: QtBot
) -> None:
    shell.translation.choose_source("DE")
    # The user says that the text is German, so its unchanged words are a translation.
    translate(Echo(None))
    assert not _offered(shell)
    shell.translation.choose_source("UK")
    echo = translate(Echo(None))
    assert _offered(shell)
    click(shell, BUTTON)
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert echo.asked[-1] == (TEXT, Language.UK, Language.EN_US)


def test_a_text_without_words_is_not_in_a_language(shell: Shell) -> None:
    shell.translation._mark_current("\n", "\n", "")
    assert not _offered(shell)


def test_the_words_belong_to_this_text_and_language(
    shell: Shell, translate: Translate, qtbot: QtBot
) -> None:
    translate()
    shell.translation.choose_target("DE")
    assert not _offered(shell)
    qtbot.waitUntil(lambda: shell.status.text == "DLX ready")
    shell.translation.choose_target("UK")
    assert _offered(shell)
    translate()
    write(shell, "Інший текст")
    assert not _offered(shell)
    qtbot.waitUntil(lambda: shell.status.text == "DLX ready")


def test_without_a_connection_the_button_waits(
    shell: Shell, translate: Translate, qtbot: QtBot
) -> None:
    echo = translate()
    shell.set_dlx_connection("DLX is unavailable")
    button = item(shell, BUTTON)
    assert _offered(shell) and not button.isEnabled()
    assert shell.status.text == ALREADY
    # A screen reader hears the reason.
    face = QAccessible.queryAccessibleInterface(button)
    assert face.text(QAccessible.Text.Description) == "DLX is unavailable"
    shell.second.translate()
    assert not shell.is_busy and shell.translation.target_code == "UK"
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=echo, request_delay=0))
    assert button.isEnabled()
    # Without a key "Translate" leads to the settings, and so does this button.
    shell.set_dlx_connection("Add a key", requires_settings=True)
    with qtbot.waitSignal(shell.settings_requested):
        shell.second.translate()
    assert shell.translation.target_code == "UK" and len(echo.asked) == 1


def test_translation_while_typing_asks_only_after_the_click(
    shell: Shell, qtbot: QtBot, translate: Translate
) -> None:
    echo = Echo()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=echo, request_delay=0))
    shell.automatic._typing.setInterval(30)
    shell.automatic.set_connection(SingleRequest(cast(DeeplxTranslator, echo)))
    shell.automatic.set_enabled(True)
    said = Mock()
    shell.status.changed.connect(lambda: said(shell.status.message))
    write(shell, TEXT)
    qtbot.waitUntil(lambda: _offered(shell))
    assert shell.status.text == ALREADY
    write(shell, f"{TEXT} Знову.")
    assert not _offered(shell)
    qtbot.waitUntil(lambda: _offered(shell))
    # The same words stay in the status, so a screen reader does not repeat them.
    values = [call.args[0] for call in said.call_args_list]
    assert "" not in values[values.index(ALREADY) :]
    qtbot.wait(150)
    assert echo.targets == [Language.UK] * 2
    click(shell, BUTTON)
    qtbot.waitUntil(lambda: not shell.is_busy)
    qtbot.wait(150)
    # Neither the new language nor the end of the translation sends the text once more.
    assert echo.targets == [Language.UK, Language.UK, Language.EN_US]
    shell.translation.choose_target("UK")
    qtbot.waitUntil(lambda: _offered(shell))
    shell.clear_source()
    assert not _offered(shell)
    qtbot.waitUntil(lambda: shell.status.text == "DLX ready")


@pytest.mark.parametrize(
    "end", ["failed", "too_long", "stopped", "off", "disconnected", "blank", "hidden"]
)
def test_the_words_go_if_no_answer_to_the_new_text_comes(
    shell: Shell, qtbot: QtBot, translate: Translate, end: str
) -> None:
    echo = Echo()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=echo, request_delay=0))
    shell.automatic._typing.setInterval(30)
    shell.automatic.set_connection(SingleRequest(cast(DeeplxTranslator, echo)))
    shell.automatic.set_enabled(True)
    write(shell, TEXT)
    qtbot.waitUntil(lambda: _offered(shell))
    if end == "failed":
        echo.translate = Mock(side_effect=RuntimeError)
    elif end == "stopped":
        echo.translate = Mock(side_effect=RateLimitedError("invented", retry_after=0.05))
    elif end == "disconnected":
        shell.automatic.set_connection(None)
        shell.set_dlx_connection("DLX is unavailable")
        assert shell.status.text == ALREADY
    elif end == "off":
        shell.automatic._typing.setInterval(60_000)
    if end == "hidden":
        open_page(shell, "files")
        shell.translation.choose_target("DE")
    elif end == "blank":
        write(shell, "   ")
    else:
        write(shell, "The harbour is empty." * (1_000 if end == "too_long" else 1))
    if end == "off":
        qtbot.wait(20)
        assert shell.status.message == ALREADY
        shell.automatic.set_enabled(False)
    qtbot.waitUntil(lambda: shell.status.message == "")
    if end in ("failed", "too_long", "stopped"):
        qtbot.waitUntil(lambda: shell.automatic.state == end)


@pytest.mark.parametrize("typing", [False, True])
def test_a_text_with_translated_parts_is_not_called_ready(
    shell: Shell, qtbot: QtBot, translate: Translate, tmp_path: Path, typing: bool
) -> None:
    class Mixed(Echo):
        """Name the language of every request by itself, as DLX does."""

        def translate(self, texts: Sequence[str], *args: Any, **options: Any) -> Any:
            english = "harbour" in texts[0]
            self.detected = Language.EN if english else Language.UK
            return super().translate(texts, *args, **options)

    mixed = Mixed()
    # Short lines go together, so each language needs a part of its own.
    first = TEXT * 90 + "\n"
    if not typing:
        translate(mixed, first + "\n".join(f"The harbour {n}. " * 80 for n in range(9)))
        assert len({text for text, _source, _target in mixed.asked}) > 2
    else:
        cache = TranslationCache(tmp_path / "cache.db")
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=mixed))
        shell.automatic._typing.setInterval(30)
        shell.automatic.set_connection(SingleRequest(cast(DeeplxTranslator, mixed), cache=cache))
        shell.automatic.set_enabled(True)
        write(shell, TEXT)
        qtbot.waitUntil(lambda: _offered(shell))
        # The first paragraph comes from the cache, so only the new one is asked for.
        write(shell, f"{TEXT}\n\nThe harbour is empty.")
        qtbot.waitUntil(lambda: shell.automatic.state == "current")
    assert shell.translation.detected_source is Language.UK
    assert not _offered(shell) and shell.status.message != ALREADY


def test_an_answer_while_typing_leaves_another_message(
    shell: Shell, qtbot: QtBot, translate: Translate
) -> None:
    echo = Echo()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=echo, request_delay=0))
    shell.automatic._typing.setInterval(30)
    shell.automatic.set_connection(SingleRequest(cast(DeeplxTranslator, echo)))
    shell.automatic.set_enabled(True)
    write(shell, TEXT)
    shell.show_message("Another message")
    qtbot.waitUntil(lambda: _offered(shell))
    assert shell.status.message == "Another message"


def test_an_answer_behind_another_page_leaves_its_status(
    shell: Shell, qtbot: QtBot, translate: Translate
) -> None:
    echo = Echo()
    echo.held.clear()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=echo, request_delay=0))
    shell.automatic._typing.setInterval(10)
    shell.automatic.set_connection(SingleRequest(cast(DeeplxTranslator, echo)))
    shell.automatic.set_enabled(True)
    write(shell, TEXT)
    qtbot.waitUntil(lambda: bool(echo.asked))
    open_page(shell, "files")
    echo.held.set()
    qtbot.waitUntil(lambda: shell.translation.is_already_in_target)
    assert shell.status.message == ""
    open_page(shell, "text")
    assert _offered(shell)


@respx.mock
def test_ai_names_its_price_before_the_click(shell: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    targets: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        data = gemini_input(request)
        targets.append(data["target_lang"])
        same = data["target_lang"] == "UK"
        return gemini_answer(
            {
                "segments": [
                    {
                        "index": segment["index"],
                        "text": segment["text"] if same else "The harbour is empty.",
                        "detected_source": "UK",
                    }
                    for segment in data["segments"]
                ]
            }
        )

    gemini_route(respx, "translate").mock(side_effect=answer)
    client = gemini_client(tmp_path, paid="b")
    use_ai(shell)
    shell.set_dlx_connection("AI is ready", TranslationJob(translator=client, request_delay=0))
    shell.set_ai_prices(client, GeminiLimits())
    write(shell, TEXT)
    click(shell, "translate")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert _offered(shell) and shell.status.message == ALREADY
    price = item(shell, "ai_price")
    assert price.isVisible() and "cent" in price.property("text")
    assert item(shell, BUTTON).property("leadsToAi")
    # The other sheet has no translation yet, and this one keeps its words.
    use_ai(shell, False)
    assert not _offered(shell)
    qtbot.waitUntil(lambda: shell.status.message == "")
    use_ai(shell)
    assert _offered(shell) and targets == ["UK"]
    click(shell, BUTTON)
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert targets == ["UK", "EN-US"] and result(shell) == "The harbour is empty."
    assert not _offered(shell)


def test_the_keyboard_reaches_the_button(shell: Shell, translate: Translate, qtbot: QtBot) -> None:
    echo = translate()
    button = item(shell, BUTTON)
    item(shell, "result_text").forceActiveFocus()
    for _ in range(4):
        if button.hasActiveFocus():
            break
        QTest.keyClick(shell.window, Qt.Key.Key_Tab)
    assert button.hasActiveFocus()
    face = QAccessible.queryAccessibleInterface(button)
    assert face.role() == QAccessible.Role.Button
    assert face.text(QAccessible.Text.Name) == "Translate into English (American)"
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert echo.targets[-1] is Language.EN_US and len(echo.asked) == 2
    # The button is gone, so the keys go on at "Translate".
    assert item(shell, "translate").hasActiveFocus()


@pytest.mark.parametrize("ai", [False, True])
@pytest.mark.parametrize("language", ["en", "uk"])
def test_the_smallest_window_has_room_for_the_longest_name(
    qapp: QApplication,
    shell: Shell,
    translate: Translate,
    qtbot: QtBot,
    language: UiLanguage,
    ai: bool,
) -> None:
    with interface_language(qapp, language):
        shell._engine.retranslate()
        shell.window.resize(640, 480)
        shell.second.set_choice(lambda: Language.PT_BR)
        if ai:
            use_ai(shell)
        translate()
        QTest.qWait(50)
        note, button = item(shell, "second_note"), item(shell, BUTTON)
        name = shell.second.name
        assert button.property("text") == name
        full = QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Name)
        assert name in full and full != name
        # The fonts of the tests are wider than those of Windows, so only the heights count here.
        assert button.mapToItem(note, QPointF(0, button.height())).y() <= note.height()
        copy = item(shell, "copy_result")
        assert note.mapToScene(QPointF(0, note.height())).y() <= copy.mapToScene(QPointF()).y()
        # At least two lines of the translation stay in sight while no notes of AI stand below.
        assert item(shell, "result_pane").height() >= 60
        shell.second.set_choice(lambda: Language.DE)
        shell.window.resize(2000, 640)
        qtbot.waitUntil(lambda: button.property("text") == _spoken(shell))
        right = button.mapToItem(note, QPointF(button.width(), 0)).x()
        assert right <= note.width() and note.height() <= 44


def test_other_choices_for_ai_leave_the_room_to_this_line(
    shell: Shell, translate: Translate, qtbot: QtBot
) -> None:
    use_ai(shell)
    echo = translate()
    shell.tools.choose_register("literary")
    # "Translate" itself translates again, and two lines would hide the text of a small window.
    assert shell.text_made_differently and not item(shell, "text_made_differently").isVisible()
    assert _offered(shell)
    click(shell, BUTTON)
    qtbot.waitUntil(lambda: not shell.is_busy)
    shell.tools.choose_register("neutral")
    assert item(shell, "text_made_differently").isVisible() and len(echo.asked) == 2


def test_the_popup_and_the_page_share_the_second_language(
    run_shell: RunShell, fake_dlx: FakeDLXFactory, qtbot: QtBot, tmp_path: Path
) -> None:
    def check(shell: Shell) -> None:
        assert shell.second.name == "German"
        shell.popup.second_chosen.emit(Language.PL)
        assert shell.second.name == "Polish"
        qtbot.waitUntil(lambda: shell.translation.can_start)
        write(shell, TEXT)
        click(shell, "translate")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert _offered(shell) and _spoken(shell) == "Translate into Polish"
        click(shell, BUTTON)
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert result(shell) == f"[PL] {TEXT}"
        # Another target from the list or the button does not change the second language.
        saved = Settings.load(tmp_path / "settings.json", env_file=None)
        assert saved.second_lang is Language.PL

    with fake_dlx([]) as server:
        server.detected = "UK"
        run_shell(
            Settings.model_validate(
                {
                    "deeplx_url": server.url,
                    "deeplx_token": server.token,
                    "second_lang": "DE",
                    "ui_language": "en",
                }
            ),
            check,
        )
