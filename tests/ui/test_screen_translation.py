"""Translate a region of the screen in its place, from the selection to the closed view."""

import logging
from collections.abc import Sequence
from contextlib import closing
from itertools import combinations
from pathlib import Path
from sqlite3 import connect
from threading import Event
from time import monotonic
from typing import Any
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QPainter, QScreen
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
from dlx_tray.ui import motion, screen_capture
from dlx_tray.ui.overlay_text import text_font
from dlx_tray.ui.overlay_window import arrange
from dlx_tray.ui.screen_capture import LastRegion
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

    def _worker(self, text: str, source: Language, target: Language) -> TranslationWorker | None:
        if not self.ready:
            return None
        job = TranslationJob(
            translator=self.provider, retry_policy=RetryPolicy(max_attempts=1), request_delay=0
        )
        return TranslationWorker(
            job,
            text,
            source,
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
        view = self.shell.screen_translation
        self.qtbot.waitUntil(lambda: view.is_active and view.stage == stage)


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
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    read(monkeypatch)
    return Desk(shell, qtbot, tmp_path / "history.sqlite3")


def read(monkeypatch: pytest.MonkeyPatch, *, doubtful: bool = False, empty: bool = False) -> None:
    fragments = [
        Fragment("Hafen", 20, 25, 72, 42, 52, 95),
        Fragment("Schalter offen", 20, 85, 145, 102, 70, 95, doubtful),
    ]
    found = ocr.Recognition("", fragments=() if empty else tuple(fragments))
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: found)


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
    desk.capture("empty")
    monkeypatch.setattr(ocr, "recognize", lambda *_a, **_o: ocr.Recognition("Hafen"))
    assert desk.shell.screen_translation.message == "No text found"
    assert not desk.provider.requests

    QTest.keyClick(desk.view, Qt.Key.Key_Return)

    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "text")


@pytest.mark.parametrize("error", [ocr.OcrTimeoutError, ocr.OcrUnavailableError, ValueError])
def test_a_failed_reading_is_explained(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def fail(*_args: object, **_options: object) -> ocr.Recognition:
        raise error

    monkeypatch.setattr(ocr, "recognize", fail)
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

    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "ready")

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

    monkeypatch.setattr(motion, "animations_enabled", lambda: True)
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


def _press(
    window: QQuickWindow, scan_code: int, key: int, text: str, *, control: bool = False
) -> None:
    """Press a key as Windows reports it in a Ukrainian layout."""
    modifier = Qt.KeyboardModifier.ControlModifier if control else Qt.KeyboardModifier.NoModifier
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        event = QKeyEvent(kind, key, modifier, scan_code, 0, 0, text)
        QGuiApplication.sendEvent(window, event)


KEY_R = 0x13, 0x41A, "к"
KEY_L = 0x26, 0x414, "д"


