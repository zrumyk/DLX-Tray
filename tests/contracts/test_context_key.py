"""Verify the shared UTF-16 context heuristic and word-boundary trimming."""

import pytest

from dlx_tray.contracts.context_key import is_context_dependent, preceding_context


@pytest.mark.parametrize(
    ("text", "dependent"),
    [
        ("X" * 199, True),
        ("X" * 200, False),
        ("\U0001f600" * 100, False),
        ('  "' + "X" * 400, True),
        ("and " + "X" * 400, True),
        ("X" * 395 + " you", True),
        ("X" * 396 + " you", False),
        ("X" * 300 + " yourselfish", False),
        ("X" * 300 + " мені", True),
    ],
)
def test_context_dependency_thresholds(text: str, dependent: bool) -> None:
    assert is_context_dependent(text) is dependent


def test_preceding_context_keeps_words_and_utf16_boundaries() -> None:
    text = "Dr. Savchuk reviewed the patient's histopathology"
    assert preceding_context(["Older paragraph.", text], 20) == ("histopathology",)
    assert preceding_context(["Older paragraph.", text], 24) == ("patient's histopathology",)
    assert preceding_context(["Old", "First", " ", "Second"], 30) == ("First", "Second")
    assert preceding_context(["A \U0001f600"], 2) == ("\U0001f600",)
    assert preceding_context(["A \U0001f600"], 1) == ()
