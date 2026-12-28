"""Use a chosen glossary in every route of the app and show what the translation lacks."""

import logging
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.conftest import RunShell
from tests.ui.qml_view import choose_file, click, item, open_page, result, translate, write

from dlx_tray.config import Settings
from dlx_tray.core.models import GlossaryEntry, Language, MissingTerm
from dlx_tray.services import ocr
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.ocr import Fragment
from dlx_tray.ui import motion
from dlx_tray.ui.overlay_window import arrange
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.term_hint import TermHint

TEXT = "The boathouse is near the piers."
SENT = "The “елінг” is near the piers."
ENTRIES = (GlossaryEntry("boathouse", "елінг"), GlossaryEntry("pier", "мол <b>"))


def _settings(url: str, source: Language) -> Settings:
    return Settings.model_validate(
        {
            "dlx_mode": "dlx_only",
            "deeplx_url": url,
            "deeplx_token": "fake-dlx",
            "source_lang": source,
            "request_delay": 0,
            "cache_enabled": False,
        }
    )


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


@pytest.mark.parametrize("source", [Language.EN, Language.AUTO])
def test_every_route_uses_the_glossary(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: Language,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    fragment = Fragment(TEXT, 20, 25, 260, 42, 52, 95)
    found = ocr.Recognition("", fragments=(fragment,))
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: found)
    document = tmp_path / "plan.txt"
    document.write_text(TEXT, "utf-8")

    with fake_dlx([]) as server:
        requests: list[list[str]] = []
        server.on_request = lambda texts, step: requests.append(texts) or step
        server.answers = {SENT: "«Елінг» біля пірсів.", TEXT: "Човновий сарай біля пірсів."}

        def check(shell: Shell) -> None:
            shell.glossary.use((Glossary("Harbor", Language.EN, Language.UK, id=1), ENTRIES))
            # The Text page
            write(shell, TEXT)
            translate(shell, qtbot)
            assert result(shell) == "Елінг біля пірсів."
            QTest.qWait(50)
            assert _text(shell, "hint_text") == (
                "The glossary suggests: <b>pier → мол &lt;b&gt;</b>"
            )
            # The selection
            hotkey.selection_ready.emit(TEXT, None)
            popup = shell.popup.view
            assert popup is not None
            qtbot.waitUntil(lambda: popup.controller.tone == "done")
            assert popup.controller.document.toPlainText() == "Елінг біля пірсів."
            shown = popup.window.findChild(QQuickItem, "selection_hint_text")
            assert shown is not None and shown.isVisible()
            popup.controller.close()
            qtbot.waitUntil(lambda: shell.popup.view is None)
            # A file
            open_page(shell, "files")
            choose_file(shell, "open_dialog", document)
            qtbot.waitUntil(lambda: not shell.is_busy)
            assert not item(shell, "file_terms").isVisible()
            translate(shell, qtbot, "file_translate")
            assert result(shell) == "Елінг біля пірсів."
            assert item(shell, "file_terms").isVisible()
            # The screen
            screen = QGuiApplication.primaryScreen()
            picture = QImage(400, 60, QImage.Format.Format_RGB32)
            picture.fill(Qt.GlobalColor.white)
            view = shell.screen_translation
            view.start(picture, screen, QRect(50, 50, 400, 60), Language.EN, Language.UK)
            qtbot.waitUntil(lambda: view.stage == "done")
            assert view.text == "Елінг біля пірсів."
            window = view._views.window
            assert window is not None
            note = window.findChild(QQuickItem, "overlay_note")
            assert note is not None and note.isVisible()
            center = QPointF(note.x() + note.width() / 2, note.y() + note.height() / 2)
            assert window.mask().contains(center.toPoint())
            view.dismiss()
            sent = [[SENT]] * 4
            assert requests == sent
            # Typing never needs a second request, so an unknown language keeps the text.
            open_page(shell, "text")
            shell.automatic._typing.setInterval(20)
            shell.automatic.set_enabled(True)
            write(shell, TEXT + " ")
            write(shell, TEXT)
            qtbot.waitUntil(lambda: shell.automatic.state == "current")
            if source is Language.AUTO:
                assert requests == [*sent, [TEXT]]
                assert shell._text_hint.terms[0]["source"] == "boathouse"
            else:
                assert requests == [*sent, [SENT]]
                assert [term["source"] for term in shell._text_hint.terms] == ["pier"]

        run_shell(_settings(server.url, source), check)
    assert "елінг" not in caplog.text.casefold() and "boathouse" not in caplog.text


