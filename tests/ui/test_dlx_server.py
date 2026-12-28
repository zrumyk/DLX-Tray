"""DLX comes back after a failed start and after its end, for everything that translates."""

from __future__ import annotations

import os
import signal
from collections.abc import Callable
from itertools import count, pairwise
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock

import pytest
import requests
from PySide6.QtCore import QThread, QUrl
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.dlx_process import ScriptedProcess
from tests.fakes.fake_dlx import running_fake_dlx
from tests.services.procs import FAKE_COMMAND, answers, pid_alive, wait_until
from tests.ui.conftest import RunShell
from tests.ui.qml_view import (
    click,
    edit_settings,
    item,
    open_page,
    result,
    translate,
    use_ai,
    write,
)

from dlx_tray import app
from dlx_tray.config import Settings
from dlx_tray.core.models import Language, ProviderUnavailableError
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.deeplx_process import DLXProcess
from dlx_tray.ui import dlx_server
from dlx_tray.ui.dlx_server import DlxServer
from dlx_tray.ui.file_queue import FileQueue
from dlx_tray.ui.selection_controller import SelectionController
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.settings_page import SettingsPage
from dlx_tray.ui.shell import Shell

TRYING = "DLX did not start. Trying again…"
STOPPED = "DLX stopped. Starting it again…"
GONE = "DLX did not start"
CHECKING = "DLX does not answer. Checking it…"
HUNG = "DLX hung. Starting it again…"
WAITING = "Waiting for DLX. The translation starts when it is ready."


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dlx_server, "CHECK_INTERVAL_MS", 20)
    monkeypatch.setattr(dlx_server, "RESTART_PAUSES", (0.05, 0.05, 0.05))


@pytest.fixture
def process(dlx_process: ScriptedProcess) -> ScriptedProcess:
    return dlx_process


def _status(shell: Shell) -> str:
    return shell.translation.shown_status


def _wait_for(shell: Shell, qtbot: QtBot, status: str) -> None:
    qtbot.waitUntil(lambda: _status(shell) == status)


def _crash_and_return(shell: Shell, qtbot: QtBot, process: ScriptedProcess) -> None:
    starts = process.starts
    process.crash()
    qtbot.waitUntil(lambda: process.starts > starts and _status(shell) == "DLX ready")


# ------------------------------------------------------------------ the server alone


def test_a_real_process_that_ends_is_started_again_and_leaves_nothing(qtbot: QtBot) -> None:
    process = DLXProcess(FAKE_COMMAND, startup_timeout=15)
    server = DlxServer(process, lambda: True)
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready", timeout=15_000)
    first, first_token, pid = process.base_url, process.token, process.pid
    assert pid is not None
    os.kill(pid, signal.SIGTERM)
    qtbot.waitUntil(lambda: server.state == "restarting", timeout=15_000)
    qtbot.waitUntil(lambda: server.state == "ready", timeout=15_000)
    assert process.token != first_token and process.pid != pid
    assert answers(process.base_url)
    second, last = process.base_url, process.pid
    server.wait()
    process.stop()
    assert last is not None and wait_until(lambda: not pid_alive(last))
    assert not answers(second) and (first == second or not answers(first))


