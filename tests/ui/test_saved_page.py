"""Star translations and use the page with the saved ones, with a real SQLite file."""

import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.conftest import RunShell
from tests.ui.qml_view import click, item, open_page, press_keys, result, translate, write

from dlx_tray.config import Settings
from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.history import HistoryEntry, HistoryStore, SavedStore, Translation
from dlx_tray.ui import saved_controller
from dlx_tray.ui.shell import Shell


@pytest.fixture
def path(shell: Shell, tmp_path: Path, qtbot: QtBot) -> Path:
    path = tmp_path / "history.sqlite3"
    shell.set_history(path, enabled=False, limit=1)
    qtbot.waitUntil(lambda: shell.saved._worker is None)
    return path


def _add(path: Path, source: str, target: str = "Переклад", file_name: str | None = None) -> None:
    SavedStore(path).add(
        Translation(
            source_lang=Language.EN,
            target_lang=Language.UK,
            source_text=source,
            target_text=target,
            provider="dlx",
            file_name=file_name,
        )
    )


def _sources(path: Path) -> list[str]:
    return [entry.source_text for entry in SavedStore(path).search("")]


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def _open_saved(shell: Shell, qtbot: QtBot) -> None:
    open_page(shell, "saved")
    qtbot.waitUntil(lambda: not _text(shell, "saved_message").startswith("Loading"))


def test_star_saves_the_result_with_history_off(
    shell: Shell, qtbot: QtBot, path: Path, fake_dlx: FakeDLXFactory
) -> None:
    star = item(shell, "star")
    # Reading what is saved creates nothing.
    assert not star.isEnabled() and not path.exists()
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        shell.set_dlx_connection("DLX ready", TranslationJob(translator=dlx))
        write(shell, "One\u00a0two")
        assert not star.isEnabled()
        translate(shell, qtbot)
        width = star.width()
        QAccessible.setActive(True)
        try:
            state = QAccessible.queryAccessibleInterface(star).state()
        finally:
            QAccessible.setActive(False)
        assert state.checkable and not state.checked  # type: ignore[attr-defined]
        click(shell, "star")
        qtbot.waitUntil(lambda: star.property("saved") and star.isEnabled())
        assert star.width() == width and shell.status.text == "Translation added to Saved."
        (entry,) = SavedStore(path).search("")
        assert (entry.source_text, entry.target_text) == ("One\u00a0two", "[UK] One\u00a0two")
        assert (entry.source_lang, entry.target_lang) == (Language.AUTO, Language.UK)
        assert entry.provider == "dlx" and HistoryStore(path, 1).list() == []

        # Another text or language is another translation.
        item(shell, "source_text").forceActiveFocus()
        press_keys(shell, "x")
        assert not star.isEnabled() and not star.property("saved")
        write(shell, "One\u00a0two")
        assert not star.isEnabled()
        translate(shell, qtbot)
        assert star.property("saved")
        shell.translation.choose_target("DE")
        assert not star.isEnabled()
        shell.translation.choose_target("UK")
        assert star.isEnabled() and star.property("saved")
        click(shell, "star")
        qtbot.waitUntil(lambda: not star.property("saved") and star.isEnabled())
    assert _sources(path) == [] and result(shell) == "[UK] One\u00a0two"


