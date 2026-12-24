"""Show the window with its real frame, ask Windows about it, and print the answers as JSON."""

import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QPointF
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dlx_tray.ui import window_frame
from dlx_tray.ui.shell import Shell

user32 = window_frame._user32
user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.SendMessageW.restype = ctypes.c_ssize_t


def look(shell: Shell) -> dict[str, object]:
    window = shell.window
    handle = int(window.winId())
    ratio = window.devicePixelRatio()

    def item(name: str) -> QQuickItem:
        found = window.findChild(QQuickItem, name)
        assert found is not None, name
        return found

    def center(name: str) -> tuple[float, float]:
        target = item(name)
        place = target.mapToScene(QPointF(target.width() / 2, target.height() / 2))
        return place.x(), place.y()

    def packed(x: float, y: float) -> int:
        origin = wintypes.POINT(0, 0)
        user32.ClientToScreen(handle, ctypes.byref(origin))
        left, top = round(origin.x + x * ratio), round(origin.y + y * ratio)
        return (top & 0xFFFF) << 16 | (left & 0xFFFF)

    def hit(x: float, y: float) -> int:
        return user32.SendMessageW(handle, 0x84, 0, packed(x, y))

    def press(name: str) -> None:
        code = hit(*center(name))
        # Like real input. Qt passes a message that is only sent on to Windows, which then waits.
        for message in (0xA1, 0xA2):
            user32.PostMessageW(handle, message, code, packed(*center(name)))
        QTest.qWait(100)

    names = ("nav_text", "nav_glossaries", "nav_settings", "source_text")
    buttons = ("window_minimize", "window_maximize", "window_close")
    answers: dict[str, object] = {name: hit(*center(name)) for name in (*names, *buttons)}
    pages = item("page_entries")
    free = pages.x() + pages.width() + 40, 24
    answers["free"] = hit(*free)
    answers["top edge"] = hit(center("nav_files")[0], 1)
    answers["size"] = [window.width(), window.height()]
    answers["title above the content"] = window.geometry().top() - window.frameGeometry().top()
    shell._ask("Question", "Text", "Accept", lambda _accepted, _option: None)
    QTest.qWait(50)
    answers["free with a question"] = hit(*free)
    press("window_close")
    answers["open with a question"] = window.isVisible()
    shell.answer_question(False, False)
    press("window_close")
    answers["open after closing"] = window.isVisible()
    return answers


def main() -> None:
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    shell = Shell(glossary_path=Path(sys.argv[1]) / "glossaries.sqlite3")
    # Beside every monitor and without the focus, so it disturbs nobody. Windows allows no window
    # larger than the screen, and the one of the CI has 1024 x 768.
    shell.window.setProperty("_q_showWithoutActivating", True)
    shell.window.setGeometry(-6000, 100, 960, 640)
    shell.show()
    # Outside of the screen no frame is drawn, and only a frame puts the content in place.
    for width in (961, 960):
        shell.window.setWidth(width)
        shell.window.grabWindow()
        QTest.qWait(50)
    sys.stdout.write(json.dumps(look(shell)))
    shell.stop_translation()
    shell.release()


if __name__ == "__main__":
    main()
