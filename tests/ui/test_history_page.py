"""Browse, open and delete saved translations on the QML page with a real SQLite file."""

from collections.abc import Callable
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import click, item

from dlx_tray.core.models import (
    Language,
    NoteKind,
    PhilologicalNote,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.shell import Shell


@pytest.fixture
def store(shell: Shell, tmp_path: Path) -> HistoryStore:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=10)
    return HistoryStore(path, 10)


@pytest.fixture
def show(shell: Shell, qtbot: QtBot) -> Callable[[], None]:
    def click_page() -> None:
        click(shell, "nav_history")
        qtbot.waitUntil(lambda: _message(shell) != "Loading history…")

    return click_page


def _add(
    store: HistoryStore,
    source: str,
    target: str = "Переклад",
    file_name: str | None = None,
    annotations: TranslationAnnotations | None = None,
    provider: str = "dlx",
) -> None:
    store.add(
        source_lang=Language.EN,
        target_lang=Language.UK,
        source_text=source,
        target_text=target,
        file_name=file_name,
        provider=provider,
        annotations=annotations,
    )


def _message(shell: Shell) -> str:
    return item(shell, "history_message").property("text")


def _press(shell: Shell, key: Qt.Key) -> None:
    QTest.keyClick(shell.window, key)


def test_entries_are_searched_browsed_and_opened(
    shell: Shell, qtbot: QtBot, store: HistoryStore, show: Callable[[], None]
) -> None:
    for source in ("alpha", "beta", "gamma"):
        _add(store, source, source.upper(), file_name="b.txt" if source == "beta" else None)
    show()
    assert _message(shell) == "Entries: 3"
    entries = item(shell, "history_list_view")
    assert item(shell, "history_source_text").property("text") == "gamma"
    entries.forceActiveFocus()
    _press(shell, Qt.Key.Key_Down)
    assert item(shell, "history_source_text").property("text") == "beta"
    assert item(shell, "history_target_text").property("text") == "BETA"
    heading = item(shell, "history_heading").property("text")
    assert heading.startswith("b.txt · Today, ") and heading.endswith("Provider: DLX")
    _press(shell, Qt.Key.Key_End)
    _press(shell, Qt.Key.Key_Down)
    assert shell.history.row == 2
    position = entries.mapToScene(QPointF(50, 20)).toPoint()
    QTest.mouseClick(
        shell.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, position
    )
    assert shell.history.row == 0

    item(shell, "history_search").forceActiveFocus()
    for letter in "ALP":
        _press(shell, Qt.Key(ord(letter)))
    assert not item(shell, "history_open").isEnabled()
    qtbot.waitUntil(lambda: _message(shell) == "Entries: 1")
    entries.forceActiveFocus()
    _press(shell, Qt.Key.Key_Return)
    assert item(shell, "source_text").hasActiveFocus()
    assert item(shell, "source_text").property("text") == "alpha"
    assert item(shell, "result_text").property("text") == "ALPHA"
    assert shell.selected_languages == (Language.EN, Language.UK)
    assert not item(shell, "notes_list").isVisible()


def test_translations_by_ai_have_a_sign(
    shell: Shell, store: HistoryStore, show: Callable[[], None]
) -> None:
    # Some texts had parts from the cache of another service.
    for source, provider in (("alpha", "dlx"), ("beta", "cloud_ai"), ("gamma", "dlx, cloud_ai")):
        _add(store, source, provider=provider)
    show()

    def signs(parent: QQuickItem) -> list[bool]:
        found = [parent.isVisible()] if parent.objectName() == "entry_ai" else []
        return found + [each for child in parent.childItems() for each in signs(child)]

    QTest.qWait(50)
    assert sorted(signs(item(shell, "history_list_view"))) == [False, True, True]
    # The newest entry is chosen first.
    assert "Provider: DLX, Gemini" in item(shell, "history_heading").property("text")