def _count_readings(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    read_again = ocr.recognize
    readings: list[int] = []

    def count(*args: Any, **options: Any) -> ocr.Recognition:
        readings.append(args[0].width)
        return read_again(*args, **options)

    monkeypatch.setattr(ocr, "recognize", count)
    return readings


def test_another_language_translates_the_same_text(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    readings = _count_readings(monkeypatch)
    chosen: list[Language] = []
    view = desk.shell.screen_translation
    view.target_chosen.connect(chosen.append)
    desk.capture()
    assert view.target_code == "UK" and view.source_name == "German" and not view.status
    drawing = view.drawing

    monkeypatch.setitem(WORDS, "Hafen", "Harbor")
    monkeypatch.setitem(WORDS, "Schalter offen", "Counter open")
    desk.provider.gate.clear()
    desk.press("overlay_language")
    assert view.choosing and desk.part("overlay_languages").isVisible()
    # The list has a place of its own in the window.
    choices = desk.part("overlay_languages")
    middle = choices.mapToScene(QPointF(choices.width() / 2, choices.height() / 2)).toPoint()
    assert desk.view.mask().contains(middle)
    view.choose_target("EN-US")
    assert not view.choosing and not desk.view.mask().contains(middle)
    # The old translation stays and can be used until the new one arrives.
    desk.wait_for("translating")
    assert desk.view.property("translated") and view.text == TRANSLATION and view.can_copy
    desk.press("overlay_original")
    assert view.original
    desk.provider.gate.set()
    desk.wait_for("done")
    assert view.text == "Harbor\n\nCounter open" and not view.original
    assert view.message == "German → English (American)" and view.drawing > drawing
    assert len(readings) == 1 and chosen == [Language.EN_US]
    # The Text page keeps its language, the next region does not.
    assert desk.shell.selected_languages[1] is Language.UK
    view.dismiss()
    desk.capture()
    assert view.target_code == "EN-US"


def test_a_failed_language_keeps_the_old_translation(desk: Desk) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    desk.provider.errors = [ProviderUnavailableError("down")]
    view.choose_target("PL")
    desk.wait_for("failed")
    assert view.message == "DLX is unavailable" and view.target_code == "PL"
    assert desk.view.property("translated") and view.text == TRANSLATION
    desk.press("overlay_copy")
    assert QGuiApplication.clipboard().text() == TRANSLATION
    assert not desk.part("overlay_repeat").isVisible()
    desk.press("overlay_retry")
    desk.wait_for("done")
    assert view.message == "German → Polish"
    # Two quick choices leave only the last one.
    desk.provider.gate.clear()
    view.choose_target("FR")
    desk.wait_for("translating")
    view.choose_target("CS")
    desk.provider.gate.set()
    desk.wait_for("done")
    assert view.target_code == "CS" and view.message == "German → Czech"


def test_the_language_can_be_chosen_while_the_text_is_read(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Event()
    fragments = ocr.recognize

    def wait(*args: Any, **options: Any) -> ocr.Recognition:
        assert gate.wait(10)
        return fragments(*args, **options)

    monkeypatch.setattr(ocr, "recognize", wait)
    desk.capture("reading")
    view = desk.shell.screen_translation
    view.choose_target("PL")
    assert not desk.provider.requests and view.stage == "reading"
    gate.set()
    desk.wait_for("done")
    assert view.message == "German → Polish" and len(desk.provider.requests) == 2


def test_the_text_can_be_in_the_new_language(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    for word in tuple(WORDS):
        monkeypatch.setitem(WORDS, word, word)
    view.choose_target("DE")
    desk.wait_for("same")
    assert not view.translated and view.text == "Hafen\n\nSchalter offen"


def test_keys_of_the_language_list(desk: Desk) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    _press(desk.view, *KEY_L, control=True)
    assert not view.choosing
    _press(desk.view, *KEY_L)
    assert view.choosing
    items = desk.part("overlay_language_list")
    assert items.hasActiveFocus()
    codes = [language["code"] for language in view.languages]
    place = codes.index("UK")
    assert items.property("currentIndex") == place
    # The keys of the view belong to the list now.
    _press(desk.view, *KEY_R)
    QTest.keyClick(desk.view, Qt.Key.Key_Up)
    assert view.is_active and view.choosing and not view.original
    # The hook reports Escape, also while another app has the focus.
    desk.shell.escape_pressed()
    assert view.is_active and not view.choosing
    _press(desk.view, *KEY_L)
    QTest.keyClick(desk.view, Qt.Key.Key_Escape)
    assert view.is_active and not view.choosing
    _press(desk.view, *KEY_L)
    QTest.keyClick(desk.view, Qt.Key.Key_Home)
    QTest.keyClick(desk.view, Qt.Key.Key_Down)
    QTest.keyClick(desk.view, Qt.Key.Key_Return)
    desk.wait_for("done")
    assert view.target_code == codes[1]
    desk.shell.escape_pressed()
    assert not view.is_active


def test_r_reads_the_same_region_again(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    readings = _count_readings(monkeypatch)
    desk.capture()
    view = desk.shell.screen_translation
    seen: list[bool] = []
    grab = screen_capture.grab

    def record(screen: QScreen) -> QImage:
        seen.append(view.is_active)
        return grab(screen)

    monkeypatch.setattr(screen_capture, "grab", record)
    _press(desk.view, *KEY_R, control=True)
    assert view.is_active and len(readings) == 1
    _press(desk.view, *KEY_R)
    # The old translation is gone before the new picture is taken.
    assert not view.is_active and desk.shell.dialog_open
    desk.wait_for("done")
    assert seen == [False] and readings == [300, 300]
    assert not desk.shell.capture.is_active and not desk.shell.dialog_open
    region = desk.view.property("pictureArea").toRect().translated(desk.view.position())
    assert region.size().toTuple() == (300, 150)
    assert view.text == TRANSLATION

    # Escape before the picture is taken ends it.
    desk.press("overlay_repeat")
    desk.shell.escape_pressed()
    QTest.qWait(250)
    assert not view.is_active and len(seen) == 1 and not desk.shell.dialog_open


def test_r_pressed_many_times_does_not_pile_up(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.capture()
    readings = _count_readings(monkeypatch)
    view = desk.shell.screen_translation
    for _ in range(5):
        view.repeat()
    desk.wait_for("done")
    assert len(readings) == 1


def test_a_changed_monitor_is_named(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    monkeypatch.setattr(LastRegion, "screen", lambda _region: None)
    _press(desk.view, *KEY_R)
    assert view.is_active and view.text == TRANSLATION and desk.view.property("translated")
    assert view.message == "The monitor has changed. Select the area again."
    assert view.tone == "problem" and view.status == view.message
    desk.press("overlay_original")
    assert view.message == "Original"
    view.dismiss()
    # During a selection the hint says it, and the selection goes on.
    start(desk.shell, desk.qtbot)
    capture = desk.shell.capture
    assert "R the last area" in capture.hint
    _press(capture.windows[0], *KEY_R)
    assert capture.is_active and capture.lost_monitor and "gone or has changed" in capture.hint
    select(desk.shell, (100, 80), (400, 230))
    desk.wait_for("done")


@pytest.mark.parametrize("way", ["window", "hook"])
def test_r_takes_the_last_region_during_a_selection(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    readings = _count_readings(monkeypatch)
    capture = desk.shell.capture
    start(desk.shell, desk.qtbot)
    assert "last area" not in capture.hint
    _press(capture.windows[0], *KEY_R)
    capture.select_last()
    assert capture.is_active
    select(desk.shell, (100, 80), (400, 230))
    desk.wait_for("done")
    desk.shell.screen_translation.dismiss()
    start(desk.shell, desk.qtbot)
    if way == "window":
        _press(capture.windows[0], *KEY_R)
    else:
        capture.select_last()
    assert not capture.is_active
    desk.wait_for("done")
    assert readings == [300, 300]


def test_the_button_of_the_page_reviews_the_last_region(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.capture()
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: ocr.Recognition("Hafen"))
    desk.shell.capture_screen()
    desk.qtbot.waitUntil(lambda: desk.shell.capture.is_active)
    desk.shell.capture.select_last()
    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "ready")
    assert desk.shell.images.picture_size.toTuple() == (300, 150)
    assert not desk.shell.screen_translation.is_active


@pytest.mark.parametrize("width", [560, 1400])
def test_labels_go_when_they_do_not_fit(desk: Desk, width: int) -> None:
    desk.capture()
    desk.view.setProperty("barArea", QRectF(0, 160, width, 46))
    QTest.qWait(30)
    bar, language = desk.part("overlay_bar"), desk.part("overlay_language")
    assert bar.width() <= width
    assert bool(desk.part("overlay_copy").property("text")) is (width == 1400)
    assert language.property("text") == ("Ukrainian" if width == 1400 else "UK")
    assert desk.part("overlay_source").property("text") == ("German" if width == 1400 else "DE")
    last = desk.part("overlay_close")
    assert last.mapToItem(bar, QPointF(last.width(), 0)).x() <= bar.width()


@pytest.mark.parametrize("top", [0, 300, 700])
def test_the_language_list_has_room(top: int) -> None:
    screen = QRect(0, 0, 1000, 1000)
    layout = arrange(QRect(100, top, 300, 200), 1.0, screen)
    choices = layout.choices.translated(layout.window.topLeft())
    bar = layout.bar.translated(layout.window.topLeft())
    assert screen.contains(choices) and choices.height() == 300 and not choices.intersects(bar)


def test_the_language_of_the_screen_survives_a_restart(run_shell: RunShell, tmp_path: Path) -> None:
    def settings() -> Settings:
        path = tmp_path / "settings.json"
        saved = Settings.load(path, env_file=None).screen_lang if path.exists() else None
        return Settings.model_validate(
            {"dlx_mode": "dlx_only", "deeplx_url": "http://127.0.0.1:1", "screen_lang": saved}
        )

    def first(shell: Shell) -> None:
        assert shell.screen_translation.chosen_target is None
        shell.screen_translation.target_chosen.emit(Language.PL)
        assert settings().screen_lang is Language.PL

    def second(shell: Shell) -> None:
        assert shell.screen_translation.chosen_target is Language.PL
        assert shell.selected_languages[1] is Language.UK

    run_shell(settings(), first)
    run_shell(settings(), second)


def test_two_monitors_of_one_model_are_told_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    def monitor(left: int, serial: str = "") -> Mock:
        screen = Mock(spec=QScreen)
        screen.name.return_value = screen.model.return_value = "Model"
        screen.manufacturer.return_value = "Maker"
        screen.serialNumber.return_value = serial
        screen.geometry.return_value = QRect(left, 0, 1920, 1080)
        screen.devicePixelRatio.return_value = 1.0
        return screen

    first, second = monitor(0), monitor(1920)
    connected = [first, second]
    monkeypatch.setattr(QGuiApplication, "screens", lambda: connected)
    region = LastRegion.of(second, QRect(1, 2, 30, 40))
    assert region.screen() is second
    connected.remove(second)
    assert region.screen() is None
    connected[:] = [first, monitor(1920, "another one")]
    assert region.screen() is None


def test_the_bar_stays_under_a_region_at_the_edge(desk: Desk) -> None:
    desk.capture()
    bar, note = desk.part("overlay_bar"), desk.part("overlay_note")
    desk.view.setProperty("pictureArea", QRectF(650, 0, 300, 150))
    desk.view.setProperty("barArea", QRectF(0, 160, 1000, 46))
    desk.view.setProperty("noteArea", QRectF(0, 210, 1000, 34))
    QTest.qWait(30)
    # As near as the edge of the screen allows.
    assert bar.x() == pytest.approx(min(650, 1000 - bar.width()))
    assert note.x() == pytest.approx(min(650, 1000 - note.width()))
    desk.view.setProperty("pictureArea", QRectF(20, 0, 300, 150))
    QTest.qWait(30)
    assert bar.x() == note.x() == 20


def test_every_button_closes_the_language_list(desk: Desk) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    said: list[str] = []
    view.announced.connect(said.append)
    for name in ("overlay_original", "overlay_original", "overlay_copy"):
        view.show_languages("target")
        desk.press(name)
        assert not view.choosing and view.is_active
    assert said == ["Original", "Translation"]
    view.show_languages("target")
    desk.press("overlay_repeat")
    desk.wait_for("done")
    assert not view.choosing


def test_without_a_text_the_list_offers_its_languages(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Event()

    def nothing(*_args: Any, **_options: Any) -> ocr.Recognition:
        assert gate.wait(10)
        return ocr.Recognition("", unsure=True)

    monkeypatch.setattr(ocr, "recognize", nothing)
    desk.capture("reading")
    view = desk.shell.screen_translation
    gate.set()
    desk.wait_for("empty")
    # Another language can still help, and only the user knows whether there is a text.
    assert view.choosing == "source" and "choose its language" in view.note
    assert desk.part("overlay_note").isVisible() and not desk.provider.requests


def test_the_lost_monitor_is_named_during_another_message(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    monkeypatch.setattr(LastRegion, "screen", lambda _region: None)
    desk.provider.gate.clear()
    view.choose_target("PL")
    desk.wait_for("translating")
    view.repeat()
    desk.provider.gate.set()
    desk.wait_for("done")
    assert view.message.startswith("The monitor has changed")
    assert desk.part("overlay_status").property("text") == view.message
    desk.press("overlay_copy")
    assert not desk.part("overlay_status").property("text")
    assert view.message == "German → Polish"


KEY_S = 0x1F, 0x406, "\u0456"
KEY_X = 0x2D, 0x427, "ч"
KEY_K = 0x25, 0x41B, "л"


class Reader:
    """Reads the region with an answer for each language."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.languages: list[Language] = []
        self.pictures: list[int] = []
        self.trusted: list[bool] = []
        self.answers: dict[Language, ocr.Recognition] = {}
        monkeypatch.setattr(ocr, "recognize", self)

    def __call__(self, picture: ocr.Picture, language: Language, **options: Any) -> ocr.Recognition:
        self.languages.append(language)
        self.pictures.append(picture.width)
        self.trusted.append(options["trusted"])
        return self.answers.get(language, self.sure(language))

    @staticmethod
    def sure(language: Language) -> ocr.Recognition:
        return ocr.Recognition(
            "", fragments=(Fragment("Hafen", 20, 25, 72, 42, 52, 95),), language=language
        )

    def doubt(self, language: Language, better: Language | None, *, empty: bool = False) -> None:
        found = () if empty else self.sure(language).fragments
        self.answers[language] = ocr.Recognition(
            "", fragments=found, language=language, unsure=True, suggestion=better
        )


@pytest.fixture
def reader(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Reader:
    return Reader(monkeypatch)


def test_an_unknown_language_is_not_sent_and_can_be_chosen(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.AUTO, None)
    chosen: list[Language] = []
    view = desk.shell.screen_translation
    view.source_chosen.connect(chosen.append)
    desk.capture("unsure")
    assert view.tone == "problem" and view.note.startswith("Could not tell the language")
    assert desk.part("overlay_note").isVisible() and view.choosing == "source"
    assert desk.part("overlay_language_list").hasActiveFocus() and not desk.provider.requests
    assert {"auto", "PL", "JA"} <= {item["code"] for item in view.languages}
    assert "EN-US" not in {item["code"] for item in view.languages}
    # The list and the message do not cover each other or the bar.
    parts = [desk.part(name) for name in ("overlay_note", "overlay_languages", "overlay_bar")]
    areas = [part.mapRectToScene(part.boundingRect()) for part in parts]
    assert not any(one.intersects(two) for one, two in combinations(areas, 2))
    # Without another capture, because the screen can show something else by now.
    view.choose_language("PL")
    desk.wait_for("done")
    assert reader.languages == [Language.AUTO, Language.PL] and len(set(reader.pictures)) == 1
    assert desk.provider.requests == [("Hafen",)] and chosen == [Language.PL]
    # It stays for the next region, and the Images page keeps its own.
    view.dismiss()
    desk.capture()
    assert reader.languages[-1] is Language.PL and desk.shell.images.language is Language.AUTO


def test_a_wrong_choice_offers_the_language_of_the_text(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.DE, Language.PL)
    view = desk.shell.screen_translation
    view.chosen_source = Language.DE
    desk.capture("unsure")
    assert "Polish" in view.note and not view.choosing and not desk.provider.requests
    assert desk.part("overlay_suggested").property("text") == "Read as Polish"
    QTest.keyClick(desk.view, Qt.Key.Key_Return)
    desk.wait_for("done")
    assert reader.languages == [Language.DE, Language.PL] and view.source_name == "Polish"


@pytest.mark.parametrize("key", [False, True])
def test_a_false_alarm_can_be_ignored(desk: Desk, reader: Reader, key: bool) -> None:
    reader.doubt(Language.AUTO, None)
    desk.capture("unsure")
    if key:
        _press(desk.view, *KEY_K)
    else:
        desk.press("overlay_keep")
    desk.wait_for("done")
    assert reader.languages == [Language.AUTO] and desk.provider.requests == [("Hafen",)]


def test_the_language_of_the_text_can_be_chosen_at_any_time(desk: Desk, reader: Reader) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    _press(desk.view, *KEY_S)
    assert view.choosing == "source"
    # The other list takes its place.
    desk.press("overlay_language")
    assert view.choosing == "target"
    desk.press("overlay_source")
    assert view.choosing == "source"
    items = desk.part("overlay_language_list")
    names = [entry["code"] for entry in view.languages]
    items.setProperty("currentIndex", names.index("CS"))
    QTest.keyClick(desk.view, Qt.Key.Key_Return)
    desk.wait_for("done")
    assert reader.languages == [Language.AUTO, Language.CS] and view.source_name == "Czech"


def test_a_swap_with_a_translation_sends_nothing(desk: Desk, reader: Reader) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    assert view.can_swap and view.source_name == "German"
    desk.press("overlay_swap")
    assert (view.source_name, view.target_name) == ("Ukrainian", "German")
    assert view.translated and "R: read again" in view.note
    QTest.qWait(30)
    assert len(desk.provider.requests) == len(reader.languages) == 1
    # The second time everything is as before.
    _press(desk.view, *KEY_X)
    assert view.target_name == "Ukrainian" and not view.note
    desk.press("overlay_swap")
    _press(desk.view, *KEY_R)
    desk.qtbot.waitUntil(lambda: len(reader.languages) == 2)
    desk.wait_for("done")
    assert reader.languages[-1] is Language.UK and view.target_code == "DE"
    # Another region begins with the usual pair.
    view.dismiss()
    desk.capture()
    assert reader.languages[-1] is Language.AUTO and view.target_code == "UK"


def test_a_swap_needs_a_known_language(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.AUTO, None)
    desk.capture("unsure")
    view = desk.shell.screen_translation
    assert not view.can_swap and not desk.part("overlay_swap").isEnabled()
    view.swap()
    assert view.stage == "unsure" and view.target_code == "UK"


def test_a_swap_without_a_translation_reads_at_once(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.UK, Language.DE)
    view = desk.shell.screen_translation
    view.chosen_source, view.chosen_target = Language.UK, Language.DE
    desk.capture("unsure")
    desk.press("overlay_swap")
    desk.wait_for("done")
    assert reader.languages == [Language.UK, Language.DE] and view.target_code == "UK"


def test_a_found_language_stands_on_the_bar(desk: Desk, reader: Reader) -> None:
    reader.answers[Language.AUTO] = reader.sure(Language.PL)
    desk.provider.detected = Language.PL
    desk.provider.gate.clear()
    desk.capture("translating")
    view = desk.shell.screen_translation
    # Known from the reading, before DLX has answered.
    assert view.source_name == "Polish" and view.source_code == "auto"
    desk.provider.gate.set()
    desk.wait_for("done")
    assert view.message == "Polish → Ukrainian"


@pytest.mark.usefixtures("dlx_process")
def test_the_language_of_the_text_survives_a_restart(run_shell: RunShell, tmp_path: Path) -> None:
    def choose(shell: Shell) -> None:
        assert shell.screen_translation.chosen_source is None
        shell.screen_translation.source_chosen.emit(Language.PL)

    run_shell(Settings(), choose)
    saved = Settings.load(tmp_path / "settings.json", env_file=None)
    assert saved.screen_source_lang is Language.PL and saved.image_lang is Language.AUTO

    def check(shell: Shell) -> None:
        assert shell.screen_translation.chosen_source is Language.PL

    run_shell(saved, check)


@pytest.mark.parametrize("width", [600, 1000])
def test_the_question_about_the_language_fits(desk: Desk, reader: Reader, width: int) -> None:
    reader.doubt(Language.DE, Language.PL)
    desk.shell.screen_translation.chosen_source = Language.DE
    desk.capture("unsure")
    desk.view.setProperty("barArea", QRectF(0, 160, width, 46))
    QTest.qWait(30)
    bar, last = desk.part("overlay_bar"), desk.part("overlay_close")
    assert last.mapToItem(bar, QPointF(last.width(), 0)).x() <= bar.width() <= width
    assert desk.part("overlay_suggested").property("text").startswith("Read as P")


def test_another_target_after_a_swap_reads_the_text_again(desk: Desk, reader: Reader) -> None:
    desk.capture()
    view = desk.shell.screen_translation
    view.swap()
    view.choose_target("PL")
    desk.qtbot.waitUntil(lambda: len(reader.languages) == 2)
    desk.wait_for("done")
    # The first text was German and must not be sent as Ukrainian.
    assert reader.languages[-1] is Language.UK and view.pair == (Language.UK, Language.PL)


def test_a_second_swap_brings_the_same_pair_back(desk: Desk, reader: Reader) -> None:
    view = desk.shell.screen_translation
    view.chosen_target = Language.EN_US
    desk.capture()
    view.swap()
    assert view.pair == (Language.EN, Language.DE)
    view.swap()
    assert view.pair == (Language.AUTO, Language.EN_US) and not view.note


def test_the_same_language_twice_cannot_be_swapped(desk: Desk, reader: Reader) -> None:
    view = desk.shell.screen_translation
    view.chosen_source, view.chosen_target = Language.DE, Language.DE
    desk.capture()
    assert not view.can_swap


def test_the_images_page_takes_the_doubt_along(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.AUTO, None)
    desk.capture("unsure")
    desk.shell.screen_translation.edit()
    desk.qtbot.waitUntil(lambda: bool(desk.shell.images.doubt))
    assert desk.shell.images.doubt["can_keep"] and not desk.provider.requests


def test_a_list_that_opened_by_itself_leaves_the_keys_alone(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.AUTO, None)
    desk.capture("unsure")
    view = desk.shell.screen_translation
    _press(desk.view, *KEY_R)
    desk.qtbot.waitUntil(lambda: len(reader.languages) == 2)
    desk.wait_for("unsure")
    # The first step into the list makes it the owner of the keys.
    QTest.keyClick(desk.view, Qt.Key.Key_Down)
    QTest.keyClick(desk.view, Qt.Key.Key_Down)
    _press(desk.view, *KEY_K)
    assert view.stage == "unsure" and view.choosing == "source"
    chosen = view.languages[1]["code"]
    QTest.keyClick(desk.view, Qt.Key.Key_Return)
    desk.wait_for("done")
    assert reader.languages[-1] == chosen


def test_an_ignored_offer_is_gone(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.DE, Language.PL)
    view = desk.shell.screen_translation
    view.chosen_source = Language.DE
    desk.capture("unsure")
    _press(desk.view, *KEY_K)
    desk.wait_for("done")
    assert not desk.part("overlay_suggested").isVisible()
    QTest.keyClick(desk.view, Qt.Key.Key_Return)
    desk.qtbot.waitUntil(lambda: desk.shell.images.stage == "text")
    assert desk.shell.images.text == "Hafen" and not desk.shell.images.doubt


def test_an_offered_language_is_only_for_this_region(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.DE, Language.PL)
    chosen: list[Language] = []
    view = desk.shell.screen_translation
    view.chosen_source = Language.DE
    view.source_chosen.connect(chosen.append)
    desk.capture("unsure")
    desk.press("overlay_suggested")
    desk.wait_for("done")
    assert not chosen and view.chosen_source is Language.DE


def test_only_a_language_chosen_for_this_text_is_trusted(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.PL, None)
    view = desk.shell.screen_translation
    view.chosen_source = Language.PL
    # Chosen for an earlier region.
    desk.capture("unsure")
    view.choose_language("PL")
    desk.wait_for("unsure")
    assert reader.trusted == [False, True]
    view.choose_source("auto")
    desk.wait_for("done")
    assert reader.trusted == [False, True, False]


def test_a_swap_after_a_failed_translation_sends_nothing(desk: Desk, reader: Reader) -> None:
    desk.provider.errors = [ProviderUnavailableError("down")]
    view = desk.shell.screen_translation
    view.chosen_source = Language.DE
    desk.capture("failed")
    sent = len(desk.provider.requests)
    _press(desk.view, *KEY_X)
    QTest.qWait(50)
    assert len(desk.provider.requests) == sent and len(reader.languages) == 1
    assert view.pair == (Language.UK, Language.DE) and "R: read again" in view.note


def test_the_other_list_stays_open_under_the_user(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Event()

    def unsure(*_args: Any, **_options: Any) -> ocr.Recognition:
        assert gate.wait(10)
        return ocr.Recognition("", unsure=True)

    monkeypatch.setattr(ocr, "recognize", unsure)
    desk.capture("reading")
    view = desk.shell.screen_translation
    view.show_languages("target")
    gate.set()
    desk.wait_for("empty")
    assert view.choosing == "target" and not view.offered


def test_a_key_makes_an_offered_list_a_usual_one(desk: Desk, reader: Reader) -> None:
    reader.doubt(Language.AUTO, None)
    desk.capture("unsure")
    view, items = desk.shell.screen_translation, desk.part("overlay_language_list")
    assert view.offered and items.property("currentIndex") == -1
    _press(desk.view, *KEY_S)
    assert not view.offered and items.property("currentIndex") == 0
    reader.doubt(Language.AUTO, None)
    QTest.keyClick(desk.view, Qt.Key.Key_Return)
    desk.qtbot.waitUntil(lambda: len(reader.languages) == 2)
    assert view.is_active
