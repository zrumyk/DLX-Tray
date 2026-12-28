"""Keep all of the Windows clipboard for a moment and put it back."""

from __future__ import annotations

import ctypes
from collections.abc import Iterator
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

_MESSAGE_ONLY = wintypes.HWND(-3)
_MOVEABLE = 0x0002
_METAFILE = 14


def _registered(*names: str) -> tuple[int, ...]:
    return tuple(_user32.RegisterClipboardFormatW(name) for name in names)


# Handles that are no memory: CF_BITMAP, CF_METAFILEPICT, CF_PALETTE and what only its owner can
# draw. Windows makes a bitmap and an old metafile again from the formats beside them.
_NO_MEMORY = {2, 3, 9, 0x80, 0x82, 0x83, 0x8E, *range(0x200, 0x300)}
# OLE keeps references to the object of the app here, which are wrong in another copy.
_OLE_INTERNAL = set(_registered("DataObject", "Ole Private Data"))
# Text, pictures, files and formatted text are read before the many formats of an Office app.
_MAIN = {
    *(1, 7, 8, 13, 15, 16, 17),
    *_registered("HTML Format", "Rich Text Format", "PNG", "Preferred DropEffect"),
}
# An app asks with these to keep its content, for example a password, out of every history. The
# mere presence counts, so they stay even if they have no data.
_PRIVATE = set(
    _registered("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")
)
# A DWORD of 0 keeps the content out of the history of Windows and off other devices.
_NOT_AGAIN = _registered("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")
_ZERO = bytes(4)

_OPEN_SECONDS = 0.5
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


@contextmanager
def _opened(window: int | None) -> Iterator[bool]:
    opened = bool(_user32.OpenClipboard(window))
    try:
        yield opened
    finally:
        if opened:
            _user32.CloseClipboard()


def read_clipboard() -> ClipboardContent | None:
    """Copy every format that can be put back, or return nothing if the clipboard stays busy.

    The app that owns the content may have to produce it first, so call this in another thread.
    """
    limit = monotonic() + _OPEN_SECONDS
    while True:
        with _opened(None) as opened:
            if opened:
                return _read()
        if monotonic() >= limit:
            return None
        sleep(0.01)


def _read() -> ClipboardContent:
    present: list[int] = []
    kind = 0
    while kind := _user32.EnumClipboardFormats(kind):
        present.append(kind)
    data: dict[int, bytes] = {}
    size = 0
    limit = monotonic() + _OTHER_SECONDS
    for kind in sorted(present, key=lambda kind: kind not in _MAIN):
        if kind in _NO_MEMORY or kind in _OLE_INTERNAL or kind in _NOT_AGAIN:
            continue
        if kind in _PRIVATE:
            data[kind] = _format_data(kind) or _ZERO
            continue
        may_read = kind in _MAIN or (monotonic() < limit and size < _OTHER_BYTES)
        if may_read and (content := _format_data(kind)):
            data[kind] = content
            size += len(content)
    return ClipboardContent(
        # The first format is the one that its app likes best.
        tuple((kind, data[kind]) for kind in present if kind in data),
        _user32.GetClipboardSequenceNumber(),
        is_unreadable=bool(present) and not data.keys() - _PRIVATE,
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


def _handle(kind: int, data: bytes) -> int | None:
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


def _free(kind: int, handle: int) -> None:
    if kind == _METAFILE:
        _gdi32.DeleteEnhMetaFile(handle)
    else:
        _kernel32.GlobalFree(handle)


def give_back(content: ClipboardContent, sequence: int) -> GiveBack:
    """Put the content back if the clipboard still has this number.

    The histories have seen the content once, so they are asked not to take it again.
    """
    formats = content.formats
    if formats:
        formats += tuple((kind, _ZERO) for kind in _NOT_AGAIN)
    # Windows takes data only from a window. The data stays when the window goes.
    window = _user32.CreateWindowExW(
        0, "STATIC", None, 0, 0, 0, 0, 0, _MESSAGE_ONLY, None, None, None
    )
    if not window:
        return GiveBack.FAILED
    handles: list[tuple[int, int]] = []
    try:
        with _opened(window) as opened:
            if not opened:
                return GiveBack.BUSY
            if _user32.GetClipboardSequenceNumber() != sequence:
                return GiveBack.CHANGED
            for kind, data in formats:
                handle = _handle(kind, data)
                if handle is None:
                    return GiveBack.FAILED
                handles.append((kind, handle))
            if not _user32.EmptyClipboard():
                return GiveBack.FAILED
            # Windows owns every handle that it has taken.
            handles = [
                (kind, handle)
                for kind, handle in handles
                if not _user32.SetClipboardData(kind, handle)
            ]
            return GiveBack.FAILED if handles else GiveBack.DONE
    finally:
        for kind, handle in handles:
            _free(kind, handle)
        _user32.DestroyWindow(window)
