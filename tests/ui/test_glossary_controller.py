"""Manage glossaries, extract terms and find notes through the controllers."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication
from pytestqt.qtbot import QtBot

from dlx_tray.contracts.ai_models import ExtractTermsResponse
from dlx_tray.core.models import (
    CloudAuthError,
    CloudQuotaExceededError,
    GlossaryEntry,
    Language,
    NoteKind,
    PhilologicalNote,
    ProviderUnavailableError,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
)
from dlx_tray.providers.gemini import GeminiTranslator
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.ui.glossary_controller import (
    GlossaryController,
    GlossaryLibrary,
    GlossarySelection,
)
from dlx_tray.ui.notes_controller import NotesController
from dlx_tray.ui.operations import Operations

_TERMS = (GlossaryEntry("tide", "flow", 11, notes="reviewed"),)


def test_library_changes_reach_the_active_glossary(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "glossaries.sqlite3"
    library = GlossaryLibrary(path)
    active = GlossaryController(Operations(), path)
    library.glossary_changed.connect(active.update_saved)
    rows: list[int] = []
    library.listed.connect(rows.append)

    def wait() -> None:
        qtbot.waitUntil(lambda: not library.is_busy)

    library.refresh()
    assert library.is_busy and library.message == "Working…"
    wait()
    assert rows == [-1]
    library.save(Glossary("Created", Language.EN, Language.UK), _TERMS)
    qtbot.waitUntil(lambda: rows == [-1, 0])
    created = library.glossaries[0]

    exported = tmp_path / "Exported.csv"
    library.export_file(created, exported)
    wait()
    assert library.message == "Glossary exported."
    library.import_file(exported, Glossary("Imported", Language.DE, Language.UK))
    qtbot.waitUntil(lambda: len(rows) == 3)
    assert [glossary.name for glossary in library.glossaries] == ["Created", "Imported"]
    assert rows[-1] == 1

    active.use((created, _TERMS))
    assert active.terms(Language.EN, Language.UK) == _TERMS
    assert active.terms(Language.DE, Language.UK) == ()
    merged: list[bool] = []
    library.merge(created, (GlossaryEntry("Tide", "reviewed"),), lambda: merged.append(True))
    qtbot.waitUntil(lambda: bool(merged))
    assert active.terms(Language.EN, Language.UK) == (GlossaryEntry("Tide", "reviewed"),)
    loaded: list[tuple[GlossaryEntry, ...]] = []
    library.load_entries(library.glossaries[1], loaded.append)
    qtbot.waitUntil(lambda: loaded == [_TERMS])

    (tmp_path / "broken.csv").write_text("broken", encoding="utf-8")
    library.import_file(tmp_path / "broken.csv", Glossary("Bad", Language.EN, Language.UK))
    wait()
    assert library.message == "The glossary file or its entries are invalid."
    library.export_file(created, tmp_path / "missing" / "terms.csv")
    wait()
    assert library.message == "Could not complete the glossary operation."

    library.delete(created)
    qtbot.waitUntil(lambda: len(library.glossaries) == 1)
    assert active.chosen_ids == () and active.term_glossaries == ()
    assert [glossary.name for glossary in GlossaryStore(path).list()] == ["Imported"]


def test_one_glossary_for_each_pair_is_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "glossaries.sqlite3"
    store = GlossaryStore(path)
    pairs = [
        ("English", Language.EN, Language.UK),
        ("Any", Language.AUTO, Language.UK),
        ("German", Language.DE, Language.UK),
        ("Second", Language.EN, Language.UK),
    ]
    saved = [store.save(Glossary(*pair), [GlossaryEntry("tide", pair[0])]) for pair in pairs]
    english, general, german, second = [(item, store.entries(item.id or 0)) for item in saved]
    controller = GlossaryController(Operations(), path)
    choices: list[tuple[int, ...]] = []
    controller.choice_changed.connect(lambda: choices.append(controller.chosen_ids))
    for selection in (general, english, german):
        controller.use(selection)

    def term(source: Language) -> str:
        return next((entry.target_term for entry in controller.terms(source, Language.UK)), "")

    assert [term(Language.EN), term(Language.DE), term(Language.PL)] == ["English", "German", "Any"]
    assert controller.terms(Language.EN, Language.DE) == ()
    assert controller.replaced_by(second[0]) == "English"
    assert controller.replaced_by(english[0]) == ""
    controller.use(second)
    assert term(Language.EN) == "Second" and not controller.is_chosen(english[0])
    controller.stop_using(german[0])
    controller.stop_using(german[0])
    assert term(Language.DE) == "Any" and len(choices) == 5
    remembered = choices[-1]

    # After a restart one of them is gone.
    assert second[0].id is not None and general[0].id is not None
    store.delete(second[0].id)
    restored = GlossaryController(Operations(), path)
    restored.choice_changed.connect(lambda: choices.append(restored.chosen_ids))
    restored.restore(remembered)
    assert restored.chosen_ids == remembered and restored.term_glossaries == ()
    qtbot.waitUntil(lambda: restored.chosen_ids == (general[0].id,))
    assert choices[-1] == (general[0].id,)
    assert restored.terms(Language.EN, Language.UK)[0].target_term == "Any"
    # A glossary that gets the languages of another one takes its place.
    restored.use(german)
    moved = Glossary("Moved", Language.AUTO, Language.UK, id=german[0].id)
    restored.update_saved(german[0].id or 0, (moved, german[1]))
    assert restored.chosen_ids == (german[0].id,)


def test_unreadable_glossaries_stay_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    (tmp_path / "glossaries.sqlite3").mkdir()
    controller = GlossaryController(Operations(), tmp_path / "glossaries.sqlite3")
    controller.restore((3, 5))
    controller.restore((7,))
    qtbot.waitUntil(lambda: controller._reading is None)
    assert controller.chosen_ids == (3, 5) and controller.term_glossaries == ()
    controller.wait()


def _saved(path: Path, *names: str) -> list[GlossarySelection]:
    store = GlossaryStore(path)
    glossaries = [
        store.save(Glossary(name, Language.EN, Language.UK), [GlossaryEntry("tide", name)])
        for name in names
    ]
    return [(glossary, store.entries(glossary.id or 0)) for glossary in glossaries]


def _term(controller: GlossaryController) -> str:
    return "".join(entry.target_term for entry in controller.terms(Language.EN, Language.UK))


def test_a_newer_choice_wins_after_a_failed_read(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "glossaries.sqlite3"
    old, new = _saved(path, "A old", "B new")
    assert old[0].id and new[0].id

    def restart(ids: tuple[int, ...], *, fails: bool = False) -> GlossaryController:
        controller = GlossaryController(Operations(), path)
        with monkeypatch.context() as patch:
            if fails:
                patch.setattr(GlossaryStore, "list", Mock(side_effect=OSError))
            controller.restore(ids)
            qtbot.waitUntil(lambda: controller._reading is None)
        return controller

    controller = restart((old[0].id,), fails=True)
    controller.use(new)
    assert controller.chosen_ids == (old[0].id, new[0].id)
    controller = restart(controller.chosen_ids)
    assert _term(controller) == "B new" and controller.chosen_ids == (new[0].id,)

    controller = restart((old[0].id,), fails=True)
    controller.use(old)
    assert controller.chosen_ids == (old[0].id,)
    controller.stop_using(old[0])
    assert controller.chosen_ids == ()
    controller = restart((old[0].id,), fails=True)
    controller.stop_using(old[0])
    assert controller.chosen_ids == ()


@pytest.mark.parametrize("change", ["delete", "edit", "use another"])
def test_a_change_during_the_read_wins(qtbot: QtBot, tmp_path: Path, change: str) -> None:
    path = tmp_path / "glossaries.sqlite3"
    old, new = _saved(path, "A old", "B new")
    assert old[0].id and new[0].id
    controller = GlossaryController(Operations(), path)
    choices: list[tuple[int, ...]] = []
    controller.choice_changed.connect(lambda: choices.append(controller.chosen_ids))
    controller.restore((old[0].id,))
    controller.wait()
    # The result is there, but the interface has not taken it yet.
    if change == "delete":
        controller.update_saved(old[0].id, None)
    elif change == "edit":
        controller.update_saved(old[0].id, (old[0], (GlossaryEntry("tide", "edited"),)))
    else:
        controller.use(new)
    qtbot.waitUntil(lambda: controller._reading is None)
    expected = {"delete": ("", ()), "edit": ("edited", (old[0].id,))}
    term, ids = expected.get(change, ("B new", (new[0].id,)))
    assert (_term(controller), controller.chosen_ids) == (term, ids)
    assert choices[-1] == ids


def test_a_glossary_deleted_during_the_read_does_not_stop_it(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "glossaries.sqlite3"
    ((first, _),) = _saved(path, "A old")
    store = GlossaryStore(path)
    german = store.save(Glossary("German", Language.DE, Language.UK), [GlossaryEntry("Tor", "x")])
    listed = store.list()
    assert first.id and german.id
    store.delete(first.id)
    monkeypatch.setattr(GlossaryStore, "list", lambda _store: listed)
    controller = GlossaryController(Operations(), path)
    controller.restore((first.id, german.id))
    qtbot.waitUntil(lambda: controller._reading is None)
    assert controller.chosen_ids == (german.id,)


def test_library_can_be_destroyed_right_after_an_operation(qtbot: QtBot, tmp_path: Path) -> None:
    # This used to abort the process within a few hundred attempts.
    for _ in range(300):
        library = GlossaryLibrary(tmp_path / "glossaries.sqlite3")
        library.refresh()
        while library.is_busy:
            QCoreApplication.processEvents()
        del library
        QCoreApplication.processEvents()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (None, ""),
        (CloudAuthError, "Google rejected the Gemini key. Check it in Settings."),
        (CloudQuotaExceededError, "The Gemini key cannot be used now. Its limit is reached."),
        (ProviderUnavailableError, "Could not extract document terms."),
    ],
)
def test_term_extraction(
    qtbot: QtBot, tmp_path: Path, error: type[Exception] | None, message: str
) -> None:
    operations = Operations()
    glossary = GlossaryController(operations, tmp_path / "glossaries.sqlite3")
    messages: list[str] = []
    settings: list[bool] = []
    reviews: list[tuple[object, object]] = []
    glossary.message_changed.connect(messages.append)
    glossary.settings_requested.connect(lambda: settings.append(True))
    glossary.terms_extracted.connect(lambda *review: reviews.append(review))
    languages = Language.EN, Language.UK
    glossary.extract("Tide", *languages, deep=False)
    assert settings == [True]
    response = ExtractTermsResponse(document_brief="Brief", terms=[])
    cloud = Mock(spec=GeminiTranslator)
    cloud.extract_terms.side_effect = [error or response]
    glossary.set_provider(cloud, 45_000)
    glossary.extract(" \n", *languages, deep=False)
    assert not operations.is_busy
    glossary.extract("Tide", *languages, deep=True)
    assert operations.cancellable
    qtbot.waitUntil(lambda: not operations.is_busy)
    assert messages[-1] == message
    assert reviews == ([] if error else [(("Tide", *languages), response)])


def test_notes_follow_utf16_positions_and_line_endings() -> None:
    notes = NotesController()
    changes: list[bool] = []
    notes.changed.connect(lambda: changes.append(True))
    assert notes.segment_at(0, in_source=True) is None
    source, target = "😀\r\n\r\nTwo", "Один\n\n2"
    note = PhilologicalNote(NoteKind.IDIOM, "A note")
    annotations = TranslationAnnotations(
        StylisticRegister.NEUTRAL,
        (
            SegmentAnnotation(0, 0, (), (), ()),
            SegmentAnnotation(source.index("Two"), target.index("2"), (), (), (note,)),
        ),
    )
    notes.show(annotations, source, target, True)
    assert notes.has_notes and notes.from_history
    first, second = annotations.segments
    # The emoji takes two units and each line break takes one.
    assert notes.segment_at(3, in_source=True) == (1, first)
    assert notes.segment_at(4, in_source=True) == (2, second)
    assert notes.segment_at(5, in_source=False) == (1, first)
    assert notes.segment_at(6, in_source=False) == (2, second)
    notes.show(TranslationAnnotations(StylisticRegister.NEUTRAL, ()), "", "", True)
    assert notes.annotations is None and not notes.has_notes and not notes.from_history
    assert len(changes) == 2
