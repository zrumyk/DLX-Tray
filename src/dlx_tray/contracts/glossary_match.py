"""Match canonical glossary entries against individual source segments."""

# ruff: noqa: RUF001
# The compiled alphabet and suffix table deliberately use Cyrillic letters.

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import NamedTuple, Protocol
from unicodedata import category, normalize

MAX_BLOCK_TERMS = 150
MAX_GLOSSARY_POS_CHARS = 80
MAX_GLOSSARY_NOTE_CHARS = 500
_MIN_STEM_CHARS = 4
_LETTERS = re.compile(r"[^\W\d_]+")
_LATIN = re.compile(r"[a-zà-öø-ÿ]+")
_UKRAINIAN = re.compile(r"[а-щьюяєіїґ]+")
_LATIN_ENDINGS = ("est", "ing", "ed", "em", "en", "er", "es", "e", "n", "s")
_UKRAINIAN_ENDINGS = (
    "ого",
    "ому",
    "ими",
    "іми",
    "ами",
    "ями",
    "ові",
    "еві",
    "ей",
    "ою",
    "ею",
    "ів",
    "ій",
    "им",
    "ім",
    "их",
    "іх",
    "ий",
    "а",
    "е",
    "и",
    "і",
    "о",
    "у",
    "ю",
    "я",
    "є",
    "ї",
    "ь",
)


class GlossaryPair(Protocol):
    @property
    def source_term(self) -> str: ...

    @property
    def target_term(self) -> str: ...

    @property
    def priority(self) -> int: ...

    @property
    def pos(self) -> str | None: ...

    @property
    def notes(self) -> str | None: ...


class MatchedTerm(NamedTuple):
    source: str
    target: str
    pos: str
    note: str


def glossary_sense(entry: GlossaryPair) -> tuple[str, str]:
    """Bound legacy saved metadata identically for dispatch and cache keys."""
    return (
        (entry.pos or "").strip()[:MAX_GLOSSARY_POS_CHARS].rstrip(),
        (entry.notes or "").strip()[:MAX_GLOSSARY_NOTE_CHARS].rstrip(),
    )


def _fold(text: str) -> str:
    return normalize("NFC", normalize("NFC", text).casefold())


def canonical_term(term: str) -> str:
    return _fold(term.strip())


def _word_character(char: str) -> bool:
    return char.isalnum() or char == "_" or category(char).startswith("M")


def _word_pattern(match: re.Match[str]) -> str:
    word = match[0]
    if len(word) < _MIN_STEM_CHARS:
        return re.escape(word)
    if _UKRAINIAN.fullmatch(word):
        endings = _UKRAINIAN_ENDINGS
        stem = next(
            (
                word[: -len(ending)]
                for ending in endings
                if len(word) - len(ending) >= _MIN_STEM_CHARS and word.endswith(ending)
            ),
            word,
        )
    elif _LATIN.fullmatch(word):
        endings = _LATIN_ENDINGS
        stem = word
    else:
        return re.escape(word)
    return rf"{re.escape(stem)}(?:{'|'.join(endings)})?"


def _term_pattern(term: str) -> re.Pattern[str]:
    parts = []
    offset = 0
    for match in _LETTERS.finditer(term):
        parts.append(re.escape(term[offset : match.start()]))
        parts.append(_word_pattern(match))
        offset = match.end()
    parts.append(re.escape(term[offset:]))
    return re.compile("".join(parts))


def _contains_term(text: str, pattern: re.Pattern[str]) -> bool:
    match = pattern.search(text)
    while match is not None:
        start, end = match.span()
        if (start == 0 or not _word_character(text[start - 1])) and (
            end == len(text) or not _word_character(text[end])
        ):
            return True
        match = pattern.search(text, start + 1)
    return False


def matching_terms(segments: Iterable[str], canonical_terms: Iterable[str]) -> Iterator[str]:
    """Find regular inflections, keeping punctuation and short words exact."""
    folded = tuple(map(_fold, segments))
    for term in canonical_terms:
        pattern = _term_pattern(term)
        if term and any(_contains_term(text, pattern) for text in folded):
            yield term


def matched_glossary(text: str, entries: Iterable[GlossaryPair]) -> tuple[MatchedTerm, ...]:
    """Return sorted glossary terms with their target spellings and sense metadata.

    Equal-priority translations of the same term resolve lexicographically so reordering a
    glossary cannot change its meaning or its cache key. Distinct terms may overlap.
    """
    winners: dict[str, tuple[int, MatchedTerm]] = {}
    for entry in entries:
        term = canonical_term(entry.source_term)
        candidate = (-entry.priority, MatchedTerm(term, entry.target_term, *glossary_sense(entry)))
        if term and (term not in winners or candidate < winners[term]):
            winners[term] = candidate
    return tuple(winners[term][1] for term in matching_terms((text,), sorted(winners)))
