"""Fit translations into the places of a picture and draw them (ADR-079)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QTextLayout,
    QTextOption,
)

from dlx_tray.services.placement import Box, Extent, FreeSpace, Place, Room

if TYPE_CHECKING:
    from PIL.Image import Image

_FAMILY = "Segoe UI"
_MEASURED_SIZE = 100
_SMALLEST_SHARE = 0.7
_SMALLEST_PIXELS = 11
_NEAR = 12
# A paragraph may be a little higher than its place before its letters shrink.
_SPARE_HEIGHT = 0.55
_LABEL_PADDING = 7


def text_font(size: float, bold: bool) -> QFont:
    font = QFont(_FAMILY)
    font.setPixelSize(max(1, round(size)))
    font.setBold(bold)
    return font


class FontMetrics:
    """Measures the font of the translation for the search of the places."""

    def __init__(self) -> None:
        # The texts are forgotten together with this object.
        self._extents: dict[str, Extent] = {}

    @staticmethod
    def _measure(text: str) -> Extent:
        rect = QFontMetricsF(text_font(_MEASURED_SIZE, False)).tightBoundingRect(text)
        return Extent(*(v / _MEASURED_SIZE for v in (rect.width(), rect.height(), rect.top())))

    def extent(self, text: str) -> Extent:
        if text not in self._extents:
            self._extents[text] = self._measure(text)
        return self._extents[text]

    def coverage(self, text: str, width: int, height: int, bold: bool) -> float:
        image = QImage(width, height, QImage.Format.Format_Grayscale8)
        image.fill(0)
        # The height of the box fits the regular letters.
        font = text_font(height / max(self.extent(text).height, 0.01), bold)
        rect = QFontMetricsF(font).tightBoundingRect(text)
        painter = QPainter(image)
        painter.setPen(QColor("white"))
        painter.setFont(font)
        painter.scale(width / max(rect.width(), 1), 1)
        painter.drawText(-rect.topLeft(), text)
        painter.end()
        pixels = to_grey(image).histogram()
        return sum(value * count for value, count in enumerate(pixels)) / (255 * width * height)


def to_grey(image: QImage) -> Image:
    from PIL import Image

    size = image.width(), image.height()
    data = bytes(image.constBits())
    return Image.frombuffer("L", size, data, "raw", "L", image.bytesPerLine(), 1)


def to_rgb(image: QImage) -> Image:
    from PIL import Image

    image = image.convertToFormat(QImage.Format.Format_RGB888)
    size = image.width(), image.height()
    data = bytes(image.constBits())
    return Image.frombuffer("RGB", size, data, "raw", "RGB", image.bytesPerLine(), 1)


@dataclass(frozen=True, slots=True)
class Label:
    """The colours of the theme for a text on a background that cannot be painted over."""

    background: QColor
    ink: QColor


@dataclass(frozen=True, slots=True)
class DrawnText:
    """A translation in its place, in the pixels of the picture."""

    rect: QRect
    image: QImage
    text: str
    # Not all of it could be drawn.
    cut: bool
    doubtful: bool
    # How it was fitted, to draw the same again in another size.
    place: Place
    room: Room
    fitted: _Fitted


@dataclass(frozen=True, slots=True)
class _Fitted:
    text: str
    font: QFont
    width: float
    used_width: float
    cut: bool


def _arrange(
    text: str, font: QFont, width: float, alignment: Qt.AlignmentFlag
) -> tuple[QTextLayout, float, float]:
    """Break a text into lines. Return it with its height and its widest line."""
    layout = QTextLayout(text, font)
    option = QTextOption(alignment)
    option.setWrapMode(QTextOption.WrapMode.WordWrap)
    option.setTextDirection(
        Qt.LayoutDirection.RightToLeft
        if _is_right_to_left(text)
        else Qt.LayoutDirection.LeftToRight
    )
    layout.setTextOption(option)
    layout.beginLayout()
    height = widest = 0.0
    while (line := layout.createLine()).isValid():
        line.setLineWidth(width)
        line.setPosition(QPointF(0, height))
        height += line.height()
        widest = max(widest, line.naturalTextWidth())
    layout.endLayout()
    return layout, height, widest


def _is_right_to_left(text: str) -> bool:
    letter = next((char for char in text if char.isalpha()), "")
    return "\u0590" <= letter <= "\u08ff" or "\ufb1d" <= letter <= "\ufefc"


def _fit(place: Place, room: Room, text: str, scale: float) -> _Fitted:
    """Shrink the letters until the text fits, and cut it if they would become too small."""
    left = Qt.AlignmentFlag.AlignLeft
    width = max(1, room.box.width)
    limit = room.box.height + place.size * _SPARE_HEIGHT
    smallest = max(min(_SMALLEST_PIXELS * scale, place.size), place.size * _SMALLEST_SHARE)
    size = place.size
    while True:
        font = text_font(size, place.bold)
        _, height, widest = _arrange(text, font, width, left)
        fits = widest <= width + 0.5 and height <= limit
        if fits or size <= smallest:
            break
        size = max(smallest, size - 0.5)
    if not fits:
        text = _cut(text, font, width, limit)
        _, _, widest = _arrange(text, font, width, left)
    elif len(place.lines) > 1:
        # A paragraph keeps its old width if the text fits there.
        own = place.box.width * 1.04
        narrow = _arrange(text, font, own, left)
        if narrow[1] <= limit and narrow[2] <= own + 0.5:
            width = own
            widest = narrow[2]
    return _Fitted(text, font, width, min(widest, width), not fits)


def _cut(text: str, font: QFont, width: float, limit: float) -> str:
    """Return the longest beginning that fits, with an ellipsis."""
    metrics = QFontMetricsF(font)
    if limit < 2 * metrics.height():
        return metrics.elidedText(text, Qt.TextElideMode.ElideRight, width)
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        _, height, widest = _arrange(
            text[:middle].rstrip() + "…", font, width, Qt.AlignmentFlag.AlignLeft
        )
        if height <= limit and widest <= width + 0.5:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + "…"


def draw_translations(
    picture: QImage,
    pixels: Image,
    places: Sequence[Place],
    texts: Sequence[str],
    label: Label,
    scale: float,
    erased: Sequence[Place] = (),
) -> tuple[QImage, list[DrawnText]]:
    """Return the picture without the old text, and every translation for its place.

    The text of the erased places stands in one of the other translations.
    """
    # A converted copy, because painting needs a format with real colours.
    cleaned = picture.convertToFormat(QImage.Format.Format_RGB32)
    painter = QPainter(cleaned)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    _erase(painter, (*places, *erased))
    space = FreeSpace(pixels)
    drawn: list[DrawnText] = []
    for place, text in zip(places, texts, strict=True):
        room = space.around(place)
        if not place.plain:
            box = place.box
            last = min(cleaned.width() - 8, box.left + round(box.width * 1.15))
            room = Room(Box(box.left, box.top, max(box.right, last), box.bottom))
        fitted = _fit(place, room, text, scale)
        rect, image = _draw(place, room, fitted, label)
        _draw_label(painter, place, rect, label)
        space.take(Box(rect.left(), rect.top(), rect.right() + 1, rect.bottom() + 1))
        drawn.append(DrawnText(rect, image, text, fitted.cut, place.doubtful, place, room, fitted))
    painter.end()
    return cleaned, drawn


def draw_enlarged(
    picture: QImage,
    factor: float,
    drawn: Sequence[DrawnText],
    label: Label,
    erased: Sequence[Place] = (),
) -> QImage:
    """Draw the same translations into a larger copy of their picture, with sharp letters."""
    result = picture.convertToFormat(QImage.Format.Format_RGB32)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(factor, factor)
    _erase(painter, (*(item.place for item in drawn), *erased))
    for item in drawn:
        _draw_label(painter, item.place, item.rect, label)
        layout, origin, rect = _placed(item.place, item.room, item.fitted)
        area = QRectF(
            rect.x() * factor, rect.y() * factor, rect.width() * factor, rect.height() * factor
        ).toAlignedRect()
        # Straight on the picture the letters would get the coloured edges of ClearType.
        layer = QImage(area.size(), QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(0)
        letters = QPainter(layer)
        letters.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        letters.translate(-area.topLeft())
        letters.scale(factor, factor)
        letters.setPen(QColor(*item.place.ink) if item.place.plain else label.ink)
        layout.draw(letters, origin)
        letters.end()
        painter.save()
        painter.resetTransform()
        painter.drawImage(area.topLeft(), layer)
        painter.restore()
    painter.end()
    return result


def erase_text(
    picture: QImage, original: QImage, drawn: Sequence[DrawnText], label: Label, page: QColor
) -> None:
    """Take the old text out of a picture with transparency, whose empty parts stay empty.

    The places were found on a page of this colour.
    """
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    for item in drawn:
        place = item.place
        ground = _ground(original, place, page)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        for line in place.lines if place.plain else ():
            area = QRectF(line.left - 2, line.top - 2, line.width + 5, line.height + 5)
            painter.fillRect(area.toAlignedRect(), ground)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        _draw_label(painter, place, item.rect, label)
    painter.end()


def _ground(picture: QImage, place: Place, page: QColor) -> QColor:
    """The colour around the lines of a place, with its transparency."""

    def is_ground(colour: QColor) -> bool:
        # A border near the letters, or what is outside of a highlight, looks different.
        share = colour.alphaF()
        shown = (
            share * own + (1 - share) * other
            for own, other in (
                (colour.red(), page.red()),
                (colour.green(), page.green()),
                (colour.blue(), page.blue()),
            )
        )
        return all(abs(a - b) <= _NEAR for a, b in zip(shown, place.background, strict=True))

    seen: Counter[int] = Counter()
    for line in place.lines:
        left, right = round(line.left) - 3, round(line.right) + 3
        top, bottom = round(line.top) - 2, round(line.bottom) + 2
        rows = range(top, bottom + 1, max(1, (bottom - top) // 8))
        columns = range(left, right + 1, max(1, (right - left) // 24))
        points = [(x, y) for y in rows for x in (left, right)]
        points += [(x, y) for x in columns for y in (top, bottom)]
        seen.update(
            picture.pixel(x, y)
            for x, y in points
            if 0 <= x < picture.width() and 0 <= y < picture.height()
        )
    colours = (QColor.fromRgba(value) for value, _count in seen.most_common())
    return next(filter(is_ground, colours), QColor(*place.background))


def _erase(painter: QPainter, places: Sequence[Place]) -> None:
    for place in places:
        if place.plain:
            for line in place.lines:
                area = QRectF(line.left - 2, line.top - 2, line.width + 5, line.height + 5)
                painter.fillRect(area.toAlignedRect(), QColor(*place.background))


def _draw_label(painter: QPainter, place: Place, rect: QRect, label: Label) -> None:
    """Cover a background that cannot be painted over."""
    if place.plain:
        return
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(label.background)
    box = place.box
    old = QRect(box.left, box.top, box.width, box.height)
    area = rect.united(old).adjusted(-_LABEL_PADDING, -3, _LABEL_PADDING, 3)
    painter.drawRoundedRect(QRectF(area), 5, 5)


def _placed(place: Place, room: Room, fitted: _Fitted) -> tuple[QTextLayout, QPointF, QRect]:
    """The lines of a translation with the point where they begin and the area that they take."""
    right_to_left = _is_right_to_left(fitted.text)
    alignment = (
        Qt.AlignmentFlag.AlignHCenter
        if room.centred
        else Qt.AlignmentFlag.AlignRight
        if right_to_left
        else Qt.AlignmentFlag.AlignLeft
    )
    left = float(room.box.left)
    width = fitted.width
    if room.centred:
        left += (width - fitted.used_width) / 2
    elif right_to_left:
        # The free space on the right belongs to the text only as far as it is needed.
        width = max(fitted.used_width, min(width, place.box.width))
        left += width - fitted.used_width
    layout, height, _ = _arrange(fitted.text, fitted.font, fitted.used_width + 1, alignment)
    top = place.baseline - QFontMetricsF(fitted.font).ascent()
    rect = QRectF(left - 1, top, fitted.used_width + 3, height).toAlignedRect()
    return layout, QPointF(left, top), rect


def _draw(place: Place, room: Room, fitted: _Fitted, label: Label) -> tuple[QRect, QImage]:
    layout, origin, rect = _placed(place, room, fitted)
    image = QImage(rect.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setPen(QColor(*place.ink) if place.plain else label.ink)
    layout.draw(painter, origin - QPointF(rect.topLeft()))
    painter.end()
    return rect, image
