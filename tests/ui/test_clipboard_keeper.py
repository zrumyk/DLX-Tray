"""Cover what comes back into the clipboard after the selection shortcut, and what stays."""

import logging
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from os import getpid
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from dlx_tray.config import DEFAULT_SELECTION_HOTKEY
from dlx_tray.ui import clipboard_keeper
from dlx_tray.ui.selection_hotkey import SelectionHotkey

if sys.platform == "win32":
    from dlx_tray.ui import _win32_clipboard as clipboard
    from dlx_tray.ui import _win32_hotkey as native

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard")

EDITOR, POPUP, OTHER_APP = 10, 20, 30


def test_windows_gives_every_kind_of_content_back() -> None:
    program = subprocess.run(
        [sys.executable, Path(__file__).with_name("clipboard_program.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert (program.returncode, program.stdout.strip()) == (0, ""), program.stderr


@dataclass
class Desk:
    """A clipboard, a keyboard and an editor that answers the copy command when it is told to."""

    text: str = "Earlier"
    owner: int = OTHER_APP
    number: int = 1
    foreground: int = EDITOR
    modifiers: bool = False
    pointer: bool = False
    is_open: bool = False
    # The editor answers every request at once.
    answers: bool = True
    requests: int = 0
    now: float = 0.0
    returned: list[str] = field(default_factory=list[str])

    def copy(self, text: str, owner: int) -> None:
        self.text, self.owner = text, owner
        self.number += 1

    def request(self) -> bool:
        self.requests += 1
        if self.answers:
            self.copy("Selection", EDITOR)
        return True

    def read(self, _is_cancelled: object) -> "clipboard.ClipboardContent | None":
        if self.is_open:
            return None
        return clipboard.ClipboardContent(((13, self.text.encode()),), self.number)

    def give_back(
        self, content: "clipboard.ClipboardContent", number: int
    ) -> "tuple[clipboard.GiveBack, int]":
        if self.is_open:
            return clipboard.GiveBack.BUSY, number
        if number != self.number:
            return clipboard.GiveBack.CHANGED, number
        self.copy(content.formats[0][1].decode(), 0)
        self.returned.append(self.text)
        return clipboard.GiveBack.DONE, self.number

    def click(self) -> bool:
        clicked, self.pointer = self.pointer, False
        return clicked


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, qapp: QApplication) -> Desk:
    desk = Desk()
    monkeypatch.setattr(native, "foreground", lambda: desk.foreground)
    monkeypatch.setattr(native, "modifiers_down", lambda: desk.modifiers)
    monkeypatch.setattr(native, "pointer_buttons_down", lambda: desk.pointer)
    monkeypatch.setattr(native, "pointer_used", desk.click)
    monkeypatch.setattr(native, "copy_selection", desk.request)
    monkeypatch.setattr(native, "clipboard_sequence", lambda: desk.number)
    monkeypatch.setattr(native, "clipboard_comes_from", lambda window: desk.owner == window)
    monkeypatch.setattr(native, "clipboard_comes_from", lambda window: desk.owner == window)
    monkeypatch.setattr(clipboard, "read_clipboard", desk.read)
    monkeypatch.setattr(clipboard, "give_back", desk.give_back)
    monkeypatch.setattr(clipboard_keeper, "monotonic", lambda: desk.now)
    monkeypatch.setattr("dlx_tray.ui.selection_hotkey.monotonic", lambda: desk.now)
    monkeypatch.setattr(QApplication.clipboard(), "text", lambda: desk.text)
    return desk


@pytest.fixture
def hotkey(desk: Desk) -> Iterator[SelectionHotkey]:
    hotkey = SelectionHotkey()
    hotkey._hook = native.KeyboardHook("Ctrl+Shift+K", Mock(), lambda: 0)
    yield hotkey
    hotkey._hook = None
    hotkey.stop()


def press(hotkey: SelectionHotkey, window: int = EDITOR) -> None:
    hook = hotkey._hook
    assert hook is not None
    hook.input_serial += 1
    hotkey._begin(hotkey._generation, native.Capture(window, 0, hook.input_serial, 0, copy=True))
    hotkey._timer.stop()
    reading = hotkey._keeper._reading
    if reading is not None:
        while not reading.is_done:
            pass


def run(hotkey: SelectionHotkey, desk: Desk, seconds: float) -> None:
    """Let the time pass in the steps of the timers."""
    for _step in range(round(seconds / 0.015) + 1):
        desk.now += 0.015
        if hotkey._capture is not None:
            hotkey._poll()
        elif hotkey._keeper._timer.isActive():
            hotkey._keeper._step()
            if hotkey._keeper._return is not None:
                hotkey._keeper._return.thread.join()
        reading = hotkey._keeper._reading
        while reading is not None and not reading.is_done:
            pass


def poll_until_copied(hotkey: SelectionHotkey, desk: Desk, requests: int = 1) -> None:
    while desk.requests < requests:
        run(hotkey, desk, 0)


def test_a_capture_gives_the_clipboard_back(
    hotkey: SelectionHotkey, desk: Desk, qtbot: QtBot
) -> None:
    with qtbot.waitSignal(hotkey.selection_ready, timeout=100) as ready:
        press(hotkey)
        run(hotkey, desk, 1)
    assert ready.args == ["Selection", native.Source(EDITOR, 0)]
    assert desk.requests == 2
    assert desk.returned == ["Earlier"] and desk.text == "Earlier"
    # Nothing is held any more.
    assert hotkey._keeper._content is None and not hotkey._keeper._timer.isActive()


def test_two_copies_of_the_user_stay(hotkey: SelectionHotkey, desk: Desk, qtbot: QtBot) -> None:
    hotkey._hook = hook = native.KeyboardHook(DEFAULT_SELECTION_HOTKEY, Mock(), lambda: 0)
    capture = native.Capture(EDITOR, desk.number, hook.input_serial, 0)
    with qtbot.waitSignal(hotkey.selection_ready, timeout=100):
        hotkey._begin(hotkey._generation, capture)
        desk.copy("Selection", EDITOR)
        run(hotkey, desk, 6)
    assert desk.text == "Selection" and not desk.returned


def test_no_selection_leaves_the_clipboard_untouched(hotkey: SelectionHotkey, desk: Desk) -> None:
    desk.answers = False
    press(hotkey)
    run(hotkey, desk, 7)
    assert desk.number == 1 and not desk.returned
    assert hotkey._keeper._content is None


def test_a_copy_that_comes_too_late_is_undone(
    hotkey: SelectionHotkey, desk: Desk, qtbot: QtBot
) -> None:
    desk.answers = False
    with qtbot.assertNotEmitted(hotkey.selection_ready):
        press(hotkey)
        run(hotkey, desk, 2)
        assert hotkey._capture is None
        desk.copy("Selection", EDITOR)
        run(hotkey, desk, 1)
    assert desk.text == "Earlier"


def test_a_missing_second_copy_is_a_failure_that_gives_back(
    hotkey: SelectionHotkey, desk: Desk
) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk)
    desk.answers = False
    run(hotkey, desk, 3)
    assert desk.requests == 2 and desk.text == "Earlier"


@pytest.mark.parametrize("reason", ["key", "click", "window", "pause", "stop"])
def test_a_cancelled_capture_gives_back(hotkey: SelectionHotkey, desk: Desk, reason: str) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk)
    # The copy is seen, and then the user does something else.
    if reason != "pause":
        hotkey._keeper.observe()
    assert hotkey._hook is not None
    if reason == "key":
        hotkey._hook.input_serial += 1
    elif reason == "click":
        desk.pointer = True
    elif reason == "window":
        desk.foreground = OTHER_APP
    elif reason == "pause":
        hotkey.set_paused(True)
    else:
        hotkey._hook = None
        hotkey.stop()
        assert desk.text == "Earlier"
    run(hotkey, desk, 1)
    assert hotkey._capture is None
    assert desk.text == "Earlier"


