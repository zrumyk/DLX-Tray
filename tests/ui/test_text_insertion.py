"""Insert a translation with a scripted Windows, and try the promise of a text with the real one."""

import logging
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QObject
from pytestqt.qtbot import QtBot

if sys.platform != "win32":
    pytest.skip("The insertion needs Windows", allow_module_level=True)

from dlx_tray.ui import _win32_clipboard as clipboard
from dlx_tray.ui import _win32_hotkey as native
from dlx_tray.ui import app_clipboard, text_insertion
from dlx_tray.ui.text_insertion import Insertion, TextInsertion

EDITOR, POPUP, OTHER = 10, 20, 30
SOURCE = native.Source(EDITOR, 1)
TEXT = "Invented translation"


def test_windows_tells_who_takes_the_text() -> None:
    program = subprocess.run(
        [sys.executable, Path(__file__).with_name("offer_program.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert (program.returncode, program.stdout.strip()) == (0, ""), program.stderr


@dataclass
class Windows:
    """The clipboard, the windows and an app that takes the text when it is told to."""

    content: str = "Earlier"
    number: int = 1
    front: int = POPUP
    process: int = 1
    takes_keys: bool = True
    comes_to_front: bool = True
    held_keys: bool = False
    takes_text: bool = True
    is_busy: bool = False
    is_open: bool = False
    is_unreadable: bool = False
    pasted: int = 0
    on_paste: Callable[[], None] = lambda: None
    events: list[str] = field(default_factory=list)
    reading: Event = field(default_factory=Event)

    def fill(self, content: str) -> None:
        self.content = content
        self.number += 1
        self.events.append(content)

    def read(self, _is_cancelled: Callable[[], bool]) -> clipboard.ClipboardContent | None:
        self.reading.wait(5)
        if self.is_busy:
            return None
        data = ((13, self.content.encode()),)
        return clipboard.ClipboardContent(data, self.number, is_unreadable=self.is_unreadable)

    def give_back(
        self, content: clipboard.ClipboardContent, number: int
    ) -> tuple[clipboard.GiveBack, int]:
        if number != self.number:
            return clipboard.GiveBack.CHANGED, number
        self.fill(content.formats[0][1].decode())
        return clipboard.GiveBack.DONE, self.number

    def bring_to_front(self, window: int) -> None:
        if self.comes_to_front:
            self.front = window

    def paste(self) -> bool:
        self.pasted += 1
        self.on_paste()
        return True


class FakeOffer:
    windows: Windows

    def __init__(self, text: str) -> None:
        self.text = text
        self.find_takers: Callable[[], set[int]] | None = None
        self.taken_at: float | None = None
        self.has_hidden_reader = False
        self.sequence = 0

    def put(self, sequence: int) -> clipboard.GiveBack:
        if self.windows.is_busy:
            return clipboard.GiveBack.BUSY
        if sequence != self.windows.number:
            return clipboard.GiveBack.CHANGED
        self.windows.fill("promise")
        self.sequence = self.windows.number
        return clipboard.GiveBack.DONE

    def leave_text(self) -> bool:
        if self.windows.is_busy:
            return False
        self.windows.fill(self.text)
        self.sequence = self.windows.number
        return True

    @property
    def is_lost(self) -> bool:
        return self.sequence != self.windows.number

    def wait(self, seconds: float) -> None:
        Event().wait(min(seconds, 0.005))
        if self.find_takers and self.windows.pasted and self.windows.takes_text:
            assert self.find_takers() == {1}
            self.taken_at = 1.0

    def close(self) -> None:
        self.windows.events.append("closed")


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> Windows:
    windows = Windows()
    windows.reading.set()
    FakeOffer.windows = windows
    monkeypatch.setattr(text_insertion, "Offer", FakeOffer)
    monkeypatch.setattr(text_insertion, "clipboard_is_open", lambda: windows.is_open)
    monkeypatch.setattr(clipboard, "read_clipboard", windows.read)
    monkeypatch.setattr(clipboard, "give_back", windows.give_back)
    monkeypatch.setattr(native, "_process_id", lambda window: windows.process if window else 0)
    monkeypatch.setattr(native, "processes_in", lambda _window: {1})
    monkeypatch.setattr(native, "clipboard_sequence", lambda: windows.number)
    monkeypatch.setattr(native, "takes_keys", lambda _process: windows.takes_keys)
    monkeypatch.setattr(native, "keys_released", lambda: not windows.held_keys)
    monkeypatch.setattr(native, "foreground", lambda: windows.front)
    monkeypatch.setattr(native, "bring_to_front", windows.bring_to_front)
    monkeypatch.setattr(native, "paste", windows.paste)
    for name, seconds in (("START", 0.3), ("FRONT", 0.3), ("SETTLE", 0.03), ("TAKE", 0.2)):
        monkeypatch.setattr(text_insertion, f"_{name}_SECONDS", seconds)
    monkeypatch.setattr(text_insertion, "_QUIET_SECONDS", 0.05)
    monkeypatch.setattr(text_insertion, "_HIDDEN_QUIET_SECONDS", 0.05)
    monkeypatch.setattr(text_insertion, "_MOST_QUIET_SECONDS", 1.0)
    monkeypatch.setattr(text_insertion, "_BUSY_SECONDS", 0.1)
    return windows


@pytest.fixture
def insertion(qtbot: QtBot) -> Iterator[TextInsertion]:
    parent = QObject()
    insertion = TextInsertion(parent)
    yield insertion
    insertion.stop()


def _run(insertion: TextInsertion, qtbot: QtBot) -> Insertion:
    results: list[Insertion] = []
    insertion.ended.connect(results.append)
    with qtbot.waitSignal(insertion.finished, timeout=5000):
        insertion.start(TEXT, SOURCE)
        assert insertion.is_running
    assert not insertion.is_running and len(results) == 1
    return results[0]


def test_the_earlier_content_comes_back_after_the_app_has_taken_the_text(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    assert _run(insertion, qtbot) is Insertion.TAKEN
    assert windows.pasted == 1 and windows.front == EDITOR
    assert windows.events == ["promise", "Earlier", "closed"]


def test_the_popup_can_close_before_the_clipboard_is_given_back(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    windows.is_open = True
    with qtbot.waitSignal(insertion.ended, timeout=5000) as ended:
        insertion.start(TEXT, SOURCE)
    assert ended.args == [Insertion.TAKEN]
    qtbot.wait(100)
    # The app may still read.
    assert insertion.is_running and windows.events == ["promise"]
    with qtbot.waitSignal(insertion.finished, timeout=5000):
        windows.is_open = False
    assert windows.content == "Earlier"


def _set(name: str, value: object) -> Callable[[Windows], None]:
    return lambda windows: setattr(windows, name, value)


@pytest.mark.parametrize(
    ("change", "result", "pasted"),
    [
        (_set("process", 2), Insertion.CLOSED, 0),
        (_set("process", 0), Insertion.CLOSED, 0),
        (_set("takes_keys", False), Insertion.PROTECTED, 0),
        (_set("comes_to_front", False), Insertion.NOT_IN_FRONT, 0),
        (_set("held_keys", True), Insertion.NOT_IN_FRONT, 0),
        (_set("takes_text", False), Insertion.NOT_TAKEN, 1),
    ],
)
def test_otherwise_the_translation_stays_in_the_clipboard(
    change: Callable[[Windows], None],
    result: Insertion,
    pasted: int,
    windows: Windows,
    insertion: TextInsertion,
    qtbot: QtBot,
) -> None:
    change(windows)
    assert _run(insertion, qtbot) is result
    assert windows.pasted == pasted and windows.content == TEXT
    assert "Earlier" not in windows.events


def test_another_window_in_front_gets_no_keys(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[int] = []

    def foreground() -> int:
        looks.append(EDITOR)
        # The user goes elsewhere as soon as the window was there.
        return EDITOR if len(looks) == 1 else OTHER

    monkeypatch.setattr(native, "foreground", foreground)
    assert _run(insertion, qtbot) is Insertion.NOT_IN_FRONT
    assert not windows.pasted and windows.content == TEXT


def test_a_clipboard_in_use_is_named(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    windows.is_busy = True
    assert _run(insertion, qtbot) is Insertion.NOT_COPIED
    assert not windows.pasted and windows.content == "Earlier"


def test_a_copy_of_the_user_after_the_insertion_stays(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    insertion.ended.connect(lambda _result: windows.fill("Copied by the user"))
    windows.is_open = True
    insertion.ended.connect(lambda _result: setattr(windows, "is_open", False))
    assert _run(insertion, qtbot) is Insertion.TAKEN
    assert windows.content == "Copied by the user"


def test_a_slow_clipboard_does_not_change_the_window_late(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    windows.reading.clear()
    results: list[Insertion] = []
    insertion.ended.connect(results.append)
    insertion.start(TEXT, SOURCE)
    # A second press does nothing.
    insertion.start("Another", SOURCE)
    qtbot.wait(400)
    windows.reading.set()
    qtbot.waitUntil(lambda: not insertion.is_running)
    assert results == [Insertion.NOT_IN_FRONT]
    assert windows.front == POPUP and windows.content == TEXT


def test_content_that_cannot_be_kept_leaves_the_translation(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot, caplog: pytest.LogCaptureFixture
) -> None:
    windows.is_unreadable = True
    with caplog.at_level(logging.INFO):
        assert _run(insertion, qtbot) is Insertion.TAKEN
    # What the app has taken is still there.
    assert windows.content == "promise"
    assert "Could not keep the earlier content" in caplog.text
    assert TEXT not in caplog.text and "Earlier" not in caplog.text


def test_the_end_of_the_app_leaves_the_translation(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    pasted = Event()
    windows.takes_text = False
    windows.on_paste = pasted.set
    insertion.start(TEXT, SOURCE)
    assert pasted.wait(5)
    insertion.stop()
    assert windows.content == TEXT and windows.events[-1] == "closed"


def test_a_clipboard_that_never_closes_keeps_the_translation(
    windows: Windows,
    insertion: TextInsertion,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(text_insertion, "_MOST_QUIET_SECONDS", 0.1)
    windows.is_open = True
    assert _run(insertion, qtbot) is Insertion.TAKEN
    assert windows.content == "promise"


def test_this_app_uses_the_clipboard_only_after_the_insertion(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    results: list[Insertion] = []
    insertion.ended.connect(results.append)
    pasted = Event()
    windows.takes_text = False
    windows.on_paste = pasted.set
    insertion.start(TEXT, SOURCE)
    assert pasted.wait(5)
    # Qt and the thread would wait for each other otherwise.
    app_clipboard.app_clipboard()
    assert not insertion.is_running and windows.events[-1] == "closed"
    windows.takes_text = True
    # The late signal of the first thread does not end the second one.
    insertion.start(TEXT, SOURCE)
    qtbot.waitUntil(lambda: not insertion.is_running)
    assert results == [Insertion.CANCELLED, Insertion.TAKEN]
    assert not app_clipboard._finishers


def test_every_use_of_the_clipboard_ends_the_insertion() -> None:
    """A direct use of Qt's clipboard hangs while a text is promised. The hotkey pauses then."""
    source = Path(text_insertion.__file__).parents[1]
    users = {
        path.name for path in source.rglob("*.py") if ".clipboard()" in path.read_text("utf-8")
    }
    assert users == {"app_clipboard.py", "selection_hotkey.py"}


def test_a_cancelled_insertion_sends_no_keys(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot
) -> None:
    windows.held_keys = True
    with qtbot.waitSignal(insertion.finished, timeout=5000):
        insertion.start(TEXT, SOURCE)
        insertion.cancel()
    assert not windows.pasted and windows.front == POPUP


def test_the_clipboard_becomes_free_too_late(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def put(_offer: FakeOffer, _sequence: int) -> clipboard.GiveBack:
        return clipboard.GiveBack.BUSY

    monkeypatch.setattr(FakeOffer, "put", put)
    assert _run(insertion, qtbot) is Insertion.NOT_COPIED
    # The words are true: nothing was copied.
    assert windows.content == "Earlier"


def test_the_earlier_content_returns_if_the_translation_cannot_stay(
    windows: Windows, insertion: TextInsertion, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows.takes_text = False
    monkeypatch.setattr(FakeOffer, "leave_text", lambda _offer: False)
    assert _run(insertion, qtbot) is Insertion.NOT_COPIED
    assert windows.content == "Earlier"


def test_an_unexpected_error_still_ends_the_insertion(
    windows: Windows,
    insertion: TextInsertion,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(text: str) -> None:
        raise RuntimeError(text)

    monkeypatch.setattr(text_insertion, "Offer", fail)
    assert _run(insertion, qtbot) is Insertion.NOT_COPIED
    assert "RuntimeError" in caplog.text and TEXT not in caplog.text


def test_this_program_takes_its_own_keys_and_the_kernel_does_not() -> None:
    from os import getpid

    assert native.takes_keys(getpid())
    # The process "System".
    assert not native.takes_keys(4)
    assert not native.takes_keys(0)
