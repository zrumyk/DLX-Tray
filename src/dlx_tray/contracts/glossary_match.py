"""Match canonical glossary entries against individual source segments."""

# ruff: noqa: RUF001
# The compiled alphabet and suffix table deliberately use Cyrillic letters.

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import NamedTuple, Protocol
from unicodedata import category, is_normalized, normalize

MAX_BLOCK_TERMS = 150
MAX_GLOSSARY_POS_CHARS = 80
MAX_GLOSSARY_NOTE_CHARS = 500
_MIN_STEM_CHARS = 4
_LETTERS = re.compile(r"[^\W\d_]+")
_LATIN = re.compile(r"[a-zà-öø-ÿ]+")
_UKRAINIAN = re.compile(r"[а-щьюяєіїґ]+")
_LATIN_ENDINGS = ("est", "ing", "ed", "em", "en", "er", "ern", "es", "e", "n", "s")
# "Haus" becomes "Häuser", "Garten" becomes "Gärten".
_UMLAUT = re.compile(r"(.*?)(au|[aou])([^aeiouyäöü]*(?:e[lnr])?)")
_UMLAUTS = {"a": "ä", "o": "ö", "u": "ü", "au": "äu"}
_PLAIN_VOWELS = str.maketrans("äöü", "aou")
_VOWELS = frozenset("aeiouyаеиіоуюяєї")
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
# Endings of a case that no dictionary form has.
_UKRAINIAN_CASES = ("ої", "ом", "ем", "єм", "ам", "ям", "ах", "ях")
_SOFTENED = {"г": "з", "к": "ц", "х": "с"}
_OPEN_SYLLABLE = re.compile(r"(.*)[ое]([^аеиіоуюяєї]+)")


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


def _ukrainian_forms(word: str) -> list[str]:
    stem, ending = next(
        (
            (word[: -len(ending)], ending)
            for ending in _UKRAINIAN_ENDINGS
            if len(word) - len(ending) >= _MIN_STEM_CHARS and word.endswith(ending)
        ),
        (word, ""),
    )
    forms = [rf"{re.escape(stem)}(?:{'|'.join((*_UKRAINIAN_ENDINGS, *_UKRAINIAN_CASES))})?"]
    if stem[-1] in _SOFTENED:
        # "книга" becomes "книзі".
        forms.append(f"{re.escape(stem[:-1])}{_SOFTENED[stem[-1]]}і")
    if ending in ("а", "я", "о") and (syllable := _OPEN_SYLLABLE.fullmatch(stem)):
        # "сторона" becomes "сторін".
        forms.append(f"{re.escape(syllable[1])}і{re.escape(syllable[2])}")
    return forms


def _latin_forms(word: str, *, is_last: bool) -> list[str]:
    forms = [rf"{re.escape(word)}(?:{'|'.join(_LATIN_ENDINGS)})?"]
    if word[-1] == "y" and word[-2] not in _VOWELS:
        forms.append(f"{re.escape(word[:-1])}ies")
    if parts := _UMLAUT.fullmatch(word):
        forms.append(f"{re.escape(parts[1] + _UMLAUTS[parts[2]] + parts[3])}(?:e|en|er|ern|n)?")
    if word[-1] == "e" and not is_last:
        # An adjective: "kleine Fracht", "kleiner Fracht". A noun would match "officer".
        forms.append(f"{re.escape(word)}[rm]")
    return forms


def _word_pattern(word: str, *, is_last: bool) -> str:
    if len(word) >= _MIN_STEM_CHARS:
        if _UKRAINIAN.fullmatch(word):
            return f"(?:{'|'.join(_ukrainian_forms(word))})"
        if _LATIN.fullmatch(word):
            return f"(?:{'|'.join(_latin_forms(word, is_last=is_last))})"
    return re.escape(word)


def _term_pattern(term: str) -> re.Pattern[str]:
    parts = []
    offset = 0
    words = list(_LETTERS.finditer(term))
    for index, match in enumerate(words):
        parts.append(re.escape(term[offset : match.start()]))
        parts.append(_word_pattern(match[0], is_last=index == len(words) - 1))
        offset = match.end()
        if offset == len(term) or not _word_character(term[offset]):
            # Try the other endings unless the word ends here.
            parts.append(r"(?!\w)")
    parts.append(re.escape(term[offset:]))
    return re.compile("".join(parts))


def _is_whole(text: str, start: int, end: int) -> bool:
    return (start == 0 or not _word_character(text[start - 1])) and (
        end == len(text) or not _word_character(text[end])
    )


def _contains_term(text: str, pattern: re.Pattern[str]) -> bool:
    match = pattern.search(text)
    while match is not None:
        if _is_whole(text, *match.span()):
            return True
        match = pattern.search(text, match.start() + 1)
    return False


class TermPlace(NamedTuple):
    """Where a term stands in the original text."""

    start: int
    end: int
    term: str


def _fold_with_offsets(text: str) -> tuple[str, list[int] | None]:
    """Fold a text and return where each folded letter begins, or None if nothing moved."""
    folded = text.casefold()
    if len(folded) == len(text) and is_normalized("NFC", folded) and is_normalized("NFC", text):
        return folded, None
    parts: list[str] = []
    offsets: list[int] = []
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and category(text[end]).startswith("M"):
            end += 1
        parts.append(_fold(text[start:end]))
        offsets.extend([start] * len(parts[-1]))
        start = end
    offsets.append(len(text))
    return "".join(parts), offsets


def _index_key(word: str) -> str:
    """The start of a word that its forms share. A vowel after it can change."""
    first, second = word[0].translate(_PLAIN_VOWELS), word[1:2].translate(_PLAIN_VOWELS)
    return first if second in _VOWELS else first + second


class TermFinder:
    """Find the forms of many terms in one pass over a text."""

    def __init__(self, canonical_terms: Iterable[str]) -> None:
        self._by_start: dict[str, list[str]] = {}
        self._others: list[str] = []
        self._patterns: dict[str, re.Pattern[str]] = {}
        for term in dict.fromkeys(filter(None, canonical_terms)):
            word = _LETTERS.match(term)
            if word is not None:
                self._by_start.setdefault(_index_key(word[0]), []).append(term)
            else:
                self._others.append(term)

    def _pattern(self, term: str) -> re.Pattern[str]:
        pattern = self._patterns.get(term)
        if pattern is None:
            pattern = self._patterns[term] = _term_pattern(term)
        return pattern

    def places(self, text: str) -> list[TermPlace]:
        """Return every place in the order of the text. Places of different terms can overlap."""
        folded, offsets = _fold_with_offsets(text)
        found = []
        for word in _LETTERS.finditer(folded):
            start = word.start()
            for term in self._by_start.get(_index_key(word[0]), ()):
                match = self._pattern(term).match(folded, start)
                if match is not None and _is_whole(folded, start, match.end()):
                    found.append((start, match.end(), term))
        for term in self._others:
            found.extend(
                (*match.span(), term)
                for match in self._pattern(term).finditer(folded)
                if _is_whole(folded, *match.span())
            )
        found.sort()
        if offsets is None:
            return [TermPlace(*place) for place in found]
        return [TermPlace(offsets[start], offsets[end], term) for start, end, term in found]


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
