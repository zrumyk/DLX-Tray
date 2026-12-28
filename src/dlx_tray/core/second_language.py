"""Decide whether a text needs no translation, and where it goes instead."""

from __future__ import annotations

from dlx_tray.core.models import Language


def second_language(target: Language, chosen: Language | None) -> Language:
    """Where a text goes that is already in the target language."""
    candidates = (chosen, Language.EN_US, Language.UK)
    return next(
        language
        for language in candidates
        if language is not None and language.base is not target.base
    )


def is_already_in(target: Language, text: str, translation: str, detected: Language | None) -> bool:
    """Whether the answer of a service shows that the text was in the target language."""

    def is_unchanged() -> bool:
        return translation.split() == text.split()

    if detected is None:
        return is_unchanged()
    # The scripts of Chinese and the two kinds of Portuguese differ, so such a text can need one.
    differs = target.is_regional and target.base in (Language.ZH, Language.PT)
    return detected.base is target.base and (not differs or is_unchanged())