def test_starts_are_limited_and_the_pauses_grow(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    assert list(dlx_server.RESTART_PAUSES) == [2, 10, 30]
    monkeypatch.setattr(dlx_server, "RESTART_PAUSES", (0.05, 0.15, 0.3))
    times: list[float] = []
    process = Mock(spec=DLXProcess)

    def fail() -> None:
        times.append(monotonic())
        raise ProviderUnavailableError("scripted failure")

    process.start.side_effect = fail
    server = DlxServer(process, lambda: True)
    states: list[str] = []
    server.changed.connect(lambda: states.append(server.state))
    server.start()
    qtbot.waitUntil(lambda: server.state == "unavailable")
    assert states == ["starting", "restarting", "unavailable"]
    assert len(times) == 4
    pauses = [after - before for before, after in pairwise(times)]
    assert all(
        real > planned - 0.03 for real, planned in zip(pauses, (0.05, 0.15, 0.3), strict=True)
    )
    qtbot.wait(400)
    assert len(times) == 4
    # The button starts at once and brings the automatic starts back.
    server.start()
    assert server.state == "starting"
    qtbot.waitUntil(lambda: server.state == "unavailable")
    assert len(times) == 8
    server.wait()


@pytest.mark.parametrize("stable", [False, True])
def test_a_server_that_keeps_ending_is_given_up(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, stable: bool
) -> None:
    monkeypatch.setattr(dlx_server, "STABLE_SECONDS", 0 if stable else 600)
    process = Mock(spec=DLXProcess)
    process.is_running.return_value = False
    server = DlxServer(process, lambda: True)
    server.start()
    if stable:
        qtbot.waitUntil(lambda: process.start.call_count > 6)
    else:
        qtbot.waitUntil(lambda: server.state == "unavailable")
        assert process.start.call_count == 4
    server.wait()


def test_a_server_that_nobody_needs_stays_off_until_it_is_needed(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    needed = True
    process = Mock(spec=DLXProcess)
    server = DlxServer(process, lambda: needed)
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready")
    needed = False
    process.is_running.return_value = False
    qtbot.waitUntil(lambda: server.state == "off")
    qtbot.wait(150)
    assert process.start.call_count == 1
    needed = process.is_running.return_value = True
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready")
    # The mode can also change during the pause.
    monkeypatch.setattr(dlx_server, "RESTART_PAUSES", (0.5,))
    process.is_running.return_value = False
    qtbot.waitUntil(lambda: server.state == "restarting")
    needed = False
    qtbot.waitUntil(lambda: server.state == "off")
    assert process.start.call_count == 2
    server.wait()


def test_nothing_starts_after_the_window_is_closed(qtbot: QtBot) -> None:
    process = Mock(spec=DLXProcess)
    process.start.side_effect = ProviderUnavailableError("scripted failure")
    server = DlxServer(process, lambda: True)
    server.start()
    qtbot.waitUntil(lambda: server.state == "restarting")
    server.close()
    starts = process.start.call_count
    qtbot.wait(200)
    server.start()
    server.wait()
    assert process.start.call_count == starts


# ------------------------------------------------------------------ the whole app


def test_a_failed_start_is_repeated_and_the_button_helps_after_the_last_one(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.failures = 4

    def check(shell: Shell) -> None:
        write(shell, "Hello")
        button = item(shell, "start_dlx")
        assert _status(shell) == "Starting DLX…" and not button.isVisible()
        _wait_for(shell, qtbot, TRYING)
        assert not button.isVisible() and not item(shell, "translate").isEnabled()
        _wait_for(shell, qtbot, GONE)
        assert process.starts == 4 and button.isVisible()
        assert not item(shell, "translate").isEnabled()
        for page in ("files", "images", "text"):
            open_page(shell, page)
            assert button.isVisible()
        QTest.qWait(50)
        click(shell, "start_dlx")
        assert not button.isVisible()
        _wait_for(shell, qtbot, "DLX ready")
        translate(shell, qtbot)
        assert result(shell) == "[UK] Hello"

    run_shell(Settings(), check)
    assert process.starts == 5 and process.sent == [(5, ["Hello"])]


def test_the_button_stays_away_from_ai_and_from_modes_without_dlx(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.failures = 99

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, GONE)
        use_ai(shell)
        assert not item(shell, "start_dlx").isVisible()
        use_ai(shell, False)
        assert item(shell, "start_dlx").isVisible()

        def without_dlx(page: SettingsPage) -> None:
            page.edit("dlx_mode", "official_only")
            page.edit("selection_hotkey", "")

        edit_settings(shell, without_dlx)
        assert not item(shell, "start_dlx").isVisible()

    run_shell(Settings.model_validate({"gemini_paid_key": "x"}), check)


def test_everything_uses_the_new_address(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        write(shell, "Before")
        translate(shell, qtbot)
        process.gate.clear()
        process.crash()
        _wait_for(shell, qtbot, STOPPED)
        # The finished translation stays, and nothing new can start.
        assert result(shell) == "[UK] Before"
        write(shell, "After")
        assert not item(shell, "translate").isEnabled()
        hotkey.selection_ready.emit("Too early", None)
        assert shell.popup.view is not None
        assert shell.popup.view.controller.message == WAITING
        shell.popup.view.controller.close()
        qtbot.waitUntil(lambda: shell.popup.view is None)
        screen = shell.screen_translation.translator
        assert screen is not None and screen.status() == STOPPED
        assert screen.make_worker("Too early", Language.EN, Language.UK) is None
        process.gate.set()
        _wait_for(shell, qtbot, "DLX ready")
        translate(shell, qtbot)
        assert result(shell) == "[UK] After"
        hotkey.selection_ready.emit("Popup", None)
        popup = shell.popup.view.controller
        qtbot.waitUntil(lambda: popup.tone == "done")
        popup.close()
        qtbot.waitUntil(lambda: shell.popup.view is None)
        worker = screen.make_worker("Screen", Language.EN, Language.UK)
        assert worker is not None
        worker.run()
        shell.automatic.set_enabled(True)
        write(shell, "Typed")
        qtbot.waitUntil(lambda: result(shell) == "[UK] Typed")

    run_shell(Settings(), check)
    assert process.sent == [
        (1, ["Before"]),
        (2, ["After"]),
        (2, ["Popup"]),
        (2, ["Screen"]),
        (2, ["Typed"]),
    ]


def test_the_popup_names_the_way_to_start_dlx(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.failures = 99

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, GONE)
        hotkey.selection_ready.emit("Selected", None)
        assert shell.popup.view is not None
        popup = shell.popup.view.controller
        assert popup.message == "DLX did not start. Start it in the main window."
        popup.close()
        qtbot.waitUntil(lambda: shell.popup.view is None)

    run_shell(Settings(), check)


def _official(monkeypatch: pytest.MonkeyPatch) -> Mock:
    answer = requests.Response()
    answer.status_code = 200
    answer._content = b'{"translations":[{"text":"Official","detected_source_language":"en"}]}'
    official = Mock(return_value=answer)
    monkeypatch.setattr(requests.Session, "send", official)
    return official


def _lose(marker: str) -> Callable[[list[str], str], str]:
    """Lose the first request with ``marker``. The test ends the server then."""
    lost = count()

    def step(texts: list[str], step: str) -> str:
        return "drop" if any(marker in text for text in texts) and next(lost) == 0 else step

    return step


def test_a_part_that_failed_waits_and_the_finished_ones_stay(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess
) -> None:
    first, second = "First " + "a" * 1400, "Second " + "b" * 1400
    process.steps = _lose("Second")

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        write(shell, f"{first}\n\n{second}")
        qtbot.waitUntil(item(shell, "translate").isEnabled)
        process.gate.clear()
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure))
        process.crash()
        # The running translation does not go on naming a server that is gone.
        _wait_for(shell, qtbot, STOPPED)
        assert result(shell).startswith("[UK] First")
        process.gate.set()
        _wait_for(shell, qtbot, "DLX ready")
        qtbot.wait(150)
        assert shell.failure and len(process.sent) == 2
        shell.answer_failure("continue")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert result(shell) == f"[UK] {first}\n\n[UK] {second}"

    run_shell(Settings(retries=0, dlx_concurrency=1, request_delay=0), check)
    assert [(number, texts[0][:6]) for number, texts in process.sent] == [
        (1, "First "),
        (1, "Second"),
        (2, "Second"),
    ]


def test_a_list_of_files_goes_on_with_the_new_server(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess, tmp_path: Path
) -> None:
    paths = [tmp_path / f"{name}.txt" for name in ("one", "two", "three")]
    for path in paths:
        path.write_text(f"Text {path.stem}", encoding="utf-8")
    asked = Event()

    def steps(texts: list[str], step: str) -> str:
        if texts == ["Text two"] and not asked.is_set():
            asked.set()
            return "drop"
        return step

    process.steps = steps

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        open_page(shell, "files")
        shell.files.open_all(paths)
        queue = shell.files.queue
        qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["waiting"] * 3)
        qtbot.waitUntil(lambda: shell.translation.can_start)
        shell._translate_queue()
        qtbot.waitUntil(asked.is_set)
        _crash_and_return(shell, qtbot, process)
        qtbot.waitUntil(lambda: not queue.running, timeout=15_000)
        assert [entry.state for entry in queue.entries] == ["done"] * 3
        # The exit would ask about the unsaved files.
        queue.discard(None)

    run_shell(Settings(request_delay=0), check)
    assert process.sent == [
        (1, ["Text one"]),
        (1, ["Text two"]),
        (2, ["Text two"]),
        (2, ["Text three"]),
    ]


@pytest.mark.parametrize("returns", [True, False], ids=["returns", "gone"])
def test_the_next_file_waits_for_dlx_and_then_takes_the_official_api(
    run_shell: RunShell,
    qtbot: QtBot,
    process: ScriptedProcess,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    returns: bool,
) -> None:
    """DLX never ran, the list uses the key, and the user presses Start DLX meanwhile."""
    paths = [tmp_path / f"{name}.txt" for name in ("one", "two")]
    for path in paths:
        path.write_text(f"Text {path.stem}", encoding="utf-8")
    process.failures = 4
    official = _official(monkeypatch)
    release, asked = Event(), Event()
    answer = official.return_value

    def send(*_args: object, **_options: object) -> requests.Response:
        asked.set()
        assert release.wait(10)
        return answer

    official.side_effect = send

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, GONE)
        open_page(shell, "files")
        shell.files.open_all(paths)
        queue = shell.files.queue
        qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["waiting"] * 2)
        qtbot.waitUntil(lambda: shell.translation.can_start)
        shell._translate_queue()
        qtbot.waitUntil(asked.is_set)
        process.gate.clear()
        process.failures = 0 if returns else 99
        click(shell, "start_dlx")
        release.set()
        qtbot.waitUntil(lambda: queue.entries[0].state == "done")
        qtbot.wait(150)
        assert queue.running and queue.entries[1].state == "waiting"
        process.gate.set()
        qtbot.waitUntil(lambda: not queue.running)
        assert [entry.state for entry in queue.entries] == ["done"] * 2
        queue.discard(None)

    run_shell(Settings.model_validate({"deepl_api_key": "invented:fx"}), check)
    assert official.call_count == (1 if returns else 2)
    assert process.sent == ([(5, ["Text two"])] if returns else [])


