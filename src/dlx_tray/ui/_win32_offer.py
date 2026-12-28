"""Offer a text in the Windows clipboard and notice which program takes it.

The clipboard holds only the promise of the text. Windows asks for the text when a program reads
it, so the request shows that it was read. Clipboard managers read too. Windows names a program
that has opened the clipboard with a window, but browsers open it without one. The asking thread
waits for the answer, though, and the wait chains of Windows show for whom it waits.
"""

from __future__ import annotations

import ctypes
import logging
from collections.abc import Callable
from ctypes import wintypes
from time import monotonic, sleep

from dlx_tray.ui import _win32_clipboard as clipboard

log = logging.getLogger(__name__)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
# These keep the other threads of Python out. The system has thousands of threads to go through,
# and a wait for Python after each one took 10 seconds beside a busy window.
_quick_kernel32 = ctypes.PyDLL("kernel32")
_quick_user32 = ctypes.PyDLL("user32")

_window_proc = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _WindowClass(ctypes.Structure):
    _fields_ = (
        ("style", wintypes.UINT),
        ("procedure", _window_proc),
        ("class_extra", ctypes.c_int),
        ("window_extra", ctypes.c_int),
        ("instance", wintypes.HINSTANCE),
        ("icon", wintypes.HANDLE),
        ("cursor", wintypes.HANDLE),
        ("background", wintypes.HANDLE),
        ("menu", wintypes.LPCWSTR),
        ("name", wintypes.LPCWSTR),
    )


class _ThreadEntry(ctypes.Structure):
    size: int
    thread: int
    process: int
    _fields_ = tuple(
        (name, wintypes.DWORD)
        for name in ("size", "usage", "thread", "process", "base", "delta", "flags")
    )


class _ThreadWindows(ctypes.Structure):
    size: int
    _fields_ = (
        ("size", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("windows", wintypes.HWND * 6),
        ("caret", wintypes.RECT),
    )


class _WaitingThread(ctypes.Structure):
    _fields_ = tuple((name, wintypes.DWORD) for name in ("process", "thread", "wait", "switches"))


class _LockedObject(ctypes.Structure):
    _fields_ = (
        ("name", wintypes.WCHAR * 128),
        ("timeout", ctypes.c_longlong),
        ("alertable", wintypes.BOOL),
    )


class _WaitObject(ctypes.Union):
    _fields_ = (("lock", _LockedObject), ("thread", _WaitingThread))


class _WaitNode(ctypes.Structure):
    _fields_ = (("kind", ctypes.c_int), ("status", ctypes.c_int), ("data", _WaitObject))


_user32.RegisterClassW.argtypes = (ctypes.POINTER(_WindowClass),)
_user32.CreateWindowExW.argtypes = (
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
)
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DestroyWindow.argtypes = (wintypes.HWND,)
_user32.DefWindowProcW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.PeekMessageW.argtypes = (
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
)
_user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
_user32.DispatchMessageW.restype = ctypes.c_ssize_t
_user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.GetClipboardOwner.restype = wintypes.HWND
_user32.GetOpenClipboardWindow.restype = wintypes.HWND
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_quick_user32.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(_ThreadWindows))
_kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
_kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_quick_kernel32.Thread32First.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
_quick_kernel32.Thread32Next.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_advapi32.OpenThreadWaitChainSession.argtypes = (wintypes.DWORD, wintypes.LPVOID)
_advapi32.OpenThreadWaitChainSession.restype = wintypes.HANDLE
_advapi32.GetThreadWaitChain.argtypes = (
    wintypes.HANDLE,
    ctypes.c_size_t,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(_WaitNode),
    ctypes.POINTER(wintypes.BOOL),
)
_advapi32.CloseThreadWaitChainSession.argtypes = (wintypes.HANDLE,)

_TEXT = 13
_RENDER = 0x0305
_THREADS = 4
_NO_HANDLE = ctypes.c_void_p(-1).value
_SENT_MESSAGE, _THREAD = 2, 8
_CHAIN_NODES = 16
_OPEN_SECONDS = 1.0
# The histories would keep a text that is here only for a moment.
_PASSING = tuple(
    (kind, bytes(4))
    for kind in clipboard.registered(
        "ExcludeClipboardContentFromMonitorProcessing",
        "CanIncludeInClipboardHistory",
        "CanUploadToCloudClipboard",
    )
)


def _threads_with_messages(processes: set[int]) -> list[int]:
    """The threads that have used windows or the clipboard. No other one can ask."""
    snapshot = _kernel32.CreateToolhelp32Snapshot(_THREADS, 0)
    if snapshot == _NO_HANDLE:
        return []
    found: list[int] = []
    entry = _ThreadEntry()
    entry.size = ctypes.sizeof(entry)
    windows = _ThreadWindows()
    windows.size = ctypes.sizeof(windows)
    try:
        more = _quick_kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while more:
            if entry.process in processes and _quick_user32.GetGUIThreadInfo(
                entry.thread, ctypes.byref(windows)
            ):
                found.append(entry.thread)
            more = _quick_kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return found


