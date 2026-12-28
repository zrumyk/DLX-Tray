"""Keep all of the Windows clipboard for a moment and put it back."""

from __future__ import annotations

import ctypes
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum, auto
from time import monotonic, sleep

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

_user32.OpenClipboard.argtypes = (wintypes.HWND,)
_user32.EnumClipboardFormats.argtypes = (wintypes.UINT,)
_user32.EnumClipboardFormats.restype = wintypes.UINT
_user32.GetClipboardData.argtypes = (wintypes.UINT,)
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.GetClipboardOwner.restype = wintypes.HWND
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_user32.RegisterClipboardFormatW.argtypes = (wintypes.LPCWSTR,)
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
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
_kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
_kernel32.GlobalFree.restype = wintypes.HGLOBAL
_kernel32.GlobalSize.argtypes = (wintypes.HGLOBAL,)
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
_gdi32.GetEnhMetaFileBits.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID)
_gdi32.GetEnhMetaFileBits.restype = wintypes.UINT
_gdi32.SetEnhMetaFileBits.argtypes = (wintypes.UINT, ctypes.c_char_p)
_gdi32.SetEnhMetaFileBits.restype = wintypes.HANDLE
_gdi32.DeleteEnhMetaFile.argtypes = (wintypes.HANDLE,)

MESSAGE_ONLY = wintypes.HWND(-3)
_MOVEABLE = 0x0002
_METAFILE = 14


def registered(*names: str) -> tuple[int, ...]:
    return tuple(_user32.RegisterClipboardFormatW(name) for name in names)


# Handles that are no memory: CF_BITMAP, CF_METAFILEPICT, CF_PALETTE and what only its owner can
# draw. Windows makes a bitmap and an old metafile again from the formats beside them.
_NO_MEMORY = {2, 3, 9, 0x80, 0x82, 0x83, 0x8E, *range(0x200, 0x300)}
# OLE keeps references to the object of the app here, which are wrong in another copy.
_OLE_INTERNAL = set(registered("DataObject", "Ole Private Data"))
# Text, pictures, files and formatted text are read before the many formats of an Office app.
_MAIN = {
    *(1, 7, 8, 13, 15, 16, 17),
    *registered("HTML Format", "Rich Text Format", "PNG", "Preferred DropEffect"),
}
# An app asks with these to keep its content, for example a password, out of every history. The
# mere presence counts, so they stay even if they have no data.
_PRIVATE = set(
    registered("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")
)
# A DWORD of 0 keeps the content out of the history of Windows and off other devices.
_NOT_AGAIN = registered("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")
_ZERO = bytes(4)

_OPEN_SECONDS = 0.5
_MAIN_SECONDS = 2.0
# Formats other than the main ones only while there is time and room for them.
_OTHER_SECONDS = 0.5
_OTHER_BYTES = 256 * 1024 * 1024


class GiveBack(Enum):
    DONE = auto()
    # Another program has the clipboard open.
    BUSY = auto()
    # Somebody has used the clipboard since.
    CHANGED = auto()
    FAILED = auto()


@dataclass(frozen=True, slots=True, repr=False)
class ClipboardContent:
    """What was in the clipboard. It has no text form, so it cannot get into a log."""

    formats: tuple[tuple[int, bytes], ...]
    sequence: int
    # There was something, but nothing that can be put back.
    is_unreadable: bool = False
    # How many of the main formats the app promised and did not hand out.
    missing: int = 0


@contextmanager
def _own_window() -> Iterator[int | None]:
    """A window of this thread to open the clipboard with.

    Without a window another program could open it too and change it in the middle, and Windows
    takes data only from a window. The data stays when the window goes.
    """
    window = _user32.CreateWindowExW(
        0, "STATIC", None, 0, 0, 0, 0, 0, MESSAGE_ONLY, None, None, None
    )
    try:
        yield window
    finally:
        if window:
            _user32.DestroyWindow(window)


@contextmanager
def opened(window: int | None) -> Iterator[bool]:
    opened = bool(window and _user32.OpenClipboard(window))
    try:
        yield opened
    finally:
        if opened:
            _user32.CloseClipboard()


def read_clipboard(is_cancelled: Callable[[], bool]) -> ClipboardContent | None:
    """Copy every format that can be put back, or return nothing if that takes too long.

    The app that owns the content may have to produce it first, so call this in another thread.
    """
    limit = monotonic() + _OPEN_SECONDS
    with _own_window() as window:
        while True:
            with opened(window) as is_open:
                if is_open:
                    return _read(is_cancelled)
            if monotonic() >= limit or is_cancelled():
                return None
            sleep(0.01)


