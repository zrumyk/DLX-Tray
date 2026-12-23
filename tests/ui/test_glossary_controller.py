"""Manage glossaries, extract terms and find notes through the controllers."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication
from pytestqt.qtbot import QtBot

from dlx_tray.contracts.cloud_v1 import ExtractTermsResponse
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
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.ui.glossary_controller import GlossaryController, GlossaryLibrary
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
    assert not active.applies_to(Language.DE, Language.UK)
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
    assert active.active is None and active.active_id is None
    assert [glossary.name for glossary in GlossaryStore(path).list()] == ["Imported"]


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
        (CloudAuthError, "Cloud AI rejected the token. Check it in Settings."),
        (CloudQuotaExceededError, "The Cloud AI quota has been reached."),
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
    cloud = Mock(spec=CloudAiTranslator)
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
