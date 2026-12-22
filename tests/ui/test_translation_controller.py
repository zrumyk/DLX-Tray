"""Run the translation workflow through its controller, without a window."""

from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtGui import QTextDocument
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory

from dlx_tray.core.models import DEFAULT_TRANSLATION_OPTIONS, Language, ProviderUnavailableError
from dlx_tray.core.pipeline import FailureAction, TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.translation_controller import (
    ChunkFailure,
    TranslationController,
    document_text,
)

type MakeController = Callable[..., TranslationController]


@pytest.fixture
def make(qtbot: QtBot) -> Iterator[MakeController]:
    made: list[TranslationController] = []

    def create(
        job: TranslationJob | None = None,
        source: Language = Language.AUTO,
        target: Language = Language.EN,
    ) -> TranslationController:
        controller = TranslationController(
            Operations(), QTextDocument(), QTextDocument(), job=job, source=source, target=target
        )
        made.append(controller)
        return controller

    yield create
    for controller in made:
        controller.operations.shut_down()


def _start(controller: TranslationController) -> None:
    controller.translate(
        document_text(controller.source_document),
        *controller.languages,
        DEFAULT_TRANSLATION_OPTIONS,
    )


def _translate(qtbot: QtBot, controller: TranslationController) -> None:
    with qtbot.waitSignal(controller.operations.stopped):
        _start(controller)


def _messages(controller: TranslationController) -> list[str]:
    messages: list[str] = []
    controller.message_changed.connect(messages.append)
    return messages


