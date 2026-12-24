"""Save and restore a window position in the format of QWidget.saveGeometry().

Profiles from the Widgets versions store that format, and going back to one still works.
Up to v4.5.0 the title row stood outside of the stored position. Qt ignores the minor version
of the format, so it tells the two apart.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QDataStream, QIODevice, QPoint, QRect
from PySide6.QtGui import QGuiApplication, QScreen

_MAGIC = 0x1D9D0CB
_MAJOR = 3
_TITLE_INSIDE = 1
# For a maximized window the stored frame does not tell the height of its title row.
_USUAL_TITLE_HEIGHT = 31


@dataclass(frozen=True, slots=True)
class Placement:
    """The restored-size position with the title row, and the window state."""

    normal: QRect
    maximized: bool = False
    full_screen: bool = False


def read_placement(data: bytes) -> Placement | None:
    stream = QDataStream(QByteArray(data))
    stream.setVersion(QDataStream.Version.Qt_4_0)
    magic, major, minor = stream.readUInt32(), stream.readUInt16(), stream.readUInt16()
    if magic != _MAGIC or major != _MAJOR:
        return None
    frame, normal = QRect(), QRect()
    stream >> frame >> normal  # pyright: ignore[reportUnusedExpression]
    stream.readInt32()
    maximized, full_screen = stream.readUInt8(), stream.readUInt8()
    if stream.status() != QDataStream.Status.Ok or not normal.isValid():
        return None
    if minor < _TITLE_INSIDE:
        # The window keeps its outer size, and its content gets the title row.
        known = not maximized and not full_screen
        title = max(0, normal.top() - frame.top()) if known else _USUAL_TITLE_HEIGHT
        normal.setTop(normal.top() - title)
    return Placement(normal, bool(maximized), bool(full_screen))


def write_placement(placement: Placement, frame: QRect, current: QRect, screen: QScreen) -> bytes:
    data = QByteArray()
    stream = QDataStream(data, QIODevice.OpenModeFlag.WriteOnly)
    stream.setVersion(QDataStream.Version.Qt_4_0)
    stream.writeUInt32(_MAGIC)
    stream.writeUInt16(_MAJOR)
    stream.writeUInt16(_TITLE_INSIDE)
    stream << frame << placement.normal  # pyright: ignore[reportUnusedExpression]
    stream.writeInt32(QGuiApplication.screens().index(screen))
    stream.writeUInt8(placement.maximized)
    stream.writeUInt8(placement.full_screen)
    stream.writeInt32(screen.geometry().width())
    stream << current  # pyright: ignore[reportUnusedExpression]
    return bytes(data.data())


def fit_to_screen(rect: QRect) -> QRect:
    """Move and shrink a saved position so that the whole window can be reached."""
    screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
    area = screen.availableGeometry()
    size = rect.size().boundedTo(area.size())
    left = min(max(rect.left(), area.left()), area.right() - size.width() + 1)
    top = min(max(rect.top(), area.top()), area.bottom() - size.height() + 1)
    return QRect(QPoint(left, top), size)
