"""Place a window over a region of a monitor, with a bar of actions beside it."""

from __future__ import annotations

import ctypes
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QRect, QRectF
from PySide6.QtGui import QColor, QRegion, QScreen
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow

_WINDOW = Path(__file__).with_name("qml") / "OverlayWindow.qml"
_FRAME = 2
_GAP = 8
_BAR_HEIGHT = 46
_WIDEST_BAR = 1000
_NOTE_HEIGHT = 34
_LIST_HEIGHT = 300
_LIST_GAP = 4


@dataclass(frozen=True, slots=True)
class Layout:
    """`window` is relative to the monitor, the others to the window. In points of Qt."""

    window: QRect
    picture: QRectF
    bar: QRect
    # A line about the translation beside the bar.
    note: QRect
    # The list of languages can stand here.
    choices: QRect


def arrange(area: QRect, scale: float, available: QRect) -> Layout:
    """Find a place for the bar: below the region, above it, or inside it."""
    left, top = area.x() / scale, area.y() / scale
    right, bottom = left + area.width() / scale, top + area.height() / scale
    bar_width = min(_WIDEST_BAR, available.width())
    bar_x = max(available.left(), min(math.floor(left), available.right() + 1 - bar_width))
    bar_y = math.ceil(bottom) + _GAP
    if bar_y + _BAR_HEIGHT > available.bottom() + 1:
        bar_y = math.floor(top) - _GAP - _BAR_HEIGHT
    if bar_y < available.top():
        bar_y = min(math.floor(bottom), available.bottom() + 1) - _GAP - _BAR_HEIGHT
    bar = QRect(bar_x, bar_y, bar_width, _BAR_HEIGHT)
    note_y = bar_y + _BAR_HEIGHT + _GAP
    if note_y + _NOTE_HEIGHT > available.bottom() + 1:
        note_y = bar_y - _GAP - _NOTE_HEIGHT
    note = QRect(bar_x, note_y, bar_width, _NOTE_HEIGHT)
    below = available.bottom() + 1 - (bar_y + _BAR_HEIGHT + _LIST_GAP)
    above = bar_y - _LIST_GAP - available.top()
    if below >= min(_LIST_HEIGHT, above):
        height = min(_LIST_HEIGHT, below)
        choices = QRect(bar_x, bar_y + _BAR_HEIGHT + _LIST_GAP, bar_width, height)
    else:
        height = min(_LIST_HEIGHT, above)
        choices = QRect(bar_x, bar_y - _LIST_GAP - height, bar_width, height)
    region = QRectF(left, top, right - left, bottom - top)
    frame = region.adjusted(-_FRAME, -_FRAME, _FRAME, _FRAME).toAlignedRect()
    window = frame.united(bar).united(note).united(choices)
    # Windows puts the window on a whole pixel, so the picture makes up for the difference.
    shift_x = area.x() - round(window.x() * scale)
    shift_y = area.y() - round(window.y() * scale)
    picture = QRectF(shift_x / scale, shift_y / scale, region.width(), region.height())
    origin = -window.topLeft()
    return Layout(
        window,
        picture,
        bar.translated(origin),
        note.translated(origin),
        choices.translated(origin),
    )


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


class OverlayWindow:
    def __init__(self, engine: QQmlEngine, view: QObject) -> None:
        self._engine = engine
        self._view = view
        # Compiled with the first region.
        self._component: QQmlComponent | None = None
        self.window: QQuickWindow | None = None
        # What takes clicks beside the region.
        self._controls: list[QQuickItem] = []
        self._layout: Layout | None = None
        self.scale = 1.0

    @property
    def is_open(self) -> bool:
        return self.window is not None

    @property
    def label_colours(self) -> tuple[QColor, QColor]:
        assert self.window is not None
        return self.window.property("labelBackground"), self.window.property("labelInk")

    def open(self, screen: QScreen, area: QRect) -> None:
        self.close()
        if self._component is None:
            self._component = QQmlComponent(self._engine, str(_WINDOW))
        # The picture of a monitor has physical pixels, whatever Qt rounds.
        origin = screen.geometry().topLeft()
        self.scale = screen.devicePixelRatio()
        available = screen.availableGeometry().translated(-origin)
        self._layout = layout = arrange(area, self.scale, available)
        window = self._component.createWithInitialProperties(
            {
                "view": self._view,
                "pictureArea": layout.picture,
                "barArea": QRectF(layout.bar),
                "noteArea": QRectF(layout.note),
                "choicesArea": QRectF(layout.choices),
                "pixelScale": self.scale,
                "animated": animations_enabled(),
            }
        )
        if not isinstance(window, QQuickWindow):
            raise RuntimeError(self._component.errorString())
        self.window = window
        window.setScreen(screen)
        window.setGeometry(layout.window.translated(origin))
        for name in ("overlay_bar", "overlay_note", "overlay_languages"):
            control = window.findChild(QQuickItem, name)
            assert control is not None
            self._controls.append(control)
            control.xChanged.connect(self._mask)
            control.yChanged.connect(self._mask)
            control.widthChanged.connect(self._mask)
            control.heightChanged.connect(self._mask)
            control.visibleChanged.connect(self._mask)
        self._mask()
        window.setVisible(True)
        window.raise_()
        window.requestActivate()

    def _mask(self) -> None:
        """Leave the clicks beside the bar to the windows below."""
        if self.window is None or self._layout is None:
            return
        frame = self._layout.picture.adjusted(-_FRAME, -_FRAME, _FRAME, _FRAME).toAlignedRect()
        region = QRegion(frame)
        for item in self._controls:
            if item.isVisible() or item.objectName() == "overlay_bar":
                area = QRectF(item.x(), item.y(), item.width(), item.height())
                region = region.united(QRegion(area.toAlignedRect()))
        self.window.setMask(region)

    def close(self) -> None:
        window, self.window = self.window, None
        self._controls.clear()
        if window is not None:
            # Closing would end the app while the main window is hidden.
            window.setVisible(False)
            # The call can come from a handler of this window.
            window.deleteLater()

    def release(self) -> None:
        self.close()
        if self._component is not None:
            shiboken6.delete(self._component)
            self._component = None
