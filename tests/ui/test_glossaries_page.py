"""Manage glossaries on the QML page with a real SQLite file."""

from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.ui.qml_view import choose_file, click, click_item, item, list_item, type_text

from dlx_tray.config import UiLanguage
from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.ui.glossaries_page import GlossaryEditor, _Role
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell
from dlx_tray.ui.term_model import TermModel


@pytest.fixture
def store(shell: Shell, tmp_path: Path) -> GlossaryStore:
    return GlossaryStore(tmp_path / "glossaries.sqlite3")


@pytest.fixture
def idle(shell: Shell, qtbot: QtBot) -> Callable[[], None]:
    def wait() -> None:
        # A finished operation can start the next one from the event loop.
        QTest.qWait(1)
        qtbot.waitUntil(lambda: shell.glossaries.can_create)
        QTest.qWait(1)
        qtbot.waitUntil(lambda: shell.glossaries.can_create)

    return wait


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


def test_create_export_import_and_delete(
    shell: Shell,
    qtbot: QtBot,
    store: GlossaryStore,
    idle: Callable[[], None],
    tmp_path: Path,
) -> None:
    click(shell, "nav_glossaries")
    idle()
    assert item(shell, "glossaries_empty").isVisible()
    assert not item(shell, "glossary_list").isVisible()
    click(shell, "glossary_first")
    name = item(shell, "glossary_name")
    qtbot.waitUntil(name.hasActiveFocus)
    # The dialog blocks the window until it gets an answer.
    assert not shell.window.close() and shell.dialog_open
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    assert _text(shell, "glossary_error") == "Enter a glossary name."
    name.setProperty("text", " Created glossary ")
    click(shell, "add_term")
    for letter in "TIDE":
        QTest.keyClick(shell.window, Qt.Key(ord(letter)))
    click(shell, "glossary_save")
    assert "Enter unique source terms" in _text(shell, "glossary_error")
    editor = shell.glossaries.editor
    assert isinstance(editor, GlossaryEditor)
    terms = editor.terms
    assert isinstance(terms, TermModel)
    for column, text in ((1, "flow"), (3, "reviewed in class"), (4, "11")):
        terms.edit(0, column, text)
    click(shell, "add_term")
    terms.choose(1, True)
    click(shell, "remove_terms")
    assert terms.count == 1
    click(shell, "glossary_save")
    idle()
    assert not shell.dialog_open
    assert _text(shell, "glossary_title") == "Created glossary"
    assert _text(shell, "glossary_details") == "Any language → Ukrainian · Terms: 1"

    path = tmp_path / "Imported"
    choose_file(shell, "export_dialog", path)
    idle()
    assert _text(shell, "glossary_message") == "Glossary exported."
    choose_file(shell, "import_dialog", path.with_suffix(".csv"))
    assert not item(shell, "add_term").isVisible()
    assert _text(shell, "glossary_name") == "Imported"
    editor = shell.glossaries.editor
    assert isinstance(editor, GlossaryEditor)
    editor.save("Imported", "From a file", "EN", "DE")
    idle()
    created, imported = store.list()
    assert created.id is not None and imported.id is not None
    expected = (GlossaryEntry("tide", "flow", 11, notes="reviewed in class"),)
    assert store.entries(created.id) == store.entries(imported.id) == expected
    assert (imported.source, imported.target) == (Language.EN, Language.DE)
    assert _text(shell, "glossary_title") == "Imported"

    click(shell, "glossary_delete")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    assert _text(shell, "question_text") == "Delete glossary “Imported”?"
    QTest.keyClick(shell.window, Qt.Key.Key_Escape)
    assert len(store.list()) == 2
    click(shell, "glossary_delete")
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    idle()
    assert [glossary.name for glossary in store.list()] == ["Created glossary"]
    assert _text(shell, "glossary_title") == "Created glossary"