@pytest.fixture
def held(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess, tmp_path: Path
) -> Callable[[Callable[[Shell, FileQueue], None]], None]:
    """Run the app with a list whose second file waits for DLX."""
    paths = [tmp_path / f"{name}.txt" for name in ("one", "two")]
    for path in paths:
        path.write_text(f"Text {path.stem}", encoding="utf-8")

    def run(check: Callable[[Shell, FileQueue], None]) -> None:
        def start(shell: Shell) -> None:
            _wait_for(shell, qtbot, "DLX ready")
            open_page(shell, "files")
            shell.files.open_all(paths)
            queue = shell.files.queue
            qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["waiting"] * 2)
            qtbot.waitUntil(lambda: shell.translation.can_start)
            answered = Event()

            def steps(_texts: list[str], step: str) -> str:
                assert answered.wait(10)
                return step

            process.steps = steps
            shell._translate_queue()
            qtbot.waitUntil(lambda: bool(process.sent))
            process.gate.clear()
            # The first file still gets its answer, and the app already knows of the end.
            shell.set_dlx_returns(True)
            answered.set()
            qtbot.waitUntil(lambda: queue.holds)
            process.crash()
            _wait_for(shell, qtbot, STOPPED)
            try:
                check(shell, queue)
            finally:
                process.gate.set()
                queue.discard(None)

        run_shell(Settings(request_delay=0), start)

    return run


