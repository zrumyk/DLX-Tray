"""A window station of its own, so that a test program never touches the clipboard of the user."""

import ctypes
import subprocess
import sys
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreateWindowStationW.restype = wintypes.HANDLE
user32.SetProcessWindowStation.argtypes = (wintypes.HANDLE,)
user32.CreateDesktopW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
)
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
user32.GetUserObjectInformationW.argtypes = (
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.LPVOID,
)


def enter() -> tuple[int, str]:
    """Move this process there, and return the desktop with the name for other programs."""
    station = user32.CreateWindowStationW(None, 0, 0x37F, None)
    if not station or not user32.SetProcessWindowStation(station):
        sys.exit("no window station")
    desktop = user32.CreateDesktopW("check", None, None, 0, 0x1FF, None)
    if not desktop or not user32.SetThreadDesktop(desktop):
        sys.exit("no desktop")
    name = ctypes.create_unicode_buffer(256)
    user32.GetUserObjectInformationW(station, 2, name, ctypes.sizeof(name), None)
    return desktop, f"{name.value}\\check"


class _StartupInfo(ctypes.Structure):
    _fields_ = (
        ("size", wintypes.DWORD),
        ("reserved", wintypes.LPWSTR),
        ("desktop", wintypes.LPWSTR),
        ("title", wintypes.LPWSTR),
        ("numbers", wintypes.DWORD * 8),
        ("show", wintypes.WORD),
        ("more", wintypes.WORD),
        ("handles", wintypes.HANDLE * 4),
    )


class _Process(ctypes.Structure):
    process: int
    process_id: int
    _fields_ = (
        ("process", wintypes.HANDLE),
        ("thread", wintypes.HANDLE),
        ("process_id", wintypes.DWORD),
        ("thread_id", wintypes.DWORD),
    )


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
_kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))


class Program:
    """A Python program on that desktop. ``subprocess`` cannot choose one."""

    def __init__(self, desktop: str, *arguments: str) -> None:
        start = _StartupInfo()
        start.size = ctypes.sizeof(start)
        start.desktop = desktop
        self._process = _Process()
        # The launcher of a virtual environment starts a second process.
        python = getattr(sys, "_base_executable", sys.executable)
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline([python, *arguments]))
        no_window = 0x08000000
        if not _kernel32.CreateProcessW(
            None,
            command,
            None,
            None,
            False,
            no_window,
            None,
            None,
            ctypes.byref(start),
            ctypes.byref(self._process),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        self.process_id = self._process.process_id

    @property
    def result(self) -> int | None:
        """The exit code, or nothing while it runs."""
        if _kernel32.WaitForSingleObject(self._process.process, 0):
            return None
        code = wintypes.DWORD()
        _kernel32.GetExitCodeProcess(self._process.process, ctypes.byref(code))
        return code.value