def test_browse_edit_and_lock(
    shell: Shell, qtbot: QtBot, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    for name, count in (("First", 1), ("Second", 300), ("Third", 2)):
        store.save(
            Glossary(name, Language.EN, Language.UK),
            [GlossaryEntry(f"{name} {number}", "x") for number in range(count)],
        )
    click(shell, "nav_glossaries")
    idle()
    item(shell, "glossary_list_view").forceActiveFocus()
    # Terms follow the selection even when it moves faster than they load.
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    QTest.keyClick(shell.window, Qt.Key.Key_Up)
    idle()
    assert _text(shell, "glossary_title") == "Second"
    assert _text(shell, "glossary_details").endswith("Terms: 300")
    terms = item(shell, "shown_terms")
    terms.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_End)
    assert terms.property("contentY") > 0

    item(shell, "glossary_list_view").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Return)
    qtbot.waitUntil(item(shell, "glossary_name").hasActiveFocus)
    type_text(shell, "glossary_name", "Renamed")
    click(shell, "glossary_save")
    idle()
    renamed = next(glossary for glossary in store.list() if glossary.name == "Renamed")
    assert renamed.id is not None and len(store.entries(renamed.id)) == 300
    assert _text(shell, "glossary_title") == "Renamed"

    assert _text(shell, "glossary_usage") == "Not used"
    click(shell, "glossary_use")
    assert len(shell.glossary.terms(Language.EN, Language.UK)) == 300
    assert _text(shell, "glossary_usage") == "Used for translation"
    QTest.qWait(50)
    assert not item(shell, "glossary_use").isVisible()
    # The list has the focus now, and Space there does the same as the switch of the row.
    assert item(shell, "glossary_list_view").hasActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    idle()
    assert not shell.glossary.chosen_ids and _text(shell, "glossary_use") == "Use"


@pytest.mark.parametrize(
    ("source", "target", "usage", "details"),
    [
        (Language.EN, Language.UK, "Used for translation", "Terms are put into the text."),
        (Language.UK, Language.EN_US, "Used as a hint", "Terms from Ukrainian are not"),
        (Language.AUTO, Language.UK, "Used for translation", "Terms from English and German"),
        (Language.AUTO, Language.DE, "Used for translation", "Terms from English are"),
        (Language.AUTO, Language.EN_GB, "Used for translation", "Terms from German are"),
        (Language.AUTO, Language.PL, "Used as a hint", "Terms are not put"),
        (Language.EN, Language.FR, "Used as a hint", "Terms are not put"),
    ],
)
def test_the_page_says_how_a_glossary_is_used(
    shell: Shell,
    store: GlossaryStore,
    idle: Callable[[], None],
    source: Language,
    target: Language,
    usage: str,
    details: str,
) -> None:
    for name in ("First", "Second"):
        store.save(Glossary(name, source, target), [GlossaryEntry("tide", "x")])
    click(shell, "nav_glossaries")
    idle()
    assert _text(shell, "glossary_usage_details").startswith("Its terms have no effect")
    click(shell, "glossary_use")
    assert _text(shell, "glossary_usage") == usage
    assert _text(shell, "glossary_usage_details").startswith(details)
    model = shell.glossaries._model
    roles = [model.data(model.index(row), _Role.IN_USE) for row in range(2)]
    assert roles == [True, False]
    shell.glossaries.select(1)
    idle()
    assert _text(shell, "glossary_usage_details").startswith("“First” is in use")
    click(shell, "glossary_use")
    assert shell.glossary.chosen_for(source, target) is not None
    assert [model.data(model.index(row), _Role.IN_USE) for row in range(2)] == [False, True]


