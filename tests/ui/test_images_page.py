"""The Images page: sources of an image, the check of the text, and its translation."""

import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QClipboard, QColor, QGuiApplication, QImage, QWheelEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.core.test_pipeline import FakeTranslator
from tests.ui.qml_view import choose_file, click, item, open_page, result, write

from dlx_tray.core.models import GlossaryEntry, Language, TranslationResult
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services import ocr
from dlx_tray.services.glossary import Glossary
from dlx_tray.services.ocr import OcrTimeoutError, OcrUnavailableError, Recognition
from dlx_tray.ui import images_page
from dlx_tray.ui.images_page import ScaledPicture, read_image
from dlx_tray.ui.shell import Shell

type Answer = Recognition | Exception
type Show = Callable[..., None]


class FakeOcr:
    """Answers without the engine and records what it was asked."""

    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.languages: list[Language] = []
        self.sizes: list[tuple[int, int]] = []
        self.trusted: list[bool] = []
        self.held = Event()
        self.held.set()

    def __call__(
        self, picture: ocr.Picture, language: Language, *, cancel: Event, trusted: bool
    ) -> Recognition:
        self.languages.append(language)
        self.trusted.append(trusted)
        self.sizes.append((picture.width, picture.height))
        self.held.wait(5)
        if cancel.is_set():
            raise ocr.OcrCancelledError
        answer = self.answers.pop(0) if self.answers else Recognition("Hafen")
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOcr]:
    fake = FakeOcr()
    monkeypatch.setattr(ocr, "recognize", fake)
    yield fake
    fake.held.set()


@pytest.fixture
def translator(shell: Shell) -> FakeTranslator:
    fake = FakeTranslator()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=fake, request_delay=0))
    return fake


@pytest.fixture
def show(shell: Shell, qtbot: QtBot, engine: FakeOcr) -> Show:
    """Open an image and show its text, which is the given answer."""

    def show(answer: Answer | None = None) -> None:
        if answer is not None:
            engine.answers.append(answer)
        shell.page_requested.emit("images")
        shell.images.open_image(picture())
        finish(shell, qtbot)
        assert shell.images.stage == "ready"
        shell.images.read_text()
        finish(shell, qtbot)

    return show


@pytest.fixture
def clipboard(qapp: QApplication) -> Iterator[QClipboard]:
    clipboard = QGuiApplication.clipboard()
    yield clipboard
    # Data made in Python must not outlive the interpreter.
    clipboard.clear()


def picture(width: int = 60, height: int = 40) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    return image


def finish(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not shell.images.is_reading)
    # A new page needs a frame to put its parts in place.
    QTest.qWait(60)


def text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def correct(shell: Shell, qtbot: QtBot, letters: str) -> None:
    """Type at the start of the recognised text."""
    item(shell, "image_text").forceActiveFocus()
    for letter in letters:
        QTest.keyClick(shell.window, Qt.Key(ord(letter.upper())))
    assert shell.images.is_edited


def test_the_page_is_created_with_the_first_visit(shell: Shell) -> None:
    assert not shell.window.findChildren(QQuickItem, "image_capture")

    open_page(shell, "images")

    assert item(shell, "image_capture").isVisible()
    shell.images.set_shortcut("Ctrl+Shift+K")
    assert "Ctrl+Shift+K" in text(shell, "image_privacy")
    shell.images.set_shortcut("")
    assert "Ctrl" not in text(shell, "image_privacy")


def test_an_image_is_read_only_on_request(
    shell: Shell, qtbot: QtBot, engine: FakeOcr, translator: FakeTranslator
) -> None:
    open_page(shell, "images")
    shell.images.open_image(picture())
    finish(shell, qtbot)
    assert not engine.languages and shell.images.stage == "ready"
    assert not item(shell, "image_text_panel").isVisible()
    assert item(shell, "image_translate").isEnabled()
    assert text(shell, "image_text_button") == "Read the text"

    click(shell, "image_text_button")
    finish(shell, qtbot)
    assert item(shell, "image_text_panel").isVisible() and not translator.calls
    assert item(shell, "image_text").hasActiveFocus()
    click(shell, "image_text_button")
    QTest.qWait(30)
    assert not item(shell, "image_text_panel").isVisible()
    assert text(shell, "image_text_button") == "Show text"

    # The text is known now, so only another language reads the image again.
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert len(engine.languages) == 1 and [call[0] for call in translator.calls] == [["Hafen"]]
    assert not item(shell, "image_text_panel").isVisible()
    shell.images.choose_language("PL")
    assert shell.image_result.outdated == "language" and len(engine.languages) == 1
    QTest.qWait(50)
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: len(translator.calls) == 2 and not shell.is_busy)
    assert engine.languages == [Language.AUTO, Language.PL]
    assert translator.calls[1][1] is Language.PL