@pytest.mark.parametrize("when", ["during", "after"])
@pytest.mark.parametrize("owner", [OTHER_APP, POPUP, 0])
def test_a_copy_from_elsewhere_stays(
    hotkey: SelectionHotkey, desk: Desk, when: str, owner: int
) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk, 1 if when == "during" else 2)
    if when == "after":
        run(hotkey, desk, 0.03)
        assert hotkey._capture is None
    desk.answers = False
    desk.copy("Copied by the user", owner)
    run(hotkey, desk, 7)
    assert desk.text == "Copied by the user" and not desk.returned


@pytest.mark.parametrize("touch", ["key", "click"])
def test_a_copy_of_the_user_in_the_same_app_stays(
    hotkey: SelectionHotkey, desk: Desk, touch: str
) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    run(hotkey, desk, 0.03)
    if touch == "key":
        assert hotkey._hook is not None
        hotkey._hook.input_serial += 1
    else:
        desk.pointer = True
    desk.copy("Copied by the user", EDITOR)
    run(hotkey, desk, 7)
    assert desk.text == "Copied by the user" and not desk.returned


def test_a_copy_just_before_giving_back_stays(
    hotkey: SelectionHotkey, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def give_back(
        content: "clipboard.ClipboardContent", number: int
    ) -> "tuple[clipboard.GiveBack, int]":
        # Another app is faster than the app that looked at the number.
        if desk.text == "Selection":
            desk.copy("Copied by the user", OTHER_APP)
        return desk.give_back(content, number)

    monkeypatch.setattr(clipboard, "give_back", give_back)
    press(hotkey)
    run(hotkey, desk, 2)
    assert desk.text == "Copied by the user" and not desk.returned


def test_the_newest_content_before_the_copy_is_kept(hotkey: SelectionHotkey, desk: Desk) -> None:
    desk.modifiers = True
    press(hotkey)
    run(hotkey, desk, 0.1)
    desk.copy("Newer", OTHER_APP)
    desk.modifiers = False
    run(hotkey, desk, 1)
    assert desk.requests == 2 and desk.text == "Newer"


def test_nothing_is_copied_while_the_clipboard_cannot_be_kept(
    hotkey: SelectionHotkey, desk: Desk
) -> None:
    desk.is_open = True
    press(hotkey)
    run(hotkey, desk, 3)
    assert hotkey._capture is None
    assert desk.requests == 0 and desk.text == "Earlier"


def test_a_busy_clipboard_is_tried_again(hotkey: SelectionHotkey, desk: Desk) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    desk.is_open = True
    run(hotkey, desk, 1)
    assert desk.text == "Selection"
    desk.is_open = False
    run(hotkey, desk, 0.1)
    assert desk.text == "Earlier"


def test_a_second_shortcut_keeps_the_first_content(hotkey: SelectionHotkey, desk: Desk) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk)
    # The second one comes before the first one has given anything back.
    press(hotkey)
    run(hotkey, desk, 1)
    assert desk.returned == ["Earlier"] and desk.text == "Earlier"