def test_no_route_uses_a_paused_glossary(
    run_shell: RunShell,
    hotkey: SelectionHotkey,
    fake_dlx: FakeDLXFactory,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    fragment = Fragment(TEXT, 20, 25, 260, 42, 52, 95)
    found = ocr.Recognition("", fragments=(fragment,))
    monkeypatch.setattr(ocr, "recognize", lambda *_args, **_options: found)
    document = tmp_path / "plan.txt"
    document.write_text(TEXT, "utf-8")
    plain = "Човновий сарай біля пірсів."

    with fake_dlx([]) as server:
        requests: list[list[str]] = []
        server.on_request = lambda texts, step: requests.append(texts) or step
        server.answers = {TEXT: plain}

        def check(shell: Shell) -> None:
            shell.glossary.use((Glossary("Harbor", Language.EN, Language.UK, id=1), ENTRIES))
            shell.glossary.set_paused(True)
            write(shell, TEXT)
            translate(shell, qtbot)
            assert result(shell) == plain and not shell._text_hint.terms
            # The selection
            hotkey.selection_ready.emit(TEXT, None)
            popup = shell.popup.view
            assert popup is not None
            qtbot.waitUntil(lambda: popup.controller.tone == "done")
            assert popup.controller.document.toPlainText() == plain
            shown = popup.window.findChild(QQuickItem, "selection_hint_text")
            assert shown is None or not shown.isVisible()
            popup.controller.close()
            qtbot.waitUntil(lambda: shell.popup.view is None)
            # A file
            open_page(shell, "files")
            choose_file(shell, "open_dialog", document)
            qtbot.waitUntil(lambda: not shell.is_busy)
            translate(shell, qtbot, "file_translate")
            assert result(shell) == plain
            assert not item(shell, "file_terms").isVisible()
            # The screen and an image
            picture = QImage(400, 60, QImage.Format.Format_RGB32)
            picture.fill(Qt.GlobalColor.white)
            view = shell.screen_translation
            screen = QGuiApplication.primaryScreen()
            view.start(picture, screen, QRect(50, 50, 400, 60), Language.EN, Language.UK)
            qtbot.waitUntil(lambda: view.stage == "done")
            assert view.text == plain
            view.dismiss()
            assert shell.term_options.term_glossaries == ()
            # Typing
            open_page(shell, "text")
            shell.automatic._typing.setInterval(20)
            shell.automatic.set_enabled(True)
            write(shell, TEXT + " ")
            write(shell, TEXT)
            qtbot.waitUntil(lambda: shell.automatic.state == "current")
            assert requests == [[TEXT]] * 5 and not shell._text_hint.terms

        run_shell(_settings(server.url, Language.EN), check)


def test_the_choice_survives_a_restart(
    run_shell: RunShell, fake_dlx: FakeDLXFactory, qtbot: QtBot, tmp_path: Path
) -> None:
    store = GlossaryStore(tmp_path / "glossaries.sqlite3")
    saved = store.save(Glossary("Harbor", Language.EN, Language.UK), ENTRIES)
    other = store.save(
        Glossary("Hafen", Language.DE, Language.UK), [GlossaryEntry("Bootshaus", "елінг")]
    )
    settings_file = tmp_path / "settings.json"
    with fake_dlx([]) as server:
        requests: list[list[str]] = []
        server.on_request = lambda texts, step: requests.append(texts) or step

        def start() -> Settings:
            """The settings of a real start with the address of the server."""
            stored = Settings.load(settings_file, env_file=None) if settings_file.exists() else None
            settings = _settings(server.url, Language.AUTO)
            settings.cache_enabled = True
            settings.chosen_glossaries = stored.chosen_glossaries if stored else ()
            settings.glossaries_paused = stored.glossaries_paused if stored else False
            return settings

        def first(shell: Shell) -> None:
            # Nothing is in use until the user chooses it.
            assert shell.chosen_glossaries == ()
            shell.glossary.use((saved, ENTRIES))
            assert Settings.load(settings_file, env_file=None).chosen_glossaries == (saved.id,)

        def second(shell: Shell) -> None:
            qtbot.waitUntil(lambda: bool(shell.glossary.term_glossaries))
            write(shell, TEXT)
            translate(shell, qtbot)
            translate(shell, qtbot)
            assert requests == [[SENT]]
            # A second glossary for this target leaves only the hint.
            shell.glossary.use((other, store.entries(other.id or 0)))
            translate(shell, qtbot)
            translate(shell, qtbot)
            assert requests == [[SENT], [TEXT]]
            shell.glossaries.library.delete(saved)
            qtbot.waitUntil(lambda: not shell.glossaries.library.is_busy)
            shell.glossary.set_paused(True)

        def third(shell: Shell) -> None:
            # The switch keeps the choice, and both outlast the app.
            qtbot.waitUntil(lambda: bool(shell.glossary.chosen))
            assert shell.glossary.paused and shell.glossary.term_glossaries == ()
            assert shell.panel.state == "off"

        run_shell(start(), first)
        run_shell(start(), second)
        run_shell(start(), third)
    kept = Settings.load(settings_file, env_file=None)
    assert kept.chosen_glossaries == (other.id,) and kept.glossaries_paused


def test_the_list_opens_copies_and_closes(shell: Shell, qtbot: QtBot) -> None:
    terms = [MissingTerm(f"term {number}", f"термін {number}") for number in range(6)]
    assert not shell.window.findChildren(QQuickItem, "hint_text")
    hint = shell._text_hint
    hint.show(terms)
    QTest.qWait(50)
    assert _text(shell, "hint_text").endswith("</b> and 5 more")
    assert _text(shell, "hint_show") == "Show"
    height = item(shell, "hint_text").height()
    click(shell, "hint_show")
    QTest.qWait(50)
    assert _text(shell, "hint_show") == "Hide"
    shown = item(shell, "hint_list")
    assert shown.isVisible() and shown.height() > 3 * height
    copy = next(
        part
        for row in shown.property("contentItem").childItems()
        for part in row.childItems()
        if part.objectName() == "hint_copy_1"
    )
    center = copy.mapToScene(QPointF(copy.width() / 2, copy.height() / 2)).toPoint()
    QTest.mouseClick(shell.window, Qt.MouseButton.LeftButton, pos=center)
    assert QGuiApplication.clipboard().text() == "термін 1"
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert _text(shell, "hint_show") == "Show" and shell.window.isVisible()
    hint.show([])
    QTest.qWait(50)
    assert not [
        found for found in shell.window.findChildren(QQuickItem, "hint_text") if found.isVisible()
    ]


def test_an_edit_or_another_language_removes_the_hint(shell: Shell, qtbot: QtBot) -> None:
    translation = shell.translation
    document = translation.source_document
    write(shell, "pier")
    translation._mark_current("pier", "x", "dlx", missing_terms=(MissingTerm("pier", "мол"),))
    assert shell._text_hint.text == "The glossary suggests: pier → мол"
    translation.choose_target("DE")
    assert not shell._text_hint.text
    translation.choose_target("UK")
    assert shell._text_hint.text and translation.missing_terms(document)
    write(shell, "piers")
    assert not shell._text_hint.text


def test_hint_alone() -> None:
    hint = TermHint()
    assert (hint.text, hint.styled_text, hint.terms) == ("", "", [])
    QGuiApplication.clipboard().setText("before")
    hint.copy(0)
    assert QGuiApplication.clipboard().text() == "before"


@pytest.mark.parametrize(("top", "side"), [(100, "below"), (330, "above")])
def test_the_note_stays_on_the_screen(top: int, side: str) -> None:
    screen = QRect(0, 0, 1000, 600)
    layout = arrange(QRect(100, top, 300, 190), 1.0, screen)
    note = layout.note.translated(layout.window.topLeft())
    bar = layout.bar.translated(layout.window.topLeft())
    assert screen.contains(note) and screen.contains(bar) and not note.intersects(bar)
    assert (note.top() > bar.bottom()) == (side == "below")