def test_a_target_language_sends_nothing(
    shell: Shell, qtbot: QtBot, engine: FakeOcr, translator: FakeTranslator
) -> None:
    requests: list[str] = []

    class Request(SingleRequest):
        def translate(self, text: str, *_args: object, **_options: object) -> TranslationResult:
            requests.append(text)
            return TranslationResult(text.upper(), Language.EN, "dlx")

    shell.automatic.set_connection(Request(Mock(spec=DeeplxTranslator)))
    shell.automatic._typing.setInterval(10)
    shell.automatic.set_enabled(True)
    write(shell, "draft")
    qtbot.waitUntil(lambda: requests == ["draft"] and shell.automatic.state == "current")

    open_page(shell, "images")
    shell.images.open_image(picture())
    finish(shell, qtbot)
    shell.translation.choose_target("DE")
    QTest.qWait(100)
    assert requests == ["draft"] and not translator.calls
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    shell.translation.choose_target("PL")
    QTest.qWait(100)
    assert requests == ["draft"] and len(translator.calls) == 1
    assert text(shell, "image_state").startswith("Another language is chosen")

    # The Text page translates its draft once the user sees it again.
    open_page(shell, "text")
    qtbot.waitUntil(lambda: requests == ["draft", "draft"])


def test_only_the_button_sends_the_checked_text(
    shell: Shell, qtbot: QtBot, show: Show, translator: FakeTranslator
) -> None:
    write(shell, "older")
    shell.translation.choose_source("EN")
    show()
    assert text(shell, "image_text") == "Hafen"
    correct(shell, qtbot, "x")
    QTest.qWait(50)
    assert not translator.calls

    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    QTest.qWait(100)

    assert [call[0] for call in translator.calls] == [["xHafen"]]
    # The image has its own language, whatever the Text page had before.
    assert translator.calls[0][1] is Language.AUTO
    # The translation stays here, and the draft on the Text page stays there.
    assert item(shell, "nav_images").property("checked")
    assert text(shell, "image_result_text") == "XHAFEN"
    assert shell._source_text.toPlainText() == "older"
    assert shell.selected_languages[0] is Language.EN
    # The text has corrections, so closing the image asks first.
    shell.images.close()
    assert shell.question
    click(shell, "question_cancel")
    QTest.qWait(50)

    click(shell, "image_open_text")
    assert item(shell, "nav_text").property("checked")
    assert shell.translation.source_document.toPlainText() == "xHafen"
    assert result(shell) == "XHAFEN" and shell.translation.is_current
    assert shell.selected_languages == (Language.AUTO, Language.UK)
    # Nothing is lost any more.
    shell.images.close()
    assert shell.images.stage == "empty" and not shell.question
    assert not shell.image_result.stage and len(translator.calls) == 1


def test_ctrl_enter_translates_with_the_chosen_language(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr, translator: FakeTranslator
) -> None:
    show()
    shell.images.choose_language("PL")
    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: bool(translator.calls) and not shell.is_busy)

    assert translator.calls[0][1] is Language.PL
    assert engine.languages == [Language.AUTO, Language.PL]


def test_translate_waits_for_a_provider_or_opens_settings(shell: Shell, show: Show) -> None:
    shell.set_dlx_connection("Starting DLX…")
    show()
    assert not item(shell, "image_translate").isEnabled()
    assert text(shell, "image_state") == "Starting DLX…"

    shell.set_dlx_connection("Add a key", None, requires_settings=True)
    click(shell, "image_translate")

    assert item(shell, "nav_settings").property("checked")
    assert shell.translation.source_document.isEmpty()