def test_a_waiting_list_keeps_its_languages(
    held: Callable[[Callable[[Shell, FileQueue], None]], None],
    qtbot: QtBot,
    process: ScriptedProcess,
) -> None:
    def check(shell: Shell, queue: FileQueue) -> None:
        assert shell.status.text == STOPPED
        shell.translation.choose_target("DE")
        process.gate.set()
        qtbot.waitUntil(lambda: not queue.running)
        results = [entry.result for entry in queue.entries]
        assert all(found is not None for found in results)
        assert [found.preview.text for found in results if found is not None] == [
            "[UK] Text one",
            "[UK] Text two",
        ]

    held(check)


def test_a_waiting_list_takes_no_file_and_ends_with_its_last_one(
    held: Callable[[Callable[[Shell, FileQueue], None]], None],
    qtbot: QtBot,
    process: ScriptedProcess,
    tmp_path: Path,
) -> None:
    new = tmp_path / "new.txt"
    new.write_text("New", encoding="utf-8")

    def check(shell: Shell, queue: FileQueue) -> None:
        assert not shell.can_drop([QUrl.fromLocalFile(str(new))])
        queue.add([new])
        assert len(queue.entries) == 2
        queue.remove(queue.entries[1].key)
        assert not queue.running and not queue.holds
        process.gate.set()
        _wait_for(shell, qtbot, "DLX ready")

    held(check)
    assert len(process.sent) == 1


