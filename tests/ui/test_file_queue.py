"""Translate several files one after the other through the window (ADR-089)."""

from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
import respx
from docx import Document
from PySide6.QtCore import QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory
from tests.fakes.fake_gemini import gemini_client, gemini_route, translate_all
from tests.ui.qml_view import choose_file, click, item, open_page

from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.gemini import GeminiTranslator
from dlx_tray.providers.gemini_usage import GeminiUsage
from dlx_tray.services.cache import TranslationCache
from dlx_tray.services.history import HistoryStore
from dlx_tray.services.recovery import RecoveryStore
from dlx_tray.ui import file_queue
from dlx_tray.ui.file_queue import FileQueue
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import FileIOWorker


@pytest.fixture
def server(fake_dlx: FakeDLXFactory) -> Iterator[FakeDLX]:
    with fake_dlx([]) as server:
        yield server


@pytest.fixture
def connected(shell: Shell, server: FakeDLX) -> Iterator[Shell]:
    """The Files page with a connection that never tries a request again by itself."""
    with DeeplxTranslator(server.url, server.token) as translator:
        job = TranslationJob(
            translator=translator, request_delay=0, retry_policy=RetryPolicy(max_attempts=1)
        )
        shell.set_dlx_connection("DLX", job)
        open_page(shell, "files")
        yield shell


def _write(folder: Path, **texts: str) -> list[Path]:
    paths = []
    for name, text in texts.items():
        path = folder / f"{name}.txt"
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths


def _three(folder: Path) -> list[Path]:
    return _write(folder, one="One", two="Two", three="Three")


def _wait(shell: Shell, qtbot: QtBot) -> None:
    queue = shell.files.queue
    qtbot.waitUntil(lambda: not shell.is_busy and not queue.running, timeout=10_000)


def _add(shell: Shell, qtbot: QtBot, paths: list[Path]) -> FileQueue:
    shell.open_files([QUrl.fromLocalFile(str(path)) for path in paths])
    _wait(shell, qtbot)
    return shell.files.queue


def _states(queue: FileQueue) -> list[str]:
    return [entry.state for entry in queue.entries]


def _translate(shell: Shell, qtbot: QtBot) -> None:
    click(shell, "list_translate")
    assert shell.files.queue.running
    _wait(shell, qtbot)


def _choose_folder(shell: Shell, qtbot: QtBot, folder: Path) -> None:
    found = shell.window.findChild(QObject, "list_folder_dialog")
    assert found is not None
    # The offscreen platform cannot show the dialog.
    shell.save_all_files(QUrl.fromLocalFile(str(folder)))
    _wait(shell, qtbot)


def _row(shell: Shell, name: str, number: int) -> QQuickItem:
    """A part of a row, by the place of the row."""

    def search(parent: QQuickItem) -> Iterator[QQuickItem]:
        for child in parent.childItems():
            if child.objectName() == name:
                yield child
            yield from search(child)

    found = list(search(item(shell, "file_rows")))
    return sorted(found, key=lambda part: part.mapToScene(QPointF()).y())[number]


def test_several_files_are_translated_in_order_and_saved_together(
    connected: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX
) -> None:
    shell, asked = connected, []
    server.on_request = lambda texts, _target: asked.extend(texts) or "ok"
    paths = _three(tmp_path)
    document = Document()
    document.add_paragraph("Four")
    document.save(str(tmp_path / "four.docx"))
    queue = _add(shell, qtbot, [*paths, tmp_path / "four.docx"])
    assert _states(queue) == ["waiting"] * 4
    # Nothing is sent before the user asks for it.
    assert not asked and not shell.files.unsaved
    start = item(shell, "list_translate")
    assert start.property("text") == "Translate (4)"
    # The keys lead to the next step.
    qtbot.waitUntil(start.hasActiveFocus)

    _translate(shell, qtbot)
    assert asked == ["One", "Two", "Three", "Four"]
    assert _states(queue) == ["done"] * 4 and shell.files.unsaved
    assert queue.finished and not start.isVisible()
    qtbot.waitUntil(item(shell, "list_save").hasActiveFocus)

    # The dialog begins beside the originals.
    assert Path(shell.originals_folder(False).toLocalFile()) == tmp_path
    folder = tmp_path / "Translations"
    folder.mkdir()
    (folder / "two-translated.txt").write_text("mine", encoding="utf-8")
    _choose_folder(shell, qtbot, folder)
    assert _states(queue) == ["saved"] * 4 and not shell.files.unsaved
    assert (folder / "one-translated.txt").read_text("utf-8") == "[UK] One"
    assert (folder / "two-translated.txt").read_text("utf-8") == "mine"
    assert (folder / "two-translated (2).txt").read_text("utf-8") == "[UK] Two"
    saved = Document(str(folder / "four-translated.docx"))
    assert [paragraph.text for paragraph in saved.paragraphs] == ["[UK] Four"]
    assert len(list(folder.iterdir())) == 5
    note = item(shell, "list_note").property("text")
    assert "“Translations”: 4" in note and "two-translated (2).txt" in note