def test_corrections_are_dropped_only_after_a_question(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr
) -> None:
    show()
    correct(shell, qtbot, "a")

    # The first step back only hides the text.
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert not shell.question
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert shell.question["title"] == "Discard your corrections?"
    click(shell, "question_cancel")
    assert text(shell, "image_text") == "aHafen"

    # Another language alone changes nothing. The corrections are asked about before the reading.
    picker = item(shell, "image_languages")
    picker.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    assert not shell.question and shell.images.needs_reading
    click(shell, "image_text_button")
    assert shell.question
    click(shell, "question_cancel")
    assert text(shell, "image_text") == "aHafen" and len(engine.languages) == 1
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    shell.images.choose_language("auto")
    assert not shell.images.needs_reading

    shell.images.open_image(picture())
    click(shell, "question_accept")
    finish(shell, qtbot)
    assert shell.images.stage == "ready" and not text(shell, "image_text")


def test_escape_stops_reading_and_a_late_answer_is_ignored(
    shell: Shell, qtbot: QtBot, engine: FakeOcr
) -> None:
    engine.held.clear()
    shell.page_requested.emit("images")
    shell.images.open_image(picture())
    finish(shell, qtbot)
    click(shell, "image_text_button")
    qtbot.waitUntil(lambda: bool(engine.languages))
    assert shell.images.stage == "reading"
    assert text(shell, "image_state") == "Reading the text…"

    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert shell.images.stage == "ready" and shell.images.picture
    engine.held.set()
    shell.images.wait()
    QTest.qWait(20)
    assert shell.images.stage == "ready"

    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert shell.images.stage == "empty"
    assert not shell.images.picture and not shell._pictures.images


def test_doubtful_text_shows_a_warning(
    shell: Shell, qtbot: QtBot, show: Show, translator: FakeTranslator
) -> None:
    doubt = "The text is uncertain. Compare it with the image."
    show(Recognition("Hafcn", doubtful=True))
    # Also before anything was sent, where the user can still correct it.
    state = text(shell, "image_state")
    assert state.startswith(doubt) and state.endswith("choose it above.")
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    QTest.qWait(30)
    # The picture has no places for the text, and both notes stand there.
    assert text(shell, "image_state") == f"{shell.image_result.note} {doubt}"
    show()
    assert not text(shell, "image_state")


@pytest.mark.parametrize(
    ("answer", "title"),
    [
        (OcrTimeoutError(), "Reading takes too long"),
        (OcrUnavailableError(), "Could not start the text recognition"),
        (MemoryError(), "Could not read the image"),
    ],
)
def test_a_problem_is_explained_beside_the_image(
    shell: Shell, show: Show, answer: Answer, title: str
) -> None:
    show(answer)

    assert shell.images.stage == "nothing"
    assert shell.images.notice["title"] == title
    assert item(shell, "image_notice").isVisible()
    # Another language can still help.
    assert text(shell, "image_text_button") == "Read the text"
    assert item(shell, "image_preview").property("source").toString().startswith("image://")


@pytest.mark.parametrize("suffix", ["png", "jpg", "bmp"])
def test_a_chosen_file_is_read_and_not_changed(
    shell: Shell, qtbot: QtBot, engine: FakeOcr, tmp_path: Path, suffix: str
) -> None:
    path = tmp_path / f"фото.{suffix}"
    assert picture().save(str(path))
    before = path.read_bytes(), path.stat().st_mtime_ns
    open_page(shell, "images")

    choose_file(shell, "image_dialog", path)
    finish(shell, qtbot)
    shell.images.read_text()
    finish(shell, qtbot)

    assert engine.sizes == [(60, 40)]
    assert text(shell, "image_text") == "Hafen"
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert [entry.name for entry in tmp_path.iterdir() if entry.suffix != ".sqlite3"] == [path.name]


