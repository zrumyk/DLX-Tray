"""The context of a paragraph, for requests to Gemini and the keys of the cache."""

import re
import unicodedata
from collections.abc import Sequence

from dlx_tray.core.chunker import utf16_len

_DIALOGUE_START = ("—", "\u2013", "- ", '"', "“", "«", "„", "'", "\u2018", "»")
_PRONOUN = re.compile(
    r"\b(?:I|me|my|mine|myself|you|your|yours|yourself|ich|mir|mich|du|dir|dich|ihr|Sie|"
    r"я|мені|мене|ти|тобі|ви|вам)\b",
    re.IGNORECASE,
)


def _word_character(character: str) -> bool:
    return (
        character.isalnum()
        or character in "_'-\u2019"
        or unicodedata.category(character).startswith("M")
    )


def is_context_dependent(text: str) -> bool:
    text = text.strip()
    units = utf16_len(text)
    return (
        units < 200
        or text.startswith(_DIALOGUE_START)
        or text[:1].islower()
        or (units < 400 and _PRONOUN.search(text) is not None)
    )


def preceding_context(preceding: Sequence[str], budget: int) -> tuple[str, ...]:
    """Keep up to two recent source texts and trim at a complete word."""
    context: list[str] = []
    for previous in reversed(preceding):
        if not budget or len(context) == 2:
            break
        text = previous.strip()
        if not text:
            continue
        size = utf16_len(text)
        if size <= budget:
            context.append(text)
            budget -= size
            continue
        start = len(text)
        while start:
            units = 2 if ord(text[start - 1]) > 0xFFFF else 1
            if units > budget:
                break
            budget -= units
            start -= 1
        if (
            0 < start < len(text)
            and _word_character(text[start - 1])
            and _word_character(text[start])
        ):
            while start < len(text) and not text[start].isspace():
                start += 1
        if suffix := text[start:].lstrip():
            context.append(suffix)
        break
    return tuple(reversed(context))