def test_each_file_has_its_own_entry_in_the_history(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "history.sqlite3"
    connected.translation.set_history(path, enabled=True, limit=10)
    _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    names = {entry.file_name for entry in HistoryStore(path, 10).list()}
    assert names == {"one.txt", "two.txt", "three.txt"}


def test_one_file_keeps_its_own_page(connected: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    queue = _add(connected, qtbot, _three(tmp_path)[:1])
    assert not queue.active and connected.files.file is not None
    # More files make a list, because the page has room for one.
    _add(connected, qtbot, _three(tmp_path))
    assert queue.active and connected.files.file is None
    # The list only grows, and the same file is not added twice.
    _add(connected, qtbot, [*_write(tmp_path, four="Four"), tmp_path / "one.txt"])
    assert [entry.path.stem for entry in queue.entries] == ["one", "two", "three", "four"]


def test_files_that_cannot_be_translated_are_named(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls = [QUrl.fromLocalFile(str(tmp_path / name)) for name in ("a.doc", "b.odt", "c.txt")]
    assert connected.can_drop(urls) and not connected.can_drop(urls[:2])
    paths = [*_three(tmp_path), tmp_path / "a.doc", tmp_path / "b.odt", *_write(tmp_path, no=" ")]
    queue = _add(connected, qtbot, paths)
    note = item(connected, "list_note")
    assert "2" in note.property("text") and ".doc, .odt" in note.property("text")
    assert _states(queue) == ["waiting"] * 3 + ["bad"]
    assert _row(connected, "row_words", 3).property("text") == (
        "The file contains no text to translate."
    )
    # A file that cannot be read stays out of the work.
    _translate(connected, qtbot)
    assert _states(queue) == ["done"] * 3 + ["bad"]
    assert not note.property("text")

    monkeypatch.setattr(file_queue, "MAX_FILES", 5)
    _add(connected, qtbot, _write(tmp_path, five="Five", six="Six"))
    assert len(queue.entries) == 5 and "up to 5 files" in note.property("text")


def test_the_size_of_all_files_together_is_limited(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_queue, "MAX_BYTES", 7)
    queue = _add(connected, qtbot, _three(tmp_path))
    assert [entry.path.stem for entry in queue.entries] == ["one", "two"]
    assert queue.note_warns


def test_an_error_ends_only_its_file(
    connected: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX
) -> None:
    server.on_request = lambda texts, _target: "503" if texts == ["Two"] else "ok"
    queue = _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    # No dialog held up the third file.
    assert _states(queue) == ["done", "failed", "done"] and not connected.dialog_open
    assert _row(connected, "row_words", 1).property("text") == (
        "The translation provider is unavailable."
    )
    server.on_request = None
    again = _row(connected, "row_again", 1)
    assert again.property("visible") and not _row(connected, "row_again", 0).property("visible")
    QMetaObject.invokeMethod(again, "clicked")
    _wait(connected, qtbot)
    assert _states(queue) == ["done"] * 3


def test_a_limit_pauses_the_queue_and_repeats_the_part(
    connected: Shell,
    qtbot: QtBot,
    tmp_path: Path,
    server: FakeDLX,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, answers = 100.0, iter(["ok", "429-retry-after", "ok", "ok"])
    monkeypatch.setattr(file_queue, "monotonic", lambda: now)
    connected.files.queue.set_cooldown(lambda: 0.0)
    asked = []

    def answer(texts: list[str], _target: str) -> str:
        asked.extend(texts)
        return next(answers)

    server.on_request = answer
    queue = _add(connected, qtbot, _three(tmp_path))
    click(connected, "list_translate")
    qtbot.waitUntil(lambda: _states(queue) == ["done", "paused", "waiting"])
    assert connected.status.text == "Request limit: the queue goes on in 9 s"
    assert not connected.dialog_open
    now += 9
    _end_cooldown(connected)
    _wait(connected, qtbot)
    assert _states(queue) == ["done"] * 3 and asked == ["One", "Two", "Two", "Three"]


def _end_cooldown(shell: Shell) -> None:
    """The provider keeps the time of a limit too, and the test does not wait for it."""
    job = shell.translation.job
    assert job is not None and isinstance(job.translator, DeeplxTranslator)
    translator = job.translator
    translator._blocked_until = 0.0


def test_the_queue_stops_after_three_pauses_and_goes_on(
    connected: Shell,
    qtbot: QtBot,
    tmp_path: Path,
    server: FakeDLX,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    times = count(100, 1000)
    # Every look at the clock is after the end of the limit.
    monkeypatch.setattr(file_queue, "monotonic", lambda: next(times))
    server.on_request = lambda _texts, _target: "429"
    queue = _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    assert _states(queue) == ["waiting"] * 3 and queue.stopped
    assert "has stopped" in item(connected, "list_note").property("text")
    start = item(connected, "list_translate")
    assert start.property("text") == "Go on"
    server.on_request = None
    _end_cooldown(connected)
    _translate(connected, qtbot)
    assert _states(queue) == ["done"] * 3 and not queue.note


def test_the_waits_of_the_job_itself_are_pauses_too(
    shell: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX
) -> None:
    answers, release = iter(["ok", "429-retry-after"]), Event()
    server.on_request = lambda _texts, _target: next(answers, "ok")

    def sleep(seconds: float, cancel: Event) -> bool:
        release.wait(10)
        translator._blocked_until = 0.0
        return True

    with DeeplxTranslator(server.url, server.token) as translator:
        job = TranslationJob(translator=translator, request_delay=0, sleep=sleep)
        shell.set_dlx_connection("DLX", job)
        open_page(shell, "files")
        queue = _add(shell, qtbot, _three(tmp_path))
        click(shell, "list_translate")
        qtbot.waitUntil(lambda: _states(queue) == ["done", "paused", "waiting"])
        assert "the queue goes on in" in shell.status.text
        assert "Paused by the limit" in _row(shell, "row_words", 1).property("text")
        shown = []
        shell.status.changed.connect(lambda: shown.append(shell.status.text))
        release.set()
        _wait(shell, qtbot)
        # The limit is over, so its message does not hide the place in the list.
        assert "File 3 of 3" in shown and "DLX rate limit reached." not in shown
        assert _states(queue) == ["done"] * 3

        # A limit without an end stops the queue before the job gives up.
        server.on_request = lambda _texts, _target: "429"
        _add(shell, qtbot, _write(tmp_path, four="Four"))
        _translate(shell, qtbot)
        assert _states(queue) == ["done"] * 3 + ["waiting"] and queue.stopped


def test_planned_pauses_of_the_free_gemini_key_never_stop_the_queue(
    shell: Shell, qtbot: QtBot, tmp_path: Path, respx_mock: respx.MockRouter
) -> None:
    gemini_route(respx_mock, "translate").mock(side_effect=translate_all)
    now = [1_800_000_000.0]
    pauses: list[float] = []

    def sleep(seconds: float, cancel: Event) -> bool:
        pauses.append(seconds)
        now[0] += seconds
        return not cancel.is_set()

    usage = GeminiUsage(tmp_path / "usage.sqlite3", now=lambda: now[0])
    translator = GeminiTranslator({"free": "fixture", "paid": None}, usage)
    job = TranslationJob(
        translator=translator,
        request_delay=0,
        sleep=sleep,
        retry_policy=RetryPolicy(max_attempts=1),
    )
    shell.set_dlx_connection("Using Gemini", job)
    open_page(shell, "files")
    # Every part fills a request, so the file needs more than four minutes of the free plan.
    text = "\n\n".join(f"{number} " + "word " * 2_300 for number in range(22))
    queue = _add(shell, qtbot, _write(tmp_path, long=text, short="Two"))
    _translate(shell, qtbot)
    assert _states(queue) == ["done", "done"] and not queue.stopped
    assert len(pauses) > 3


def test_a_used_up_gemini_key_keeps_the_other_files(
    shell: Shell, qtbot: QtBot, tmp_path: Path, respx_mock: respx.MockRouter
) -> None:
    route = gemini_route(respx_mock, "translate").respond(
        429, json={"error": {"message": "limit: 20 requests per day. Please retry in 2h."}}
    )
    usage = GeminiUsage(tmp_path / "usage.sqlite3")
    translator = GeminiTranslator({"free": "fixture", "paid": None}, usage)
    shell.set_dlx_connection("Using Gemini", TranslationJob(translator=translator, request_delay=0))
    open_page(shell, "files")
    queue = _add(shell, qtbot, _three(tmp_path))
    _translate(shell, qtbot)
    assert _states(queue) == ["failed", "waiting", "waiting"] and queue.stopped
    assert "no requests left for today. It works again at" in item(shell, "list_note").property(
        "text"
    )
    assert route.call_count == 1
    assert "The other files still wait." in item(shell, "list_note").property("text")


def test_a_running_queue_keeps_its_service(
    shell: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX, respx_mock: respx.MockRouter
) -> None:
    """The next files must not follow the page that is open by then."""
    respx_mock.post(f"{server.url}/translate").pass_through()
    gemini = gemini_route(respx_mock, "translate").mock(side_effect=translate_all)
    with DeeplxTranslator(server.url, server.token) as dlx:
        jobs = {
            True: TranslationJob(translator=gemini_client(tmp_path, paid="x"), request_delay=0),
            False: TranslationJob(translator=dlx, request_delay=0),
        }

        def connect() -> None:
            shell.set_dlx_connection(
                "Ready", jobs[shell.ai_mode], select_job=lambda _options, ai: jobs[ai]
            )

        shell.mode_changed.connect(connect)
        shell.tools.set_ai_mode(True)
        open_page(shell, "files")
        queue = _add(shell, qtbot, _three(tmp_path))
        click(shell, "list_translate")
        open_page(shell, "images")
        assert not shell.ai_mode
        _wait(shell, qtbot)
    assert _states(queue) == ["done"] * 3 and gemini.call_count == 3


def test_two_silent_files_stop_the_queue(
    connected: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX
) -> None:
    server.on_request = lambda _texts, _target: "503"
    queue = _add(connected, qtbot, [*_three(tmp_path), *_write(tmp_path, four="Four")])
    _translate(connected, qtbot)
    assert _states(queue) == ["failed", "failed", "waiting", "waiting"] and queue.stopped


@pytest.fixture
def held(server: FakeDLX) -> Iterator[Event]:
    """Hold the answer for the second file until the test lets it go."""
    release = Event()

    def answer(texts: list[str], _target: str) -> str:
        if texts == ["Two"]:
            release.wait(10)
        return "ok"

    server.on_request = answer
    yield release
    release.set()


def test_cancel_one_file_and_all_of_them(
    connected: Shell, qtbot: QtBot, tmp_path: Path, held: Event
) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    click(connected, "list_translate")
    qtbot.waitUntil(lambda: _states(queue) == ["done", "working", "waiting"])
    assert connected.status.text == "File 2 of 3"
    # The languages belong to all files of the run.
    assert not item(connected, "target_languages").property("enabled")
    queue.remove(queue.entries[1].key)
    # The server has not answered yet.
    assert _states(queue)[1] == "stopping" and connected.status.text == "Cancelling…"
    held.set()
    _wait(connected, qtbot)
    assert _states(queue) == ["done", "cancelled", "done"]

    held.clear()
    queue.wait_again(queue.entries[1].key)
    _add(connected, qtbot, _write(tmp_path, four="Four"))
    click(connected, "list_translate")
    qtbot.waitUntil(lambda: _states(queue)[1] == "working")
    click(connected, "list_cancel")
    assert not item(connected, "list_cancel").isVisible()
    held.set()
    _wait(connected, qtbot)
    # What is finished stays.
    assert _states(queue) == ["done", "cancelled", "done", "waiting"]
    assert connected.status.text != "File 2 of 4"


def test_other_work_between_two_files_does_not_stop_the_queue(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    queue, operations = connected.files.queue, connected.operations
    _add(connected, qtbot, _three(tmp_path))
    ran = Mock()

    def squeeze_in(busy: bool) -> None:
        if not busy and not ran.called and _states(queue)[:2] == ["done", "waiting"]:
            operations.start(FileIOWorker(ran), "Other", cancellable=False)

    operations.busy_changed.connect(squeeze_in)
    _translate(connected, qtbot)
    ran.assert_called_once_with()
    assert _states(queue) == ["done"] * 3


def test_a_finished_file_is_not_taken_away_without_a_question(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    store = RecoveryStore(tmp_path / "unsaved")
    queue = _add(connected, qtbot, _three(tmp_path))
    queue.remove(queue.entries[2].key)
    assert len(queue.entries) == 2 and not connected.question
    _translate(connected, qtbot)
    # A copy of each file survives the end of the app.
    qtbot.waitUntil(lambda: len(store.list()) == 2)
    queue.remove(queue.entries[0].key)
    assert connected.question and len(queue.entries) == 2
    click(connected, "question_accept")
    assert [entry.path.stem for entry in queue.entries] == ["two"]
    qtbot.waitUntil(lambda: [file.name for file in store.list()] == ["two-translated.txt"])
    path = tmp_path / "two-out"
    dialog = connected.window.findChild(QObject, "list_save_dialog")
    assert dialog is not None
    dialog.setProperty("key", queue.entries[0].key)
    choose_file(connected, "list_save_dialog", path)
    _wait(connected, qtbot)
    assert path.with_suffix(".txt").read_text("utf-8") == "[UK] Two"
    qtbot.waitUntil(lambda: not store.list())
    # Nothing is lost with a saved file.
    queue.remove(queue.entries[0].key)
    assert not queue.active and item(connected, "open_file").isVisible()


def test_the_question_before_another_file_names_every_file_and_saves_them(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    done = Mock()
    connected.files.when_discardable(done)
    assert "one.txt, two.txt, three.txt." in connected.question["text"]
    connected.save_from_question()
    done.assert_not_called()
    assert not connected.question and _states(queue) == ["done"] * 3
    dialog = connected.window.findChild(QObject, "list_folder_dialog")
    assert dialog is not None and dialog.property("visible")
    QMetaObject.invokeMethod(dialog, "reject")
    qtbot.waitUntil(lambda: not connected.dialog_open)
    connected.files.when_discardable(done)
    click(connected, "question_accept")
    done.assert_called_once_with()


def test_a_folder_that_cannot_be_written_keeps_every_translation(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    _choose_folder(connected, qtbot, tmp_path / "Archive")
    assert _states(queue) == ["done"] * 3 and connected.files.unsaved
    assert "“Archive”" in item(connected, "list_note").property("text")
    assert item(connected, "list_note_action").property("text") == "Another folder…"
    folder = tmp_path / "Good"
    folder.mkdir()
    write = file_queue.write_beside_others

    def fail_once(folder: Path, name: str, export: Callable[[Path], object]) -> Path:
        if name.startswith("two"):
            raise OSError
        return write(folder, name, export)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(file_queue, "write_beside_others", fail_once)
        _choose_folder(connected, qtbot, folder)
    assert _states(queue) == ["saved", "done", "saved"]
    assert queue.note_warns and "Not saved: 1" in queue.note
    # The next time only the one that is left is written.
    _choose_folder(connected, qtbot, folder)
    assert len(list(folder.iterdir())) == 3


def test_the_original_is_never_replaced(connected: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    key = queue.entries[0].key
    queue.save_one(key, tmp_path / "one.txt")
    _wait(connected, qtbot)
    assert (tmp_path / "one.txt").read_text("utf-8") == "One" and "original" in queue.note
    queue.save_one(key, tmp_path / "one.pdf")
    assert ".txt" in queue.note and _states(queue)[0] == "done"
    # The dialog did not ask about a name that got its extension afterwards.
    queue.save_one(key, tmp_path / "two")
    _wait(connected, qtbot)
    assert (tmp_path / "two.txt").read_text("utf-8") == "Two"
    assert (tmp_path / "two (2).txt").read_text("utf-8") == "[UK] One"


def test_a_saved_file_can_be_translated_into_another_language(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    queue = _add(connected, qtbot, _three(tmp_path)[:2])
    _translate(connected, qtbot)
    folder = tmp_path / "Out"
    folder.mkdir()
    _choose_folder(connected, qtbot, folder)
    assert not _row(connected, "row_again", 0).property("visible")
    connected.translation.choose_target(Language.DE.value)
    again = _row(connected, "row_again", 0)
    assert again.property("visible")
    QMetaObject.invokeMethod(again, "clicked")
    _wait(connected, qtbot)
    assert _states(queue) == ["done", "saved"]
    _choose_folder(connected, qtbot, folder)
    assert (folder / "one-translated (2).txt").read_text("utf-8") == "[DE] One"


def test_exit_asks_about_every_file_and_ends_after_saving(
    connected: Shell, qtbot: QtBot, tmp_path: Path, held: Event
) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    click(connected, "list_translate")
    qtbot.waitUntil(lambda: _states(queue)[1] == "working")
    connected.exit_application()
    held.set()
    qtbot.waitUntil(lambda: bool(connected.question))
    # The rest was not started any more.
    assert _states(queue) == ["done", "cancelled", "waiting"] and not queue.running
    assert "one.txt" in connected.question["text"]
    folder = tmp_path / "Out"
    folder.mkdir()
    click(connected, "question_save")
    dialog = connected.window.findChild(QObject, "list_folder_dialog")
    assert dialog is not None and dialog.property("visible")
    connected.set_file_dialog_open(False)
    _choose_folder(connected, qtbot, folder)
    qtbot.waitUntil(lambda: connected.is_closed)
    assert [path.name for path in folder.iterdir()] == ["one-translated.txt"]


def test_the_cache_answers_a_repeated_file_without_a_request(
    shell: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX
) -> None:
    asked = []
    server.on_request = lambda texts, _target: asked.extend(texts) or "ok"
    with DeeplxTranslator(server.url, server.token) as translator:
        cache = TranslationCache(tmp_path / "cache.db")
        job = TranslationJob(translator=translator, cache=cache, request_delay=0)
        shell.set_dlx_connection("DLX", job)
        open_page(shell, "files")
        queue = _add(shell, qtbot, _write(tmp_path, one="Same", two="Same"))
        _translate(shell, qtbot)
        assert _states(queue) == ["done"] * 2 and asked == ["Same"]


@pytest.mark.parametrize("step", ["503", "ok"])
def test_an_old_translation_is_not_saved_for_a_new_language(
    connected: Shell, qtbot: QtBot, tmp_path: Path, server: FakeDLX, step: str
) -> None:
    queue = _add(connected, qtbot, _three(tmp_path)[:2])
    _translate(connected, qtbot)
    folder = tmp_path / "Out"
    folder.mkdir()
    _choose_folder(connected, qtbot, folder)
    server.on_request = lambda _texts, _target: step
    connected.translation.choose_target(Language.DE.value)
    if step == "ok":
        # It only waits for its turn.
        queue.wait_again(queue.entries[0].key)
    else:
        connected.translate_again(queue.entries[0].key)
        _wait(connected, qtbot)
    before = _states(queue)
    assert before == ["waiting" if step == "ok" else "failed", "saved"]
    _choose_folder(connected, qtbot, folder)
    assert _states(queue) == before
    assert sorted(path.name for path in folder.iterdir()) == [
        "one-translated.txt",
        "two-translated (2).txt",
        "two-translated.txt",
    ]


def test_the_keys_reach_every_row_of_a_long_list(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    connected.window.resize(640, 480)
    texts = {f"file{number:02}": "Text" for number in range(30)}
    queue = _add(connected, qtbot, _write(tmp_path, **texts))
    view = item(connected, "file_rows")
    rows = view.property("contentItem")
    qtbot.waitUntil(item(connected, "list_translate").hasActiveFocus)
    # The rows out of sight come with the next frames.
    qtbot.waitUntil(lambda: len(rows.childItems()) >= 30)
    view.setProperty("contentY", 0)
    _row(connected, "row_remove", 0).forceActiveFocus()
    seen = set()
    for _ in range(40):
        focused = connected.window.activeFocusItem()
        if focused is None or focused.objectName() != "row_remove":
            break
        name = focused.property("hint")
        seen.add(name)
        top = focused.mapToItem(view, QPointF()).y()
        assert -1 <= top <= view.height() - focused.height() + 1, name
        QTest.keyClick(connected.window, Qt.Key.Key_Tab)
    assert len(seen) == len(queue.entries) == 30


def test_a_click_on_a_row_at_the_edge_is_not_lost(
    connected: Shell, qtbot: QtBot, tmp_path: Path
) -> None:
    connected.window.resize(640, 480)
    texts = {f"file{number:02}": "Text" for number in range(12)}
    queue = _add(connected, qtbot, _write(tmp_path, **texts))
    view = item(connected, "file_rows")
    qtbot.waitUntil(item(connected, "list_translate").hasActiveFocus)
    # Only the upper half of the cross of this row can be seen.
    row = next(
        row
        for row in range(12)
        if _row(connected, "row_remove", row).mapToItem(view, QPointF()).y() > view.height() - 40
    )
    cross = _row(connected, "row_remove", row)
    top = cross.mapToItem(view, QPointF()).y()
    view.setProperty("contentY", view.property("contentY") + top - view.height() + 14)
    place = cross.mapToScene(QPointF(cross.width() / 2, 8)).toPoint()
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(connected.window, left, pos=place)
    QTest.mouseMove(connected.window, place + QPoint(1, 0))
    QTest.qWait(20)
    QTest.mouseRelease(connected.window, left, pos=place + QPoint(1, 0))
    assert len(queue.entries) == 11


def test_the_list_is_emptied_at_once(connected: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    click(connected, "list_clear")
    assert not queue.active and not connected.question
    _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    click(connected, "list_clear")
    assert "one.txt, two.txt, three.txt." in connected.question["text"] and queue.active
    click(connected, "question_accept")
    assert not queue.active


def test_the_last_saved_file_is_shown(
    connected: Shell, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = Mock()
    monkeypatch.setattr(file_queue, "select_in_explorer", shown)
    queue = _add(connected, qtbot, _three(tmp_path))
    _translate(connected, qtbot)
    queue.save_one(queue.entries[2].key, tmp_path / "third.txt")
    _wait(connected, qtbot)
    folder = tmp_path / "Out"
    folder.mkdir()
    _choose_folder(connected, qtbot, folder)
    click(connected, "list_note_action")
    shown.assert_called_once_with(folder / "two-translated.txt")
    queue.show_in_folder(queue.entries[2].key)
    shown.assert_called_with(tmp_path / "third.txt")
    (tmp_path / "third.txt").unlink()
    queue.show_in_folder(queue.entries[2].key)
    assert "no longer" in queue.note


def test_a_lost_connection_is_named(connected: Shell, qtbot: QtBot, tmp_path: Path) -> None:
    queue = _add(connected, qtbot, _three(tmp_path))
    queue.start(lambda _source: None, connected.translation.languages)
    assert not queue.running and "connection" in queue.note
    assert _states(queue) == ["waiting"] * 3