def test_unusable_files_are_explained(
    shell: Shell,
    qtbot: QtBot,
    engine: FakeOcr,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    damaged = tmp_path / "secret-name.png"
    damaged.write_bytes(b"no image")
    shell.open_images([QUrl.fromLocalFile(str(damaged))])
    finish(shell, qtbot)
    assert item(shell, "image_notice").property("title") == "Could not open the image"
    assert item(shell, "image_capture").isVisible()
    assert "secret-name" not in caplog.text

    large = tmp_path / "large.png"
    picture().save(str(large))
    monkeypatch.setattr(images_page, "MAX_PIXELS", 100)
    shell.open_images([QUrl.fromLocalFile(str(large))])
    finish(shell, qtbot)
    assert item(shell, "image_notice").property("title") == "The image is too large"
    shell.images.open_image(picture())
    finish(shell, qtbot)
    assert item(shell, "image_notice").property("title") == "The image is too large"
    # There is nothing left to read in another language.
    shell.images.choose_language("PL")
    assert not shell.images.is_reading
    assert not engine.languages


def drop(shell: Shell, *paths: Path) -> bool:
    urls = [QUrl.fromLocalFile(str(path)) for path in paths]
    if not shell.can_drop(urls):
        return False
    shell.open_images(urls)
    return True


def test_one_dropped_image_opens_on_its_page(
    shell: Shell, qtbot: QtBot, engine: FakeOcr, tmp_path: Path
) -> None:
    first, second = tmp_path / "one.PNG", tmp_path / "two.jpeg"
    for path in (first, second):
        picture().save(str(path))
    assert not drop(shell, first, tmp_path / "text.txt")
    assert drop(shell, first, second)
    assert item(shell, "image_notice").property("title") == "Open one image"
    assert not engine.languages

    assert drop(shell, second)
    finish(shell, qtbot)
    assert shell.images.stage == "ready" and shell.images.path == second
    assert not item(shell, "image_notice").isVisible()


def test_an_image_is_pasted_on_both_pages(
    shell: Shell, qtbot: QtBot, engine: FakeOcr, tmp_path: Path, clipboard: QClipboard
) -> None:
    paste = Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier
    open_page(shell, "images")
    clipboard.setText("only text")
    QTest.keyClick(shell.window, *paste)
    assert item(shell, "image_notice").property("title") == "The clipboard has no image"

    clipboard.setImage(picture())
    QTest.keyClick(shell.window, *paste)
    finish(shell, qtbot)
    click(shell, "image_text_button")
    finish(shell, qtbot)
    assert engine.sizes == [(60, 40)]
    # A text goes into the focused editor.
    clipboard.setText("ab")
    QTest.keyClick(shell.window, *paste)
    assert "ab" in text(shell, "image_text")
    shell.images.keep_text()

    path = tmp_path / "copied.bmp"
    picture(30, 20).save(str(path))
    files = QMimeData()
    files.setUrls([QUrl.fromLocalFile(str(path))])
    clipboard.setMimeData(files)
    open_page(shell, "text")
    item(shell, "source_text").forceActiveFocus()
    QTest.keyClick(shell.window, *paste)
    finish(shell, qtbot)
    assert shell.images.picture_size.toTuple() == (30, 20)
    assert item(shell, "nav_images").property("checked")
    assert shell.translation.source_document.isEmpty()


def test_text_goes_first_when_the_clipboard_has_both(
    shell: Shell, engine: FakeOcr, clipboard: QClipboard
) -> None:
    both = QMimeData()
    both.setText("words")
    both.setImageData(picture())
    clipboard.setMimeData(both)
    item(shell, "source_text").forceActiveFocus()

    QTest.keyClick(shell.window, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)

    assert shell.translation.source_document.toPlainText() == "words"
    assert not engine.languages


def test_transparent_background_becomes_white() -> None:
    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    pixels = ScaledPicture(image).pixels(2)

    assert (pixels.width, pixels.height) == (8, 8)
    assert set(pixels.data[: pixels.width]) == {255}


def test_a_rotated_photo_is_turned_in_memory(tmp_path: Path) -> None:
    from PIL import Image

    path = tmp_path / "photo.jpg"
    photo = Image.new("RGB", (60, 40), "white")
    exif = Image.Exif()
    exif[0x0112] = 6
    photo.save(path, exif=exif)

    assert read_image(path).size().toTuple() == (40, 60)


def test_the_real_engine_reads_a_picture(
    shell: Shell, qtbot: QtBot, caplog: pytest.LogCaptureFixture
) -> None:
    if not (ocr.resolve_models() / "eng.traineddata").is_file():
        pytest.skip("run scripts/fetch_ocr_models.py to test the real engine")
    from PIL import Image, ImageDraw, ImageFont

    drawing = Image.new("RGB", (400, 60), "white")
    font = ImageFont.truetype("segoeui.ttf", 18)
    ImageDraw.Draw(drawing).text((12, 12), "The harbour office", fill="black", font=font)
    image = QImage(drawing.tobytes(), 400, 60, 1200, QImage.Format.Format_RGB888).copy()
    caplog.set_level(logging.DEBUG)
    shell.page_requested.emit("images")
    shell.images.choose_language("EN")

    shell.images.open_image(image)
    finish(shell, qtbot)
    shell.images.read_text()
    finish(shell, qtbot)

    assert shell.images.text == "The harbour office"
    assert "harbour" not in caplog.text


def test_a_new_language_during_loading_reads_the_new_file(
    shell: Shell,
    qtbot: QtBot,
    show: Show,
    engine: FakeOcr,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show()
    held, original = Event(), images_page.read_image

    def slow(path: Path) -> QImage:
        held.wait(5)
        return original(path)

    monkeypatch.setattr(images_page, "read_image", slow)
    path = tmp_path / "second.png"
    picture(30, 20).save(str(path))
    shell.images.open_file(path)
    # The earlier image must not stand beside the text of the new one.
    assert not shell.images.picture

    shell.images.choose_language("PL")
    held.set()
    finish(shell, qtbot)
    shell.images.read_text()
    finish(shell, qtbot)

    assert engine.sizes[-1] == (30, 20) and engine.languages[-1] is Language.PL
    assert shell.images.picture_size.toTuple() == (30, 20)


def test_the_largest_image_with_deep_colours_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "deep.png"
    image = QImage(7000, 7000, QImage.Format.Format_RGBA64)
    image.fill(Qt.GlobalColor.white)
    assert image.save(str(path))
    del image

    assert read_image(path).width() == 7000


def test_the_picture_can_be_enlarged_and_moved(shell: Shell, qtbot: QtBot, engine: FakeOcr) -> None:
    open_page(shell, "images")
    shell.images.open_image(picture(3000, 1500))
    finish(shell, qtbot)
    view, inside = item(shell, "image_area"), item(shell, "image_view")
    large = item(shell, "image_large")
    fit = view.property("magnification")
    assert view.property("fitted") and fit < 1 and not item(shell, "zoom_out").isEnabled()
    assert text(shell, "zoom_percent") == f"{round(100 * fit)}%"
    assert not large.property("source").toString()

    middle = view.mapToScene(QPointF(view.width() / 2, view.height() / 2))
    for _ in range(8):
        click(shell, "zoom_in")
    grown = view.property("magnification")
    assert grown == pytest.approx(fit * 1.25**8)
    # The middle stays, and the whole picture is loaded for the sharp view.
    assert inside.property("contentX") == pytest.approx(
        (inside.property("contentWidth") - inside.width()) / 2, abs=2
    )
    assert "page-large" in large.property("source").toString()
    qtbot.waitUntil(lambda: large.property("sourceSize").width() == 3000)

    control = Qt.KeyboardModifier.ControlModifier
    left = inside.property("contentX")
    QTest.mousePress(shell.window, Qt.MouseButton.LeftButton, pos=middle.toPoint())
    QTest.mouseMove(shell.window, middle.toPoint() - QPoint(50, 0))
    QTest.mouseRelease(
        shell.window, Qt.MouseButton.LeftButton, pos=middle.toPoint() - QPoint(50, 0)
    )
    assert inside.property("contentX") == pytest.approx(left + 50)
    QTest.keyClick(shell.window, Qt.Key.Key_Left)
    assert inside.property("contentX") == pytest.approx(left - 10)
    QTest.keyClick(shell.window, Qt.Key.Key_Minus, control)
    assert view.property("magnification") == pytest.approx(grown * 0.8)
    QTest.keyClick(shell.window, Qt.Key.Key_0, control)
    assert view.property("magnification") == fit and inside.property("contentX") == 0
    # Another size of the window keeps the whole picture in sight.
    shell.window.resize(800, 500)
    QTest.qWait(50)
    assert view.property("magnification") < fit and view.property("fitted")


def test_the_wheel_keeps_the_point_under_the_pointer(
    shell: Shell, qtbot: QtBot, engine: FakeOcr
) -> None:
    open_page(shell, "images")
    shell.images.open_image(picture(1000, 800))
    finish(shell, qtbot)
    view, inside = item(shell, "image_area"), item(shell, "image_view")
    image = item(shell, "image_preview")
    point = QPointF(view.width() / 2 + 60, view.height() / 2 - 40)

    def under() -> tuple[float, float]:
        size = view.property("magnification")
        place = image.mapFromItem(view, point)
        return place.x() / size, place.y() / size

    # A picture that is smaller than the page always stands in its middle.
    for _ in range(3):
        click(shell, "zoom_in")
    before = under()
    scene = view.mapToScene(point)
    for turn in (120, 120, 120, 120, 120, -120):
        event = QWheelEvent(
            scene,
            QPointF(shell.window.mapToGlobal(scene.toPoint())),
            QPoint(),
            QPoint(0, turn),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(shell.window, event)
    assert view.property("magnification") > 1 and inside.property("contentX") > 0
    assert under() == pytest.approx(before, abs=1)


def test_a_new_reading_keeps_the_old_text_until_it_succeeds(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr, translator: FakeTranslator
) -> None:
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    shell.images.choose_language("PL")
    engine.held.clear()
    QTest.qWait(30)
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.images.stage == "reading")
    QTest.qWait(30)
    click(shell, "image_cancel")
    assert shell.images.stage == "text" and shell.images.needs_reading
    assert shell.images.text == "Hafen" and shell.image_result.stage == "done"
    engine.held.set()

    for answer in (Recognition(""), OcrTimeoutError()):
        engine.answers.append(answer)
        shell.images.read_text()
        finish(shell, qtbot)
        asked = bool(shell.images.doubt)
        assert asked is isinstance(answer, Recognition)
        assert bool(shell.images.notice) is not asked
        assert shell.images.text == "Hafen" and shell.image_result.stage == "done"
    # The next choice makes the notice old.
    shell.images.choose_language("auto")
    assert not shell.images.notice and not shell.images.needs_reading
    shell.images.choose_language("PL")
    shell.images.read_text()
    finish(shell, qtbot)
    assert not shell.images.needs_reading and not shell.image_result.stage

    # A known text of another image is never mixed with the old one.
    shell.images.open_text(picture(), Recognition("Other"))
    finish(shell, qtbot)
    assert shell.images.text == "Other"


def test_a_translation_that_cannot_start_is_explained(
    shell: Shell, qtbot: QtBot, engine: FakeOcr
) -> None:
    gate = Event()

    class Slow(FakeTranslator):
        def translate(self, *args, **options):
            assert gate.wait(5)
            return super().translate(*args, **options)

    slow = Slow()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=slow, request_delay=0))
    write(shell, "draft")
    open_page(shell, "images")
    shell.images.open_image(picture())
    finish(shell, qtbot)
    engine.held.clear()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.images.stage == "reading")
    open_page(shell, "text")
    click(shell, "translate")
    engine.held.set()
    finish(shell, qtbot)
    open_page(shell, "images")
    assert shell.images.notice["title"] == "The text was not translated"
    assert item(shell, "image_notice").isVisible()
    gate.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    QTest.qWait(50)
    # Nothing is sent later by itself.
    assert [call[0] for call in slow.calls] == [["draft"]]
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert [call[0] for call in slow.calls] == [["draft"], ["Hafen"]]
    assert not shell.images.notice


