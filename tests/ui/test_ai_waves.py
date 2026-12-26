"""The waves of AI: they move only while something waits, and never where nobody can see them."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QPointF, QUrl
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import click, item, open_page, use_ai

from dlx_tray.core.models import (
    ContextBlock,
    IndexedResult,
    Language,
    RequestReport,
    TranslationOptions,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch
from dlx_tray.ui import motion
from dlx_tray.ui.ai_cost import JobCost
from dlx_tray.ui.shell import Shell


@pytest.fixture
def moving(monkeypatch: pytest.MonkeyPatch, still: None) -> None:
    """This Windows shows animations. It has to come before the shell."""
    monkeypatch.setattr(motion, "animations_enabled", lambda: True)


class _Slow:
    """AI that answers when the test wants it."""

    name = "cloud_ai"

    def __init__(self) -> None:
        self.release = Event()
        self.reports: list[RequestReport] = []

    def translate_block(
        self,
        block: ContextBlock,
        source: Language,
        target: Language,
        options: TranslationOptions,
        dispatch: RequestDispatch,
    ) -> list[IndexedResult]:
        while not self.release.wait(0.01):
            while self.reports:
                dispatch.on_request(self.reports.pop())
        return [
            IndexedResult(segment.index, TranslationResult(segment.text, None, self.name))
            for segment in block.segments
        ]


@pytest.fixture
def slow() -> _Slow:
    return _Slow()


@pytest.fixture
def waiting(shell: Shell, slow: _Slow, qtbot: QtBot) -> Iterator[Shell]:
    """A text that AI is asked for."""
    use_ai(shell)
    job = TranslationJob(translator=slow, request_delay=0)
    shell.set_dlx_connection("AI is ready", job, select_job=lambda _options, _ai: job)
    shell.translation.source_document.setPlainText("Harbour")
    click(shell, "translate")
    qtbot.waitUntil(lambda: item(shell, "ai_waves").property("waits"))
    QTest.qWait(30)
    yield shell
    slow.release.set()
    qtbot.waitUntil(lambda: not shell.is_busy)


def _ribbons(waves: QQuickItem) -> list[QQuickItem]:
    found = [waves] if waves.property("back") is not None else []
    return found + [each for child in waves.childItems() for each in _ribbons(child)]


def _picture(shell: Shell, name: str) -> QImage:
    waves = item(shell, name)
    place = waves.mapToScene(QPointF(0, 0))
    picture = shell.window.grabWindow()
    scale = picture.devicePixelRatio()
    return picture.copy(
        round(place.x() * scale),
        round(place.y() * scale),
        round(waves.width() * scale),
        round(waves.height() * scale),
    )


def test_waves_stand_in_the_empty_sheet_and_then_below_the_text(
    waiting: Shell, slow: _Slow, qtbot: QtBot
) -> None:
    waves, hem = item(waiting, "ai_waves"), item(waiting, "ai_hem")
    assert waves.opacity() == 1 and hem.opacity() == 0
    assert not waves.property("paid")
    slow.reports.append(RequestReport(1, "paid", "sent", 0.01, exact=False))
    qtbot.waitUntil(lambda: bool(waves.property("paid")))
    words = item(waiting, "ai_work_title")
    assert waves.property("lower") <= words.mapToItem(waves.parentItem(), 0, 0).y()
    hint = item(waiting, "result_text_hint")
    for height in (480, 700):
        waiting.window.resize(640, height)
        QTest.qWait(30)
        assert waves.y() >= hint.mapToItem(waves.parentItem(), 0, hint.height()).y()
        assert waves.y() + waves.height() <= waves.property("lower")
    # A part of the translation is there. No line may cross it.
    waiting.translation.result_document.setPlainText("Гавань")
    QTest.qWait(30)
    assert waves.opacity() == 0 and hem.opacity() == 1 and hem.property("moving")
    assert not _ribbons(waves) and _ribbons(hem)
    slow.release.set()
    qtbot.waitUntil(lambda: not waiting.is_busy)
    copy = item(waiting, "copy_result")
    qtbot.waitUntil(copy.isVisible)
    QTest.qWait(30)
    assert hem.y() >= copy.mapToItem(hem.parentItem(), 0, copy.height()).y()


def test_nothing_moves_without_animations_in_windows(waiting: Shell) -> None:
    waves = item(waiting, "ai_waves")
    assert waves.property("moving") and not waves.property("runs")
    before = _picture(waiting, "ai_waves")
    # The picture has the waves and not only the ground.
    assert len({before.pixel(before.width() // 2, y) for y in range(before.height())}) > 5
    QTest.qWait(120)
    assert _picture(waiting, "ai_waves") == before


def test_waves_run_only_in_sight(moving: None, waiting: Shell, qtbot: QtBot) -> None:
    waves = item(waiting, "ai_waves")
    qtbot.waitUntil(lambda: bool(waves.property("runs")))
    # They have risen, so only their own motion is left.
    QTest.qWait(500)
    before = _picture(waiting, "ai_waves")
    QTest.qWait(200)
    assert _picture(waiting, "ai_waves") != before
    open_page(waiting, "history")
    assert not waves.property("runs")
    open_page(waiting, "text")
    qtbot.waitUntil(lambda: bool(waves.property("runs")))
    waiting.window.showMinimized()
    qtbot.waitUntil(lambda: not waves.property("runs"))
    waiting.window.showNormal()
    qtbot.waitUntil(lambda: bool(waves.property("runs")))
    waiting.window.hide()
    qtbot.waitUntil(lambda: not waves.property("runs"))
    waiting.window.show()
    qtbot.waitUntil(lambda: bool(waves.property("runs")))


def test_a_page_at_rest_moves_nothing(moving: None, shell: Shell) -> None:
    assert not _ribbons(item(shell, "ai_hem"))
    use_ai(shell)
    QTest.qWait(500)
    for name in ("ai_waves", "ai_hem"):
        assert not item(shell, name).property("runs"), name
    assert item(shell, "ai_hem").opacity() == 1
    use_ai(shell, False)
    QTest.qWait(500)
    assert item(shell, "ai_hem").opacity() == 0


def test_a_contrast_theme_has_no_waves(waiting: Shell, slow: _Slow, qtbot: QtBot) -> None:
    slow.reports.append(RequestReport(1, "free", "sent"))
    title = item(waiting, "ai_work_title")
    qtbot.waitUntil(lambda: title.property("text") == "AI reads and translates")
    waiting.window.property("theme").setProperty("contrast", True)
    assert not item(waiting, "ai_waves").isVisible() and not item(waiting, "ai_hem").isVisible()
    # The words stay.
    assert title.isVisible()
    waiting.window.property("theme").setProperty("contrast", False)


def test_only_the_file_that_works_has_waves(
    shell: Shell, slow: _Slow, qtbot: QtBot, tmp_path: Path
) -> None:
    open_page(shell, "files")
    use_ai(shell)
    job = TranslationJob(translator=slow, request_delay=0)
    shell.set_dlx_connection("AI is ready", job, select_job=lambda _options, _ai: job)
    paths = [tmp_path / name for name in ("one.txt", "two.txt", "three.txt")]
    for path in paths:
        path.write_text("Harbour", encoding="utf-8")
    shell.open_files([QUrl.fromLocalFile(str(path)) for path in paths])
    queue = shell.files.queue
    qtbot.waitUntil(lambda: [entry.state for entry in queue.entries] == ["waiting"] * 3)
    click(shell, "list_translate")
    qtbot.waitUntil(lambda: queue.entries[0].state == "working")
    QTest.qWait(30)

    def waves(parent: QQuickItem) -> list[QQuickItem]:
        found = [] if parent.objectName() != "row_waves" else [parent]
        return found + [each for child in parent.childItems() for each in waves(child)]

    assert len(waves(shell.window.contentItem())) == 1
    slow.release.set()
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not waves(shell.window.contentItem())
    shell.files.queue.clear()


def test_a_long_cost_gives_way_to_the_buttons(shell: Shell, qtbot: QtBot) -> None:
    use_ai(shell)
    source = shell.translation.source_document
    source.setPlainText("Harbour")
    cost = JobCost({1: RequestReport(1, "free", "answered")})
    cost.add(RequestReport(2, "paid", "lost", 1.234, exact=False))
    shell.translation._mark_current("Harbour", "Гавань", "cloud_ai", cost=cost)
    sheet = item(shell, "result_pane").parentItem()
    for width in (1100, 640, 900, 640):
        shell.window.resize(width, 600)
        QTest.qWait(50)
        copy = item(shell, "copy_result")
        assert item(shell, "ai_cost").isVisible()
        assert copy.mapToItem(sheet, copy.width(), 0).x() <= sheet.width() - 13, width