def _waits_for_this_thread(threads: list[int]) -> bool:
    """Whether one of the threads has sent a message to this one and waits for the answer.

    Windows shows the whole chain only while this thread runs, so it has to ask by itself and one
    after the other. An answer takes about 30 ms, and a browser has about 20 such threads.
    """
    answering = _kernel32.GetCurrentThreadId()
    session = _advapi32.OpenThreadWaitChainSession(0, None)
    if not session:
        return False
    try:
        for thread in threads:
            count, cycle = wintypes.DWORD(_CHAIN_NODES), wintypes.BOOL()
            nodes = (_WaitNode * _CHAIN_NODES)()
            if (
                _advapi32.GetThreadWaitChain(
                    session, 0, 0, thread, ctypes.byref(count), nodes, ctypes.byref(cycle)
                )
                and count.value >= 3
                and nodes[1].kind == _SENT_MESSAGE
                and nodes[2].kind == _THREAD
                and nodes[2].data.thread.thread == answering
            ):
                return True
        return False
    finally:
        _advapi32.CloseThreadWaitChainSession(session)


def _is_asked_by(processes: set[int]) -> bool:
    """Whether one of these programs waits for the text now."""
    if window := _user32.GetOpenClipboardWindow():
        process = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(window, ctypes.byref(process))
        return process.value in processes
    return _waits_for_this_thread(_threads_with_messages(processes))


def clipboard_is_open() -> bool:
    return bool(_user32.GetOpenClipboardWindow())


class Offer:
    """A text that only chosen programs get. Use it in one thread and close it there."""

    def __init__(self, text: str) -> None:
        # Windows programs expect both characters at the end of a line.
        lines = text.replace("\r\n", "\n").replace("\n", "\r\n")
        self._data = (lines + "\0").encode("utf-16-le")
        # Nobody gets the text before this names the programs.
        self.find_takers: Callable[[], set[int]] | None = None
        self.taken_at: float | None = None
        # The reader has opened the clipboard without a window, so nobody can see how long it reads.
        self.has_hidden_reader = False
        self.sequence = 0
        self._window = _user32.CreateWindowExW(
            0, _class_name(), None, 0, 0, 0, 0, 0, clipboard.MESSAGE_ONLY, None, None, None
        )
        if self._window:
            _offers[self._window] = self

    def put(self, sequence: int) -> clipboard.GiveBack:
        """Replace the content with this number by the promise of the text."""
        return self._fill(_PASSING, sequence, promise=True)

    def leave_text(self) -> bool:
        """Put the text itself in for everybody, as the copy button does."""
        limit = monotonic() + _OPEN_SECONDS
        while True:
            result = self._fill(((_TEXT, self._data),), None)
            if result is clipboard.GiveBack.DONE:
                return True
            if result is clipboard.GiveBack.FAILED or monotonic() >= limit:
                log.warning("Could not copy the translation")
                return False
            self.wait(0.01)

    def _fill(
        self, formats: tuple[tuple[int, bytes], ...], sequence: int | None, promise: bool = False
    ) -> clipboard.GiveBack:
        if not self._window:
            return clipboard.GiveBack.FAILED
        with clipboard.opened(self._window) as opened:
            if not opened:
                return clipboard.GiveBack.BUSY
            result = clipboard.replace(formats, sequence)
            if result is clipboard.GiveBack.DONE and promise:
                # Windows answers with nothing here also when it has worked.
                _user32.SetClipboardData(_TEXT, None)
        if result is clipboard.GiveBack.DONE:
            self.sequence = _user32.GetClipboardSequenceNumber()
        return result

    @property
    def is_lost(self) -> bool:
        """Whether another program has filled the clipboard since."""
        return _user32.GetClipboardOwner() != self._window

    def wait(self, seconds: float) -> None:
        """Answer the requests of Windows for a while."""
        limit = monotonic() + seconds
        message = wintypes.MSG()
        while True:
            while _user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                _user32.DispatchMessageW(ctypes.byref(message))
            if monotonic() >= limit:
                return
            sleep(0.005)

    def render(self) -> None:
        """Hand the text out, or keep it. After a refusal Windows asks again the next time."""
        if self.find_takers is None or not _is_asked_by(self.find_takers()):
            return
        handle = clipboard.memory(_TEXT, self._data)
        if handle is None:
            return
        if _user32.SetClipboardData(_TEXT, handle):
            self.taken_at = monotonic()
            self.has_hidden_reader = not clipboard_is_open()
        else:
            clipboard.free(_TEXT, handle)

    def close(self) -> None:
        if self._window:
            _user32.DestroyWindow(self._window)
            del _offers[self._window]
            self._window = None


_offers: dict[int, Offer] = {}
_registered_name = ""


@_window_proc
def _on_message(window: int, message: int, value: int, data: int) -> int:
    if message == _RENDER and value == _TEXT and (offer := _offers.get(window)):
        offer.render()
        return 0
    return _user32.DefWindowProcW(window, message, value, data)


def _class_name() -> str:
    global _registered_name
    if not _registered_name:
        name = "DLXTrayOffer"
        description = _WindowClass()
        description.procedure = _on_message
        description.instance = _kernel32.GetModuleHandleW(None)
        description.name = name
        if _user32.RegisterClassW(ctypes.byref(description)):
            _registered_name = name
    return _registered_name
