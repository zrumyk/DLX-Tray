"""Windows keyboard hooks and clipboard primitives for the global shortcuts."""

from __future__ import annotations

import ctypes
import logging
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from ntpath import basename
from os import getpid
from threading import Event, Thread

from dlx_tray.config import DEFAULT_SELECTION_HOTKEY

log = logging.getLogger(__name__)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_hook_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_CTRL, _SHIFT, _ALT = 0x11, 0x10, 0x12
_LEFT_WIN, _RIGHT_WIN = 0x5B, 0x5C
_MODIFIER_KEYS = {_CTRL, _SHIFT, 0xA0, 0xA1, 0xA2, 0xA3}
_POINTER_BUTTONS = (0x01, 0x02, 0x04, 0x05, 0x06)
_KEY_UP, _INJECTED = 0x80, 0x10
_COPY_MARKER = id(_user32)
_QUIT = 0x12
_NO_KEY = 0xE8
_ESCAPE, _RETURN, _SPACE = 0x1B, 0x0D, 0x20
_CAPTURE_ACTIONS = {_ESCAPE: "cancel", _RETURN: "accept", ord("R"): "repeat"}
_DOUBLE_COPY_MS = 650


class _KeyboardEvent(ctypes.Structure):
    vk: int
    flags: int
    time: int
    extra: int
    _fields_ = (
        ("vk", wintypes.DWORD),
        ("scan", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    )


class _KeyInput(ctypes.Structure):
    _fields_ = (
        ("vk", wintypes.WORD),
        ("scan", wintypes.WORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    )


class _MouseInput(ctypes.Structure):
    _fields_ = (
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
        ("mouse_data", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    )


class _InputData(ctypes.Union):
    _fields_ = (("keyboard", _KeyInput), ("mouse", _MouseInput))


class _Input(ctypes.Structure):
    _fields_ = (("kind", wintypes.DWORD), ("data", _InputData))


_user32.SetWindowsHookExW.argtypes = (
    ctypes.c_int,
    _hook_proc,
    wintypes.HINSTANCE,
    wintypes.DWORD,
)
_user32.SetWindowsHookExW.restype = wintypes.HANDLE
_user32.UnhookWindowsHookEx.argtypes = (wintypes.HANDLE,)
_user32.CallNextHookEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
_user32.GetAsyncKeyState.restype = wintypes.SHORT
_user32.PeekMessageW.argtypes = (
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
)
_user32.GetMessageW.argtypes = (
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
)
_user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
_user32.DispatchMessageW.restype = ctypes.c_ssize_t
_user32.PostThreadMessageW.argtypes = (
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetClipboardOwner.restype = wintypes.HWND
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
_user32.SendInput.restype = wintypes.UINT
_kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
_enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = (_enum_proc, wintypes.LPARAM)
_user32.EnumChildWindows.argtypes = (wintypes.HWND, _enum_proc, wintypes.LPARAM)
_user32.IsWindowVisible.argtypes = (wintypes.HWND,)
_user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
_user32.IsIconic.argtypes = (wintypes.HWND,)
_user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_advapi32.OpenProcessToken.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
)
_advapi32.GetTokenInformation.argtypes = (
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
)
_advapi32.GetSidSubAuthorityCount.argtypes = (wintypes.LPVOID,)
_advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
_advapi32.GetSidSubAuthority.argtypes = (wintypes.LPVOID, wintypes.DWORD)
_advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY, _TOKEN_INTEGRITY = 0x0008, 25
_RESTORE = 9


def foreground() -> int | None:
    return _user32.GetForegroundWindow()


def clipboard_sequence() -> int:
    return _user32.GetClipboardSequenceNumber()


def _process_id(window: int | None) -> int:
    process = wintypes.DWORD()
    if window:
        _user32.GetWindowThreadProcessId(window, ctypes.byref(process))
    return process.value


def _program(process_id: int) -> str:
    process = _kernel32.OpenProcess(_LIMITED_INFORMATION, False, process_id)
    if not process:
        return ""
    try:
        path = ctypes.create_unicode_buffer(32_768)
        size = wintypes.DWORD(len(path))
        found = _kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        return basename(path.value).casefold() if found else ""
    finally:
        _kernel32.CloseHandle(process)


def program_of(window: int | None) -> str:
    """The file name of the program of a window, or nothing if Windows does not tell it."""
    return _program(_process_id(window)) if window else ""


def open_programs() -> list[str]:
    """The file names of the other programs with a visible window. No title is read."""
    processes: set[int] = set()

    @_enum_proc
    def add(window: int, _data: int) -> bool:
        if _user32.IsWindowVisible(window) and _user32.GetWindowTextLengthW(window):
            processes.add(_process_id(window))
        return True

    _user32.EnumWindows(add, 0)
    return sorted({_program(process) for process in processes - {0, getpid()}} - {""})


def clipboard_belongs_to(window: int) -> bool:
    owner = _process_id(_user32.GetClipboardOwner())
    return bool(owner and owner == _process_id(window))


def clipboard_comes_from(window: int) -> bool:
    """Whether the program of the window or of a part of it has filled the clipboard.

    The frame of an app from the Microsoft Store belongs to another program than its content.
    """
    owner = _process_id(_user32.GetClipboardOwner())
    return bool(owner) and (owner == _process_id(window) or owner in processes_in(window))


def processes_in(window: int) -> set[int]:
    """The processes of a window and of its parts."""
    processes = {_process_id(window)}

    @_enum_proc
    def add(child: int, _data: int) -> bool:
        processes.add(_process_id(child))
        return True

    _user32.EnumChildWindows(window, add, 0)
    return processes - {0}


@dataclass(frozen=True, slots=True)
class Source:
    """The window that a selected text came from."""

    window: int
    process: int

    @property
    def is_open(self) -> bool:
        # Windows gives the number of a closed window to another one.
        return bool(self.process) and _process_id(self.window) == self.process


def source_of(window: int) -> Source:
    return Source(window, _process_id(window))


def _integrity(process: int) -> int | None:
    """How much Windows trusts a process, or nothing if it does not tell."""
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        label = ctypes.create_string_buffer(256)
        if not _advapi32.GetTokenInformation(
            token, _TOKEN_INTEGRITY, label, len(label), ctypes.byref(size)
        ):
            return None
        # The label starts with the address of the identifier, whose last part is the level.
        identifier = ctypes.c_void_p.from_buffer(label)
        count = _advapi32.GetSidSubAuthorityCount(identifier)[0]
        return _advapi32.GetSidSubAuthority(identifier, count - 1)[0]
    finally:
        _kernel32.CloseHandle(token)


def takes_keys(process_id: int) -> bool:
    """Whether Windows lets this app send keys to a program. It does not report a refusal."""
    own = _integrity(_kernel32.GetCurrentProcess())
    process = _kernel32.OpenProcess(_LIMITED_INFORMATION, False, process_id)
    if not process:
        return False
    try:
        other = _integrity(process)
    finally:
        _kernel32.CloseHandle(process)
    return own is not None and other is not None and other <= own


def bring_to_front(window: int) -> None:
    """Ask Windows to show and activate a window of another program."""
    if _user32.IsIconic(window):
        _user32.ShowWindowAsync(window, _RESTORE)
    _user32.SetForegroundWindow(window)


def _down(key: int) -> bool:
    return bool(_user32.GetAsyncKeyState(key) & 0x8000)


def modifiers_down() -> bool:
    return any(_down(key) for key in (_CTRL, _SHIFT, _ALT, _LEFT_WIN, _RIGHT_WIN))


def pointer_buttons_down() -> bool:
    return any(_down(key) for key in _POINTER_BUTTONS)


def pointer_used() -> bool:
    """Whether a mouse button is down or was pressed since the last question."""
    # Every button has to be asked, because the question clears its answer.
    states = [_user32.GetAsyncKeyState(key) for key in _POINTER_BUTTONS]
    return any(state & 0x8001 for state in states)


def keys_released() -> bool:
    """Whether nothing is held that would reach the next window or change a shortcut there."""
    return not (modifiers_down() or pointer_buttons_down() or _down(_RETURN) or _down(_SPACE))


def copy_selection() -> bool:
    return _press_with_ctrl("C")


def paste() -> bool:
    return _press_with_ctrl("V")


def _press_with_ctrl(letter: str) -> bool:
    key = ord(letter)
    inputs = (_Input * 4)(
        *(
            _Input(1, _InputData(keyboard=_KeyInput(key, 0, flags, 0, _COPY_MARKER)))
            for key, flags in ((_CTRL, 0), (key, 0), (key, 2), (_CTRL, 2))
        )
    )
    return _user32.SendInput(len(inputs), inputs, ctypes.sizeof(_Input)) == len(inputs)


def hide_modifiers() -> None:
    """Press a key without a meaning.

    An app that keeps the letter of a shortcut leaves a bare Ctrl+Shift, and Windows can be set to
    switch the keyboard layout with these keys.
    """
    inputs = (_Input * 2)(
        *(
            _Input(1, _InputData(keyboard=_KeyInput(_NO_KEY, 0, flags, 0, _COPY_MARKER)))
            for flags in (0, 2)
        )
    )
    _user32.SendInput(len(inputs), inputs, ctypes.sizeof(_Input))


@dataclass(frozen=True, slots=True)
class Capture:
    window: int
    sequence: int
    input_serial: int
    clipboard_updates: int
    copy: bool = False


class _HookThread:
    """Watch the keyboard in a thread of its own."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._ready = Event()
        self._thread_id = 0
        self._thread = Thread(target=self._run, name=f"DLX {name}", daemon=True)
        # The programs that get their keys unchanged.
        self.ignored: frozenset[str] = frozenset()

    def _is_ignored(self, window: int | None) -> bool:
        return bool(self.ignored) and program_of(window) in self.ignored

    def _on_key(self, event: _KeyboardEvent) -> bool:
        """Return whether to keep the key from other apps."""
        raise NotImplementedError

    def start(self) -> bool:
        self._thread.start()
        self._ready.wait()
        return bool(self._thread_id)

    def stop(self) -> None:
        if self._thread_id and not _user32.PostThreadMessageW(self._thread_id, _QUIT, 0, 0):
            if self._thread.is_alive():
                log.warning("Could not stop the %s thread", self._name)
            return
        self._thread.join()

    def _run(self) -> None:
        @_hook_proc
        def on_key(code: int, message: int, data: int) -> int:
            if code == 0:
                event = _KeyboardEvent.from_address(data)
                own_copy = event.flags & _INJECTED and event.extra == _COPY_MARKER
                if not own_copy and self._on_key(event):
                    return 1
            return _user32.CallNextHookEx(None, code, message, data)

        message = wintypes.MSG()
        # Create the queue before publishing its thread ID to stop().
        _user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        hook = _user32.SetWindowsHookExW(13, on_key, _kernel32.GetModuleHandleW(None), 0)
        if not hook:
            log.warning(
                "Could not install the %s (Windows error %s)", self._name, ctypes.get_last_error()
            )
            self._ready.set()
            return
        try:
            self._thread_id = _kernel32.GetCurrentThreadId()
            self._ready.set()
            while (status := _user32.GetMessageW(ctypes.byref(message), None, 0, 0)) > 0:
                _user32.DispatchMessageW(ctypes.byref(message))
            if status < 0:
                log.warning("The message loop of the %s failed", self._name)
        finally:
            _user32.UnhookWindowsHookEx(hook)
            self._thread_id = 0


class CaptureHook(_HookThread):
    """Report the capture shortcut, Escape, Enter and R during a capture, and Escape after it."""

    def __init__(self, shortcut: str, report: Callable[[str], None]) -> None:
        super().__init__("capture hotkey")
        self._key = ord(shortcut[-1])
        self._report = report
        self._consumed: set[int] = set()
        self.paused = False
        self.capturing = False
        self.showing = False

    def _on_key(self, event: _KeyboardEvent) -> bool:
        if event.flags & _KEY_UP:
            consumed = event.vk in self._consumed
            self._consumed.discard(event.vk)
            return consumed
        if event.vk in self._consumed:
            return True
        if self.capturing:
            action = _CAPTURE_ACTIONS.get(event.vk)
            if action == "repeat" and modifiers_down():
                action = None
        elif self.showing and event.vk == _ESCAPE:
            # Ctrl+Shift+Esc and the like belong to Windows.
            action = None if modifiers_down() else "cancel"
        else:
            action = "capture" if event.vk == self._key and self._is_shortcut() else None
        if action is None:
            return False
        self._consumed.add(event.vk)
        if action == "capture":
            hide_modifiers()
        self._report(action)
        return True

    def _is_shortcut(self) -> bool:
        return (
            not self.paused
            and _down(_CTRL)
            and _down(_SHIFT)
            and not any(_down(key) for key in (_ALT, _LEFT_WIN, _RIGHT_WIN))
            and not self._is_ignored(foreground())
        )


class KeyboardHook(_HookThread):
    def __init__(
        self,
        shortcut: str,
        activate: Callable[[Capture], None],
        clipboard_updates: Callable[[], int],
    ) -> None:
        super().__init__("selection hotkey")
        self._double_copy = shortcut == DEFAULT_SELECTION_HOTKEY
        self._key = ord("C" if self._double_copy else shortcut[-1])
        self._activate = activate
        self._clipboard_updates = clipboard_updates
        self._pressed = False
        self._consumed = False
        self._first: tuple[int, int] | None = None
        self.input_serial = 0
        self._paused = False

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        if paused:
            self._first = None
            self.input_serial += 1

    def _on_key(self, event: _KeyboardEvent) -> bool:
        if event.vk != self._key:
            if not event.flags & _KEY_UP and event.vk not in _MODIFIER_KEYS:
                self.input_serial += 1
                self._first = None
            return False
        if event.flags & _KEY_UP:
            consumed = self._consumed
            self._pressed = self._consumed = False
            return consumed
        if self._pressed:
            return self._consumed
        self._pressed = True
        self.input_serial += 1
        if (
            self._paused
            or not _down(_CTRL)
            or _down(_SHIFT) == self._double_copy
            or any(_down(key) for key in (_ALT, _LEFT_WIN, _RIGHT_WIN))
            or not (window := foreground())
            or self._is_ignored(window)
        ):
            self._first = None
            return False
        if not self._double_copy:
            self._consumed = True
            hide_modifiers()
            self._activate(
                Capture(window, 0, self.input_serial, self._clipboard_updates(), copy=True)
            )
        else:
            first = self._first
            if (
                first
                and first[0] == window
                and (event.time - first[1]) % (1 << 32) <= _DOUBLE_COPY_MS
            ):
                self._first = None
                self._activate(
                    Capture(
                        window, clipboard_sequence(), self.input_serial, self._clipboard_updates()
                    )
                )
            else:
                self._first = (window, event.time)
        return self._consumed
