"""Try the clipboard of Windows in a window station of its own, so the one of the user stays.

Prints the names of the checks that failed. It changes the station of its whole process, so the
tests start it as a program.
"""

import ctypes
import sys
from ctypes import wintypes
from threading import Thread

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

station = user32.CreateWindowStationW(None, 0, 0x37F, None)
if not station or not user32.SetProcessWindowStation(station):
    sys.exit("no window station")
desktop = user32.CreateDesktopW("check", None, None, 0, 0x1FF, None)
if not desktop or not user32.SetThreadDesktop(desktop):
    sys.exit("no desktop")

from dlx_tray.ui import _win32_clipboard as clipboard  # noqa: E402

TEXT, BITMAP, DIB, UNICODE, METAFILE = 1, 2, 8, 13, 14
EXCLUDE, HISTORY, CLOUD, HTML, OLE, OTHER = clipboard._registered(
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
    "HTML Format",
    "Ole Private Data",
    "DLX test format",
)
failed: list[str] = []


def check(name: str, is_right: bool) -> None:
    if not is_right:
        failed.append(name)


def number() -> int:
    return user32.GetClipboardSequenceNumber()


def fill(*formats: tuple[int, bytes | None]) -> None:
    """Copy as another app would do it. Without data only the format is there."""
    window = clipboard._user32.CreateWindowExW(
        0, "STATIC", None, 0, 0, 0, 0, 0, clipboard._MESSAGE_ONLY, None, None, None
    )
    assert user32.OpenClipboard(wintypes.HWND(window)) and user32.EmptyClipboard()
    for kind, data in formats:
        handle = clipboard._handle(kind, data) if data is not None else None
        clipboard._user32.SetClipboardData(kind, handle)
    # The window stays, because a format without data goes with its owner.
    user32.CloseClipboard()


def content() -> clipboard.ClipboardContent:
    kept = clipboard.read_clipboard(lambda: False)
    assert kept is not None
    return kept


def text(value: str) -> bytes:
    return (value + "\0").encode("utf-16-le")


def starts(kept: clipboard.ClipboardContent, **expected: bytes) -> bool:
    """Windows may hand out more bytes than were asked for."""
    data = {str(kind): value for kind, value in kept.formats}
    return all(data.get(kind[1:], b"").startswith(value) for kind, value in expected.items())


def expect(*formats: tuple[int, bytes]) -> dict[str, bytes]:
    return {f"_{kind}": value for kind, value in formats}


# A picture of 2 x 1 pixels with 32 bits.
header = b"".join(value.to_bytes(4, "little") for value in (40, 2, 1, 1 | 32 << 16, 0, 8))
picture = header + bytes(16) + bytes(range(8))
wanted = ((UNICODE, text("Вигаданий текст")), (HTML, b"<b>invented</b>"), (DIB, picture))
fill(*wanted, (OTHER, b"other"), (OLE, b"pointer"))
kept = content()
check("the number is the present one", kept.sequence == number())
check("all formats are read", starts(kept, **expect(*wanted, (OTHER, b"other"))))
kinds = [kind for kind, _data in kept.formats]
check("the order stays", kinds[:3] == [UNICODE, HTML, DIB])
check("OLE and bitmaps are left out", not {OLE, BITMAP} & set(kinds))
check("no text form", "invented" not in repr(kept) + str(kept))

fill((UNICODE, text("Selection")))
before = number()
check("another number", clipboard.give_back(kept, before - 1)[0] is clipboard.GiveBack.CHANGED)
check("nothing happened", number() == before)
result, given = clipboard.give_back(kept, before)
check("given back", result is clipboard.GiveBack.DONE)
check("the new number is known", given == number() != before)
again = content()
check("the same content", starts(again, **expect(*kept.formats)))
check("a bitmap is there again", bool(user32.IsClipboardFormatAvailable(BITMAP)))
user32.OpenClipboard(None)
marks = [clipboard._format_data(kind)[:4] for kind in (HISTORY, CLOUD)]
user32.CloseClipboard()
check("not for the history again", marks == [bytes(4)] * 2)

fill((UNICODE, text("password")), (EXCLUDE, None))
secret = content()
fill((UNICODE, text("Selection")))
clipboard.give_back(secret, number())
check("private content stays private", bool(user32.IsClipboardFormatAvailable(EXCLUDE)))

fill()
empty = content()
check("an empty clipboard is known", not empty.formats and not empty.is_unreadable)
fill((UNICODE, text("Selection")))
clipboard.give_back(empty, number())
check("empty again", user32.CountClipboardFormats() == 0)

fill((UNICODE, None), (OTHER, b"other"))
check("a missing text is counted", content().missing > 0)


def opened_by_another() -> bool:
    """Whether another program without a window can open the clipboard now."""
    answers: list[bool] = []

    def ask() -> None:
        user32.SetThreadDesktop(desktop)
        answers.append(bool(user32.OpenClipboard(None)))
        if answers[0]:
            user32.CloseClipboard()

    thread = Thread(target=ask)
    thread.start()
    thread.join()
    return answers[0]


taken: list[bool] = []
fill(*wanted)
check("free before", opened_by_another())
# The question comes between two formats.
clipboard.read_clipboard(lambda: bool(taken.append(opened_by_another())))
check("nobody else gets in while it is read", bool(taken) and not any(taken))
check("a cancelled read ends", clipboard.read_clipboard(lambda: True) is None)
check("it is closed again", opened_by_another())

fill((OLE, b"pointer"))
check("nothing to give back is known", content().is_unreadable)

gdi32 = ctypes.WinDLL("gdi32")
gdi32.CreateEnhMetaFileW.restype = gdi32.CloseEnhMetaFile.restype = wintypes.HANDLE
gdi32.CreateEnhMetaFileW.argtypes = (
    wintypes.HDC,
    wintypes.LPCWSTR,
    wintypes.LPVOID,
    wintypes.LPCWSTR,
)
gdi32.CloseEnhMetaFile.argtypes = (wintypes.HANDLE,)
drawing = gdi32.CloseEnhMetaFile(gdi32.CreateEnhMetaFileW(None, None, None, None))
size = clipboard._gdi32.GetEnhMetaFileBits(drawing, 0, None)
bits = ctypes.create_string_buffer(size)
clipboard._gdi32.GetEnhMetaFileBits(drawing, size, bits)
fill((METAFILE, bits.raw))
drawn = content()
fill((UNICODE, text("Selection")))
clipboard.give_back(drawn, number())
check("a drawing comes back", starts(content(), **expect((METAFILE, bits.raw))))

print("\n".join(failed))