def test_deleting_and_clearing(
    shell: Shell, qtbot: QtBot, store: HistoryStore, show: Callable[[], None]
) -> None:
    for source in ("alpha", "beta", "gamma"):
        _add(store, source)
    show()
    shell.history.select(1)
    click(shell, "history_delete")
    qtbot.waitUntil(lambda: _message(shell) == "Entries: 2")
    assert [entry.source_text for entry in store.list()] == ["gamma", "alpha"]
    assert item(shell, "history_source_text").property("text") == "alpha"

    item(shell, "history_search").setProperty("text", "gamma")
    qtbot.waitUntil(lambda: _message(shell) == "Entries: 1")
    click(shell, "history_clear")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    assert "outside this search" in item(shell, "question_text").property("text")
    _press(shell, Qt.Key.Key_Return)
    assert len(store.list()) == 2
    click(shell, "history_clear")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: _message(shell) == "Matches: 0")
    assert not store.list()
    assert not item(shell, "history_open").isVisible()


def test_unreadable_database_is_reported(
    shell: Shell, tmp_path: Path, show: Callable[[], None]
) -> None:
    shell.set_history(tmp_path, enabled=True, limit=10)
    show()
    assert _message(shell) == "Could not access translation history."
    assert not item(shell, "history_clear").isEnabled()


def test_page_is_read_only_during_a_translation_and_shows_its_entry(
    shell: Shell,
    qtbot: QtBot,
    store: HistoryStore,
    show: Callable[[], None],
    fake_dlx: FakeDLXFactory,
) -> None:
    _add(store, "old")
    release = Event()

    def wait(_texts: list[str], step: str) -> str:
        release.wait(10)
        return step

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = wait
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=translator))
        shell.translation.replace_text(shell.translation.source_document, "new")
        shell.translate()
        show()
        assert shell.is_busy and shell.history.count == 1
        for name in ("history_open", "history_delete", "history_clear"):
            assert not item(shell, name).isEnabled()
        item(shell, "history_list_view").forceActiveFocus()
        _press(shell, Qt.Key.Key_Delete)
        _press(shell, Qt.Key.Key_Return)
        assert item(shell, "history_list_view").isVisible()
        release.set()
        qtbot.waitUntil(lambda: _message(shell) == "Entries: 2")
    # The entry in view stays selected when another one arrives.
    assert item(shell, "history_source_text").property("text") == "old"
    assert shell.history.row == 1


def test_notes_of_an_entry_follow_both_cursors(
    shell: Shell, qtbot: QtBot, store: HistoryStore, show: Callable[[], None]
) -> None:
    def segment(source: int, target: int, note: str) -> SegmentAnnotation:
        return SegmentAnnotation(
            source, target, ("cloud_ai",), (), (PhilologicalNote(NoteKind.IDIOM, note),)
        )

    first = "🌿 First " + "word " * 3_000
    annotations = TranslationAnnotations(
        StylisticRegister.ACADEMIC,
        (segment(0, 0, "First note"), segment(len(first) + 2, 6, "Second note")),
    )
    _add(store, f"{first}\n\nSecond", "Eins\n\nZwei", annotations=annotations)
    show()
    click(shell, "history_open")
    notes, source = item(shell, "notes_list"), item(shell, "source_text")
    # The rest of a long text arrives later and must not clear the notes.
    qtbot.waitUntil(lambda: not shell.translation.is_loading)
    assert notes.isVisible() and notes.property("count") == 2 and shell.notes.chosen == 0
    source.setProperty("cursorPosition", source.property("length"))
    assert shell.notes.chosen == 1
    result = item(shell, "result_text")
    result.forceActiveFocus()
    result.setProperty("cursorPosition", 1)
    assert shell.notes.chosen == 0
    source.forceActiveFocus()
    _press(shell, Qt.Key.Key_X)
    assert not notes.isVisible()


def test_closing_waits_for_a_running_query(shell: Shell, qtbot: QtBot, store: HistoryStore) -> None:
    _add(store, "alpha")
    click(shell, "nav_history")
    with qtbot.waitSignal(shell.closed):
        shell.window.close()
    assert shell.is_closed and not shell.window.isVisible()


def test_refused_close_keeps_history_working(
    shell: Shell, qtbot: QtBot, store: HistoryStore, show: Callable[[], None]
) -> None:
    _add(store, "alpha")
    click(shell, "nav_history")
    assert not shell.window.close()
    # The query that delayed the close ends while a system dialog is open.
    shell.set_file_dialog_open(True)
    qtbot.waitUntil(lambda: item(shell, "history_list_view").property("count") == 1)
    assert item(shell, "history_search").isEnabled() and not shell.is_closed


