"""One background worker at a time."""

from threading import get_ident

from pytestqt.qtbot import QtBot

from dlx_tray.ui.operations import Operations
from dlx_tray.ui.workers import FileIOWorker


def test_a_worker_works_apart_and_goes_in_the_thread_of_the_interface(qtbot: QtBot) -> None:
    """Deleted in its own thread it could hang the app, see `WorkerThread`."""
    worked: list[int] = []
    heard: list[int] = []
    gone: list[int] = []
    operations = Operations()
    worker = FileIOWorker(lambda: worked.append(get_ident()))
    worker.finished.connect(lambda _result: heard.append(get_ident()))
    worker.destroyed.connect(lambda: gone.append(get_ident()))
    operations.start(worker, "Working", cancellable=False)
    assert operations.is_busy and worker.thread() is operations.thread()
    qtbot.waitUntil(lambda: not operations.is_busy)
    qtbot.waitUntil(lambda: bool(gone))
    assert worked != [get_ident()] and heard == gone == [get_ident()]


def test_a_closing_app_waits_for_its_worker(qtbot: QtBot) -> None:
    done: list[bool] = []
    operations = Operations()
    operations.start(FileIOWorker(lambda: done.append(True)), "Working", cancellable=False)
    operations.shut_down()
    assert done == [True]