def test_the_page_opens_on_a_glossary_in_use(
    shell: Shell, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    for name, target in (("A", Language.UK), ("B", Language.DE), ("C", Language.UK)):
        store.save(Glossary(name, Language.EN, target), [GlossaryEntry("tide", name)])
    for glossary in store.list()[1:]:
        shell.glossary.use((glossary, store.entries(glossary.id or 0)))
    # The source is detected, so none of them fits exactly.
    click(shell, "nav_glossaries")
    idle()
    assert _text(shell, "glossary_title") == "C"


def test_unreadable_database_is_reported(
    qtbot: QtBot, shell: Shell, tmp_path: Path, idle: Callable[[], None]
) -> None:
    (tmp_path / "glossaries.sqlite3").mkdir()
    click(shell, "nav_glossaries")
    idle()
    assert _text(shell, "glossary_message") == "Could not complete the glossary operation."


def test_failed_load_cannot_empty_a_glossary(
    shell: Shell,
    store: GlossaryStore,
    idle: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.save(Glossary("First", Language.EN, Language.UK), [GlossaryEntry("tide", "x")])

    def fail(*_args: object) -> None:
        raise OSError

    monkeypatch.setattr(GlossaryStore, "entries", fail)
    shell.translation.set_ai_pages("text", "files")
    shell.translation.source_language = Language.EN
    click(shell, "nav_glossaries")
    idle()
    # The page shows no number of terms, and an empty glossary can be neither used nor saved.
    assert _text(shell, "glossary_details") == "English → Ukrainian"
    assert _text(shell, "glossary_message") == "Could not complete the glossary operation."
    assert not item(shell, "glossary_use").isEnabled()
    click(shell, "glossary_edit")
    idle()
    assert shell.glossaries.editor is None


def test_failed_save_keeps_the_edited_terms(
    shell: Shell, store: GlossaryStore, idle: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save(Glossary("First", Language.EN, Language.UK), [GlossaryEntry("tide", "x")])
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_edit")
    idle()
    type_text(shell, "glossary_name", "Renamed")
    with monkeypatch.context() as patch:
        patch.setattr(GlossaryStore, "save", Mock(side_effect=OSError))
        click(shell, "glossary_save")
        # Nothing can close the editor while it is being saved.
        assert not item(shell, "glossary_save").isEnabled()
        QTest.keyClick(shell.window, Qt.Key.Key_Escape)
        idle()
    assert _text(shell, "glossary_error") == "Could not complete the glossary operation."
    assert _text(shell, "glossary_name") == "Renamed"
    click(shell, "glossary_save")
    idle()
    assert shell.glossaries.editor is None
    assert [glossary.name for glossary in store.list()] == ["Renamed"]


def test_editor_does_not_open_after_the_user_moved_on(
    shell: Shell, store: GlossaryStore, idle: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("First", "Second"):
        store.save(Glossary(name, Language.EN, Language.UK), [GlossaryEntry("tide", name)])
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_edit")
    click(shell, "nav_text")
    idle()
    assert shell.glossaries.editor is None
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_edit")
    shell.glossaries.select(1)
    idle()
    assert shell.glossaries.editor is None
    assert _text(shell, "glossary_title") == "Second"


def test_keyboard_reaches_every_term(
    shell: Shell, qtbot: QtBot, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    store.save(
        Glossary("Long", Language.EN, Language.UK),
        [GlossaryEntry(f"t{number:02}", "x") for number in range(60)],
    )
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_edit")
    idle()
    qtbot.waitUntil(item(shell, "glossary_name").hasActiveFocus)
    item(shell, "glossary_description").forceActiveFocus()
    terms = item(shell, "edit_terms")

    def press(key: Qt.Key, times: int = 1) -> None:
        for _ in range(times):
            QTest.keyClick(shell.window, key)
            field = shell.window.activeFocusItem()
            top = field.mapToItem(terms, 0, 0).y()
            assert not terms.isAncestorOf(field) or 0 <= top <= terms.height() - field.height()

    # Every row has a check box and five fields.
    press(Qt.Key.Key_Tab, 6 * 59 + 2)
    assert shell.window.activeFocusItem().property("text") == "t59"
    press(Qt.Key.Key_Tab, 5)
    assert item(shell, "add_term").hasActiveFocus()
    press(Qt.Key.Key_Backtab, 5)
    press(Qt.Key.Key_Up, 59)
    assert shell.window.activeFocusItem().property("text") == "t00"
    press(Qt.Key.Key_Backtab, 2)
    assert item(shell, "glossary_description").hasActiveFocus()


def test_switches_of_the_rows_choose_and_warn(
    shell: Shell, qtbot: QtBot, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    for name, source in (("A", Language.EN), ("B", Language.EN), ("C", Language.DE)):
        store.save(Glossary(name, source, Language.UK), [GlossaryEntry("tide", name)])
    click(shell, "nav_glossaries")
    idle()
    view = item(shell, "glossary_list_view")
    rows = [list_item(shell, "glossary_list_view", f"glossary_toggle_{n}") for n in range(3)]
    click_item(shell, rows[1])
    idle()
    assert [bool(row.property("checked")) for row in rows] == [False, True, False]
    model = shell.glossaries._model
    assert model.data(model.index(0), _Role.REPLACES) == "B"
    # The switch chooses, and the row that the page shows stays the same.
    assert _text(shell, "glossary_title") == "A"
    assert _text(shell, "glossary_use") == "Replace"
    click(shell, "glossary_use")
    idle()
    assert [bool(row.property("checked")) for row in rows] == [True, False, False]
    assert view.hasActiveFocus()

    shell.glossaries.select(2)
    idle()
    assert shell.glossaries.usage_kind == "asks"
    assert "Together with “A”" in _text(shell, "glossary_usage_details")
    assert _text(shell, "glossary_use") == "Use anyway"
    click(shell, "glossary_use")
    assert len(shell.glossary.chosen) == 2 and shell.glossaries.usage_kind == "on"

    click(shell, "glossaries_switch")
    assert shell.glossary.paused and not rows[0].isEnabled()
    assert _text(shell, "glossary_use") == "Turn on"
    # While everything is off, the choice can only be read.
    view.forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    idle()
    assert len(shell.glossary.chosen) == 2
    click(shell, "glossary_use")
    assert not shell.glossary.paused and len(shell.glossary.chosen) == 2


def test_a_term_is_added_in_the_editor(
    shell: Shell, qtbot: QtBot, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    store.save(Glossary("A", Language.EN, Language.UK), [GlossaryEntry("tide", "приплив")])
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_new_term")
    idle()
    editor = shell.glossaries.editor
    assert isinstance(editor, GlossaryEditor)
    terms = editor.terms
    assert isinstance(terms, TermModel) and terms.count == 2
    QTest.qWait(50)
    QTest.keyClick(shell.window, Qt.Key.Key_X)
    terms.edit(1, 1, "y")
    click(shell, "glossary_save")
    idle()
    (glossary,) = store.list()
    assert GlossaryEntry("x", "y") in store.entries(glossary.id or 0)


def test_the_focus_follows_the_first_and_the_last_glossary(
    shell: Shell, qtbot: QtBot, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    click(shell, "nav_glossaries")
    idle()
    click(shell, "glossary_first")
    qtbot.waitUntil(item(shell, "glossary_name").hasActiveFocus)
    type_text(shell, "glossary_name", "A")
    click(shell, "glossary_save")
    idle()
    qtbot.waitUntil(item(shell, "glossary_list_view").hasActiveFocus)
    QTest.keyClick(shell.window, Qt.Key.Key_Delete)
    qtbot.waitUntil(item(shell, "question_cancel").hasActiveFocus)
    click(shell, "question_accept")
    idle()
    qtbot.waitUntil(item(shell, "glossary_first").hasActiveFocus)


def test_space_right_after_an_arrow_counts(
    shell: Shell, qtbot: QtBot, store: GlossaryStore, idle: Callable[[], None]
) -> None:
    for name, target in (("A", Language.UK), ("B", Language.DE)):
        store.save(Glossary(name, Language.EN, target), [GlossaryEntry("tide", name)])
    click(shell, "nav_glossaries")
    idle()
    item(shell, "glossary_list_view").forceActiveFocus()
    QTest.keyClick(shell.window, Qt.Key.Key_Down)
    QTest.keyClick(shell.window, Qt.Key.Key_Space)
    idle()
    qtbot.waitUntil(lambda: [item.name for item in shell.glossary.chosen] == ["B"])
    # While the terms are loading, a used glossary offers nothing.
    page, actions = shell.glossaries, []
    page.usage_changed.connect(lambda: actions.append(page.usage_action if page.is_used else ""))
    page.select(0)
    page.select(1)
    idle()
    assert not any(actions)
    shell.glossary.set_paused(True)
    page.select(0)
    idle()
    assert not page.is_used and page.usage_action == ""


def test_every_quick_switch_counts(
    shell: Shell,
    store: GlossaryStore,
    idle: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, target in (("A", Language.UK), ("B", Language.DE), ("C", Language.FR)):
        store.save(Glossary(name, Language.EN, target), [GlossaryEntry("tide", name)])
    click(shell, "nav_glossaries")
    idle()
    page = shell.glossaries

    def used() -> list[str]:
        return sorted(glossary.name for glossary in shell.glossary.chosen)

    for row in range(3):
        page.toggle(row)
    idle()
    assert used() == ["A", "B", "C"]
    # On and off again while its terms are loading.
    page.toggle(0)
    idle()
    page.toggle(0)
    page.toggle(0)
    idle()
    assert used() == ["B", "C"]
    # The switch for all glossaries comes last.
    page.toggle(0)
    shell.glossary.set_paused(True)
    idle()
    assert used() == ["B", "C"]
    shell.glossary.set_paused(False)
    with monkeypatch.context() as patch:
        patch.setattr(GlossaryStore, "entries", Mock(side_effect=OSError))
        page.toggle(0)
        idle()
    page.select(1)
    idle()
    # What could not be read is not tried again by itself.
    assert used() == ["B", "C"]


@pytest.mark.parametrize("language", ["en", "uk"])
def test_the_usage_fits_the_smallest_window(
    qapp: QApplication,
    shell: Shell,
    store: GlossaryStore,
    idle: Callable[[], None],
    language: UiLanguage,
) -> None:
    for name, source in (("A", Language.EN), ("B", Language.DE)):
        store.save(Glossary(name, source, Language.UK), [GlossaryEntry("tide", name)])
    first = store.list()[0]
    shell.glossary.use((first, store.entries(first.id or 0)))
    shell.window.resize(640, 480)
    with interface_language(qapp, language):
        shell._engine.retranslate()
        click(shell, "nav_glossaries")
        idle()
        shell.glossaries.select(1)
        idle()
        QTest.qWait(50)
        assert shell.glossaries.usage_kind == "asks"
        details, button = item(shell, "glossary_usage_details"), item(shell, "glossary_use")
        lower = button.mapToScene(QPointF(0, button.height())).y()
        assert details.width() > 180 and button.width() < details.width() + 60
        assert lower < item(shell, "shown_terms").mapToScene(QPointF(0, 0)).y()
        new = item(shell, "glossary_new_term")
        assert new.mapToScene(QPointF(0, new.height())).y() <= shell.window.height() - 32
