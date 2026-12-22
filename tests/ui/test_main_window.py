"""Exercise the main window's translation controls."""

from threading import Event
from time import perf_counter
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory

from dlx_tray.core import chunker
from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.glossary import Glossary
from dlx_tray.ui.main_window import MainWindow


@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    window = MainWindow(source=Language.DE, target=Language.EN_GB, chunk_size=200)
    qtbot.addWidget(window)
    return window


def test_language_choices(window: MainWindow) -> None:
    source = window.source_languages
    target = window.target_languages
    assert source.currentData() == Language.DE
    assert target.currentData() == Language.EN_GB
    assert source.itemData(0) == Language.AUTO
    assert {source.itemData(i) for i in range(source.count())} == {
        lang for lang in Language if lang.can_be_source
    }
    assert {target.itemData(i) for i in range(target.count())} == {
        lang for lang in Language if lang.can_be_target
    }


def test_counter_counts_utf16_units_and_translatable_chunks(window: MainWindow) -> None:
    assert window.counter.text() == "0 characters · 0 chunks"
    assert not window.translate_button.isEnabled()
    window.source_editor.setPlainText(" \n\t")
    assert window.counter.text() == "3 characters · 0 chunks"
    assert not window.translate_button.isEnabled()
    window.source_editor.setPlainText("  " + "a" * 199 + "\U0001f600")
    assert window.counter.text() == "203 characters · 2 chunks"
    assert window.translate_button.isEnabled()


def test_button_and_shortcut_emit_translation_request(window: MainWindow, qtbot: QtBot) -> None:
    window.show()
    window.activateWindow()
    window.source_editor.setFocus()
    qtbot.waitUntil(window.source_editor.hasFocus)
    text = "  Hallo\u00a0Welt\n"
    window.source_editor.setPlainText(text)
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        with qtbot.waitSignal(window.translation_requested) as request:
            qtbot.keyClick(window.source_editor, key, Qt.KeyboardModifier.ControlModifier)
        assert request.args == [text, Language.DE, Language.EN_GB]

    qtbot.keyClick(window.source_editor, Qt.Key.Key_Return)
    with qtbot.waitSignal(window.translation_requested) as request:
        qtbot.mouseClick(window.translate_button, Qt.MouseButton.LeftButton)
    assert request.args == ["\n" + text, Language.DE, Language.EN_GB]


def test_swap_uses_base_source_language_and_exchanges_texts(window: MainWindow) -> None:
    window.source_editor.setPlainText("Guten\u00a0Tag")
    window.result_editor.setPlainText("Hello\n\nthere")
    window.swap_button.click()
    assert window.source_languages.currentData() == Language.EN
    assert window.target_languages.currentData() == Language.DE
    assert window.source_editor.toPlainText() == "Hello\n\nthere"
    assert window.result_editor.document().toRawText() == "Guten\u00a0Tag"
    # The next typed character belongs at the start of the exchanged text.
    assert window.source_editor.textCursor().position() == 0
    assert window.result_editor.textCursor().position() == 0


@pytest.mark.usefixtures("ai_available")
def test_swap_updates_the_glossary_label_without_a_result(window: MainWindow) -> None:
    window.ai_button.click()
    window.set_glossary_provider(None, 1)
    window._active_glossary = (Glossary("Terms", Language.DE, Language.EN), ())
    window.target_languages.setCurrentIndex(window.target_languages.findData(Language.EN.value))
    assert window.glossary_selector.text() == "Glossary: Terms"
    window.swap_button.click()
    assert window.glossary_selector.text() == "Choose glossary…"
    window.swap_button.click()
    assert window.glossary_selector.text() == "Glossary: Terms"


def test_swap_keeps_source_text_when_result_is_empty(window: MainWindow) -> None:
    window.source_editor.setPlainText("Hallo")
    window.swap_button.click()
    assert window.source_languages.currentData() == Language.EN
    assert window.target_languages.currentData() == Language.DE
    assert window.source_editor.toPlainText() == "Hallo"
    assert window.result_editor.document().isEmpty()


def test_swap_is_disabled_for_auto_detect(window: MainWindow) -> None:
    window.source_languages.setCurrentIndex(window.source_languages.findData(Language.AUTO.value))
    assert not window.swap_button.isEnabled()


def test_copy_uses_the_entire_read_only_result(window: MainWindow) -> None:
    assert window.result_editor.isReadOnly()
    assert not window.copy_button.isEnabled()
    text = "Hello\u00a0there\n\nGoodbye"
    window.result_editor.setPlainText(text)
    window.copy_button.click()
    assert QApplication.clipboard().text() == text
    window.result_editor.clear()
    assert not window.copy_button.isEnabled()


def _type(window: MainWindow, text: str) -> None:
    cursor = window.source_editor.textCursor()
    cursor.setPosition(1000)
    cursor.insertText(text)


def test_long_text_is_counted_after_a_pause(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    split = Mock(wraps=chunker.split_segment)
    monkeypatch.setattr(chunker, "split_segment", split)
    window.source_editor.setPlainText("\n\n".join(["a" * 199] * 200))
    # The text can be translated before its chunks are counted.
    assert window.translate_button.isEnabled()
    assert window.counter.text() == "0 characters · 0 chunks"
    for _ in range(3):
        _type(window, "b")
    split.assert_not_called()
    qtbot.waitUntil(lambda: window.counter.text() == "40201 characters · 201 chunks")
    window.source_editor.setPlainText("short")
    assert window.counter.text() == "5 characters · 1 chunks"
    window.source_editor.setPlainText("\n" * 30_000)
    qtbot.waitUntil(lambda: not window.translate_button.isEnabled())
    assert window.counter.text() == "30000 characters · 0 chunks"


def test_translation_starts_with_the_current_total(qtbot: QtBot, fake_dlx: FakeDLXFactory) -> None:
    release = Event()

    def receive(_texts: list[str], step: str) -> str:
        assert release.wait(5)
        return step

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = receive
        window = MainWindow(translation_job=TranslationJob(translator=translator))
        qtbot.addWidget(window)
        try:
            window.source_editor.setPlainText("\n\n".join(["a" * 1400] * 15))
            window.translation.update_counter()
            window.source_editor.appendPlainText("\nlast")
            window.translate_button.click()
            assert window.progress_bar.maximum() == 16
            assert "16 chunks" in window.counter.text()
        finally:
            release.set()
            window.stop_translation()


def test_counter_performance_on_a_long_text(window: MainWindow) -> None:
    window.source_editor.setPlainText(("word " * 200 + "\n\n") * 500)
    assert window.source_editor.document().characterCount() > 500_000
    elapsed: list[float] = []

    def timed() -> None:
        started = perf_counter()
        window.translation._source_edited()
        elapsed.append(perf_counter() - started)

    document = window.source_editor.document()
    document.contentsChanged.disconnect(window.translation._source_edited)
    document.contentsChanged.connect(timed)
    for _ in range(10):
        _type(window, "x")
    assert len(elapsed) == 10
    # The median tolerates a pause caused by another process.
    assert sorted(elapsed)[5] < 0.01