@pytest.mark.parametrize("how", ["cancel", "exit"])
def test_a_waiting_list_stops_for_the_user(
    held: Callable[[Callable[[Shell, FileQueue], None]], None],
    qtbot: QtBot,
    process: ScriptedProcess,
    how: str,
) -> None:
    def check(shell: Shell, queue: FileQueue) -> None:
        if how == "exit":
            shell.exit_action.trigger()
            assert shell.question
        else:
            queue.cancel_all()
        assert not queue.running
        process.gate.set()
        qtbot.waitUntil(lambda: shell.translation.connection_status == "DLX ready")
        qtbot.wait(100)
        assert [entry.state for entry in queue.entries] == ["done", "waiting"]
        if how == "exit":
            QTest.qWait(50)
            click(shell, "question_cancel")

    held(check)
    assert len(process.sent) == 1


def test_a_list_without_another_service_stops_with_the_last_start(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess, tmp_path: Path
) -> None:
    paths = [tmp_path / f"{name}.txt" for name in ("one", "two")]
    for path in paths:
        path.write_text(f"Text {path.stem}", encoding="utf-8")

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        process.gate.clear()
        process.failures = 99
        open_page(shell, "files")
        shell.files.open_all(paths)
        queue = shell.files.queue
        qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["waiting"] * 2)
        qtbot.waitUntil(lambda: shell.translation.can_start)
        process.crash()
        _wait_for(shell, qtbot, STOPPED)
        shell.files.queue.start(
            lambda _source: None, shell.translation.languages, lambda: shell._dlx_returns
        )
        assert queue.running
        process.gate.set()
        qtbot.waitUntil(lambda: not queue.running)
        assert _status(shell) == GONE and queue.note_warns
        assert [entry.state for entry in queue.entries] == ["waiting"] * 2

    run_shell(Settings(), check)


def test_a_cooldown_survives_the_restart(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.steps = lambda _texts, _step: "429-retry-after-15"

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        write(shell, "Hello")
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure))
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)
        _crash_and_return(shell, qtbot, process)
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure))
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)

    run_shell(Settings(retries=0), check)
    assert process.starts == 2 and process.sent == [(1, ["Hello"])]


def test_the_key_of_the_user_is_not_spent_while_dlx_comes_back(
    run_shell: RunShell,
    qtbot: QtBot,
    process: ScriptedProcess,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    official = _official(monkeypatch)

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        write(shell, "Hello")
        process.gate.clear()
        process.failures = 99
        process.crash()
        _wait_for(shell, qtbot, STOPPED)
        assert not item(shell, "translate").isEnabled() and not official.called
        process.gate.set()
        _wait_for(shell, qtbot, GONE)
        assert item(shell, "start_dlx").isVisible()
        translate(shell, qtbot)
        assert result(shell) == "Official"

    run_shell(Settings.model_validate({"deepl_api_key": "invented:fx"}), check)
    official.assert_called_once()
    assert not process.sent


def test_an_exit_during_a_restart_leaves_no_server(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess
) -> None:
    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        process.gate.clear()
        process.crash()
        qtbot.waitUntil(lambda: process.starts == 2)
        shell.closed.connect(process.gate.set)

    run_shell(Settings(), check)
    assert process.starts == 2


def test_an_external_server_is_never_restarted(
    run_shell: RunShell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = Mock()
    monkeypatch.setattr(app, "DLXProcess", factory)
    with running_fake_dlx([]) as server:
        settings = Settings.model_validate(
            {"deeplx_url": server.url, "deeplx_token": server.token, "retries": 0}
        )

    def check(shell: Shell) -> None:
        write(shell, "Hello")
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure), timeout=10_000)
        assert not item(shell, "start_dlx").isVisible()
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)
        assert shell.translation.connection_status == "Using external DLX server"

    run_shell(settings, check)
    factory.assert_not_called()


# ------------------------------------------------------------------ a popup that waits


def _select(shell: Shell, hotkey: SelectionHotkey, text: str) -> SelectionController:
    hotkey.selection_ready.emit(text, None)
    assert shell.popup.view is not None
    return shell.popup.view.controller


