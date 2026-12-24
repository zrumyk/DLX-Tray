"""Whether Windows wants programs to move things."""

from __future__ import annotations

import ctypes
import sys


def animations_enabled() -> bool:
    """Follow the setting of Windows for animations."""
    if sys.platform != "win32":
        return True
    enabled = ctypes.c_int(1)
    get_client_area_animation = 0x1042
    ctypes.windll.user32.SystemParametersInfoW(
        get_client_area_animation, 0, ctypes.byref(enabled), 0
    )
    return bool(enabled.value)
