"""Fitting translations into the places of a picture, and drawing them."""

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import QApplication

from dlx_tray.services.ocr import Fragment
from dlx_tray.services.placement import Place, find_places
from dlx_tray.ui.overlay_text import (
    DrawnText,
    FontMetrics,
    Label,
    draw_translations,
    text_font,
    to_rgb,
)

PAPER = QColor("#f0f0f0")
LABEL = Label(QColor("#1b2430"), QColor("#e8edf3"))


@pytest.fixture(autouse=True)
def _fonts(qapp: QApplication) -> None:
    """The offscreen platform knows no fonts of Windows."""
    for name in ("segoeui.ttf", "segoeuib.ttf"):
        assert QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{name}") >= 0


def picture(width: int = 400, height: int = 200, *, button: bool = False) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(PAPER)
    painter = QPainter(image)
    if button:
        painter.fillRect(20, 20, 84, 32, QColor("white"))
        painter.setPen(QColor("#808080"))
        painter.drawRect(20, 20, 84, 32)
    painter.setPen(QColor("black"))
    painter.setFont(text_font(16, False))
    painter.drawText(QPoint(47 if button else 20, 42), "Save")
    painter.end()
    return image


def translate(image: QImage, text: str) -> tuple[QImage, Place, DrawnText]:
    metrics = FontMetrics()
    extent = metrics.extent("Save")
    left = 47 if image.pixelColor(22, 22) == QColor("white") else 20
    top = 42 + extent.top * 16
    right, bottom = left + extent.width * 16, top + extent.height * 16
    fragment = Fragment("Save", left, top, right, bottom, 30, 95)
    pixels = to_rgb(image)
    place = find_places(pixels, [fragment], metrics)[0]
    cleaned, drawn = draw_translations(image, pixels, [place], [text], LABEL, 1)
    return cleaned, place, drawn[0]


def test_a_short_text_keeps_size_colour_and_line() -> None:
    image = picture()

    cleaned, place, drawn = translate(image, "Print")

    assert place.size == pytest.approx(16, abs=1) and place.baseline == pytest.approx(42, abs=1)
    assert not drawn.cut and drawn.image.height() < 26
    # The old letters are gone, and the source picture is untouched.
    assert all(cleaned.pixelColor(x, 36) == PAPER for x in range(18, 60))
    assert image == picture()


def test_a_long_text_uses_the_free_space() -> None:
    _, _, drawn = translate(picture(), "A much longer translation " * 4)

    assert not drawn.cut
    assert drawn.rect.right() <= 400 and drawn.image.height() > 40


def test_a_text_that_does_not_fit_shrinks_and_is_cut() -> None:
    _, place, smaller = translate(picture(button=True), "Speichernd")
    assert not smaller.cut and smaller.image.height() < place.size * 1.3

    _, _, cut = translate(picture(button=True), "Alle Änderungen übernehmen")
    assert cut.cut and cut.text == "Alle Änderungen übernehmen"
    assert cut.rect.left() >= 20 and cut.rect.right() <= 105
    # The label stays in the middle of its button.
    assert abs(cut.rect.center().x() - 62) <= 3


def test_a_paragraph_without_room_is_cut_after_some_lines() -> None:
    _, _, drawn = translate(picture(120, 90), "word " * 60)

    assert drawn.cut and drawn.rect.bottom() < 100


def test_a_right_to_left_text_ends_where_the_old_one_did() -> None:
    _, place, drawn = translate(picture(), "\u05e9\u05dc\u05d5\u05dd " * 2)
    assert abs(drawn.rect.right() - max(place.box.right, drawn.rect.right())) <= 3
    assert drawn.rect.left() >= place.box.left - 2


def test_a_text_on_a_photo_gets_a_label() -> None:
    image = picture()
    for x in range(400):
        for y in range(200):
            image.setPixelColor(x, y, QColor.fromHsv((x * 7 + y * 13) % 360, 200, 200))

    cleaned, place, drawn = translate(image, "Print")

    assert not place.plain and not drawn.cut
    corner = drawn.rect.topLeft()
    assert cleaned.pixelColor(corner + QPoint(0, 2)) == LABEL.background
    shades = {drawn.image.pixelColor(x, y).lightness() for x in range(30) for y in range(20)}
    assert max(shades) > 200


def test_letters_do_not_shrink_below_the_limit() -> None:
    _, place, drawn = translate(picture(button=True), "Alle Änderungen übernehmen")

    lowest = text_font(max(11, place.size * 0.7), False)
    assert drawn.image.height() >= lowest.pixelSize()