def _close(shell: Shell, qtbot: QtBot, popup: SelectionController) -> None:
    popup.close()
    qtbot.waitUntil(lambda: shell.popup.view is None)


@pytest.mark.parametrize("first_start", [True, False])
def test_a_waiting_text_is_translated_once_by_itself(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    qtbot: QtBot,
    process: ScriptedProcess,
    first_start: bool,
) -> None:
    if first_start:
        # The status changes during the wait, from the start to another try.
        process.failures = 1
        process.gate.clear()

    def check(shell: Shell) -> None:
        if not first_start:
            _wait_for(shell, qtbot, "DLX ready")
            process.gate.clear()
            process.crash()
            _wait_for(shell, qtbot, STOPPED)
        popup = _select(shell, hotkey, "Selected")
        assert popup.message == WAITING and popup.tone == "wait"
        process.gate.set()
        qtbot.waitUntil(lambda: popup.tone == "done")
        assert popup.document.toPlainText() == "[UK] Selected"
        # Later news about DLX sends nothing again.
        _crash_and_return(shell, qtbot, process)
        qtbot.wait(200)
        assert popup.tone == "done"
        _close(shell, qtbot, popup)

    run_shell(Settings(), check)
    assert [texts for _, texts in process.sent] == [["Selected"]]


def test_a_waiting_popup_takes_another_text_and_language(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.gate.clear()

    def check(shell: Shell) -> None:
        popup = _select(shell, hotkey, "First")
        assert _select(shell, hotkey, "Second") is popup
        popup.choose_language("DE")
        assert popup.message == WAITING and popup.target_code == "DE"
        process.gate.set()
        qtbot.waitUntil(lambda: popup.tone == "done")
        assert popup.document.toPlainText() == "[DE] Second"
        _close(shell, qtbot, popup)

    run_shell(Settings(), check)
    assert process.sent == [(1, ["Second"])]


def test_a_closed_popup_sends_nothing_later(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.gate.clear()

    def check(shell: Shell) -> None:
        _close(shell, qtbot, _select(shell, hotkey, "Closed"))
        process.gate.set()
        _wait_for(shell, qtbot, "DLX ready")
        qtbot.wait(200)

    run_shell(Settings(), check)
    assert not process.sent


def test_a_waiting_text_can_go_to_ai_instead(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.gate.clear()

    def check(shell: Shell) -> None:
        popup = _select(shell, hotkey, "For AI")
        assert popup.message == WAITING and popup.can_open_in_ai
        popup.open_in_ai()
        qtbot.waitUntil(lambda: shell.popup.view is None and shell.ai_mode)
        process.gate.set()
        qtbot.waitUntil(lambda: process.is_running())
        qtbot.wait(200)

    run_shell(Settings.model_validate({"gemini_paid_key": "x"}), check)
    assert not process.sent


def test_an_exit_with_a_waiting_popup_sends_nothing(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.gate.clear()

    def check(shell: Shell) -> None:
        assert _select(shell, hotkey, "Left").message == WAITING
        shell.closed.connect(process.gate.set)

    run_shell(Settings(), check)
    assert not process.sent


def test_a_waiting_popup_says_that_dlx_is_given_up(
    run_shell: RunShell, hotkey: SelectionHotkey, qtbot: QtBot, process: ScriptedProcess
) -> None:
    process.failures = 4
    process.gate.clear()

    def check(shell: Shell) -> None:
        popup = _select(shell, hotkey, "Selected")
        process.gate.set()
        qtbot.waitUntil(lambda: popup.tone == "problem")
        assert popup.message == "DLX did not start. Start it in the main window."
        assert popup.can_retry and not process.sent
        # The button in the main window starts it, and the popup waits again.
        process.gate.clear()
        click(shell, "start_dlx")
        popup.retry()
        assert popup.message == WAITING
        process.gate.set()
        qtbot.waitUntil(lambda: popup.tone == "done")
        _close(shell, qtbot, popup)

    run_shell(Settings(), check)
    assert [texts for _, texts in process.sent] == [["Selected"]]


# ------------------------------------------------------------------ a server that hangs


class _Impatient(DeeplxTranslator):
    """Gives up a request after a second instead of 30."""

    def __init__(self, base_url: str, token: str, **options: Any) -> None:
        super().__init__(base_url, token, timeout=1, **options)


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "DeeplxTranslator", _Impatient)
    monkeypatch.setattr(dlx_server, "ANSWER_SECONDS", 0.5)
    monkeypatch.setattr(dlx_server, "DOUBT_MS", 100)


def test_a_real_process_that_hangs_is_replaced_without_a_frozen_window(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DLX_MODE", "hang-later")
    monkeypatch.setattr(dlx_server, "ANSWER_SECONDS", 1)
    monkeypatch.setattr(dlx_server, "DOUBT_MS", 100)
    process = DLXProcess(FAKE_COMMAND, startup_timeout=15)
    real_stop = process.stop
    stopped_in: list[bool] = []

    def slow_stop() -> None:
        stopped_in.append(QThread.currentThread() is server.thread())
        sleep(0.5)
        real_stop()

    monkeypatch.setattr(process, "stop", slow_stop)
    server = DlxServer(process, lambda: True)
    states: list[str] = []
    server.changed.connect(lambda: states.append(server.state))
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready", timeout=15_000)
    first, pid = process.base_url, process.pid
    assert pid is not None
    server.no_answer.emit(first)
    qtbot.waitUntil(lambda: states[-2:] == ["hung", "ready"], timeout=15_000)
    assert states == ["starting", "ready", "checking", "hung", "ready"]
    assert stopped_in == [False]
    assert process.pid != pid and wait_until(lambda: not pid_alive(pid))
    # A request to the earlier server gives up only now.
    server.no_answer.emit(first)
    qtbot.wait(300)
    assert states[-1] == "ready" and stopped_in == [False]
    last = process.pid
    server.wait()
    real_stop()
    assert last is not None and wait_until(lambda: not pid_alive(last))


@pytest.mark.parametrize("answers_late", [False, True])
def test_a_healthy_server_is_asked_once_and_left_alone(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, answers_late: bool
) -> None:
    monkeypatch.setattr(dlx_server, "DOUBT_MS", 50)
    gate = Event()
    process = Mock(spec=DLXProcess)
    process.base_url = "http://127.0.0.1:1"
    process.is_answering.side_effect = lambda _timeout: gate.wait(10)
    server = DlxServer(process, lambda: True)
    states: list[str] = []
    server.changed.connect(lambda: states.append(server.state))
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready")
    if not answers_late:
        gate.set()
    for _ in range(4):
        server.no_answer.emit(process.base_url)
    if answers_late:
        qtbot.waitUntil(lambda: server.state == "checking")
        server.no_answer.emit(process.base_url)
        gate.set()
    qtbot.waitUntil(lambda: server._question is None)
    assert server.state == "ready"
    assert states == ["starting", "ready"] + ["checking", "ready"] * answers_late
    process.is_answering.assert_called_once()
    process.stop.assert_not_called()
    # Its end is still noticed.
    process.is_running.return_value = False
    qtbot.waitUntil(lambda: server.state == "restarting")
    server.wait()


def test_a_process_that_ended_is_not_asked(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dlx_server, "CHECK_INTERVAL_MS", 60_000)
    process = Mock(spec=DLXProcess)
    process.base_url = "http://127.0.0.1:1"
    server = DlxServer(process, lambda: True)
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready")
    process.is_running.return_value = False
    server.no_answer.emit(process.base_url)
    assert server.state == "restarting"
    process.is_answering.assert_not_called()
    server.wait()


def test_a_process_that_ends_during_the_question_has_not_hung(qtbot: QtBot) -> None:
    process = Mock(spec=DLXProcess)
    process.base_url = "http://127.0.0.1:1"

    def end(_timeout: float) -> bool:
        process.is_running.return_value = False
        return False

    process.is_answering.side_effect = end
    server = DlxServer(process, lambda: True)
    states: list[str] = []
    server.changed.connect(lambda: states.append(server.state))
    server.start()
    qtbot.waitUntil(lambda: server.state == "ready")
    server.no_answer.emit(process.base_url)
    qtbot.waitUntil(lambda: "restarting" in states)
    assert "hung" not in states
    server.wait()


def test_a_server_that_keeps_hanging_is_given_up(qtbot: QtBot) -> None:
    process = Mock(spec=DLXProcess)
    process.base_url = "http://127.0.0.1:1"
    process.is_answering.return_value = False
    server = DlxServer(process, lambda: True)
    server.changed.connect(
        lambda: server.no_answer.emit(process.base_url) if server.state == "ready" else None
    )
    server.start()
    qtbot.waitUntil(lambda: server.state == "unavailable")
    assert process.start.call_count == 4 and process.stop.call_count == 4
    server.wait()


def test_a_translation_goes_on_after_dlx_has_hung(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess, impatient: None
) -> None:
    first, second = "First " + "a" * 1400, "Second " + "b" * 1400

    def hang(texts: list[str], step: str) -> str:
        if process.starts == 1 and "Second" in texts[0]:
            process.server.hangs = True
        return step

    process.steps = hang

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        seen: list[str] = []
        shell.translation.status_changed.connect(lambda: seen.append(_status(shell)))
        write(shell, f"{first}\n\n{second}")
        click(shell, "translate")
        qtbot.waitUntil(lambda: HUNG in seen, timeout=10_000)
        assert "DLX ready" not in seen[seen.index(CHECKING) : seen.index(HUNG)]
        qtbot.waitUntil(lambda: not shell.is_busy, timeout=15_000)
        assert result(shell) == f"[UK] {first}\n\n[UK] {second}"
        assert _status(shell) == "DLX ready"

    run_shell(Settings(retries=3, dlx_concurrency=1, request_delay=0), check)
    assert process.starts == 2
    # The finished part was not sent again.
    assert [number for number, texts in process.sent if "First" in texts[0]] == [1]
    assert [number for number, texts in process.sent if "Second" in texts[0]][-1] == 2


def test_a_slow_deepl_does_not_end_dlx(
    run_shell: RunShell,
    qtbot: QtBot,
    process: ScriptedProcess,
    impatient: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A busy computer must not look like a server that hangs.
    monkeypatch.setattr(dlx_server, "ANSWER_SECONDS", 10)
    monkeypatch.setattr(dlx_server, "DOUBT_MS", 10_000)
    process.steps = lambda _texts, _step: "slow"

    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        write(shell, "Hello")
        click(shell, "translate")
        qtbot.waitUntil(lambda: bool(shell.failure), timeout=10_000)
        qtbot.waitUntil(lambda: process.server.questions == 1)
        qtbot.wait(200)
        assert _status(shell) == "DLX ready"
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)

    run_shell(Settings(retries=0), check)
    assert process.starts == 1


def test_an_exit_while_dlx_hangs_leaves_no_server(
    run_shell: RunShell, qtbot: QtBot, process: ScriptedProcess, impatient: None
) -> None:
    def check(shell: Shell) -> None:
        _wait_for(shell, qtbot, "DLX ready")
        process.server.hangs = True
        write(shell, "Hello")
        click(shell, "translate")
        _wait_for(shell, qtbot, CHECKING)
        shell.answer_failure("cancel")
        qtbot.waitUntil(lambda: not shell.is_busy)

    run_shell(Settings(retries=0), check)
    assert process.starts == 1


def test_a_silent_external_server_is_asked_nothing(
    run_shell: RunShell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, impatient: None
) -> None:
    factory = Mock()
    monkeypatch.setattr(app, "DLXProcess", factory)
    with running_fake_dlx([]) as server:
        server.hangs = True
        settings = Settings.model_validate(
            {"deeplx_url": server.url, "deeplx_token": server.token, "retries": 0}
        )

        def check(shell: Shell) -> None:
            write(shell, "Hello")
            click(shell, "translate")
            qtbot.waitUntil(lambda: bool(shell.failure), timeout=10_000)
            shell.answer_failure("cancel")
            qtbot.waitUntil(lambda: not shell.is_busy)
            assert shell.translation.connection_status == "Using external DLX server"

        run_shell(settings, check)
        assert server.questions == 0
    factory.assert_not_called()


def test_a_translator_changes_its_server_as_a_whole() -> None:
    with DeeplxTranslator("http://127.0.0.1:1", "old") as translator:
        with running_fake_dlx([], token="new") as server:
            translator.use_server(server.url, "new")
            assert translator.translate(["Hi"], Language.EN, Language.UK)[0].text == "[UK] Hi"
        with pytest.raises(ValueError, match="https"):
            translator.use_server("http://example.com", "new")