def test_translation_streams_detects_and_saves_history(
    qtbot: QtBot, make: MakeController, fake_dlx: FakeDLXFactory, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        controller = make(TranslationJob(translator=translator, request_delay=0))
        controller.set_history(path, enabled=True, limit=2)
        messages = _messages(controller)
        busy: list[bool] = []
        controller.operations.busy_changed.connect(busy.append)
        controller.target_language = Language.UK
        controller.source_document.setPlainText("One\u00a0two\n\nthree")
        assert controller.can_translate and not controller.can_swap
        _start(controller)
        assert not controller.can_translate
        assert controller.operations.maximum == 2
        # A second request must not replace the running one.
        _start(controller)
        qtbot.waitUntil(lambda: not controller.operations.is_busy)

    assert document_text(controller.result_document) == "[UK] One\u00a0two\n\n[UK] three"
    assert controller.provider_text == "Provider: DLX"
    assert controller.diagnostic_provider == "dlx"
    assert controller.detected_source == Language.EN and controller.can_swap
    assert messages == ["", "Translation complete."]
    assert busy == [True, False]
    assert [entry.source_text for entry in HistoryStore(path, 2).list()] == [
        "One\u00a0two\n\nthree"
    ]


def test_swap_exchanges_languages_and_texts(qtbot: QtBot, make: MakeController) -> None:
    controller = make(source=Language.DE, target=Language.EN_GB)
    controller.source_document.setPlainText("Guten\u00a0Tag")
    controller.result_document.setPlainText("Hello\n\nthere")
    with qtbot.waitSignal(controller.languages_changed):
        controller.swap()
    assert controller.languages == (Language.EN, Language.DE)
    assert document_text(controller.source_document) == "Hello\n\nthere"
    assert document_text(controller.result_document) == "Guten\u00a0Tag"


@pytest.mark.parametrize("change", ["edit", "source", "target"])
def test_detected_language_is_dropped_when_the_input_changes(
    qtbot: QtBot, make: MakeController, fake_dlx: FakeDLXFactory, change: str
) -> None:
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        controller = make(TranslationJob(translator=translator), target=Language.UK)
        controller.source_document.setPlainText("Hello")
        _translate(qtbot, controller)
    assert controller.detected_source == Language.EN
    if change == "edit":
        controller.source_document.setPlainText("Bonjour")
    elif change == "source":
        controller.set_source_language(Language.FR)
        controller.set_source_language(Language.AUTO)
    else:
        controller.set_target_language(Language.DE)
    assert controller.detected_source is None and not controller.can_swap


def test_cancel_during_a_retry_keeps_the_text_and_offers_a_key(
    qtbot: QtBot, make: MakeController, fake_dlx: FakeDLXFactory, tmp_path: Path
) -> None:
    # Together the paragraphs are too long for one grouped request.
    first, second = "a" * 751, "b" * 751
    path = tmp_path / "history.sqlite3"
    with fake_dlx(["ok", "429"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        job = TranslationJob(translator=dlx, max_units=751, request_delay=0)
        controller = make()
        controller.set_connection("DLX ready", job, can_add_api_key=True)
        controller.set_history(path, enabled=True, limit=2)
        messages = _messages(controller)
        controller.source_document.setPlainText(f"{first}\n\n{second}")
        _start(controller)
        qtbot.waitUntil(lambda: controller.retry_text.startswith("Rate limited. Retrying in"))
        assert not controller.key_offered
        controller.operations.cancel()
        assert controller.operations.text == "Cancelling…"
        assert not controller.operations.can_cancel
        qtbot.waitUntil(lambda: not controller.operations.is_busy)

    assert document_text(controller.result_document) == f"[EN] {first}\n\n"
    assert messages[-1] == "Translation cancelled."
    assert controller.retry_text == "DLX rate limit reached."
    assert not path.exists()
    assert controller.key_offered
    with qtbot.waitSignal(controller.settings_requested):
        controller.open_key_settings()
    assert not controller.key_offered


@pytest.mark.parametrize("action", [*FailureAction, "withdrawn"])
def test_failure_waits_for_one_answer(
    qtbot: QtBot, make: MakeController, fake_dlx: FakeDLXFactory, action: FailureAction | str
) -> None:
    first, second, third = (letter * 750 + "." for letter in "abc")
    prefix = f"[EN] {first}\n\n"
    failures: list[ChunkFailure] = []
    with fake_dlx(["ok", "503", "ok"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        controller = make(
            TranslationJob(
                translator=dlx, max_units=751, request_delay=0, retry_policy=RetryPolicy(1)
            )
        )
        controller.failure_raised.connect(failures.append)
        controller.source_document.setPlainText(f"{first}\n\n{second}\n\n{third}")
        _start(controller)
        qtbot.waitUntil(lambda: bool(failures))
        failure = failures[0]
        assert (failure.number, failure.total, failure.count) == (2, 3, 1)
        assert isinstance(failure.error, ProviderUnavailableError) and not failure.in_file
        assert document_text(controller.result_document) == prefix
        if isinstance(action, FailureAction):
            controller.answer_failure(action)
        else:
            with qtbot.waitSignal(controller.failure_withdrawn):
                controller.operations.cancel()
        qtbot.waitUntil(lambda: not controller.operations.is_busy)

    assert len(failures) == 1
    expected = {
        FailureAction.CONTINUE: f"{prefix}[EN] {second}\n\n[EN] {third}",
        FailureAction.SKIP: f"{prefix}{second}\n\n[EN] {third}",
    }.get(action, prefix)  # type: ignore[arg-type]
    assert document_text(controller.result_document) == expected


def test_cancel_is_refused_once_history_is_being_written(
    qtbot: QtBot,
    make: MakeController,
    fake_dlx: FakeDLXFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()

    def open_store(path: Path, limit: int) -> HistoryStore:
        assert release.wait(5)
        return HistoryStore(path, limit)

    monkeypatch.setattr("dlx_tray.ui.translation_controller.HistoryStore", open_store)
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        controller = make(TranslationJob(translator=translator))
        messages = _messages(controller)
        # The folder in place of a database makes the save fail.
        controller.set_history(tmp_path, enabled=True, limit=2)
        controller.source_document.setPlainText("Hello")
        _start(controller)
        try:
            saving = "Saving translation to history…"
            qtbot.waitUntil(lambda: controller.operations.text == saving)
            controller.operations.cancel()
            assert controller.operations.text == saving
        finally:
            release.set()
        qtbot.waitUntil(lambda: not controller.operations.is_busy)
    assert messages[-1] == "Translation complete. Could not save to history."


def test_connection_controls_availability(make: MakeController) -> None:
    controller = make()
    controller.source_document.setPlainText("Hello")
    controller.set_connection("DLX unavailable")
    assert not controller.can_translate and controller.unavailable_reason == "DLX unavailable"
    controller.set_connection("Add a DeepL API key in Settings", requires_settings=True)
    assert controller.can_translate
    controller.source_document.setPlainText(" \n")
    assert not controller.can_translate
    assert controller.counter_text == "2 characters · 0 chunks"
