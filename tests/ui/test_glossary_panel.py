"""Switch, choose and extend glossaries beside the text, with a scripted DLX server."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLXFactory
from tests.ui.qml_view import click, click_item, item, list_item

from dlx_tray.config import UiLanguage
from dlx_tray.core.models import GlossaryEntry, Language, TermGlossary
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.ui.glossary_controller import GlossaryController, Use
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.operations import Operations
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.translation_controller import document_text

type Requests = list[list[str]]

EN, DE, FR, UK, AUTO = Language.EN, Language.DE, Language.FR, Language.UK, Language.AUTO


@pytest.fixture
def ids(tmp_path: Path) -> dict[str, int]:
    """Save glossaries before the shell opens the same file."""
    store = GlossaryStore(tmp_path / "glossaries.sqlite3")
    saved = {}
    for name, source, target, term in (
        ("Sea", EN, UK, ("harbour", "гавань")),
        ("Food", EN, UK, ("dough", "тісто")),
        ("Rail", DE, UK, ("Gleis", "колія")),
        ("Museum", AUTO, UK, ("exhibit", "експонат")),
        ("Home", UK, EN, ("дім", "home")),
    ):
        glossary = store.save(Glossary(name, source, target), (GlossaryEntry(*term),))
        assert glossary.id is not None
        saved[name] = glossary.id
    return saved


@pytest.fixture
def requests(ids: dict[str, int], shell: Shell, fake_dlx: FakeDLXFactory) -> Iterator[Requests]:
    """Connect the shell and record what DLX gets."""
    sent: Requests = []
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = lambda texts, step: sent.append(texts) or step
        shell.set_dlx_connection("DLX", TranslationJob(translator=translator, request_delay=0))
        shell.automatic.set_connection(SingleRequest(translator))
        yield sent


def _idle(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not shell.is_busy and not shell.panel._library.is_busy)
    qtbot.waitUntil(lambda: shell._term_changes._running is None)


def _open(shell: Shell, qtbot: QtBot) -> QObject:
    click(shell, "glossary_button")
    panel = shell.window.findChild(QObject, "glossary_panel")
    assert panel is not None
    qtbot.waitUntil(lambda: panel.property("opened"))
    _idle(shell, qtbot)
    QTest.qWait(30)
    return panel


def _tick(shell: Shell, qtbot: QtBot, glossary_id: int) -> None:
    click_item(shell, list_item(shell, "glossary_choices", f"glossary_choice_{glossary_id}"))
    _idle(shell, qtbot)
    QTest.qWait(30)


def _translate(shell: Shell, qtbot: QtBot, text: str) -> None:
    shell.translation.replace_text(shell.translation.source_document, text)
    shell.translate()
    _idle(shell, qtbot)


def _choose(shell: Shell, qtbot: QtBot, glossary_id: int, chosen: bool = True) -> None:
    shell.panel.open()
    _idle(shell, qtbot)
    shell.panel.choose(glossary_id, chosen)
    _idle(shell, qtbot)


def test_choice_and_switch_send_nothing_and_offer_a_new_translation(
    shell: Shell, qtbot: QtBot, requests: Requests, ids: dict[str, int]
) -> None:
    shell.translation.choose_source("EN")
    _translate(shell, qtbot, "The harbour is old.")
    assert requests == [["The harbour is old."]]
    button, line = item(shell, "glossary_button"), item(shell, "terms_differ")
    assert shell.panel.label == "Glossary" and not line.isVisible()

    _open(shell, qtbot)
    assert item(shell, "glossary_switch").hasActiveFocus()
    _tick(shell, qtbot, ids["Sea"])
    assert shell.panel.label == "Sea" and shell.panel.state == "on"
    name = QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Name)
    assert name == "Glossaries: Sea"
    qtbot.waitUntil(line.isVisible)
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert len(requests) == 1
    # The star and the text stay: the translation is still the one of this text.
    assert shell.translation.is_current and "harbour" in document_text(
        shell.translation.result_document
    )

    click(shell, "translate_again")
    _idle(shell, qtbot)
    assert len(requests) == 2 and "гавань" in requests[1][0]
    assert not line.isVisible()

    _open(shell, qtbot)
    click(shell, "glossary_switch")
    assert shell.panel.state == "off" and shell.panel.label == "Glossaries off"
    assert shell.glossary.term_glossaries == () and shell.chosen_glossaries == (ids["Sea"],)
    choice = list_item(shell, "glossary_choices", f"glossary_choice_{ids['Food']}")
    assert not choice.isEnabled()
    _idle(shell, qtbot)
    qtbot.waitUntil(line.isVisible)
    click(shell, "glossary_switch")
    _idle(shell, qtbot)
    qtbot.waitUntil(lambda: not line.isVisible())
    assert len(requests) == 2


def test_only_the_hint_changes_when_the_text_would_stay(
    shell: Shell, qtbot: QtBot, requests: Requests, ids: dict[str, int]
) -> None:
    # Terms from Ukrainian are never put into the text.
    shell.translation.choose_source("UK")
    shell.translation.choose_target("EN-GB")
    _translate(shell, qtbot, "Це мій дім.")
    assert not shell.text_hint.text
    glossary = Glossary("Home", UK, Language.EN_GB, id=99)
    shell.glossary.use((glossary, (GlossaryEntry("дім", "cottage"),)))
    qtbot.waitUntil(lambda: "cottage" in shell.text_hint.text)
    assert not shell._term_changes.differs and len(requests) == 1
    shell.glossary.set_paused(True)
    qtbot.waitUntil(lambda: not shell.text_hint.text)
    assert not shell._term_changes.differs


def test_typing_is_not_asked_to_translate_again(
    shell: Shell, qtbot: QtBot, requests: Requests, ids: dict[str, int]
) -> None:
    shell.automatic._typing.setInterval(10)
    shell.automatic.set_enabled(True)
    shell.translation.replace_text(shell.translation.source_document, "The harbour is old.")
    qtbot.waitUntil(lambda: shell.automatic.state == "current")
    _choose(shell, qtbot, ids["Sea"])
    # With "Auto-detect" the next edit would send the same text.
    assert not shell._term_changes.differs and len(requests) == 1
    assert shell.panel.state == "hint" and "While typing" in shell.panel.explanation
    qtbot.waitUntil(lambda: "гавань" in shell.text_hint.text)
    shell.automatic.set_enabled(False)
    assert shell.panel.state == "on"


def test_a_change_during_a_request_counts_for_its_answer(
    shell: Shell, qtbot: QtBot, requests: Requests, ids: dict[str, int]
) -> None:
    glossary = Glossary("Sea", EN, UK, id=ids["Sea"]), (GlossaryEntry("harbour", "гавань"),)
    shell.translation.choose_source("EN")
    shell.automatic._typing.setInterval(10)
    shell.automatic.set_enabled(True)
    shell.translation.replace_text(shell.translation.source_document, "The harbour is old.")
    qtbot.waitUntil(lambda: shell.automatic._request is not None)
    shell.glossary.use(glossary)
    qtbot.waitUntil(lambda: shell.automatic.state == "current")
    _idle(shell, qtbot)
    # The answer came without the terms, so it is offered again.
    assert requests == [["The harbour is old."]] and shell._term_changes.differs
    # The same with the button.
    shell.automatic.set_enabled(False)
    shell.glossary.set_paused(True)
    shell.translation.replace_text(shell.translation.source_document, "A harbour.")
    shell.translate()
    shell.glossary.set_paused(False)
    _idle(shell, qtbot)
    assert requests[1:] == [["A harbour."]] and shell._term_changes.differs


def test_a_pair_has_one_choice_and_any_language_its_own(
    shell: Shell, qtbot: QtBot, requests: Requests, ids: dict[str, int]
) -> None:
    shell.translation.choose_source("EN")
    _open(shell, qtbot)
    names = [row["name"] for row in shell.panel.rows]
    assert names == ["Food", "Sea", "Museum"]
    for name in ("Sea", "Food", "Museum"):
        _tick(shell, qtbot, ids[name])
    assert set(shell.chosen_glossaries) == {ids["Food"], ids["Museum"]}
    assert shell.panel.label == "Food" and "several glossaries" in shell.panel.explanation
    click(shell, "glossary_choice_none")
    assert shell.chosen_glossaries == (ids["Museum"],) and shell.panel.label == "Museum"
    shell.translation.choose_source("auto")
    QTest.qWait(20)
    assert [row["name"] for row in shell.panel.rows] == ["Food", "Rail", "Sea", "Museum"]
    assert not item(shell, "glossary_choice_none").isVisible()
    assert shell.panel.rows[1]["details"] == "German · terms: 1"
    assert requests == []


def test_a_term_is_added_from_the_text(
    shell: Shell, qtbot: QtBot, requests: Requests, ids: dict[str, int], tmp_path: Path
) -> None:
    store = GlossaryStore(tmp_path / "glossaries.sqlite3")
    shell.translation.choose_source("EN")
    _choose(shell, qtbot, ids["Sea"])
    _translate(shell, qtbot, "The lighthouse is old.")
    _open(shell, qtbot)
    click(shell, "glossary_add_term")
    QTest.qWait(30)
    assert item(shell, "new_term").hasActiveFocus() and shell.panel.receiver == "Glossary: “Sea”"
    click(shell, "new_term_add")
    assert shell.panel.message == "Enter the term and its equivalent."
    item(shell, "new_term").setProperty("text", " lighthouse ")
    item(shell, "new_equivalent").setProperty("text", "маяк")
    item(shell, "new_equivalent").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    _idle(shell, qtbot)
    assert GlossaryEntry("lighthouse", "маяк") in store.entries(ids["Sea"])
    qtbot.waitUntil(lambda: not item(shell, "new_term").isVisible())
    explanation = item(shell, "glossary_explanation")
    assert explanation.property("text").startswith("Term added. Terms are put into")
    assert [row["details"] for row in shell.panel.rows][:2] == ["Terms: 1", "Terms: 2"]
    qtbot.waitUntil(lambda: shell._term_changes.differs)

    # A glossary that is saved somewhere else is not mistaken for the one of the panel.
    assert shell.panel._new is None

    # A pair without a glossary gets one, and it is used at once.
    shell.translation.choose_source("FR")
    click(shell, "glossary_add_term")
    assert shell.panel.receiver == "New glossary: “French → Ukrainian”"
    shell.panel.add_term("port", "порт")
    _idle(shell, qtbot)
    created = next(item for item in store.list() if item.source is FR)
    assert created.id in shell.chosen_glossaries and shell.panel.label == "French → Ukrainian"
    assert len(requests) == 1


def test_a_new_glossary_is_used_unless_it_would_weaken_another(
    shell: Shell, qtbot: QtBot, ids: dict[str, int]
) -> None:
    library, page = shell.glossaries.library, shell.glossaries
    library.save(Glossary("Ships", EN, UK), (GlossaryEntry("ship", "корабель"),))
    qtbot.waitUntil(lambda: not library.is_busy)
    assert [item.name for item in shell.glossary.chosen] == ["Ships"]
    # Two glossaries with this target would end the insertion with "Auto-detect".
    page.show(True)
    qtbot.waitUntil(lambda: not library.is_busy)
    library.save(Glossary("Trains", DE, UK), (GlossaryEntry("Zug", "потяг"),))
    qtbot.waitUntil(lambda: not library.is_busy and page.name == "Trains")
    qtbot.waitUntil(lambda: page.can_use)
    assert [item.name for item in shell.glossary.chosen] == ["Ships"]
    assert "Together with “Ships”" in page.usage_details
    page.use()
    assert [item.name for item in shell.glossary.chosen] == ["Ships", "Trains"]
    # Another one for the same pair never replaces the first by itself.
    library.save(Glossary("Boats", EN, UK), (GlossaryEntry("boat", "човен"),))
    qtbot.waitUntil(lambda: not library.is_busy)
    assert "Boats" not in [item.name for item in shell.glossary.chosen]
    shell.glossary.set_paused(True)
    page.select(next(i for i, g in enumerate(library.glossaries) if g.name == "Ships"))
    assert page.usage == "Glossaries are off"


@pytest.mark.parametrize(
    ("chosen", "source", "typing", "expected"),
    [
        ([], EN, False, Use.UNUSED),
        ([(DE, UK)], EN, False, Use.UNUSED),
        ([(EN, UK)], EN, True, Use.INSERTED),
        ([(EN, UK), (DE, UK)], EN, False, Use.INSERTED_IF_CHOSEN),
        ([(EN, UK), (AUTO, UK)], EN, False, Use.INSERTED_IF_CHOSEN),
        ([(AUTO, UK)], EN, False, Use.INSERTED),
        ([(EN, UK)], AUTO, False, Use.INSERTED),
        ([(EN, UK)], AUTO, True, Use.TYPING),
        ([(EN, UK), (DE, UK)], AUTO, False, Use.SEVERAL),
        ([(AUTO, UK)], AUTO, False, Use.ANY_LANGUAGE),
        ([(FR, UK)], FR, False, Use.UNCHECKED),
        ([(FR, UK)], AUTO, False, Use.UNCHECKED),
        ([(AUTO, UK)], FR, False, Use.UNCHECKED),
    ],
)
def test_explanation_follows_the_rules_of_the_insertion(
    qapp: QApplication,
    chosen: list[tuple[Language, Language]],
    source: Language,
    typing: bool,
    expected: Use,
) -> None:
    controller = GlossaryController(Operations(), None)
    for number, languages in enumerate(chosen, 1):
        glossary = Glossary(str(number), *languages, id=number)
        controller.use((glossary, (GlossaryEntry("harbour", "гавань"),)))
    assert controller.explain(source, UK, typing=typing) is expected
    controller.set_paused(True)
    assert controller.term_glossaries == () and controller.terms(source, UK) == ()
    controller.set_paused(False)
    assert all(isinstance(item, TermGlossary) for item in controller.term_glossaries)


@pytest.mark.parametrize("language", ["en", "uk"])
@pytest.mark.parametrize("width", [640, 900, 1100])
def test_button_gives_way_to_the_language(
    qapp: QApplication, shell: Shell, qtbot: QtBot, language: UiLanguage, width: int
) -> None:
    glossary = Glossary("A very long name of a glossary for sea freight", EN, UK, id=7)
    shell.glossary.use((glossary, (GlossaryEntry("a", "b"),)))
    shell.window.resize(width, 600)
    with interface_language(qapp, language):
        shell._engine.retranslate()
        for target in ("UK", "PT-BR"):
            shell.translation.choose_target(target)
            QTest.qWait(50)
            heading, button = item(shell, "target_languages"), item(shell, "glossary_button")
            assert heading.x() + heading.width() <= button.x()
            assert button.x() + button.width() <= item(shell, "result_pane").width() + 1