def test_a_late_second_copy_is_undone_too(hotkey: SelectionHotkey, desk: Desk) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk)
    desk.answers = False
    run(hotkey, desk, 2)
    assert desk.requests == 2 and desk.text == "Earlier"
    desk.copy("Selection", EDITOR)
    run(hotkey, desk, 1)
    assert desk.text == "Earlier" and desk.returned == ["Earlier"] * 2
    assert hotkey._keeper._content is None


def test_a_slow_app_and_an_impatient_user(hotkey: SelectionHotkey, desk: Desk) -> None:
    desk.answers = False
    press(hotkey)
    run(hotkey, desk, 1.2)
    press(hotkey)
    run(hotkey, desk, 0.3)
    for _answer in range(3):
        desk.copy("Selection", EDITOR)
        run(hotkey, desk, 0.4)
    assert desk.requests == 3
    assert desk.text == "Earlier" and hotkey._keeper._content is None


def test_a_click_ends_the_wait_for_a_late_copy(hotkey: SelectionHotkey, desk: Desk) -> None:
    desk.answers = False
    press(hotkey)
    run(hotkey, desk, 2)
    desk.pointer = True
    run(hotkey, desk, 0.03)
    assert hotkey._keeper._content is None
    desk.copy("Copied by the user", EDITOR)
    run(hotkey, desk, 7)
    assert desk.text == "Copied by the user" and not desk.returned