def test_cancelled_and_skipped_results_cannot_be_saved(
    shell: Shell, qtbot: QtBot, path: Path, fake_dlx: FakeDLXFactory
) -> None:
    for action in ("cancel", "skip"):
        with fake_dlx(["401"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
            shell.set_dlx_connection("DLX ready", TranslationJob(translator=dlx))
            write(shell, "One")
            click(shell, "translate")
            qtbot.waitUntil(lambda: bool(shell.failure))
            shell.answer_failure(action)
            qtbot.waitUntil(lambda: not shell.is_busy)
        assert not item(shell, "star").isEnabled(), action


def test_history_entry_is_starred_and_outlives_history(
    shell: Shell, qtbot: QtBot, path: Path
) -> None:
    history = HistoryStore(path, 5)
    for source in ("alpha", "beta"):
        history.add(
            source_lang=Language.AUTO,
            target_lang=Language.UK,
            source_text=source,
            target_text=source.upper(),
            provider="dlx",
            file_name="b.txt" if source == "beta" else None,
        )
    open_page(shell, "history")
    qtbot.waitUntil(lambda: shell.history.count == 2)
    star = item(shell, "history_star")
    click(shell, "history_star")
    qtbot.waitUntil(lambda: star.property("saved") and star.isEnabled())
    model = shell.history._model
    role = next(key for key, name in model.roleNames().items() if name == b"saved")
    assert [model.data(model.index(row), role) for row in range(2)] == [True, False]
    shell.history.select(1)
    assert not star.property("saved")

    click(shell, "history_clear")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    assert "Saved translations stay" in _text(shell, "question_text")
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: _text(shell, "history_message") == "History is empty.")
    assert _sources(path) == ["beta"]
    _open_saved(shell, qtbot)
    assert _text(shell, "saved_message") == "Saved translations: 1"
    assert _text(shell, "saved_heading").startswith("b.txt · Today, ")


def test_saved_entries_are_searched_opened_and_deleted(
    shell: Shell, qtbot: QtBot, path: Path
) -> None:
    _open_saved(shell, qtbot)
    assert _text(shell, "saved_message").startswith("Nothing is saved yet")
    open_page(shell, "text")
    for source in ("alpha", "beta", "gamma"):
        _add(path, source, source.upper())
    shell.saved.refresh()
    _open_saved(shell, qtbot)
    qtbot.waitUntil(lambda: shell.saved_entries.count == 3)
    item(shell, "saved_search").setProperty("text", "BETA")
    qtbot.waitUntil(lambda: _text(shell, "saved_message") == "Saved translations: 1")
    view = item(shell, "saved_list_view")
    view.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert item(shell, "source_text").hasActiveFocus() and result(shell) == "BETA"
    assert shell.status.text == "Opened saved translation."
    qtbot.waitUntil(lambda: item(shell, "star").property("saved"))

    _open_saved(shell, qtbot)
    # Return keeps the entry, because it can be the only copy.
    view.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Delete)
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert len(_sources(path)) == 3
    click(shell, "saved_delete")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    qtbot.waitUntil(lambda: _text(shell, "saved_message") == "No matching translations.")
    assert _sources(path) == ["gamma", "alpha"]
    open_page(shell, "text")
    qtbot.waitUntil(lambda: not item(shell, "star").property("saved"))


def test_unreadable_database_is_reported(shell: Shell, qtbot: QtBot, path: Path) -> None:
    path.mkdir()
    _open_saved(shell, qtbot)
    assert _text(shell, "saved_message") == "Could not access saved translations."
    shell.saved.toggle(
        Translation(
            source_lang=Language.EN,
            target_lang=Language.UK,
            source_text="a",
            target_text="b",
            provider="dlx",
        )
    )
    qtbot.waitUntil(lambda: shell.status.text == "Could not change the saved translations.")
    assert shell.saved.can_change