def test_the_glossary_panel_follows_the_language_of_the_image(
    shell: Shell, qtbot: QtBot, engine: FakeOcr
) -> None:
    terms = (GlossaryEntry("Hafen", "порт"),)
    shell.glossary.use((Glossary("A", Language.DE, Language.UK, id=1), terms))
    shell.glossary.use((Glossary("B", Language.EN, Language.UK, id=2), terms))
    shell.images.choose_language("DE")
    assert shell.panel.state == "hint" and shell.panel.detects
    open_page(shell, "images")
    assert shell.panel.state == "on" and shell.panel.label == "A"
    assert shell.panel.heading == "For German → Ukrainian"
    shell.images.choose_language("FR")
    assert "French → Ukrainian" in shell.panel.receiver
    open_page(shell, "text")
    assert shell.panel.state == "hint" and shell.panel.detects


def test_the_scroll_bar_moves_the_picture_with_the_bar(
    shell: Shell, qtbot: QtBot, engine: FakeOcr
) -> None:
    open_page(shell, "images")
    shell.images.open_image(picture(1000, 3000))
    finish(shell, qtbot)
    view, inside = item(shell, "image_area"), item(shell, "image_view")
    for _ in range(8):
        click(shell, "zoom_in")
    before = inside.property("contentY")
    start = view.mapToScene(QPointF(view.width() - 4, view.height() / 2)).toPoint()
    QTest.mousePress(shell.window, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(shell.window, start + QPoint(0, 15))
    QTest.mouseMove(shell.window, start + QPoint(0, 30))
    QTest.mouseRelease(shell.window, Qt.MouseButton.LeftButton, pos=start + QPoint(0, 30))
    assert inside.property("contentY") > before


def test_an_image_without_text_asks_for_its_language(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr
) -> None:
    show(Recognition(""))
    assert shell.images.stage == "nothing" and not shell.images.notice
    assert text(shell, "doubt_title") == "No text found"
    qtbot.waitUntil(item(shell, "doubt_languages").hasActiveFocus)
    assert not item(shell, "doubt_keep").isVisible()
    assert not item(shell, "doubt_suggested").isVisible()
    shell.images.read_as("JA")
    finish(shell, qtbot)
    assert engine.languages == [Language.AUTO, Language.JA]
    assert shell.images.stage == "text" and not shell.images.doubt


def test_a_doubtful_language_is_not_sent(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr, translator: FakeTranslator
) -> None:
    shell.page_requested.emit("images")
    shell.images.choose_language("DE")
    shell.images.open_image(picture())
    finish(shell, qtbot)
    engine.answers.append(Recognition("Mosf", unsure=True, suggestion=Language.PL))
    click(shell, "image_translate")
    finish(shell, qtbot)
    assert text(shell, "doubt_title").endswith("another language: Polish")
    assert not translator.calls and not shell.images.text
    assert not item(shell, "image_translate").isEnabled()
    qtbot.waitUntil(item(shell, "doubt_suggested").hasActiveFocus)
    # The answer goes on with what the user wanted.
    click(shell, "doubt_suggested")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done")
    assert engine.languages == [Language.DE, Language.PL] and len(translator.calls) == 1
    assert shell.images.language is Language.PL


def test_a_doubtful_reading_can_be_used_anyway(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr, translator: FakeTranslator
) -> None:
    show(Recognition("Hafen", unsure=True))
    assert text(shell, "doubt_title").startswith("Could not tell") and not translator.calls
    click(shell, "doubt_keep")
    assert shell.images.text == "Hafen" and not shell.images.doubt
    assert not shell.images.needs_reading and len(engine.languages) == 1


def test_the_languages_of_an_image_can_be_swapped(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr, translator: FakeTranslator
) -> None:
    show()
    swap = item(shell, "image_swap")
    assert not swap.isEnabled()
    shell.images.close()
    show(Recognition("Hafen", language=Language.PL))
    assert shell.image_result.detected_name == "Polish" and swap.isEnabled()
    click(shell, "image_swap")
    assert shell.images.language is Language.UK
    assert shell.translation.languages[1] is Language.PL
    # The text stays, and nothing is read or sent before the next click.
    QTest.qWait(30)
    assert shell.images.text == "Hafen" and shell.images.needs_reading
    assert len(engine.languages) == 2 and not translator.calls
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    assert engine.languages[-1] is Language.UK
    click(shell, "image_swap")
    assert shell.images.language is Language.PL and shell.image_result.outdated == "language"
    assert len(translator.calls) == 1


def test_a_language_is_trusted_only_for_the_image_it_was_chosen_for(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr
) -> None:
    show(Recognition("Hafen", unsure=True))
    shell.images.read_as("PL")
    finish(shell, qtbot)
    show()
    assert engine.trusted == [False, True, False]


def test_corrections_are_not_lost_to_a_doubtful_reading(
    shell: Shell, qtbot: QtBot, show: Show, engine: FakeOcr
) -> None:
    show()
    shell.images.choose_language("PL")
    engine.answers.append(Recognition("Mosf", unsure=True))
    shell.images.read_text()
    finish(shell, qtbot)
    shell.images.document.setPlainText("my own words")
    click(shell, "doubt_keep")
    assert shell.question and shell.images.text == "my own words"
    shell.answer_question(True, False)
    assert shell.images.text == "Mosf"
