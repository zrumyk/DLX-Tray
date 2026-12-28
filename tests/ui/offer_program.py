"""Try the promise of a text with other programs in a window station of its own.

Prints the names of the checks that failed. With arguments it is such another program: it reads the
clipboard and exits with 1 if it got the text and with 2 if it got nothing.
"""

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path
from time import monotonic

from window_station import Program, enter, user32

TEXT = "Invented line\nand another"
WANTED = (TEXT.replace("\n", "\r\n") + "\0").encode("utf-16-le")

if len(sys.argv) > 1:
    # This desktop comes from the program that has started this one.
    from dlx_tray.ui import _win32_clipboard as clipboard

    with clipboard._own_window() as window:
        # A browser opens the clipboard without a window.
        opened = user32.OpenClipboard(wintypes.HWND(window) if sys.argv[1] == "window" else None)
        data = clipboard._format_data(13) if opened else b"closed"
        user32.CloseClipboard()
    sys.exit(1 if data.startswith(WANTED) else 2 if not data else 3)

_desktop, name = enter()
# The other programs run without the virtual environment.
os.environ["PYTHONPATH"] = str(Path(__file__).parents[2] / "src")

from dlx_tray.ui import _win32_clipboard as clipboard  # noqa: E402
from dlx_tray.ui._win32_offer import Offer  # noqa: E402

failed: list[str] = []


def check(name: str, is_right: bool) -> None:
    if not is_right:
        failed.append(name)


def ask(offer: Offer, way: str, *, is_taker: bool) -> int | None:
    program = Program(name, str(Path(__file__)), way)
    offer.find_takers = lambda: {program.process_id} if is_taker else {4}
    limit = monotonic() + 15
    while program.result is None and monotonic() < limit:
        offer.wait(0.01)
    return program.result


def number() -> int:
    return user32.GetClipboardSequenceNumber()


earlier = Offer("Earlier")
check("a text for everybody", earlier.leave_text())
kept = clipboard.read_clipboard(lambda: False)
assert kept is not None
for way in ("window", "none"):
    offer = Offer(TEXT)
    check("another number", offer.put(number() - 1) is clipboard.GiveBack.CHANGED)
    check("offered", offer.put(number()) is clipboard.GiveBack.DONE)
    check("the number is known", offer.sequence == number() and not offer.is_lost)
    check(f"{way}: another program gets nothing", ask(offer, way, is_taker=False) == 2)
    check(f"{way}: that is no sign", offer.taken_at is None)
    check(f"{way}: the right one gets the text", ask(offer, way, is_taker=True) == 1)
    check(f"{way}: that is seen", offer.taken_at is not None)
    check(f"{way}: the number stays", offer.sequence == number())
    result, _number = clipboard.give_back(kept, offer.sequence)
    check(f"{way}: given back", result is clipboard.GiveBack.DONE and offer.is_lost)
    offer.close()

offer = Offer(TEXT)
offer.put(number())
check("nobody is named yet", clipboard.read_clipboard(lambda: False) is not None)
check("nobody has taken it", offer.taken_at is None)
check("the text stays for everybody", offer.leave_text())
offer.close()
check("also without its window", bool(user32.IsClipboardFormatAvailable(13)))
last = clipboard.read_clipboard(lambda: False)
assert last is not None
check("with the right lines", dict(last.formats)[13].startswith(WANTED))
hidden = ctypes.c_uint(clipboard.registered("ExcludeClipboardContentFromMonitorProcessing")[0])
check("like an ordinary copy", not user32.IsClipboardFormatAvailable(hidden))

print("\n".join(failed))
