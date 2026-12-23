"""Show a message of Windows itself, for problems before the main window exists."""

import ctypes
import logging
import sys

from dlx_tray import APP_NAME

log = logging.getLogger(__name__)

_ERROR = 0x10
_WARNING = 0x30
_TO_FRONT = 0x10000


def show_error(text: str) -> None:
    _show(text, _ERROR)


def show_warning(text: str) -> None:
    _show(text, _WARNING)


def _show(text: str, icon: int) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, icon | _TO_FRONT)
    else:
        log.error(text)
