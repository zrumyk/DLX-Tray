"""The release workflow publishes these notes and the app shows them before an update."""

from pathlib import Path

from dlx_tray.services.updates import MAX_NOTES, parse_notes

NOTES = Path(__file__).resolve().parents[2] / ".github" / "release-notes.md"


def test_release_notes_have_short_points_in_both_languages() -> None:
    text = NOTES.read_text(encoding="utf-8")
    notes = parse_notes(text)
    assert notes.keys() == {"en", "uk"}
    assert len(notes["en"]) == len(notes["uk"]) == text.count("\n- ") // 2 <= MAX_NOTES
    assert not any(point.endswith("…") for points in notes.values() for point in points)
