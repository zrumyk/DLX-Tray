"""Capture a region of a monitor, cancel it, and the global shortcut for it."""

import sys
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QScreen
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.ui.conftest import RunShell
from tests.ui.qml_view import click, item, open_page

from dlx_tray.config import Settings
from dlx_tray.services import ocr
from dlx_tray.services.ocr import Recognition
from dlx_tray.ui import screen_capture
from dlx_tray.ui.capture_hotkey import CaptureHotkey
from dlx_tray.ui.screen_capture import region
from dlx_tray.ui.shell import Shell

if sys.platform == "win32":
    from dlx_tray.ui import _win32_hotkey as native

LEFT = Qt.MouseButton.LeftButton


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], list[tuple[int, int]]]:
    """Give the monitor a picture at a scale, and record the sizes that reach the engine."""

    def show(scale: float) -> list[tuple[int, int]]:
        def grab(screen: QScreen) -> QImage:
            size = screen.geometry().size() * scale
            image = QImage(size, QImage.Format.Format_RGB32)
            image.fill(QColor("white"))
            return image

        sizes: list[tuple[int, int]] = []

        def recognize(picture: ocr.Picture, *_args: object, **_options: object) -> Recognition:
            sizes.append((picture.width, picture.height))
            return Recognition("Hafen")

        monkeypatch.setattr(screen_capture, "grab", grab)
        monkeypatch.setattr(ocr, "recognize", recognize)
        return sizes

    return show


def start(shell: Shell, qtbot: QtBot) -> None:
    shell.capture_from_hotkey()
    assert shell.capture.is_active
    qtbot.waitUntil(shell.capture.windows[0].isExposed)


def select(shell: Shell, begin: tuple[int, int], end: tuple[int, int]) -> None:
    window = shell.capture.windows[0]
    QTest.mousePress(window, LEFT, pos=QPoint(*begin))
    QTest.mouseMove(window, QPoint(*end))
    QTest.qWait(20)
    QTest.mouseRelease(window, LEFT, pos=QPoint(*end))


def read_text(shell: Shell, qtbot: QtBot) -> None:
    """The page shows the captured picture first, and reads it only on request."""
    qtbot.waitUntil(lambda: shell.images.stage == "ready")
    shell.images.read_text()
    qtbot.waitUntil(lambda: shell.images.stage == "text")


def test_a_region_is_cut_from_physical_pixels() -> None:
    assert region((3840, 2160), 0.25, 0.5, 0.5, 0.25).getRect() == (960, 1080, 1920, 540)
    # Dragged to the left and up, and over the edge.
    assert region((1000, 1000), 0.5, 0.5, -0.7, -0.25).getRect() == (0, 250, 500, 250)


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
def test_a_selected_region_is_recognised(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]], scale: float
) -> None:
    sizes = screen(scale)
    start(shell, qtbot)
    assert shell.dialog_open

    # A click without a drag changes nothing.
    select(shell, (50, 60), (52, 61))
    assert shell.capture.is_active
    select(shell, (300, 200), (100, 80))
    read_text(shell, qtbot)

    assert sizes == [(200 * scale, 120 * scale)]
    assert not shell.capture.is_active and not shell.dialog_open
    assert item(shell, "nav_images").property("checked")
    # Nothing of the whole screen stays in memory.
    assert set(shell._pictures.images) == {"page"}


def test_enter_takes_the_whole_monitor(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]]
) -> None:
    sizes = screen(1.0)
    start(shell, qtbot)
    full = shell.capture.windows[0].geometry().size().toTuple()

    QTest.keyClick(shell.capture.windows[0], Qt.Key.Key_Return)
    read_text(shell, qtbot)

    assert sizes == [full]


@pytest.mark.parametrize("way", ["escape", "escape while dragging", "right button", "exit"])
def test_a_capture_is_cancelled(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]], way: str
) -> None:
    sizes = screen(1.0)
    shell.window.hide()
    start(shell, qtbot)
    window = shell.capture.windows[0]

    if way == "right button":
        QTest.mouseClick(window, Qt.MouseButton.RightButton, pos=QPoint(50, 50))
    elif way == "exit":
        shell.exit_application()
    else:
        if way == "escape while dragging":
            QTest.mousePress(window, LEFT, pos=QPoint(10, 10))
            QTest.mouseMove(window, QPoint(200, 200))
        QTest.keyClick(window, Qt.Key.Key_Escape)

    assert not shell.capture.is_active and not shell.dialog_open
    assert not shell._pictures.images and not sizes
    # A window that was in the tray stays there.
    assert not shell.window.isVisible()
    assert shell.is_closed == (way == "exit")