def test_star_does_what_it_showed_during_a_read(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite3"
    _add(path, "old")
    entry = SavedStore(path).search("")[0]
    saved = saved_controller.SavedTranslations()
    saved.set_path(path)
    # The star still looks empty, so pressing it must not remove the saved entry.
    saved.toggle(entry)
    saved.refresh()
    assert not saved.can_change and not saved.stop()
    qtbot.waitUntil(lambda: saved._worker is None)
    assert saved.contains(entry.key) and _sources(path) == ["old"]
    saved.toggle(entry)
    qtbot.waitUntil(lambda: saved._worker is None)
    assert not saved.contains(entry.key) and _sources(path) == []


def test_question_deletes_only_the_entry_it_showed(
    shell: Shell, qtbot: QtBot, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for source in ("old", "keep", "gone"):
        _add(path, source)
    _open_saved(shell, qtbot)
    click(shell, "saved_delete")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    # The entry disappears behind the question, and another one gets selected.
    SavedStore(path).delete(SavedStore(path).search("gone")[0].id)
    shell.saved_entries.reload()
    qtbot.waitUntil(lambda: _text(shell, "saved_source_text") == "keep")
    click(shell, "question_accept")
    qtbot.wait(100)
    assert _sources(path) == ["keep", "old"]

    # An accepted deletion waits for a list that is being read.
    click(shell, "saved_delete")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    release = Event()
    search = SavedStore.search

    def slow_search(store: SavedStore, query: str) -> list[HistoryEntry]:
        release.wait(5)
        return search(store, query)

    monkeypatch.setattr(SavedStore, "search", slow_search)
    shell.saved_entries.reload()
    click(shell, "question_accept")
    release.set()
    qtbot.waitUntil(lambda: _text(shell, "saved_message") == "Saved translations: 1")
    assert _sources(path) == ["old"]


def test_closing_waits_for_a_confirmed_deletion(
    shell: Shell, qtbot: QtBot, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(path, "gone")
    _open_saved(shell, qtbot)
    click(shell, "saved_delete")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    release = Event()
    search = SavedStore.search

    def slow_search(store: SavedStore, query: str) -> list[HistoryEntry]:
        release.wait(5)
        return search(store, query)

    monkeypatch.setattr(SavedStore, "search", slow_search)
    shell.saved_entries.reload()
    click(shell, "question_accept")
    shell.window.close()
    assert not shell.is_closed
    release.set()
    qtbot.waitUntil(lambda: shell.is_closed)
    assert _sources(path) == []


def test_closing_waits_for_the_star(
    shell: Shell, qtbot: QtBot, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = Event()
    add = SavedStore.add

    def slow_add(store: SavedStore, translation: Translation) -> None:
        release.wait(5)
        add(store, translation)

    monkeypatch.setattr(SavedStore, "add", slow_add)
    entry = Translation(
        source_lang=Language.EN,
        target_lang=Language.UK,
        source_text="one",
        target_text="один",
        provider="dlx",
    )
    shell.saved.toggle(entry)
    shell.window.close()
    assert not shell.is_closed
    release.set()
    qtbot.waitUntil(lambda: shell.is_closed)
    assert _sources(path) == ["one"]


def test_buttons_fit_the_smallest_window(shell: Shell, qtbot: QtBot, path: Path) -> None:
    _add(path, "alpha")
    window = shell.window
    window.resize(window.minimumWidth(), window.minimumHeight())
    shell.translation.show_entry(SavedStore(path).search("")[0])
    qtbot.wait(50)
    # The border can leave the result its smallest width.
    pane = item(shell, "result_pane")
    for name in ("star", "copy_result"):
        button = item(shell, name)
        assert button.mapToItem(pane, QPointF(0, 0)).x() >= 0, name
        assert button.width() >= button.implicitWidth(), name
    for page in ("history", "saved"):
        open_page(shell, page)
        for name in ("open", "delete"):
            button = item(shell, f"{page}_{name}")
            assert button.width() >= button.implicitWidth(), name
    about = item(shell, "nav_about")
    assert about.mapToScene(QPointF(0, about.height())).y() <= window.height() - 32


def test_upgraded_profile_keeps_its_data(
    run_shell: RunShell, qtbot: QtBot, tmp_path: Path, fake_dlx: FakeDLXFactory
) -> None:
    path = tmp_path / "history.sqlite3"
    row = (5, "2026-12-01T10:00:00+00:00", "EN", "UK", "One", "Один", None, "dlx", None)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            """CREATE TABLE history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
                source_lang TEXT NOT NULL, target_lang TEXT NOT NULL, source_text TEXT NOT NULL,
                target_text TEXT NOT NULL, file_name TEXT, provider TEXT NOT NULL, annotations TEXT
            )"""
        )
        connection.execute("INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
        connection.execute("PRAGMA user_version = 2")

    def check(shell: Shell) -> None:
        qtbot.waitUntil(lambda: shell.saved._worker is None)
        open_page(shell, "history")
        qtbot.waitUntil(lambda: shell.history.count == 1)
        click(shell, "history_star")
        qtbot.waitUntil(lambda: item(shell, "history_star").property("saved"))

    with fake_dlx([]) as server:
        run_shell(
            Settings.model_validate({"deeplx_url": server.url, "deeplx_token": server.token}), check
        )
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT * FROM history").fetchall() == [row]
    assert _sources(path) == ["One"]
