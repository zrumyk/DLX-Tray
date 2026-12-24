"""The texts and colours of Setup, which no other check compiles or reads."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "installer"
# A message box of Setup has room for about this many letters. A longer Ukrainian line is
# broken inside a word.
LONGEST_LINE = 48
# It stands only on a page, which is wider.
PAGE_MESSAGES = {"SelectDirLabel3": 60}


def _messages(language: str) -> dict[str, str]:
    text = (INSTALLER / f"{language}.isl").read_text(encoding="utf-8")
    return dict(re.findall(r"^(\w+)=(.*)$", text, flags=re.MULTILINE))


def _placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"%\d|\[\w+\]", text))


def test_ukrainian_replaces_every_text_that_english_does() -> None:
    english, ukrainian = _messages("english"), _messages("ukrainian")

    # The standard Ukrainian button already has the short word.
    assert english.keys() - ukrainian.keys() == {"ButtonFinish"}
    for name in english.keys() & ukrainian.keys():
        assert _placeholders(english[name]) == _placeholders(ukrainian[name]), name


@pytest.mark.parametrize("name", sorted(_messages("ukrainian")))
def test_ukrainian_lines_are_short_enough(name: str) -> None:
    limit = PAGE_MESSAGES.get(name, LONGEST_LINE)
    assert all(len(line) <= limit for line in _messages("ukrainian")[name].split("%n"))


@pytest.mark.parametrize(
    ("directive", "position"), [("WizardBackColorDynamicDark", 0), ("WizardBackColor", 1)]
)
def test_background_is_the_canvas_of_the_app(directive: str, position: int) -> None:
    theme = (ROOT / "src/dlx_tray/ui/qml/Theme.qml").read_text(encoding="utf-8")
    script = (INSTALLER / "dlx-tray.iss").read_text(encoding="utf-8")
    canvas = re.search(r'color canvas: .*\? "(#\w{6})" : "(#\w{6})"', theme)
    colour = re.search(rf"^{directive}=(#\w{{6}})$", script, flags=re.MULTILINE)

    assert canvas and colour
    assert colour[1] == canvas.groups()[position]
