"""Let the user select a region on a frozen picture of every monitor."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import shiboken6
from PySide6.QtCore import QMetaObject, QObject, QRect, Signal, Slot
from PySide6.QtGui import QCursor, QGuiApplication, QImage, QScreen
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow

from dlx_tray.ui.images_page import PictureProvider
from dlx_tray.ui.qt_property import qt_property

log = logging.getLogger(__name__)

_WINDOW = Path(__file__).with_name("qml") / "CaptureWindow.qml"
# A smaller region is a click or a slip of the hand.
_SMALLEST_SIDE = 6


def grab(screen: QScreen) -> QImage:
    """The picture of a monitor in its physical pixels."""
    image = screen.grabWindow(0).toImage()
    image.setDevicePixelRatio(1)
    return image


def region(size: tuple[int, int], x: float, y: float, width: float, height: float) -> QRect:
    """Turn shares of a window into the pixels of its monitor."""
    left, right = sorted((x, x + width))
    top, bottom = sorted((y, y + height))
    first = round(max(0.0, left) * size[0]), round(max(0.0, top) * size[1])
    last = round(min(1.0, right) * size[0]), round(min(1.0, bottom) * size[1])
    return QRect(*first, last[0] - first[0], last[1] - first[1])


@dataclass(frozen=True, slots=True)
class LastRegion:
    """A region and the monitor that it belongs to."""

    # Two monitors of one model can have the same name, so the place counts too.
    monitor: tuple[str, str, str, str]
    geometry: QRect
    scale: float
    area: QRect

    @classmethod
    def of(cls, screen: QScreen, area: QRect) -> LastRegion:
        monitor = screen.name(), screen.manufacturer(), screen.model(), screen.serialNumber()
        return cls(monitor, screen.geometry(), screen.devicePixelRatio(), area)

    def screen(self) -> QScreen | None:
        """The same monitor, unless it is gone, was moved or has another size."""
        return next(
            (item for item in QGuiApplication.screens() if self.of(item, self.area) == self), None
        )


class ScreenCapture(QObject):
    changed = Signal()
    hint_changed = Signal()
    # The picture of the region, its monitor and its place there in physical pixels.
    captured = Signal(QImage, QScreen, QRect)
    cancelled = Signal()
    failed = Signal()

    def __init__(self, engine: QQmlEngine, provider: PictureProvider, parent: QObject) -> None:
        super().__init__(parent)
        self._engine = engine
        self._provider = provider
        # Compiled with the first capture.
        self._component: QQmlComponent | None = None
        self._screens: list[QScreen] = []
        self._watched: list[QMetaObject.Connection] = []
        self.windows: list[QQuickWindow] = []
        self._revision = 0
        self._dragging = False
        # Forgotten with the end of the app.
        self._last: LastRegion | None = None
        self._lost_monitor = False

    @qt_property(str, notify=hint_changed)
    def hint(self) -> str:
        if self._lost_monitor:
            return self.tr(
                "The monitor of the last area is gone or has changed. Select the text again."
            )
        if self._last is not None:
            return self.tr(
                "Select the text. Enter takes the whole screen, R the last area, Esc cancels."
            )
        return self.tr("Select the text. Enter takes the whole screen, Esc cancels.")

    @qt_property(bool, notify=hint_changed)
    def lost_monitor(self) -> bool:
        return self._lost_monitor

    @property
    def is_active(self) -> bool:
        return bool(self.windows)

    def start(self) -> None:
        if self.is_active:
            return
        screens = QGuiApplication.screens()
        pictures = [grab(screen) for screen in screens]
        if not pictures or any(picture.isNull() for picture in pictures):
            log.warning("Could not capture the screen")
            self.failed.emit()
            return
        if self._component is None:
            self._component = QQmlComponent(self._engine, str(_WINDOW))
        self._revision += 1
        # A right click reports its press only after it has closed the last capture.
        self._dragging = False
        self._screens = screens
        self._lost_monitor = False
        self.hint_changed.emit()
        try:
            self._cover(screens, pictures)
        except Exception:
            # Without this the app would wait for windows that nobody sees.
            self._close()
            raise
        self.windows[self._pointed()].requestActivate()
        self.changed.emit()

    def _cover(self, screens: list[QScreen], pictures: list[QImage]) -> None:
        assert self._component is not None
        app = QGuiApplication.instance()
        assert isinstance(app, QGuiApplication)
        # A monitor that disappears or changes would leave a window over the wrong place.
        self._watched = [
            app.screenAdded.connect(self.cancel),
            app.screenRemoved.connect(self.cancel),
            *(screen.geometryChanged.connect(self.cancel) for screen in screens),
        ]
        for index, (screen, picture) in enumerate(zip(screens, pictures, strict=True)):
            name = f"screen{index}"
            self._provider.images[name] = picture
            window = self._component.createWithInitialProperties(
                {
                    "capture": self,
                    "monitor": index,
                    "picture": f"image://pictures/{name}/{self._revision}",
                }
            )
            if not isinstance(window, QQuickWindow):
                raise RuntimeError(self._component.errorString())
            window.setScreen(screen)
            window.setGeometry(screen.geometry())
            self.windows.append(window)
        for window in self.windows:
            window.setVisible(True)
            window.raise_()

    def _pointed(self) -> int:
        """The monitor under the pointer."""
        screen = QGuiApplication.screenAt(QCursor.pos())
        return self._screens.index(screen) if screen in self._screens else 0

    @Slot(int, float, float, float, float)
    def select(self, monitor: int, x: float, y: float, width: float, height: float) -> None:
        """Take a region, given in shares of the monitor."""
        if not self.is_active:
            return
        picture = self._provider.images[f"screen{monitor}"]
        area = region((picture.width(), picture.height()), x, y, width, height)
        if min(area.width(), area.height()) < _SMALLEST_SIDE:
            return
        self._take(monitor, area)

    def _take(self, monitor: int, area: QRect) -> None:
        picture = self._provider.images[f"screen{monitor}"]
        image, screen = picture.copy(area), self._screens[monitor]
        self._last = LastRegion.of(screen, area)
        self._close()
        self.captured.emit(image, screen, area)

    @Slot()
    def select_last(self) -> None:
        """Take the last region instead of a new selection."""
        if not self.is_active or self._dragging or self._last is None:
            return
        screen = self._last.screen()
        if screen in self._screens:
            self._take(self._screens.index(screen), self._last.area)
        else:
            self._lost_monitor = True
            self.hint_changed.emit()

    @property
    def can_repeat(self) -> bool:
        return self._last is not None and self._last.screen() is not None

    def capture_last(self) -> None:
        """Take a new picture of the last region without a selection."""
        screen = self._last.screen() if self._last is not None else None
        picture = grab(screen) if screen is not None else QImage()
        if self._last is None or screen is None or picture.isNull():
            log.warning("Could not capture the last region")
            self.failed.emit()
            return
        self.captured.emit(picture.copy(self._last.area), screen, self._last.area)

    @Slot(bool)
    def set_dragging(self, dragging: bool) -> None:
        self._dragging = dragging

    @Slot()
    def select_monitor(self) -> None:
        # Enter must not replace the region that the user is drawing.
        if self.is_active and not self._dragging:
            self.select(self._pointed(), 0, 0, 1, 1)

    @Slot()
    def cancel(self) -> None:
        if self.is_active:
            self._close()
            self.cancelled.emit()

    def _close(self) -> None:
        for connection in self._watched:
            self.disconnect(connection)
        self._watched = []
        self._dragging = False
        windows, self.windows = self.windows, []
        for window in windows:
            window.setVisible(False)
            # The call can come from a handler of this window.
            window.deleteLater()
        for index in range(len(self._screens)):
            self._provider.images.pop(f"screen{index}", None)
        self._screens = []
        self.changed.emit()

    def release(self) -> None:
        """Destroy the QML objects before the engine."""
        self.cancel()
        if self._component is not None:
            shiboken6.delete(self._component)
            self._component = None
