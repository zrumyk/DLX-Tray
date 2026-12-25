"""Find the language of a picture. The models themselves are read only where they are present."""

import shutil
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any

import pytest

from dlx_tray.core.models import Language
from dlx_tray.services import ocr, ocr_language
from dlx_tray.services.ocr import Line, Reading, Word, recognize
from dlx_tray.services.ocr_language import Verdict, judge
from tests.services.test_ocr import Drawing, draw, needs

AUTO, EN, DE, UK, PL = Language.AUTO, Language.EN, Language.DE, Language.UK, Language.PL


def reading(text: str, confidence: float) -> Reading:
    words = tuple(Word(word, confidence, 0, 0, 9, 9) for word in text.split())
    return Reading(
        (Line(text, 10, 10, 200, 30, 40, 1),), (words,), tuple(confidence for _ in words), 1
    )


class Models:
    """The confidence that each model would have about the lines."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **scores: float) -> None:
        self.asked: list[Language] = []
        self.scores = scores
        monkeypatch.setattr(ocr_language, "_ask", self)

    def __call__(self, _crops: Any, _cancel: Any, _models: Any, _end: Any, languages: Any) -> Any:
        self.asked += languages
        found = [
            ocr_language._Score(language, self.scores.get(language.name, 0.0))
            for language in languages
        ]
        return sorted(found, key=lambda item: -item.confidence)


def verdict(text: str, confidence: float, language: Language = AUTO) -> Verdict:
    end = monotonic() + 9
    first = reading(text, confidence)
    return judge(draw("x"), first, (), 1.0, language, Event(), None, end)


def test_a_sure_reading_asks_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch)
    assert verdict("The harbour", 95.5) == Verdict() and not models.asked


def test_the_language_that_stands_out_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch, PL=96, CS=92, SK=91, SL=91, EN=88, DE=87)
    assert verdict("Most zamkniety do wiosny", 90) == Verdict(PL)
    # Another script is out of the question here.
    assert Language.RU not in models.asked and Language.JA not in models.asked


def test_a_text_that_many_models_read_stays_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    Models(monkeypatch, PL=96.5, LV=96.4, SV=96.4, IT=96.3, EN=95.1)
    assert verdict("File not found. Check the path.", 92) == Verdict()


def test_letters_of_another_script_are_looked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch, JA=88, ZH=60)
    assert verdict("FRITO IPA ILE", 40) == Verdict(Language.JA)
    assert set(models.asked) == set(ocr_language._FAR)
    models = Models(monkeypatch, RU=95, UK=85, BG=88)
    assert verdict(
        "\u041f\u0438\u0441\u044c\u043c\u043e \u043f\u0440\u0438\u0448\u043b\u043e", 90
    ) == (Verdict(Language.RU))
    assert set(models.asked) == set(ocr_language._CYRILLIC)


def test_what_nobody_can_read_is_not_sure(monkeypatch: pytest.MonkeyPatch) -> None:
    Models(monkeypatch, PL=45, EN=30)
    assert verdict("all alll aia", 35) == Verdict(unsure=True)
    # A picture without any line.
    nothing = Reading((), (), (), 0.0)
    end = monotonic() + 9
    assert judge(draw("x"), nothing, (), 1.0, AUTO, Event(), None, end) == Verdict(unsure=True)


def test_numbers_need_no_language(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch)
    assert verdict("12 345,67", 60) == Verdict() and not models.asked


def test_a_chosen_language_is_doubted_only_for_a_clear_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Models(monkeypatch, PL=96, DE=89, CS=92, SK=91, SL=91)
    assert verdict("Most zamkniety", 89, DE) == Verdict(PL, unsure=True)
    Models(monkeypatch, PL=92, DE=90)
    assert verdict("Der Hafen", 90, DE) == Verdict()
    # The chosen model is asked, whatever script the first reading shows.
    models = Models(monkeypatch, EL=91)
    assert verdict("GAAG Kaveic", 85, Language.EL) == Verdict()
    assert Language.EL in models.asked


def test_missing_models_are_left_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert ocr_language._ask([], Event(), tmp_path, monotonic() + 9, (PL, EN)) == []


@pytest.mark.parametrize(
    ("letter", "language"),
    [("\u0142", PL), ("\u0457", UK), ("\u03c9", Language.EL), ("\u0645", Language.AR)]
    + [("\u5b57", language) for language in (Language.JA, Language.ZH)]
    + [("\ud55c", Language.KO)],
)
def test_every_model_knows_its_script(letter: str, language: Language) -> None:
    assert ocr_language._script(letter) == ocr_language._script_of(language)


def test_every_language_belongs_to_one_group() -> None:
    groups = *ocr_language._LATIN, *ocr_language._CYRILLIC, *ocr_language._FAR
    assert sorted((*groups, AUTO)) == sorted(ocr.MODELS)


@needs("eng", "deu", "ukr", "pol", "ces", "ell", "jpn")
@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("List przyszed\u0142 dzi\u015b rano, ale nikt nie znalaz\u0142 czasu.", PL),
        (
            "Λήψη του νέου αρχείου",
            Language.EL,
        ),
        ("Save changes before closing?", AUTO),
        ("\u00c4nderungen vor dem Schlie\u00dfen speichern?", AUTO),
    ],
)
def test_the_real_models_find_a_language(text: str, language: Language) -> None:
    found = recognize(draw(text), AUTO, cancel=Event())
    assert found.language is language and not found.unsure and found.text == text
    assert isinstance(draw(text), Drawing)


def test_text_that_only_the_second_look_found_counts_too(monkeypatch: pytest.MonkeyPatch) -> None:
    Models(monkeypatch, PL=96, CS=90, SK=90, SL=90)
    first = reading("12 345,67", 96)
    button = ocr.Fragment("Usun zatacznik", 10, 60, 200, 80, 40, 70)
    end = monotonic() + 9
    picture = draw("x")
    assert judge(picture, first, (button,), 1.0, AUTO, Event(), None, end) == Verdict(PL)
    # The same line found twice is one line.
    twice = ocr.Fragment("12 345,67", 5, 5, 100, 15, 20, 70)
    assert judge(picture, first, (twice,), 2.0, AUTO, Event(), None, end) == Verdict()


@pytest.mark.parametrize(
    ("scores", "expected"),
    [
        # "Port", which the three models together have read as "\u0420\u043e\u0433\u0456".
        ({"HU": 97, "DE": 96.9, "ES": 96.7, "UK": 89.5}, Verdict(DE)),
        ({"HU": 97, "DE": 96.9, "EN": 96.6, "UK": 89.5}, Verdict(EN)),
        ({"HU": 97, "EN": 96.9, "ES": 96.7, "UK": 95}, Verdict()),
        # A Ukrainian word that another model turns into nonsense.
        ({"PT": 87.5, "UK": 87, "RU": 79}, Verdict()),
        ({"PT": 87.5, "UK": 84, "RU": 79}, Verdict(unsure=True)),
    ],
)
def test_short_words_are_not_read_in_the_wrong_script(
    monkeypatch: pytest.MonkeyPatch, scores: dict[str, float], expected: Verdict
) -> None:
    Models(monkeypatch, **scores)
    assert verdict("\u0420\u043e\u0433\u0456", 83) == expected
    if expected.better is not None:
        # With Ukrainian chosen the app asks.
        asked = Verdict(expected.better, unsure=True)
        assert verdict("\u0420\u043e\u0433\u0456", 83, UK) == asked


def only_once(action: Any) -> Any:
    calls: list[int] = []

    def limited(*args: Any, **options: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:
            raise ocr.OcrTimeoutError
        return action(*args, **options)

    return limited


@needs("eng", "deu", "ukr")
def test_a_failed_check_keeps_the_text_and_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: Any) -> None:
        raise ocr.OcrTimeoutError

    monkeypatch.setattr(ocr_language, "judge", fail)
    found = recognize(draw("Save changes"), AUTO, cancel=Event())
    assert found.text == "Save changes" and found.unsure
    # Also if only the second reading, in the language that was found, takes too long.
    monkeypatch.setattr(ocr_language, "judge", lambda *_args: Verdict(PL))
    monkeypatch.setattr(ocr, "_read_twice", only_once(ocr._read_twice))
    found = recognize(draw("Save changes"), AUTO, cancel=Event())
    assert found.text == "Save changes" and found.unsure and found.language is AUTO
    monkeypatch.undo()
    monkeypatch.setattr(ocr_language, "judge", fail)
    # The user has just chosen this language, so there is nothing to ask.
    assert not recognize(draw("Save changes"), EN, cancel=Event(), trusted=True).unsure


@needs("eng", "deu", "ukr", "pol")
def test_a_damaged_model_does_not_stop_the_others(tmp_path: Path) -> None:
    for name in ("eng", "deu", "ukr", "pol"):
        shutil.copy(ocr.resolve_models() / f"{name}.traineddata", tmp_path)
    (tmp_path / "lit.traineddata").write_bytes(b"damaged")
    text = "List przyszed\u0142 dzi\u015b rano, ale nikt nie znalaz\u0142 czasu."
    assert recognize(draw(text), AUTO, cancel=Event(), models=tmp_path).language is PL


def lines(*items: tuple[str, float]) -> Reading:
    """A window with lines that the first reading is differently sure about."""
    return Reading(
        tuple(
            Line(text, 10, 40 * n, 10 + 9 * len(text), 40 * n + 20, 40, 1)
            for n, (text, _) in enumerate(items)
        ),
        tuple(
            tuple(Word(word, confidence, 0, 0, 9, 9) for word in text.split())
            for text, confidence in items
        ),
        tuple(confidence for _, confidence in items),
        1,
    )


def judged(first: Reading) -> Verdict:
    return judge(
        draw("x" + "\n" * 12, width=400), first, (), 1.0, AUTO, Event(), None, monotonic() + 9
    )


def test_a_path_or_a_link_says_nothing_about_the_language(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch, NL=92, FR=88)
    window = lines(
        ("Save changes before closing?", 96),
        (r"C:\Users\Public\Documents\Projects\report-2026.docx", 65),
        ("https://example.org/download/latest/files", 60),
        ("OK", 90),
    )
    assert judged(window) == Verdict() and not models.asked
    # Nothing else is there, so it has to do.
    assert judged(lines((r"C:\Users\Public\Documents", 65))).unsure is False


def test_most_letters_decide_and_not_the_worst_line(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch, PL=96, CS=92, SK=91, SL=91)
    english = ("The harbour office opens in the morning.", 96), ("Edit View Help \u00a9 = o", 70)
    assert judged(lines(*english)) == Verdict() and not models.asked
    # A clear English line in a Polish window does not hide the others.
    polish = ("List przyszedl dzis rano, ale nikt", 90), ("Otworz ostatni plik", 89)
    assert judged(lines(*polish, ("Open settings", 97))) == Verdict(PL)


def test_names_in_a_cyrillic_text_do_not_make_it_latin(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models(monkeypatch, UK=92, RU=85, BG=80)
    # "External DLX Tray"
    text = "\u0417\u043e\u0432\u043d\u0456\u0448\u043d\u0456\u0439 DLX Tray"
    assert verdict(text, 88) == Verdict()
    assert set(models.asked) == set(ocr_language._CYRILLIC)


@pytest.mark.parametrize("beside", ["2026-12-25", "OK", "12 KB"])
def test_two_words_with_a_slash_are_no_address(
    monkeypatch: pytest.MonkeyPatch, beside: str
) -> None:
    Models(monkeypatch, PL=96, CS=90, SK=90, SL=90)
    assert judged(lines(("Wiacz/wytacz", 88), (beside, 96))) == Verdict(PL)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (r"C:\Users\Public", True),
        ("https://example.org/a", True),
        ("example.org/download", True),
        ("www.example.org", True),
        ("name@example.org", True),
        ("Open report-2026.docx", True),
        ("Yes/No/Cancel", False),
        ("Uwaga:nowe zasady", False),
        ("Zapisz. Zamknij", False),
        ("Save the file report.docx before closing the window", False),
    ],
)
def test_an_address_is_known_by_its_signs(text: str, expected: bool) -> None:
    assert ocr_language._is_address(text) is expected


def test_an_unread_line_in_a_clear_picture_is_looked_at(monkeypatch: pytest.MonkeyPatch) -> None:
    menu = [(name, 96.0) for name in ("File", "Edit", "View", "Help", "Tools", "Window")]
    models = Models(monkeypatch, JA=85)
    # Three letters for a line of a third of the width, and before it a short piece of rubbish.
    assert judged(lines(*menu, ("ZL", 30))) == Verdict() and not models.asked
    assert judged(lines(*menu, ("ZL" + " " * 10 + "a", 30))) == Verdict(Language.JA)
    models = Models(monkeypatch, JA=40)
    assert judged(lines(*menu, ("ZL" + " " * 10 + "a", 30))) == Verdict()
    assert set(models.asked) == set(ocr_language._FAR)


def test_a_clear_text_is_not_given_to_a_model_that_cannot_read_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unread = "ZL" + " " * 10 + "a", 30.0
    ukrainian = [("\u0417\u0431\u0435\u0440\u0435\u0433\u0442\u0438", 96.0)] * 3
    german = [("\u00c4nderungen", 96.0), ("Speichern", 96.0), ("Entw\u00fcrfe", 96.0)]
    english = [("Save changes", 96.0), ("Drafts", 96.0), ("Settings", 96.0)]
    Models(monkeypatch, JA=88)
    assert judged(lines(*ukrainian, unread)) == Verdict(unsure=True)
    assert judged(lines(*german, unread)) == Verdict(unsure=True)
    assert judged(lines(*english, unread)) == Verdict(Language.JA)
    # The same if the unread line is the longest part of the picture.
    long = "ZL" + " " * 60 + "a", 30.0
    assert judged(lines(ukrainian[0], long)) == Verdict(unsure=True)
    assert judged(lines(english[0], long)) == Verdict(Language.JA)
    # This model comes without the English one.
    Models(monkeypatch, KO=88)
    assert judged(lines(*english, unread)) == Verdict(unsure=True)
    # A row of icons is no reason to ask.
    Models(monkeypatch, AR=74)
    assert judged(lines(*ukrainian, unread)) == Verdict()


@needs("eng", "deu", "ukr", "jpn", "kor", "ell", "ara", "chi_sim")
def test_a_ukrainian_window_never_becomes_rubbish() -> None:
    # "Save", "Drafts" and "Settings"
    clear = "\n".join(
        (
            "\u0417\u0431\u0435\u0440\u0435\u0433\u0442\u0438",
            "\u0427\u0435\u0440\u043d\u0435\u0442\u043a\u0438",
            "\u041d\u0430\u043b\u0430\u0448\u0442\u0443\u0432\u0430\u043d\u043d\u044f",
        )
    )
    picture = draw(clear + "\n\u03a0\u03b1\u03c1\u03ac\u03b8\u03c5\u03c1\u03bf")
    found = recognize(picture, AUTO, cancel=Event(), reviewed=False)
    texts = [item.text for item in found.fragments]
    assert found.language is AUTO and texts[:3] == clear.split("\n")
