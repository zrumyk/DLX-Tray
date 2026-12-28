"""The rule for a text that needs no translation, with the regional kinds of the languages."""

import pytest

from dlx_tray.core.models import Language, TranslationResult, translated_languages
from dlx_tray.core.second_language import is_already_in, second_language


@pytest.mark.parametrize(
    ("target", "chosen", "expected"),
    [
        (Language.UK, None, Language.EN_US),
        (Language.EN_GB, None, Language.UK),
        (Language.UK, Language.DE, Language.DE),
        (Language.DE, Language.DE, Language.EN_US),
        (Language.EN, Language.EN_US, Language.UK),
    ],
)
def test_the_second_language_is_never_the_target(
    target: Language, chosen: Language | None, expected: Language
) -> None:
    assert second_language(target, chosen) is expected


@pytest.mark.parametrize(
    ("target", "detected", "changed", "expected"),
    [
        (Language.UK, Language.UK, False, True),
        (Language.UK, Language.UK, True, True),
        (Language.UK, Language.EN, False, False),
        (Language.UK, None, False, True),
        (Language.UK, None, True, False),
        # Another spelling is not another language.
        (Language.EN_US, Language.EN, True, True),
        (Language.EN_GB, Language.EN, False, True),
        # The kinds of Portuguese and the scripts of Chinese differ enough to ask for the other.
        (Language.PT_BR, Language.PT, True, False),
        (Language.PT_BR, Language.PT, False, True),
        (Language.PT_PT, Language.PT, True, False),
        (Language.PT, Language.PT, True, True),
        (Language.ZH_HANS, Language.ZH, True, False),
        (Language.ZH_HANT, Language.ZH, False, True),
        (Language.ZH, Language.ZH, True, True),
    ],
)
def test_the_answer_shows_whether_the_text_needed_none(
    target: Language, detected: Language | None, changed: bool, expected: bool
) -> None:
    answer = "Other words" if changed else "Some\u00a0words\n"
    assert is_already_in(target, "Some words", answer, detected) is expected


def test_a_text_with_translated_parts_needed_its_translation() -> None:
    uk, en = Language.UK, Language.EN
    # The first part names Ukrainian, but others were translated.
    assert not is_already_in(uk, "Порт one", "Порт один", uk, {en})
    assert is_already_in(uk, "Порт тут", "Порт там", uk, {uk})
    assert is_already_in(Language.EN_US, "colour", "color", en, {en})


def test_only_changed_parts_count() -> None:
    answers = [
        ("Port", TranslationResult("Port", Language.EN, "dlx")),
        ("Hafen", TranslationResult("Порт", Language.DE, "dlx")),
        ("harbour", TranslationResult("Гавань", None, "dlx")),
    ]
    assert translated_languages(answers) == {Language.DE}
