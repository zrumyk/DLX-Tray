"""Let the pages stand in the title bar while Windows keeps the frame, Snap and the system menu."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QMetaObject, QPointF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickWindow

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32")
_LRESULT = ctypes.c_ssize_t
_user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_user32.DefWindowProcW.restype = _LRESULT
_user32.PostMessageW.argtypes = _user32.DefWindowProcW.argtypes
_user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
_user32.IsZoomed.argtypes = (wintypes.HWND,)
_user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
_user32.GetSystemMetricsForDpi.argtypes = (ctypes.c_int, wintypes.UINT)
_user32.GetSystemMenu.argtypes = (wintypes.HWND, wintypes.BOOL)
_user32.GetSystemMenu.restype = wintypes.HMENU
_user32.EnableMenuItem.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.UINT)
_user32.TrackPopupMenu.argtypes = (
    wintypes.HMENU,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    ctypes.c_void_p,
)
_user32.SetWindowPos.argtypes = (
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
)
_user32.TrackMouseEvent.argtypes = (ctypes.c_void_p,)
_user32.ShutdownBlockReasonCreate.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
_user32.ShutdownBlockReasonDestroy.argtypes = (wintypes.HWND,)

_NCCALCSIZE, _NCHITTEST, _SYSCOMMAND = 0x83, 0x84, 0x112
_NCMOUSEMOVE, _NCLBUTTONDOWN, _NCLBUTTONUP = 0xA0, 0xA1, 0xA2
_NCLBUTTONDBLCLK, _NCRBUTTONUP, _NCMOUSELEAVE = 0xA3, 0xA5, 0x2A2
_CLIENT, _CAPTION, _TOP = 1, 2, 12
_QUERYENDSESSION, _CLOSE_FOR_SETUP = 0x11, 1
# What Windows calls the buttons, with the names of the items that draw them.
_BUTTONS = {8: "window_minimize", 9: "window_maximize", 20: "window_close"}
_RESTORE, _MOVE, _SIZE, _MAXIMIZE = 0xF120, 0xF010, 0xF000, 0xF030
_FRAME_HEIGHT, _FRAME_PADDING = 33, 92
# Keep the place, the size and the order, and do not activate. Only the frame is new.
_FRAME_CHANGED = 0x37
_GET_TASKBAR_STATE, _GET_TASKBAR_PLACE, _HIDES_ITSELF = 4, 5, 1


class _NcCalcSize(ctypes.Structure):
    rects: ctypes.Array[wintypes.RECT]
    _fields_ = (("rects", wintypes.RECT * 3), ("position", ctypes.c_void_p))


class _TrackMouse(ctypes.Structure):
    _fields_ = (
        ("size", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("window", wintypes.HWND),
        ("time", wintypes.DWORD),
    )


class _AppBar(ctypes.Structure):
    edge: int
    _fields_ = (
        ("size", wintypes.DWORD),
        ("window", wintypes.HWND),
        ("message", wintypes.UINT),
        ("edge", wintypes.UINT),
        ("rect", wintypes.RECT),
        ("param", wintypes.LPARAM),
    )


def _hidden_taskbar_edge() -> int | None:
    """The side of a taskbar that hides itself. A window over all of it would keep it away."""
    bar = _AppBar(size=ctypes.sizeof(_AppBar))
    if not _shell32.SHAppBarMessage(_GET_TASKBAR_STATE, ctypes.byref(bar)) & _HIDES_ITSELF:
        return None
    _shell32.SHAppBarMessage(_GET_TASKBAR_PLACE, ctypes.byref(bar))
    return bar.edge


def _place(value: int) -> tuple[int, int]:
    return ctypes.c_short(value & 0xFFFF).value, ctypes.c_short(value >> 16 & 0xFFFF).value


class WindowFrame(QAbstractNativeEventFilter):
    """Give the title row to the content and tell Windows what each part of it is."""

    def __init__(self, window: QQuickWindow) -> None:
        super().__init__()
        self._window = window
        self._bar = self._item("window_bar")
        self._entries = [self._item("page_entries"), self._item("side_entries")]
        self._buttons = {code: self._item(name) for code, name in _BUTTONS.items()}
        self._pressed = 0
        # Who asked the app to end the last time.
        self.ends_for_setup = False
        size = window.size()
        self._handle = int(window.winId())
        application = QGuiApplication.instance()
        assert application is not None
        application.installNativeEventFilter(self)
        _user32.SetWindowPos(self._handle, None, 0, 0, 0, 0, _FRAME_CHANGED)
        # Until the first show Qt adds the height of a title row.
        window.resize(size)

    def release(self) -> None:
        application = QGuiApplication.instance()
        if application is not None:
            application.removeNativeEventFilter(self)

    def _item(self, name: str) -> QQuickItem:
        item = self._window.findChild(QQuickItem, name)
        assert item is not None, name
        return item

    def nativeEventFilter(self, _kind: object, message: int) -> tuple[bool, int]:  # type: ignore[override]
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == _QUERYENDSESSION:
            # Every window gets this one, and Qt answers with the first.
            self.ends_for_setup = bool(msg.lParam & _CLOSE_FOR_SETUP)
        if msg.hWnd != self._handle:
            return False, 0
        if msg.message == _NCHITTEST:
            return True, self._hit(msg)
        if msg.message == _NCCALCSIZE and msg.wParam:
            return True, self._calculate(msg)
        if msg.message == _NCMOUSEMOVE:
            self._point_at(msg.wParam)
        elif msg.message == _NCMOUSELEAVE:
            self._pressed = 0
            self._point_at(0)
        elif msg.message in (_NCLBUTTONDOWN, _NCLBUTTONDBLCLK) and msg.wParam in _BUTTONS:
            # Windows would draw its own buttons and wait for the release.
            self._pressed = msg.wParam
            return True, 0
        elif msg.message == _NCLBUTTONUP and msg.wParam in _BUTTONS:
            pressed, self._pressed = self._pressed, 0
            if pressed == msg.wParam:
                QMetaObject.invokeMethod(self._buttons[pressed], "click")
            return True, 0
        elif msg.message == _NCRBUTTONUP and msg.wParam == _CAPTION:
            self._show_menu(*_place(msg.lParam))
            return True, 0
        return False, 0

    def block_end(self, reason: str) -> None:
        """Let Windows show why the app does not end."""
        _user32.ShutdownBlockReasonCreate(self._handle, reason)

    def allow_end(self) -> None:
        _user32.ShutdownBlockReasonDestroy(self._handle)

    def _border(self) -> int:
        dpi = _user32.GetDpiForWindow(self._handle)
        return sum(
            _user32.GetSystemMetricsForDpi(part, dpi) for part in (_FRAME_HEIGHT, _FRAME_PADDING)
        )

    @property
    def _is_full_screen(self) -> bool:
        return bool(self._window.windowStates() & Qt.WindowState.WindowFullScreen)

    def _calculate(self, msg: wintypes.MSG) -> int:
        """Take away only the title row. The other sides stay as Windows wants them."""
        area = _NcCalcSize.from_address(msg.lParam).rects[0]
        top = area.top
        result = _user32.DefWindowProcW(self._handle, msg.message, msg.wParam, msg.lParam)
        if result:
            return result
        area.top = top
        if _user32.IsZoomed(self._handle) and not self._is_full_screen:
            # A maximized window reaches over the screen by its border.
            area.top += self._border()
            edge = _hidden_taskbar_edge()
            if edge is not None:
                side = ("left", "top", "right", "bottom")[edge]
                setattr(area, side, getattr(area, side) + (2 if edge < 2 else -2))
        return 0

    def _hit(self, msg: wintypes.MSG) -> int:
        result = _user32.DefWindowProcW(self._handle, msg.message, msg.wParam, msg.lParam)
        if result != _CLIENT or self._is_full_screen:
            return result
        x, y = _place(msg.lParam)
        frame = wintypes.RECT()
        _user32.GetWindowRect(self._handle, ctypes.byref(frame))
        if not _user32.IsZoomed(self._handle) and y < frame.top + self._border():
            return _TOP
        origin = wintypes.POINT(0, 0)
        _user32.ClientToScreen(self._handle, ctypes.byref(origin))
        ratio = self._window.devicePixelRatio()
        return self.part_at(QPointF((x - origin.x) / ratio, (y - origin.y) / ratio))

    def part_at(self, place: QPointF) -> int:
        """The code of Windows for a place in the content."""

        def holds(item: QQuickItem) -> bool:
            return item.contains(item.mapFromScene(place))

        if not holds(self._bar):
            return _CLIENT
        for code, button in self._buttons.items():
            if holds(button):
                return code
        return _CLIENT if any(holds(entries) for entries in self._entries) else _CAPTION

    def _point_at(self, code: int) -> None:
        """Windows keeps the pointer over the buttons to itself."""
        self._bar.setProperty("pointed", _BUTTONS.get(code, ""))
        if code in _BUTTONS:
            leave_outside_content = 0x12
            track = _TrackMouse(ctypes.sizeof(_TrackMouse), leave_outside_content, self._handle, 0)
            _user32.TrackMouseEvent(ctypes.byref(track))

    def _show_menu(self, x: int, y: int) -> None:
        menu = _user32.GetSystemMenu(self._handle, False)
        zoomed = bool(_user32.IsZoomed(self._handle))
        for command in (_RESTORE, _MOVE, _SIZE, _MAXIMIZE):
            available = zoomed if command == _RESTORE else not zoomed
            _user32.EnableMenuItem(menu, command, 0 if available else 1)
        return_command = 0x100
        command = _user32.TrackPopupMenu(menu, return_command, x, y, 0, self._handle, None)
        if command:
            _user32.PostMessageW(self._handle, _SYSCOMMAND, command, 0)