def test_pages_without_entries_offer_the_first_step(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=5)
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: shell.history.situation == "empty")
    assert item(shell, "history_empty").property("title") == "History is still empty"
    assert not item(shell, "history_search").isVisible()
    click(shell, "history_first_step")
    assert item(shell, "nav_text").property("checked")
    assert item(shell, "source_text").hasActiveFocus()

    shell.set_history(path, enabled=False, limit=5)
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: shell.history.situation == "off")
    assert item(shell, "history_empty").property("title") == "History is off"
    click(shell, "history_first_step")
    assert item(shell, "nav_settings").property("checked")

    click(shell, "nav_saved")
    qtbot.waitUntil(lambda: shell.saved_entries.situation == "empty")
    assert "Press the star" in item(shell, "saved_empty").property("text")
    click(shell, "saved_first_step")
    assert item(shell, "nav_text").property("checked")


def test_a_search_without_matches_can_be_cleared(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=5)
    _add(HistoryStore(path, 5), "alpha", "ALPHA")
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    item(shell, "history_search").setProperty("text", "none")
    qtbot.waitUntil(lambda: shell.history.situation == "nothing")
    assert item(shell, "history_search").isVisible()
    click(shell, "history_clear_search")
    qtbot.waitUntil(item(shell, "history_search").hasActiveFocus)
    qtbot.waitUntil(lambda: shell.history.situation == "list")

    # The button that deleted the last entry is gone, so the first step gets the focus.
    item(shell, "history_delete").forceActiveFocus()
    click(shell, "history_delete")
    qtbot.waitUntil(lambda: shell.history.situation == "empty")
    qtbot.waitUntil(item(shell, "history_first_step").hasActiveFocus)


def test_a_search_goes_on_after_a_word_without_matches(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=5)
    _add(HistoryStore(path, 5), "alpha", "ALPHA")
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    search = item(shell, "history_search")
    search.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Q)
    qtbot.waitUntil(lambda: shell.history.situation == "nothing")
    for key in (Qt.Key.Key_W, Qt.Key.Key_E):
        QTest.keyClick(shell.window, key)
        QTest.qWait(5)
        assert search.isVisible() and search.hasActiveFocus()
    assert search.property("text") == "qwe"


def test_trying_again_leads_to_the_list(
    shell: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=5)
    _add(HistoryStore(path, 5), "alpha", "ALPHA")
    with monkeypatch.context() as patch:
        patch.setattr(HistoryStore, "list", Mock(side_effect=OSError))
        patch.setattr(HistoryStore, "search", Mock(side_effect=OSError), raising=False)
        click(shell, "nav_history")
        qtbot.waitUntil(lambda: shell.history.situation == "failed")
        assert text_of(shell, "history_first_step") == "Try again"
    click(shell, "history_first_step")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    qtbot.waitUntil(item(shell, "history_list_view").hasActiveFocus)


def text_of(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def test_a_failed_search_can_be_tried_again(
    shell: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=5)
    _add(HistoryStore(path, 5), "alpha", "ALPHA")
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    with monkeypatch.context() as patch:
        patch.setattr(HistoryStore, "list", Mock(side_effect=OSError))
        patch.setattr(HistoryStore, "search", Mock(side_effect=OSError), raising=False)
        item(shell, "history_search").forceActiveFocus()
        QTest.keyClick(shell.window, Qt.Key.Key_A)
        qtbot.waitUntil(lambda: shell.history.situation == "failed")
        assert item(shell, "history_search").hasActiveFocus()
    click(shell, "history_first_step")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    assert item(shell, "history_search").property("text") == "a"


def test_a_question_keeps_the_focus_when_the_list_changes(
    shell: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=True, limit=5)
    _add(HistoryStore(path, 5), "alpha", "ALPHA")
    click(shell, "nav_history")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    item(shell, "history_search").setProperty("text", "none")
    qtbot.waitUntil(lambda: shell.history.situation == "nothing")
    click(shell, "history_clear")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    shell.history.search("")
    qtbot.waitUntil(lambda: shell.history.situation == "list")
    QTest.qWait(50)
    assert item(shell, "question_cancel").hasActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not shell.dialog_open)
    QTest.qWait(50)
    focused = shell.window.activeFocusItem()
    assert focused is None or focused.isVisible()
