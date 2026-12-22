"""Search and change saved translations through the controller."""

from functools import partial
from pathlib import Path
from threading import Event

import pytest
from pytestqt.qtbot import QtBot

from dlx_tray.core.models import Language
from dlx_tray.services.history import HistoryStore
from dlx_tray.ui.history_controller import HistoryController


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "history.sqlite3"
    store = HistoryStore(path, 10)
    for source in ("alpha", "beta"):
        store.add(
            source_lang=Language.EN,
            target_lang=Language.UK,
            source_text=source,
            target_text="Переклад",
            provider="dlx",
        )
    return path


def test_search_delete_and_clear(qtbot: QtBot, path: Path) -> None:
    history = HistoryController(partial(HistoryStore, path, 10))
    with qtbot.waitSignal(history.loaded):
        history.load()
        assert history.message == "Loading history…" and not history.can_clear
    assert [entry.source_text for entry in history.entries] == ["beta", "alpha"]
    assert history.message == "" and history.can_clear

    with qtbot.waitSignal(history.loaded):
        history.search("alpha")
        # The list on screen no longer matches the query.
        assert history.entry(0) is None and not history.can_clear
    entry = history.entry(0)
    assert entry is not None and entry.source_text == "alpha"
    with qtbot.waitSignal(history.loaded):
        history.delete(0)
        assert not history.can_search
    assert history.message == "No matching translations." and history.can_search
    assert [entry.source_text for entry in HistoryStore(path, 10).list()] == ["beta"]
    with qtbot.waitSignal(history.loaded):
        history.clear()
    assert not HistoryStore(path, 10).list()
    with qtbot.waitSignal(history.loaded):
        history.search("")
    assert history.message == "History is empty." and not history.can_clear


def test_unreadable_database_is_reported(qtbot: QtBot, tmp_path: Path) -> None:
    history = HistoryController(partial(HistoryStore, tmp_path, 10))
    with qtbot.waitSignal(history.loaded):
        history.load()
    assert history.message == "Could not access translation history."
    assert not history.can_clear and history.entry(0) is None


def test_stop_waits_for_a_running_query(qtbot: QtBot, path: Path) -> None:
    release = Event()

    def open_store() -> HistoryStore:
        assert release.wait(5)
        return HistoryStore(path, 10)

    history = HistoryController(open_store)
    assert history.stop()
    history = HistoryController(open_store)
    history.load()
    loaded: list[bool] = []
    history.loaded.connect(lambda: loaded.append(True))
    try:
        assert not history.stop() and not history.can_search
        with qtbot.waitSignal(history.stopped):
            release.set()
    finally:
        release.set()
        history.wait()
    assert not loaded and history.stop()
