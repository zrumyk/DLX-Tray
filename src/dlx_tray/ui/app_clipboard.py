"""The clipboard for every use by this app itself."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtGui import QClipboard, QGuiApplication

# Ends an insertion. While it promises a text in the clipboard, its thread has to answer Windows
# and needs the lock of Python for that. Qt keeps the lock while it uses the clipboard, so both
# would wait for each other.
_finishers: list[Callable[[], None]] = []


def finish_first(finish: Callable[[], None]) -> None:
    _finishers.append(finish)


def finished(finish: Callable[[], None]) -> None:
    _finishers.remove(finish)


def app_clipboard() -> QClipboard:
    """The clipboard, which nobody else in this app is using now."""
    for finish in tuple(_finishers):
        finish()
    return QGuiApplication.clipboard()