def test_a_cancelled_capture_keeps_the_earlier_text(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]]
) -> None:
    screen(1.0)
    start(shell, qtbot)
    select(shell, (10, 10), (90, 90))
    read_text(shell, qtbot)

    start(shell, qtbot)
    QTest.keyClick(shell.capture.windows[0], Qt.Key.Key_Escape)

    assert shell.images.text == "Hafen" and shell.images.picture


def test_the_button_hides_the_window_from_the_picture(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    opacity: list[float] = []

    def grab(screen: QScreen) -> QImage:
        opacity.append(shell.window.opacity())
        return QImage()

    monkeypatch.setattr(screen_capture, "grab", grab)
    open_page(shell, "images")
    click(shell, "image_capture")
    # A second press waits for the first capture.
    shell.capture_screen()
    qtbot.waitUntil(lambda: bool(opacity))

    assert opacity == [0]
    assert shell.window.opacity() == 1
    assert not shell.dialog_open
    assert item(shell, "image_notice").property("title") == "Could not capture the screen"


def test_edited_settings_are_asked_about_after_a_capture(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]]
) -> None:
    screen(1.0)
    open_page(shell, "settings")
    shell.settings.edit("chunk_size", 900)
    assert shell.settings.dirty
    start(shell, qtbot)
    select(shell, (10, 10), (90, 90))

    assert shell.question
    click(shell, "question_accept")
    read_text(shell, qtbot)
    assert not shell.settings.dirty


def test_a_question_keeps_the_shortcut_from_starting(shell: Shell) -> None:
    shell._ask("Title", "Text", "OK", lambda _accepted, _option: None)

    shell.capture_from_hotkey()

    assert not shell.capture.is_active
    shell.answer_question(False, False)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook")
