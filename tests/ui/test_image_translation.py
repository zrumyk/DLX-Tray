"""Translate the text of an image and show it in the places of the image."""

import logging
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from threading import Event, get_ident
from time import sleep
from typing import Any
from unittest.mock import Mock

import pytest
import respx
from PySide6.QtCore import QRect, Qt, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.core.test_pipeline import FakeTranslator
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.fakes.fake_gemini import gemini_route, translate_all
from tests.ui.conftest import RunShell
from tests.ui.qml_view import choose_file, click, item, open_page, use_ai, write

from dlx_tray import app
from dlx_tray.config import Settings
from dlx_tray.core.models import (
    GlossaryEntry,
    Language,
    ProviderUnavailableError,
    RateLimitedError,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch, RetryPolicy
from dlx_tray.services import ocr
from dlx_tray.services.deeplx_process import DLXProcess
from dlx_tray.services.glossary import Glossary
from dlx_tray.services.history import HistoryStore
from dlx_tray.services.ocr import Fragment, Recognition, TextLine
from dlx_tray.ui import images_page
from dlx_tray.ui.overlay_text import text_font
from dlx_tray.ui.shell import Shell

LINES = {"Hafen": 60, "Schalter offen": 140, "Boote warten": 220}
type Open = Callable[..., None]


def picture(scale: int = 1) -> QImage:
    image = QImage(400 * scale, 300 * scale, QImage.Format.Format_RGB32)
    image.fill(QColor("#f0f0f0"))
    painter = QPainter(image)
    painter.setFont(text_font(20 * scale, False))
    for words, bottom in LINES.items():
        painter.drawText(40 * scale, bottom * scale, words)
    painter.end()
    return image


def recognition(*, without: str = "", scale: int = 1) -> Recognition:
    """What the engine would say about the picture."""
    lines, fragments = [], []
    for words, bottom in LINES.items():
        left, top, right, end = (value * scale for value in (40, bottom - 16, 200, bottom + 4))
        lines.append(TextLine(words, left, top, right, end, "\n\n" if lines else ""))
        if words != without:
            fragments.append(Fragment(words, left, top, right, end, 50 * scale, 95))
    text = "\n\n".join(LINES)
    return Recognition(text, False, tuple(lines), tuple(fragments))


@pytest.fixture
def translator(shell: Shell, tmp_path: Path) -> FakeTranslator:
    fake = FakeTranslator()
    shell.set_dlx_connection(
        "DLX ready",
        TranslationJob(translator=fake, request_delay=0, retry_policy=RetryPolicy(max_attempts=1)),
    )
    shell.set_history(tmp_path / "history.sqlite3", enabled=True, limit=5)
    return fake


@pytest.fixture
def show(shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> Open:
    def show(answer: Recognition | None = None, image: QImage | None = None) -> None:
        monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: answer or recognition())
        open_page(shell, "images")
        shell.images.open_image(image or picture())
        read(shell, qtbot)

    return show


def read(shell: Shell, qtbot: QtBot) -> None:
    """Show the text beside the opened image."""
    qtbot.waitUntil(lambda: shell.images.stage == "ready")
    shell.images.read_text()
    qtbot.waitUntil(lambda: shell.images.stage == "text")
    QTest.qWait(60)


def translate(shell: Shell, qtbot: QtBot) -> None:
    # The buttons of another step can still stand in its place.
    QTest.qWait(50)
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    # The buttons get their places with the next frames.
    QTest.qWait(100)


def text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def row(bottom: int) -> QRect:
    return QRect(20, bottom - 25, 360, 40)


def test_each_translation_stands_in_its_place(
    shell: Shell,
    qtbot: QtBot,
    show: Open,
    translator: FakeTranslator,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    show()
    original = picture()
    translate(shell, qtbot)

    drawn = shell._pictures.images["page-translated"]
    assert drawn.size() == original.size()
    for bottom in LINES.values():
        assert drawn.copy(row(bottom)) != original.copy(row(bottom)).convertToFormat(drawn.format())
    # Between them nothing has changed.
    assert drawn.copy(0, 80, 400, 20) == original.copy(0, 80, 400, 20)
    assert text(shell, "image_result_text") == "HAFEN\n\nSCHALTER OFFEN\n\nBOOTE WARTEN"
    assert not text(shell, "image_state")
    preview = item(shell, "image_preview")
    assert "page-translated" in preview.property("source").toString()
    click(shell, "image_original")
    assert "page-translated" not in preview.property("source").toString()
    assert text(shell, "image_original") == "Show translation"
    click(shell, "image_original")
    assert "page-translated" in preview.property("source").toString()
    click(shell, "image_copy")
    assert QGuiApplication.clipboard().text() == text(shell, "image_result_text")
    (entry,) = HistoryStore(tmp_path / "history.sqlite3", 5).list()
    assert entry.source_text == "\n\n".join(LINES) and entry.file_name is None
    assert "Hafen" not in caplog.text and "HAFEN" not in caplog.text


def test_corrected_deleted_and_added_paragraphs(
    shell: Shell,
    qtbot: QtBot,
    show: Open,
    translator: FakeTranslator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn: list[tuple[str, str]] = []
    from dlx_tray.ui import overlay_text

    draw = overlay_text.draw_translations

    def record(preview, pixels, places, texts, label, scale, erased=()):
        drawn.extend((place.text, words) for place, words in zip(places, texts, strict=True))
        return draw(preview, pixels, places, texts, label, scale, erased)

    monkeypatch.setattr(overlay_text, "draw_translations", record)
    show()
    original = picture()
    document = shell.images.document
    document.setPlainText("Hafen!\n\nnew one\n\nBoote warten")
    translate(shell, qtbot)
    assert [call[0][0] for call in translator.calls] == ["Hafen!", "new one", "Boote warten"]
    assert ("Boote warten", "BOOTE WARTEN") in drawn and drawn[0][0] == "Hafen"

    shell.image_result.back()
    QTest.qWait(50)
    assert shell.images.text == "Hafen!\n\nnew one\n\nBoote warten"
    # Undo and delete the second paragraph alone.
    document.setPlainText("Hafen\n\nSchalter offen\n\nBoote warten")
    document.setPlainText("Hafen\n\nBoote warten")
    drawn.clear()
    translate(shell, qtbot)
    assert drawn == [("Hafen", "HAFEN"), ("Boote warten", "BOOTE WARTEN")]
    picture_now = shell._pictures.images["page-translated"]
    assert picture_now.copy(row(140)) == original.copy(row(140))
    assert not text(shell, "image_state")


def test_a_large_image_is_drawn_in_the_size_of_the_preview(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    show(recognition(scale=8), picture(8))
    translate(shell, qtbot)
    drawn = shell._pictures.images["page-translated"]
    assert max(drawn.width(), drawn.height()) == 2000
    plain = shell._pictures.images["page"]
    scaled = QRect(100, 5 * 60 - 125, 1800, 200)
    assert drawn.copy(scaled) != plain.copy(scaled)
    assert drawn.copy(100, 400, 1800, 100) == plain.copy(100, 400, 1800, 100)


@pytest.mark.parametrize(
    ("answer", "note", "has_picture"),
    [
        (Recognition("Hafen\n\nTor"), "Could not find the places", False),
        (recognition(without="Schalter offen"), "Some of the text has no place", True),
    ],
)
def test_missing_places_are_explained(
    shell: Shell,
    qtbot: QtBot,
    show: Open,
    translator: FakeTranslator,
    answer: Recognition,
    note: str,
    has_picture: bool,
) -> None:
    show(answer)
    translate(shell, qtbot)
    assert note in shell.image_result.note and note in text(shell, "image_state")
    assert item(shell, "image_save").isEnabled() is has_picture
    assert item(shell, "image_original").isVisible() is has_picture
    assert text(shell, "image_result_text") == answer.text.upper()


def test_a_drawing_that_fails_leaves_the_text(
    shell: Shell,
    qtbot: QtBot,
    show: Open,
    translator: FakeTranslator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dlx_tray.ui import overlay_text

    show()
    monkeypatch.setattr(overlay_text, "draw_translations", lambda *_args: 1 / 0)
    translate(shell, qtbot)
    assert "Could not draw" in shell.image_result.note and not shell.image_result.has_picture


def test_escape_goes_one_step_back(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    show()
    entries = (GlossaryEntry("Hafen", "порт"), GlossaryEntry("Boote", "човни"))
    shell.glossary.use((Glossary("G", Language.AUTO, Language.UK, id=1), entries))
    translate(shell, qtbot)
    assert text(shell, "image_hint_text").startswith("The glossary suggests")
    click(shell, "image_hint_show")
    QTest.qWait(30)
    assert text(shell, "image_hint_show") == "Hide"
    escape = Qt.Key.Key_Escape
    QTest.keyClick(shell.window, escape)
    assert text(shell, "image_hint_show") == "Show" and shell.image_result.stage == "done"
    # Ctrl+Enter has nothing to do here.
    QTest.keyClick(shell.window, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert len(translator.calls) == 3
    QTest.keyClick(shell.window, escape)
    assert not item(shell, "image_text_panel").isVisible()
    assert shell.image_result.stage == "done"
    QTest.keyClick(shell.window, escape)
    assert not shell.image_result.stage and shell.images.stage == "text"
    assert "page-translated" not in shell._pictures.images
    QTest.qWait(30)
    assert item(shell, "image_translate").hasActiveFocus()
    QTest.keyClick(shell.window, escape)
    assert shell.images.stage == "empty" and not shell._pictures.images


def test_a_running_translation_can_be_left(
    shell: Shell, qtbot: QtBot, show: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, started = Event(), Event()

    class Slow(FakeTranslator):
        def translate(self, *args, **options):
            started.set()
            assert gate.wait(10)
            return super().translate(*args, **options)

    slow = Slow()
    shell.set_dlx_connection("DLX ready", TranslationJob(translator=slow, request_delay=0))
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(started.is_set)
    QTest.qWait(30)
    assert shell.image_result.stage == "translating"
    assert item(shell, "image_progress").isVisible()
    # The text on its way cannot be changed.
    item(shell, "image_text").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_X)
    assert shell.images.text == "\n\n".join(LINES)
    click(shell, "image_cancel")
    assert not shell.image_result.stage and shell.images.stage == "text"
    # The next one waits for the end of the request that was sent.
    assert not item(shell, "image_translate").isEnabled()
    gate.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.image_result.stage and not shell.image_result.has_picture
    translate(shell, qtbot)

    # Another image drops the result, and its late answer stays unseen.
    gate.clear()
    shell.image_result.back()
    QTest.qWait(50)
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.image_result.stage == "translating")
    shell.images.open_image(picture())
    gate.set()
    qtbot.waitUntil(lambda: not shell.is_busy and shell.images.stage == "ready")
    assert not shell.image_result.stage


def test_an_error_uses_the_usual_question(
    shell: Shell, qtbot: QtBot, show: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken(FakeTranslator):
        def translate(self, *args, **options):
            raise ProviderUnavailableError("down")

    write(shell, "draft")
    shell.set_dlx_connection(
        "DLX ready",
        TranslationJob(
            translator=Broken(), request_delay=0, retry_policy=RetryPolicy(max_attempts=1)
        ),
    )
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: bool(shell.failure))
    shell.answer_failure("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.image_result.stage and shell.images.text == "\n\n".join(LINES)
    assert shell._source_text.toPlainText() == "draft"


def test_the_progress_reaches_the_interface_in_its_own_thread(
    shell: Shell,
    qtbot: QtBot,
    show: Open,
    translator: FakeTranslator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[int] = []
    report = shell.operations.report

    def record(value: int, maximum: int, text: str) -> None:
        threads.append(get_ident())
        report(value, maximum, text)

    monkeypatch.setattr(shell.operations, "report", record)
    show()
    translate(shell, qtbot)
    assert threads and set(threads) == {get_ident()}


def test_no_file_is_written_and_the_source_stays(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator, tmp_path: Path
) -> None:
    show()
    source = tmp_path / "notice.png"
    assert picture().save(str(source))
    digest = sha256(source.read_bytes()).hexdigest()
    shell.set_history(tmp_path / "history.sqlite3", enabled=False, limit=5)
    before = {path.name for path in tmp_path.iterdir()}
    shell.images.open_file(source)
    read(shell, qtbot)
    translate(shell, qtbot)
    assert shell.image_result.has_picture
    assert {path.name for path in tmp_path.iterdir()} == before
    assert sha256(source.read_bytes()).hexdigest() == digest


def test_the_app_ends_during_the_drawing(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: bool(shell.image_result._running) or shell.image_result.stage == "done")
    shell.stop_translation()
    assert not shell.image_result.stage


@pytest.mark.parametrize("size", [(640, 480), (1100, 700), (1500, 700)])
def test_the_buttons_of_the_result_fit(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator, size: tuple[int, int]
) -> None:
    show()
    translate(shell, qtbot)
    shell.window.resize(*size)
    QTest.qWait(80)
    click(shell, "image_hide_text")
    shell.translation.choose_target("PT-BR")
    QTest.qWait(30)
    names = ("image_text_button", "image_copy", "image_save", "image_translate")
    buttons: list[QQuickItem] = [item(shell, name) for name in names]
    edges = [button.mapToScene(button.boundingRect().topLeft()).x() for button in buttons]
    assert edges == sorted(edges) and edges[-1] + buttons[-1].width() <= size[0]
    assert all(
        left + button.width() <= right
        for left, button, right in zip(edges, buttons, edges[1:], strict=False)
    )


def test_joined_paragraphs_are_sent_as_one(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    show()
    original = picture()
    shell.images.document.setPlainText("Hafen Schalter offen\n\nBoote warten")
    translate(shell, qtbot)
    assert [call[0][0] for call in translator.calls] == ["Hafen Schalter offen", "Boote warten"]
    drawn = shell._pictures.images["page-translated"]
    # The old text of the second one is gone, because it stands in the first one now.
    assert drawn.copy(row(140)) != original.copy(row(140)).convertToFormat(drawn.format())


def test_a_transparent_background_becomes_white(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    image = QImage(400, 300, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setFont(text_font(20, False))
    painter.setPen(QColor("black"))
    for words, bottom in LINES.items():
        painter.drawText(40, bottom, words)
    painter.end()
    show(image=image)
    translate(shell, qtbot)
    drawn = shell._pictures.images["page-translated"]
    assert drawn.pixelColor(5, 5) == QColor("white")
    area = drawn.copy(row(60))
    colours = {area.pixelColor(x, y).lightness() for x in range(360) for y in range(40)}
    assert min(colours) < 80 and max(colours) == 255


def test_the_text_page_gets_everything_about_the_translation(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    write(shell, "older")
    entries = (GlossaryEntry("Hafen", "порт"),)
    shell.glossary.use((Glossary("G", Language.AUTO, Language.UK, id=1), entries))
    show()
    translate(shell, qtbot)
    click(shell, "image_open_text")
    QTest.qWait(50)
    controller = shell.translation
    assert controller.is_current and controller.detected_source is Language.EN
    assert controller.can_swap and shell._text_hint.text
    # Images names no service, the text does.
    assert controller.provider_text
    controller.source_document.undo()
    assert controller.source_document.toPlainText() == "older"


def test_a_skipped_part_is_not_a_finished_translation(
    shell: Shell, qtbot: QtBot, show: Open
) -> None:
    broken = FakeTranslator(ProviderUnavailableError("down"))
    shell.set_dlx_connection(
        "DLX ready",
        TranslationJob(
            translator=broken, request_delay=0, retry_policy=RetryPolicy(max_attempts=1)
        ),
    )
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: bool(shell.failure))
    shell.answer_failure("skip")
    qtbot.waitUntil(lambda: shell.image_result.stage == "done" and not shell.is_busy)
    QTest.qWait(100)
    assert text(shell, "image_result_text").startswith("Hafen\n\nSCHALTER")
    click(shell, "image_open_text")
    assert not shell.translation.is_current and shell.translation.savable is None


def test_an_answer_that_comes_at_once_is_shown(
    shell: Shell,
    qtbot: QtBot,
    show: Open,
    translator: FakeTranslator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = shell.operations.start

    def slowly(*args: Any, **options: Any) -> None:
        start(*args, **options)
        sleep(0.1)

    monkeypatch.setattr(shell.operations, "start", slowly)
    show()
    translate(shell, qtbot)
    assert shell.image_result.has_picture


def test_a_problem_with_the_places_keeps_the_text(
    shell: Shell, show: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(images_page, "combine", lambda *_args: 1 / 0)
    show()
    assert shell.images.text == "\n\n".join(LINES) and not shell.images.places


def test_the_text_page_keeps_the_name_of_its_provider(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    shell.translation._show_provider("Older")
    show()
    translate(shell, qtbot)
    assert shell.translation.provider == "Older"
    click(shell, "image_open_text")
    QTest.qWait(50)
    assert shell.translation.provider == translator.name


def test_the_text_page_drops_a_text_that_is_still_loading(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    show()
    translate(shell, qtbot)
    controller = shell.translation
    controller.replace_text(controller.source_document, "Draft of a long text.\n" * 60_000)
    assert controller.is_loading
    shell.open_image_text()
    qtbot.waitUntil(lambda: not controller.is_loading)
    assert controller.source_document.toPlainText() == "\n\n".join(LINES)


@pytest.mark.parametrize("mode", ["official_only", "dlx_with_deepl_fallback"])
def test_the_modes_with_the_official_api(
    run_shell: RunShell,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    fake_dlx: FakeDLXFactory,
    vault: Mock,
    mode: str,
) -> None:
    vault.get_password.return_value = "test-key:fx"
    official = Mock(spec=app.DeepLOfficialTranslator)
    official.name = "deepl"
    sent: list[str] = []

    def answer(texts: list[str], *_args: object, dispatch: RequestDispatch) -> list[Any]:
        dispatch.on_start()
        sent.extend(texts)
        return [TranslationResult(words.upper(), Language.EN, "deepl") for words in texts]

    official.translate.side_effect = answer
    monkeypatch.setattr(app, "DeepLOfficialTranslator", Mock(return_value=official))
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: recognition())

    def check(shell: Shell) -> None:
        qtbot.waitUntil(lambda: shell.translation.can_start)
        open_page(shell, "images")
        shell.images.open_image(picture())
        read(shell, qtbot)
        assert not sent
        translate(shell, qtbot)
        assert shell.image_result.has_picture and not shell.failure
        assert text(shell, "image_result_text") == "\n\n".join(LINES).upper()

    with fake_dlx(["429"]) as server:
        monkeypatch.setenv("DLX_DEEPLX_URL", server.url)
        monkeypatch.setenv("DLX_DEEPLX_TOKEN", server.token)
        run_shell(Settings.model_validate({"dlx_mode": mode, "selection_hotkey": ""}), check)
    assert "\n\n".join(sent) == "\n\n".join(LINES)


def test_the_translated_image_is_saved_in_full_size(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator, tmp_path: Path
) -> None:
    source = tmp_path / "harbour.jpg"
    assert picture(8).save(str(source), quality=95)
    show(recognition(scale=8), picture(8))
    shell.images.open_file(source)
    read(shell, qtbot)
    assert not item(shell, "image_save").isVisible()
    translate(shell, qtbot)
    assert shell.suggested_image_url().fileName() == "harbour-translated.jpg"
    assert shell.image_filters()[0] == "JPG image (*.jpg *.jpeg)"

    def save(path: Path) -> None:
        choose_file(shell, "image_save_dialog", path)
        if shell.question:
            click(shell, "question_accept")
        qtbot.waitUntil(lambda: not shell.image_result.is_saving)

    save(tmp_path / "out.png")
    saved, original = QImage(str(tmp_path / "out.png")), picture(8)
    assert shell.status.text == "Translated image saved."
    assert saved.size() == original.size() == shell.images.picture_size
    # The letters stand where the page shows them, and have all pixels.
    small = shell._pictures.images["page-translated"]
    area = QRect(20 * 8, 35 * 8, 360 * 8, 40 * 8)
    shown = small.copy(QRect(*(value * 5 for value in (20, 35, 360, 40))))
    reduced = saved.copy(area).scaled(shown.size(), mode=Qt.TransformationMode.SmoothTransformation)
    difference = [
        abs(shown.pixelColor(x, y).lightness() - reduced.pixelColor(x, y).lightness())
        for x in range(0, shown.width(), 5)
        for y in range(0, shown.height(), 5)
    ]
    assert sum(difference) / len(difference) < 6
    assert saved.copy(100, 90 * 8, 3000, 100) != original.copy(area.adjusted(0, 0, -80, 0))

    taken = tmp_path / "taken.jpg"
    taken.write_bytes(b"old")
    shell.save_image(QUrl.fromLocalFile(str(tmp_path / "taken")), 0)
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    assert "taken.jpg" in text(shell, "question_text")
    click(shell, "question_cancel")
    assert taken.read_bytes() == b"old"
    save(tmp_path / "missing" / "x.png")
    assert "Could not save the image" in shell.status.text


def test_what_changed_after_the_translation_is_named(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator
) -> None:
    show()
    shell.images.choose_language("EN")
    translate(shell, qtbot)
    result = shell.image_result
    assert not result.outdated
    shell.images.document.setPlainText("Hafen!\n\nSchalter offen\n\nBoote warten")
    assert text(shell, "image_state") == "The text was corrected. This is the last translation."
    assert result.has_picture and item(shell, "image_translate").isVisible()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: len(translator.calls) == 6 and not shell.is_busy)
    qtbot.waitUntil(lambda: result.stage == "done")
    QTest.qWait(50)
    assert text(shell, "image_result_text").startswith("HAFEN!") and not result.outdated

    entries = (GlossaryEntry("Hafen", "порт"),)
    calls = len(translator.calls)
    shell.glossary.use((Glossary("G", Language.EN, Language.UK, id=1), entries))
    qtbot.waitUntil(lambda: bool(result.hint.text))
    QTest.qWait(50)
    # This service gets no terms, so only the hint is new.
    assert len(translator.calls) == calls and not shell._image_term_changes.differs
    shell.glossary.set_paused(True)
    qtbot.waitUntil(lambda: not result.hint.text)


def test_a_known_text_is_shown_at_once(
    shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "recognize", Mock(side_effect=AssertionError))
    shell._edit_screen_text(picture(), recognition())
    qtbot.waitUntil(lambda: shell.images.stage == "text")
    QTest.qWait(50)
    assert item(shell, "image_text_panel").isVisible()
    assert shell.images.text == "\n\n".join(LINES)


def test_the_filter_of_the_dialog_chooses_the_kind(
    shell: Shell, qtbot: QtBot, show: Open, translator: FakeTranslator, tmp_path: Path
) -> None:
    show()
    translate(shell, qtbot)
    for name, index, expected in (
        ("a.png", 0, "a.png"),
        ("b.png", 1, "b.jpg"),
        ("c.jpeg", 0, "c.jpeg"),
        ("d", 1, "d.jpg"),
        ("e.v2", 0, "e.v2.png"),
    ):
        shell.save_image(QUrl.fromLocalFile(str(tmp_path / name)), index)
        qtbot.waitUntil(lambda: not shell.image_result.is_saving)
        assert (tmp_path / expected).is_file(), name
    assert (tmp_path / "b.jpg").read_bytes()[:2] == b"\xff\xd8"
    # A picture that is gone cannot be saved, and the user hears it.
    shell.image_result.back()
    shell.save_image(QUrl.fromLocalFile(str(tmp_path / "x.png")), 0)
    assert "Could not save the image" in shell.status.text


@pytest.mark.parametrize("key", ["paid-fixture", ""])
def test_images_use_dlx_while_ai_is_on(
    key: str,
    run_shell: RunShell,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock: respx.MockRouter,
) -> None:
    """The switch of the Text and the Files page costs no money on this one."""
    gemini = gemini_route(respx_mock, "translate").mock(side_effect=translate_all)
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: recognition())

    def check(shell: Shell) -> None:
        use_ai(shell)
        qtbot.waitUntil(lambda: shell._selection_status == "DLX ready")
        write(shell, "Draft")
        open_page(shell, "images")
        assert shell.translation.connection_status == "DLX ready"
        shell.images.open_image(picture())
        read(shell, qtbot)
        translate(shell, qtbot)
        assert shell.image_result.result is not None
        assert shell.image_result.result[0].provider == "dlx"
        # The text goes on with AI, and nothing was sent for it.
        open_page(shell, "text")
        assert shell.ai_mode and not shell.automatic.available
        status = "AI is ready" if key else "Add a Gemini key in Settings"
        assert shell.translation.connection_status == status

    sent: list[str] = []

    def answer(texts: list[str], step: str) -> str:
        sent.extend(texts)
        return step

    with fake_dlx([]) as server:
        server.on_request = answer
        respx_mock.post(f"{server.url}/translate").pass_through()
        process = Mock(spec=DLXProcess, base_url=server.url, token=server.token)
        monkeypatch.setattr(app, "DLXProcess", Mock(return_value=process))
        run_shell(
            Settings.model_validate({"gemini_paid_key": key, "translate_while_typing": True}), check
        )
    assert sorted(sent) == sorted(LINES) and not gemini.called


def _two_services(shell: Shell, dlx: FakeTranslator) -> None:
    """Connect the pages like app.py: AI for Text and Files, DLX for Images."""
    retry = RetryPolicy(max_attempts=1)
    jobs = {
        True: TranslationJob(translator=Mock(), retry_policy=retry),
        False: TranslationJob(translator=dlx, request_delay=0, retry_policy=retry),
    }

    def connect() -> None:
        shell.set_dlx_connection(
            "AI is ready" if shell.ai_mode else "DLX ready",
            jobs[shell.ai_mode],
            can_add_api_key=not shell.ai_mode,
            select_job=lambda _options, ai: jobs[ai],
        )

    shell.mode_changed.connect(connect)
    shell.tools.set_ai_mode(True)


def test_another_page_leaves_the_running_translation_and_its_status(
    shell: Shell, qtbot: QtBot, show: Open
) -> None:
    release = Event()

    class Slow(FakeTranslator):
        def translate(self, *args, **options):
            assert release.wait(10)
            return super().translate(*args, **options)

    _two_services(shell, Slow())
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: shell.is_busy)
    open_page(shell, "text")
    assert shell.ai_mode and shell.status.text == "DLX ready"
    release.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.translation.shown_status == "AI is ready"
    open_page(shell, "images")
    assert shell.image_result.stage == "done"
    # AI has other glossaries, so it does not offer to translate the text of DLX again.
    shell.open_image_text()
    QTest.qWait(50)
    assert shell.ai_mode and shell._shown_text() is None


def test_a_limit_of_dlx_belongs_to_the_pages_with_dlx(
    shell: Shell, qtbot: QtBot, show: Open
) -> None:
    class Limited(FakeTranslator):
        name = "dlx"

        def translate(self, *args, **options):
            raise RateLimitedError("limited", 0)

    _two_services(shell, Limited())
    show()
    click(shell, "image_translate")
    qtbot.waitUntil(lambda: bool(shell.failure))
    shell.answer_failure("cancel")
    # The user is quicker than the end of the worker.
    shell.show_file(False)
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.status.text == "AI is ready" and not shell.status.key_offered
    shell.show_neither()
    assert shell.status.text == "DLX rate limit reached." and shell.status.key_offered