def test_an_app_that_hangs_does_not_stop_the_window(
    hotkey: SelectionHotkey, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    goes_on = Event()

    def give_back(content: "clipboard.ClipboardContent", number: int) -> object:
        goes_on.wait(10)
        return desk.give_back(content, number)

    monkeypatch.setattr(clipboard, "give_back", give_back)
    monkeypatch.setattr(clipboard_keeper, "_STOP_SECONDS", 0.05)
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    keeper = hotkey._keeper
    hotkey._poll()
    desk.now += 1
    keeper._step()
    waiting = keeper._return
    assert waiting is not None
    # These return although the other app still holds the thread.
    keeper._step()
    assert keeper._return is waiting and keeper._content is not None
    hotkey._hook = None
    hotkey.stop()
    assert waiting.thread.is_alive() and keeper._content is None
    goes_on.set()
    waiting.thread.join()
    assert desk.text == "Earlier"


def test_a_given_up_capture_ends_the_reading(
    hotkey: SelectionHotkey, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clipboard_keeper, "_Reading", Mock(return_value=Mock(is_done=False)))
    monkeypatch.setattr(native, "copy_selection", Mock(side_effect=AssertionError))
    assert hotkey._hook is not None
    hotkey._begin(hotkey._generation, native.Capture(EDITOR, 0, 0, 0, copy=True))
    hotkey._timer.stop()
    reading = hotkey._keeper._reading
    assert reading is not None
    desk.now += 3
    hotkey._poll()
    assert hotkey._capture is None and reading.is_cancelled is True


def test_the_end_of_the_app_leaves_a_copy_of_the_user(
    hotkey: SelectionHotkey, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def give_back(
        content: "clipboard.ClipboardContent", number: int
    ) -> "tuple[clipboard.GiveBack, int]":
        nonlocal calls
        calls += 1
        desk.copy("Copied by the user", OTHER_APP)
        return desk.give_back(content, number)

    monkeypatch.setattr(clipboard, "give_back", give_back)
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    hotkey._keeper.stop()
    # The first look at the new number is enough.
    assert calls == 1 and desk.text == "Copied by the user"


def test_a_busy_clipboard_at_the_end_is_logged(
    hotkey: SelectionHotkey,
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    desk.is_open = True

    def later(seconds: float) -> None:
        desk.now += seconds

    monkeypatch.setattr(clipboard_keeper, "sleep", later)
    hotkey._keeper.stop()
    assert "Could not give the clipboard its earlier content back" in caplog.messages
    assert hotkey._keeper._content is None


def test_a_format_that_cannot_be_kept_is_logged(
    hotkey: SelectionHotkey,
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    content = clipboard.ClipboardContent(((16, b"1"),), 1, missing=1)
    monkeypatch.setattr(clipboard, "read_clipboard", lambda _cancelled: content)
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    assert [record.getMessage() for record in caplog.records] == [
        "Could not keep 1 formats of the clipboard"
    ]


def test_a_shortcut_elsewhere_first_ends_the_earlier_one(
    hotkey: SelectionHotkey, desk: Desk
) -> None:
    press(hotkey)
    poll_until_copied(hotkey, desk, 2)
    run(hotkey, desk, 0.03)
    desk.foreground = OTHER_APP
    desk.answers = False
    press(hotkey, OTHER_APP)
    assert desk.text == "Earlier"
    run(hotkey, desk, 7)
    assert desk.text == "Earlier" and len(desk.returned) == 1


def test_the_log_names_no_content(
    hotkey: SelectionHotkey,
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(clipboard, "give_back", lambda *_: (clipboard.GiveBack.FAILED, 0))
    press(hotkey)
    run(hotkey, desk, 2)
    assert [record.message for record in caplog.records] == [
        "Could not give the clipboard its earlier content back"
    ]
    kept = clipboard.ClipboardContent(((13, b"Earlier"),), 1)
    assert "Earlier" not in repr(kept)


def test_an_own_window_is_part_of_its_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native._user32, "GetClipboardOwner", lambda: 3)
    monkeypatch.setattr(native, "_process_id", {1: 100, 2: 200, 3: 200, None: 0}.get)

    def children(window: int, add: object, _data: int) -> bool:
        assert window == 1 and callable(add)
        return bool(add(2, 0))

    monkeypatch.setattr(native._user32, "EnumChildWindows", children)
    # The content of an app from the Microsoft Store lies in the frame of another program.
    assert native.clipboard_comes_from(1)
    monkeypatch.setattr(native, "_process_id", {1: 100, 2: 200, 3: 300, None: 0}.get)
    assert not native.clipboard_comes_from(1)
    monkeypatch.setattr(native._user32, "GetClipboardOwner", lambda: None)
    assert not native.clipboard_comes_from(1)


def test_a_text_of_this_app_has_no_window_to_insert_into(
    hotkey: SelectionHotkey, desk: Desk, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native, "source_of", lambda window: native.Source(window, getpid()))
    with qtbot.waitSignal(hotkey.selection_ready, timeout=100) as ready:
        press(hotkey)
        run(hotkey, desk, 1)
    assert ready.args == ["Selection", None]