def test_the_hook_keeps_only_its_own_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    held = {native._CTRL, native._SHIFT}
    monkeypatch.setattr(native, "_down", lambda key: key in held)
    hidden = Mock()
    monkeypatch.setattr(native, "hide_modifiers", hidden)
    report = Mock()
    hook = native.CaptureHook("Ctrl+Shift+Y", report)

    def key(name: int, flags: int = 0) -> bool:
        return hook._on_key(native._KeyboardEvent(name, 0, flags, 0, 0))

    escape, enter = 0x1B, 0x0D
    assert not key(ord("X")) and not key(escape)
    # Holding the keys starts one capture.
    assert key(ord("Y")) and key(ord("Y")) and key(ord("Y"), native._KEY_UP)
    assert not key(ord("Y"), native._KEY_UP)
    report.assert_called_once_with("capture")
    # Windows must not take the rest for the keys that switch the layout.
    hidden.assert_called_once()

    hook.capturing = True
    assert key(escape) and key(escape, native._KEY_UP)
    assert key(enter) and key(enter, native._KEY_UP)
    assert [call.args[0] for call in report.call_args_list] == ["capture", "cancel", "accept"]
    # The shortcut is still held, so this R is no key of its own.
    assert not key(ord("R"))
    held.clear()
    assert key(ord("R")) and key(ord("R"), native._KEY_UP)
    assert report.call_args.args == ("repeat",)
    held.update({native._CTRL, native._SHIFT})
    report.reset_mock()
    hook.capturing = False

    # A translation over the screen leaves Enter to other apps, and the shortcut starts anew.
    hook.showing = True
    assert not key(escape)
    held.clear()
    assert key(escape) and key(escape, native._KEY_UP) and not key(enter)
    assert not key(ord("R")) and not key(ord("L"))
    held.update({native._CTRL, native._SHIFT})
    assert key(ord("Y")) and key(ord("Y"), native._KEY_UP)
    assert [call.args[0] for call in report.call_args_list] == ["cancel", "capture"]
    hook.showing = False

    held.add(native._ALT)
    assert not key(ord("Y"))
    held.remove(native._ALT)
    held.remove(native._SHIFT)
    assert not key(ord("Y"))
    held.add(native._SHIFT)
    hook.paused = True
    assert not key(ord("Y"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keyboard hook")
def test_the_hotkey_starts_and_stops_its_hook(qtbot: QtBot) -> None:
    hotkey = CaptureHotkey()
    received: list[str] = []
    hotkey.requested.connect(lambda: received.append("requested"))
    hotkey.cancelled.connect(lambda: received.append("cancelled"))
    hotkey.accepted.connect(lambda: received.append("accepted"))
    hotkey.repeated.connect(lambda: received.append("repeated"))
    assert hotkey.configure("Ctrl+Shift+Y")
    hook = hotkey._hook
    assert hook is not None and hook._thread.is_alive()
    for action in ("capture", "cancel", "accept", "repeat"):
        hook._report(action)
    qtbot.waitUntil(lambda: len(received) == 4)
    assert received == ["requested", "cancelled", "accepted", "repeated"]

    hook._report("capture")
    hotkey.set_paused(True)
    QTest.qWait(20)
    hotkey.configure("")
    assert not hook._thread.is_alive()
    assert len(received) == 4


@pytest.mark.usefixtures("dlx_process")
def test_the_language_of_images_survives_a_restart(
    run_shell: RunShell, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The working folder can have an .env of the developer.
    monkeypatch.chdir(tmp_path)

    def choose(shell: Shell) -> None:
        shell.images.choose_language("PL")

    run_shell(Settings.load(), choose)

    assert Settings.load().image_lang == "PL"
    run_shell(Settings.load(), lambda shell: _assert_equal(shell.images.language_code, "PL"))


def _assert_equal(actual: object, expected: object) -> None:
    assert actual == expected


def test_the_hint_fits_a_small_monitor(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]]
) -> None:
    screen(1.0)
    start(shell, qtbot)
    window = shell.capture.windows[0]
    window.resize(320, 240)
    QTest.qWait(50)

    hint = window.findChild(QQuickItem, "capture_hint")
    assert hint is not None
    assert hint.x() >= 0 and hint.x() + hint.width() <= 320
    shell.capture.cancel()


@pytest.mark.parametrize("way", ["escape", "close"])
def test_a_capture_is_cancelled_before_it_starts(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    grab = Mock()
    monkeypatch.setattr(screen_capture, "grab", grab)
    open_page(shell, "images")
    click(shell, "image_capture")
    assert shell.capture_waits

    if way == "escape":
        QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    else:
        shell.window.close()
    assert shell.window.opacity() == 1 and not shell.dialog_open
    QTest.qWait(300)

    grab.assert_not_called()
    assert not shell.capture.is_active


def test_enter_does_not_replace_a_region_that_is_being_drawn(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]]
) -> None:
    sizes = screen(1.0)
    start(shell, qtbot)
    window = shell.capture.windows[0]
    QTest.mousePress(window, LEFT, pos=QPoint(10, 10))
    QTest.mouseMove(window, QPoint(110, 60))

    QTest.keyClick(window, Qt.Key.Key_Return)
    # The hook reports the key without the window.
    shell.capture.select_monitor()
    assert shell.capture.is_active

    QTest.mouseRelease(window, LEFT, pos=QPoint(110, 60))
    read_text(shell, qtbot)
    assert sizes == [(100, 50)]


def test_a_failed_window_or_a_changed_monitor_ends_the_capture(
    shell: Shell,
    qtbot: QtBot,
    screen: Callable[[float], list[tuple[int, int]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    screen(1.0)
    with monkeypatch.context() as broken:
        broken.setattr(QQuickWindow, "setGeometry", Mock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            shell.capture.start()
    assert not shell.dialog_open and not shell._pictures.images

    start(shell, qtbot)
    monitor = shell.capture.windows[0].screen()
    monitor.geometryChanged.emit(monitor.geometry())
    assert not shell.capture.is_active


def test_enter_works_after_a_right_click_ended_the_last_capture(
    shell: Shell, qtbot: QtBot, screen: Callable[[float], list[tuple[int, int]]]
) -> None:
    sizes = screen(1.0)
    start(shell, qtbot)
    QTest.mouseClick(shell.capture.windows[0], Qt.MouseButton.RightButton, pos=QPoint(50, 50))
    start(shell, qtbot)

    QTest.keyClick(shell.capture.windows[0], Qt.Key.Key_Return)

    read_text(shell, qtbot)
    assert len(sizes) == 1


def test_a_repeated_capture_waits_the_whole_delay(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    times: list[float] = []

    def grab(screen: QScreen) -> QImage:
        times.append(monotonic())
        return QImage()

    monkeypatch.setattr(screen_capture, "grab", grab)
    shell.capture_screen()
    QTest.qWait(100)
    shell.cancel_capture()
    begun = monotonic()
    shell.capture_screen()
    qtbot.waitUntil(lambda: bool(times))
    QTest.qWait(200)

    assert len(times) == 1 and times[0] - begun > 0.13
