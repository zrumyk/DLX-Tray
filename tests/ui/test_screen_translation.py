"""Translate a region of the screen in its place, from the selection to the closed view."""

import logging
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from threading import Event
from time import monotonic

import pytest
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QScreen
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.ui.conftest import RunShell
from tests.ui.qml_view import item
from tests.ui.test_screen_capture import select, start

from dlx_tray.config import Settings
from dlx_tray.core.models import (
    Formality,
    Language,
    ProviderUnavailableError,
    RateLimitedError,
    TranslationError,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.base import Translator
from dlx_tray.services import ocr
from dlx_tray.services.history import HistoryStore
from dlx_tray.services.ocr import Fragment
from dlx_tray.ui import overlay_window, screen_capture
from dlx_tray.ui.overlay_text import text_font
from dlx_tray.ui.overlay_window import arrange
from dlx_tray.ui.screen_translation import ScreenTranslator
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.workers import TranslationWorker

WORDS = {"Hafen": "Гавань", "Schalter offen": "Віконце чекає"}
TRANSLATION = "\n\n".join(WORDS.values())


class Dictionary(Translator):
    """Answers from a list of words, or fails."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, ...]] = []
        self.errors: list[TranslationError] = []
        self.gate = Event()
        self.gate.set()
        self.detected = Language.DE

    @property
    def name(self) -> str:
        return "DLX"

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
    ) -> list[TranslationResult]:
        self.requests.append(tuple(texts))
        assert self.gate.wait(10)
        if self.errors:
            raise self.errors.pop(0)
        return [TranslationResult(WORDS.get(t, t), self.detected, self.name) for t in texts]


class Desk:
    """The shell with an invented screen, an invented reading and a scripted provider."""

    def __init__(self, shell: Shell, qtbot: QtBot, history: Path) -> None:
        self.shell, self.qtbot = shell, qtbot
        self.provider = Dictionary()
        self.deadline = 0.0
        self.ready = True
        self.busy = False
        self.history = history
        shell.set_screen_translator(
            ScreenTranslator(
                self._worker, lambda: "Starting DLX…", lambda: self.deadline, lambda: self.busy
            )
        )

    def _worker(self, text: str, target: Language) -> TranslationWorker | None:
        if not self.ready:
            return None
        job = TranslationJob(
            translator=self.provider, retry_policy=RetryPolicy(max_attempts=1), request_delay=0
        )
        return TranslationWorker(
            job,
            text,
            Language.AUTO,
            target,
            Formality.DEFAULT,
            lambda: HistoryStore(self.history, 10),
        )

    @property
    def saved(self) -> list[str]:
        """The translations in the history."""
        with closing(connect(self.history)) as connection:
            return [row[0] for row in connection.execute("SELECT target_text FROM history")]

    @property
    def view(self) -> QQuickWindow:
        window = self.shell.screen_translation._views.window
        assert window is not None
        return window

    def part(self, name: str) -> QQuickItem:
        found = self.view.findChild(QQuickItem, name)
        assert found is not None, name
        return found

    def press(self, name: str) -> None:
        QTest.qWait(30)
        target = self.part(name)
        assert target.isVisible() and target.isEnabled(), name
        center = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
        QTest.mouseClick(self.view, Qt.MouseButton.LeftButton, pos=center)

    def capture(self, stage: str = "done") -> None:
        start(self.shell, self.qtbot)
        select(self.shell, (100, 80), (400, 230))
        self.wait_for(stage)

    def wait_for(self, stage: str) -> None:
        self.qtbot.waitUntil(lambda: self.shell.screen_translation.stage == stage)


@pytest.fixture
def desk(shell: Shell, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Desk:
    def grab(screen: QScreen) -> QImage:
        image = QImage(screen.geometry().size(), QImage.Format.Format_RGB32)
        image.fill(QColor("#f0f0f0"))
        painter = QPainter(image)
        painter.setFont(text_font(20, False))
        painter.drawText(120, 120, "Hafen")
        painter.drawText(120, 180, "Schalter offen")
        painter.end()
        return image

    monkeypatch.setattr(screen_capture, "grab", grab)
    monkeypatch.setattr(overlay_window, "animations_enabled", lambda: False)
    read(monkeypatch)
    return Desk(shell, qtbot, tmp_path / "history.sqlite3")


def read(monkeypatch: pytest.MonkeyPatch, *, doubtful: bool = False, empty: bool = False) -> None:
    fragments = [
        Fragment("Hafen", 20, 25, 72, 42, 52, 95),
        Fragment("Schalter offen", 20, 85, 145, 102, 70, 95, doubtful),
    ]
    monkeypatch.setattr(
        ocr, "read_fragments", lambda *_args, **_options: [] if empty else fragments
    )


def test_the_selection_alone_translates_in_place(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    desk.shell.window.hide()
    draft = desk.shell._source_text.toPlainText()

    desk.capture()

    view = desk.shell.screen_translation
    assert sorted(sum(desk.provider.requests, ())) == ["Hafen", "Schalter offen"]
    assert view.text == TRANSLATION
    assert view.message == "German → Ukrainian" and view.tone == "done"
    # The window lies over the region, and the main window stays where it was.
    origin = desk.view.screen().geometry().topLeft()
    region = desk.view.property("pictureArea").toRect().translated(desk.view.position() - origin)
    assert region == QRect(100, 80, 300, 150)
    assert not desk.shell.window.isVisible()
    assert desk.shell._source_text.toPlainText() == draft
    assert desk.saved == [view.text]
    assert "Hafen" not in caplog.text and "Гавань" not in caplog.text

    QTest.keyClick(desk.view, Qt.Key.Key_Escape)
    assert not view.is_active and not desk.shell._pictures.images
    assert not desk.shell.window.isVisible() and not desk.shell.is_closed


def test_original_copy_and_edit(desk: Desk) -> None:
    desk.capture()
    view = desk.shell.screen_translation

    assert desk.view.property("translated")
    QTest.keyClick(desk.view, Qt.Key.Key_Space)
    assert view.original and not desk.view.property("translated")
    desk.press("overlay_original")
    assert not view.original

    desk.press("overlay_copy")
    assert QGuiApplication.clipboard().text() == TRANSLATION
    QGuiApplication.clipboard().clear()
    QTest.keyClick(desk.view, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QGuiApplication.clipboard().text() == TRANSLATION

    desk.press("overlay_edit")
    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "text")
    assert not view.is_active
    assert item(desk.shell, "nav_images").property("checked")
    assert desk.shell.images.text == "Hafen\n\nSchalter offen"
    assert desk.shell.images.picture_size.toTuple() == (300, 150)


def test_a_doubtful_text_is_marked(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    read(monkeypatch, doubtful=True)

    desk.capture()

    view = desk.shell.screen_translation
    assert view.message == "Possible errors" and view.tone == "problem"
    assert [text["doubtful"] for text in view.texts] == [False, True]


def test_escape_stops_every_step(desk: Desk) -> None:
    desk.provider.gate.clear()
    desk.capture("translating")
    view = desk.shell.screen_translation

    # The hook reports the key while another app has the focus.
    desk.shell.cancel_capture()
    assert not view.is_active and not desk.shell._pictures.images

    # The next region does not wait for the answer to the last one.
    begun = monotonic()
    desk.capture("translating")
    assert monotonic() - begun < 5
    desk.provider.gate.set()
    desk.wait_for("done")
    desk.qtbot.waitUntil(lambda: not view._running)
    assert len(desk.saved) == 1


def test_a_new_capture_replaces_the_view(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.capture()
    grab = screen_capture.grab
    covered: list[bool] = []

    def watch(screen: QScreen) -> QImage:
        covered.append(desk.shell.screen_translation.is_active)
        return grab(screen)

    monkeypatch.setattr(screen_capture, "grab", watch)
    desk.shell.capture_from_hotkey()
    desk.qtbot.waitUntil(lambda: desk.shell.capture.is_active)

    assert covered == [False]
    desk.shell.cancel_capture()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ProviderUnavailableError("down"), "DLX is unavailable"),
        (TranslationError("bad"), "The translation failed"),
        (RateLimitedError("slow"), "DLX was rate-limited. Try again."),
    ],
)
def test_an_error_offers_another_try(desk: Desk, error: TranslationError, message: str) -> None:
    desk.provider.errors = [error]
    desk.capture("failed")
    view = desk.shell.screen_translation
    assert view.message == message and view.tone == "problem"

    desk.press("overlay_retry")

    desk.wait_for("done")
    assert view.tone == "done"


def test_a_rate_limit_is_counted_down(desk: Desk) -> None:
    desk.deadline = monotonic() + 40
    desk.provider.errors = [RateLimitedError("slow")]

    desk.capture("failed")

    assert desk.shell.screen_translation.message.startswith("DLX limit, try again in ")


def test_dlx_that_still_starts_is_named(desk: Desk) -> None:
    desk.ready = False
    desk.capture("failed")
    assert desk.shell.screen_translation.message == "Starting DLX…"

    desk.ready = True
    desk.press("overlay_retry")
    desk.wait_for("done")


def test_another_translation_is_waited_for(desk: Desk) -> None:
    desk.busy = True
    desk.capture("failed")
    assert desk.shell.screen_translation.message == "Another translation is running"
    assert not desk.provider.requests

    desk.busy = False
    desk.press("overlay_retry")
    desk.wait_for("done")


def test_a_region_without_text_opens_on_the_page(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    read(monkeypatch, empty=True)
    monkeypatch.setattr(ocr, "recognize", lambda *_a, **_o: ocr.Recognition("Hafen"))
    desk.capture("empty")
    assert desk.shell.screen_translation.message == "No text found"
    assert not desk.provider.requests

    QTest.keyClick(desk.view, Qt.Key.Key_Return)

    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "text")


@pytest.mark.parametrize("error", [ocr.OcrTimeoutError, ocr.OcrUnavailableError, ValueError])
def test_a_failed_reading_is_explained(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def fail(*_args: object, **_options: object) -> list[Fragment]:
        raise error

    monkeypatch.setattr(ocr, "read_fragments", fail)
    desk.capture("empty")

    assert desk.shell.screen_translation.tone == "problem"
    assert not desk.provider.requests


def test_a_text_in_the_target_language_is_named(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(WORDS, "Hafen", "Hafen")
    monkeypatch.setitem(WORDS, "Schalter offen", "Schalter offen")

    desk.capture("same")

    assert "Ukrainian" in desk.shell.screen_translation.message


def test_the_button_of_the_page_keeps_the_review(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "recognize", lambda *_a, **_o: ocr.Recognition("Hafen"))
    desk.shell.capture_screen()
    desk.qtbot.waitUntil(lambda: desk.shell.capture.is_active)
    desk.qtbot.waitUntil(desk.shell.capture.windows[0].isExposed)
    select(desk.shell, (100, 80), (400, 230))

    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "text")

    assert not desk.provider.requests
    assert not desk.shell.screen_translation.is_active


def test_the_app_exits_while_a_view_is_open(desk: Desk) -> None:
    desk.capture()

    desk.shell.exit_application()

    assert desk.shell.is_closed and not desk.shell.screen_translation.is_active


def test_the_appearance_is_animated_only_when_windows_allows_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.capture()
    assert desk.view.property("elapsed") == 260
    desk.shell.cancel_capture()

    monkeypatch.setattr(overlay_window, "animations_enabled", lambda: True)
    desk.capture()
    assert desk.view.property("elapsed") < 260
    desk.qtbot.waitUntil(lambda: desk.view.property("elapsed") == 260)


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize(
    ("area", "side"),
    [
        (QRect(301, 203, 500, 300), "below"),
        (QRect(301, 603, 500, 397), "above"),
        (QRect(0, 0, 1500, 1000), "inside"),
        (QRect(1450, 10, 50, 40), "below"),
    ],
)
def test_the_picture_covers_the_same_pixels(scale: float, area: QRect, side: str) -> None:
    x, y, width, height = area.x(), area.y(), area.width(), area.height()
    area = QRect(*(round(value * scale) for value in (x, y, width, height)))
    screen = QRect(0, 0, 1500, 1000)

    layout = arrange(area, scale, screen)

    first = round(layout.window.x() * scale) + layout.picture.x() * scale
    top = round(layout.window.y() * scale) + layout.picture.y() * scale
    assert (first, top) == pytest.approx((area.x(), area.y()))
    assert layout.picture.width() * scale == pytest.approx(area.width())
    bar = layout.bar.translated(layout.window.topLeft())
    assert screen.contains(bar)
    middle = bar.center().y() * scale
    assert side == (
        "below" if middle > area.bottom() else "above" if middle < area.top() else "inside"
    )


@pytest.mark.parametrize(("mode", "in_place"), [("dlx_only", True), ("official_only", False)])
def test_only_modes_with_dlx_translate_in_place(
    run_shell: RunShell, mode: str, in_place: bool
) -> None:
    def check(shell: Shell) -> None:
        assert (shell.screen_translation.translator is not None) == in_place

    settings = {"dlx_mode": mode, "deeplx_url": "http://127.0.0.1:1", "selection_hotkey": ""}
    run_shell(Settings.model_validate(settings), check)
