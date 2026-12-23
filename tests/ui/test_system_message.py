"""Check the messages shown before the main window exists."""

import ctypes
from unittest.mock import Mock

import pytest

from dlx_tray.ui.system_message import show_error, show_warning


@pytest.mark.parametrize(("show", "icon"), [(show_error, 0x10), (show_warning, 0x30)])
def test_message_uses_the_native_box(
    monkeypatch: pytest.MonkeyPatch, show: Mock, icon: int
) -> None:
    box = Mock(return_value=1)
    monkeypatch.setattr(ctypes.windll.user32, "MessageBoxW", box)
    show("Could not open the log")
    owner, text, title, flags = box.call_args.args
    assert owner is None
    assert (text, title) == ("Could not open the log", "DLX Tray")
    assert flags & 0xF0 == icon
