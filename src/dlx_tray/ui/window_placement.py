"""Save and restore a window position in the format of QWidget.saveGeometry().

Profiles from the Widgets versions store that format, and going back to one still works.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QDataStream, QIODevice, QPoint, QRect
from PySide6.QtGui import QGuiApplication, QScreen

_MAGIC = 0x1D9D0CB
_MAJOR = 3


@dataclass(frozen=True, slots=True)
class Placement:
    """The restored-size position without the frame, and the window state."""

    normal: QRect
    maximized: bool = False
    full_screen: bool = False


def read_placement(data: bytes) -> Placement | None:
    stream = QDataStream(QByteArray(data))
    stream.setVersion(QDataStream.Version.Qt_4_0)
    magic, major = stream.readUInt32(), stream.readUInt16()
    stream.readUInt16()
    if magic != _MAGIC or major != _MAJOR:
        return None
    _frame, normal = QRect(), QRect()
    stream >> _frame >> normal  # pyright: ignore[reportUnusedExpression]
    stream.readInt32()
    maximized, full_screen = stream.readUInt8(), stream.readUInt8()
    if stream.status() != QDataStream.Status.Ok or not normal.isValid():
        return None
    return Placement(normal, bool(maximized), bool(full_screen))


def write_placement(placement: Placement, frame: QRect, current: QRect, screen: QScreen) -> bytes:
    data = QByteArray()
    stream = QDataStream(data, QIODevice.OpenModeFlag.WriteOnly)
    stream.setVersion(QDataStream.Version.Qt_4_0)
    stream.writeUInt32(_MAGIC)
    stream.writeUInt16(_MAJOR)
    stream.writeUInt16(0)
    stream << frame << placement.normal  # pyright: ignore[reportUnusedExpression]
    stream.writeInt32(QGuiApplication.screens().index(screen))
    stream.writeUInt8(placement.maximized)
    stream.writeUInt8(placement.full_screen)
    stream.writeInt32(screen.geometry().width())
    stream << current  # pyright: ignore[reportUnusedExpression]
    return bytes(data.data())


def fit_to_screen(rect: QRect, title_height: int) -> QRect:
    """Move and shrink a saved position so that the whole window can be reached."""
    screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
    area = screen.availableGeometry().adjusted(0, title_height, 0, 0)
    size = rect.size().boundedTo(area.size())
    left = min(max(rect.left(), area.left()), area.right() - size.width() + 1)
    top = min(max(rect.top(), area.top()), area.bottom() - size.height() + 1)
    return QRect(QPoint(left, top), size)