def _read(is_cancelled: Callable[[], bool]) -> ClipboardContent | None:
    present: list[int] = []
    kind = 0
    while kind := _user32.EnumClipboardFormats(kind):
        present.append(kind)
    data: dict[int, bytes] = {}
    size = missing = 0
    started = monotonic()
    for kind in sorted(present, key=lambda kind: kind not in _MAIN):
        if kind in _NO_MEMORY or kind in _OLE_INTERNAL or kind in _NOT_AGAIN:
            continue
        # Everybody else has to wait while the clipboard is open.
        seconds = monotonic() - started
        if is_cancelled() or (kind in _MAIN and seconds > _MAIN_SECONDS):
            return None
        if kind in _PRIVATE:
            data[kind] = _format_data(kind) or _ZERO
            continue
        if kind not in _MAIN and (seconds > _OTHER_SECONDS or size > _OTHER_BYTES):
            continue
        if content := _format_data(kind):
            data[kind] = content
            size += len(content)
        elif kind in _MAIN:
            missing += 1
    return ClipboardContent(
        # The first format is the one that its app likes best.
        tuple((kind, data[kind]) for kind in present if kind in data),
        _user32.GetClipboardSequenceNumber(),
        is_unreadable=bool(present) and not data.keys() - _PRIVATE,
        missing=missing,
    )


def _format_data(kind: int) -> bytes:
    handle = _user32.GetClipboardData(kind)
    if not handle:
        return b""
    if kind == _METAFILE:
        size = _gdi32.GetEnhMetaFileBits(handle, 0, None)
        bits = ctypes.create_string_buffer(size)
        return bits.raw if size and _gdi32.GetEnhMetaFileBits(handle, size, bits) else b""
    size = _kernel32.GlobalSize(handle)
    address = _kernel32.GlobalLock(handle) if size else None
    if not address:
        return b""
    try:
        return ctypes.string_at(address, size)
    finally:
        _kernel32.GlobalUnlock(handle)


def memory(kind: int, data: bytes) -> int | None:
    if kind == _METAFILE:
        return _gdi32.SetEnhMetaFileBits(len(data), data)
    handle = _kernel32.GlobalAlloc(_MOVEABLE, len(data))
    if not handle:
        return None
    address = _kernel32.GlobalLock(handle)
    if not address:
        _kernel32.GlobalFree(handle)
        return None
    ctypes.memmove(address, data, len(data))
    _kernel32.GlobalUnlock(handle)
    return handle


def free(kind: int, handle: int) -> None:
    if kind == _METAFILE:
        _gdi32.DeleteEnhMetaFile(handle)
    else:
        _kernel32.GlobalFree(handle)


def give_back(content: ClipboardContent, sequence: int) -> tuple[GiveBack, int]:
    """Put the content back if the clipboard still has this number, and return its new number.

    The app that owns the present content is asked to let go and can hang for seconds, so call this
    in another thread. The histories have seen the content once and are asked not to take it again.
    """
    formats = content.formats
    if formats:
        formats += tuple((kind, _ZERO) for kind in _NOT_AGAIN)
    with _own_window() as window:
        with opened(window) as is_open:
            result = replace(formats, sequence) if is_open else GiveBack.BUSY
        if result is GiveBack.DONE:
            # Windows counts once more when the clipboard is closed. If somebody else has filled it
            # by now, the number from before cannot match, and that is right.
            number = _user32.GetClipboardSequenceNumber()
            if _user32.GetClipboardOwner() == window:
                sequence = number
        return result, sequence


def replace(formats: tuple[tuple[int, bytes], ...], sequence: int | None) -> GiveBack:
    """Fill the open clipboard if it has this number, or in any case without one."""
    if sequence is not None and _user32.GetClipboardSequenceNumber() != sequence:
        return GiveBack.CHANGED
    handles: list[tuple[int, int]] = []
    try:
        for kind, data in formats:
            handle = memory(kind, data)
            if handle is None:
                return GiveBack.FAILED
            handles.append((kind, handle))
        if not _user32.EmptyClipboard():
            return GiveBack.FAILED
        # Windows owns every handle that it has taken.
        handles = [
            (kind, handle) for kind, handle in handles if not _user32.SetClipboardData(kind, handle)
        ]
        return GiveBack.FAILED if handles else GiveBack.DONE
    finally:
        for kind, handle in handles:
            free(kind, handle)
