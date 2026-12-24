"""Put glossary terms into a text for DLX and look for them in the answer (ADR-081)."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache

from dlx_tray.contracts.glossary_match import TermFinder, TermPlace, canonical_term
from dlx_tray.core import chunker
from dlx_tray.core.models import Chunk, GlossaryEntry, Language, MissingTerm, TermGlossary

_ENGLISH = (Language.EN, Language.EN_US, Language.EN_GB)
# The live check covered these languages. From Ukrainian the hint is better.
_INSERTING_SOURCES = {Language.EN: ("\u201c", "\u201d"), Language.DE: ("\u201e", "\u201c")}
_INSERTING_TARGETS = (*_ENGLISH, Language.DE, Language.UK)

_MARKS = '\u00ab\u00bb\u201e\u201c\u201d"'
_ANY_MARK = re.compile(f"[{_MARKS}]")
_QUOTED = re.compile(f"[{_MARKS}]([^{_MARKS}\\n]+)[{_MARKS}]")
_CLOSING = re.compile(rf"[.,;:!?\u2026]*[{_MARKS}]")
_SENTENCE_START = re.compile(rf"(?:^|[.!?\u2026:\n])[\s{_MARKS}(]*$")

# English nouns whose plural looks like the singular.
_SAME_PLURAL = frozenset(
    ("aircraft", "series", "species", "sheep", "fish", "deer", "means", "offspring")
)
_POSSESSIVE = re.compile(r"['\u2019]s\b")
# German nouns with these endings can look the same in the plural.
_UNCLEAR_NUMBER = re.compile(r"(?:er|el|en|chen|lein|ge[^\W\d_]{2,}e)$")
_GENITIVE = frozenset(("des", "eines", "dieses", "jenes", "jedes", "keines")).union(
    ("meines", "deines", "seines", "ihres", "unseres", "eures")
)
_SINGULAR = _GENITIVE.union(
    ("das", "dem", "ein", "eine", "einen", "einem", "einer"), ("im", "am", "zum", "vom", "beim")
)
_WORDS_BEFORE = re.compile(rf"(?:(\w+)\s+)?(\w+)\s+[{_MARKS}]?$")


def _family(language: Language) -> Language:
    return Language.EN if language in _ENGLISH else language


def _inserts(source: Language, target: Language) -> bool:
    return (
        source in _INSERTING_SOURCES
        and target in _INSERTING_TARGETS
        and source is not _family(target)
    )


@lru_cache(maxsize=16)
def _finder(terms: tuple[str, ...]) -> TermFinder:
    return TermFinder(terms)


def _is_present(target_term: str, text: str) -> bool:
    return bool(_finder((canonical_term(target_term),)).places(text))


class _Entries:
    """The entries of one glossary, ready for a search."""

    def __init__(self, entries: Iterable[GlossaryEntry]) -> None:
        self._entries: dict[str, GlossaryEntry] = {}
        for entry in entries:
            key = canonical_term(entry.source_term)
            old = self._entries.get(key)
            if (
                key
                and entry.target_term.strip()
                and (
                    old is None
                    or (-entry.priority, entry.target_term) < (-old.priority, old.target_term)
                )
            ):
                self._entries[key] = entry
        self._finder = TermFinder(self._entries)

    def find(self, text: str) -> list[tuple[TermPlace, GlossaryEntry]]:
        """Return the places without overlaps. The longest term wins, then the first one."""
        chosen: list[tuple[TermPlace, GlossaryEntry]] = []
        places = []
        for place in self._finder.places(text):
            entry = self._entries[place.term]
            # The abbreviation "US" is not the word "us".
            term = entry.source_term.strip()
            if not (len(term) > 1 and term.isupper()) or text[place.start : place.end].isupper():
                places.append((place, entry))
        starts: list[int] = []
        ends: list[int] = []
        for place, entry in sorted(
            places, key=lambda item: (item[0].start - item[0].end, item[0].start, item[0].term)
        ):
            index = bisect_right(starts, place.start)
            if (index == 0 or ends[index - 1] <= place.start) and (
                index == len(starts) or place.end <= starts[index]
            ):
                starts.insert(index, place.start)
                ends.insert(index, place.end)
                chosen.append((place, entry))
        chosen.sort(key=lambda item: item[0].start)
        return chosen


@lru_cache(maxsize=8)
def _prepared(entries: tuple[GlossaryEntry, ...]) -> _Entries:
    return _Entries(entries)


@dataclass(frozen=True, slots=True)
class InsertedTerms:
    """A text with target terms in it, and how to get a clean answer."""

    text: str
    # The source and the target of each inserted term, in the order of the text.
    pairs: tuple[tuple[str, str], ...]
    # How many of them got quotation marks from the app.
    _marked: int
    _text_has_marks: bool
    # Terms that the user has quoted in one of their places.
    _quoted_by_user: frozenset[str]

    def clean(self, answer: str) -> str:
        """Remove the quotation marks that the app has added."""
        pairs = [match.span() for match in _QUOTED.finditer(answer)]
        if self._text_has_marks or len(pairs) != self._marked:
            ours = {target for _, target in self.pairs} - self._quoted_by_user
            pairs = [pair for target in ours for pair in _marks_around(target, answer)]
        for position in sorted({position for start, end in pairs for position in (start, end - 1)})[
            ::-1
        ]:
            answer = answer[:position] + answer[position + 1 :]
        return answer


def _marks_around(target_term: str, text: str) -> Iterator[tuple[int, int]]:
    """Find the forms of a term in quotation marks. Some languages put a comma inside."""
    for place in _finder((canonical_term(target_term),)).places(text):
        closing = _CLOSING.match(text, place.end)
        if closing is not None and place.start and text[place.start - 1] in _MARKS:
            yield place.start - 1, closing.end()


def _has_dictionary_form(
    language: Language, entry: GlossaryEntry, text: str, place: TermPlace
) -> bool:
    """Whether the place is surely singular, because the inserted term will be."""
    found = text[place.start : place.end]
    if language is Language.EN:
        return (
            canonical_term(found) == place.term
            and place.term.split()[-1] not in _SAME_PLURAL
            and _POSSESSIVE.match(text, place.end) is None
        )
    words, terms = found.split(), entry.source_term.split()
    if len(words) != len(terms):
        return False
    for word, term in zip(words[:-1], terms[:-1], strict=True):
        if canonical_term(word) != canonical_term(term) and not (word.islower() and term.islower()):
            return False
    before = _WORDS_BEFORE.search(text, max(0, place.start - 80), place.start)
    near = {word.casefold() for word in before.groups() if word} if before else set[str]()
    last, term = canonical_term(words[-1]), canonical_term(terms[-1])
    if last == term:
        return not _UNCLEAR_NUMBER.search(term) or bool(near & _SINGULAR)
    return last in (term + "s", term + "es") and bool(near & _GENITIVE)


class ChosenTerms:
    """What the chosen glossaries mean for one pair of languages."""

    def __init__(
        self, glossaries: Sequence[TermGlossary], source: Language, target: Language
    ) -> None:
        self._source = source
        self._glossaries = [item for item in glossaries if item.target == target and item.entries]
        glossary = None
        if source is not Language.AUTO:
            glossary = self._for(source)
        elif len(self._glossaries) == 1:
            glossary = self._glossaries[0]
        language = source if source is not Language.AUTO or glossary is None else glossary.source
        self._inserting = glossary if glossary and _inserts(language, target) else None
        self._language = language

    def __bool__(self) -> bool:
        return bool(self._glossaries)

    def _for(self, source: Language) -> TermGlossary | None:
        """An exact source language wins over any language."""
        return next(
            (item for item in self._glossaries if item.source == source),
            next((item for item in self._glossaries if item.source is Language.AUTO), None),
        )

    def fits(self, detected: Language | None) -> bool:
        """Whether an answer to a text with terms can stay."""
        return self._source is not Language.AUTO or detected in (None, self._language)

    def insert(self, text: str) -> InsertedTerms | None:
        """Return the text for DLX, or nothing if it stays as it is."""
        if self._inserting is None:
            return None
        parts: list[str] = []
        pairs: list[tuple[str, str]] = []
        quoted: set[str] = set()
        marked = offset = 0
        for place, entry in _prepared(self._inserting.entries).find(text):
            if not _has_dictionary_form(self._language, entry, text, place):
                continue
            found = text[place.start : place.end]
            source, target = entry.source_term.strip(), entry.target_term.strip()
            term = target
            if found.isupper() and not source.isupper():
                term = term.upper()
            elif found[0].isupper() and (
                source[0].islower()
                or _SENTENCE_START.search(text, max(0, place.start - 20), place.start)
            ):
                term = term[0].upper() + term[1:]
            if text[place.start - 1 : place.start] in tuple(_MARKS) and text[
                place.end : place.end + 1
            ] in tuple(_MARKS):
                quoted.add(target)
            else:
                opening, closing = _INSERTING_SOURCES[self._language]
                term = opening + term + closing
                marked += 1
            parts += text[offset : place.start], term
            offset = place.end
            pairs.append((place.term, target))
        if not pairs:
            return None
        return InsertedTerms(
            "".join(parts) + text[offset:],
            tuple(pairs),
            marked,
            _ANY_MARK.search(text) is not None,
            frozenset(quoted),
        )

    def missing(
        self, sources: Iterable[str], answer: str, detected: Language | None
    ) -> tuple[MissingTerm, ...]:
        """Return the terms of the source that the answer has in no known form."""
        glossary = self._for(
            detected or Language.AUTO if self._source is Language.AUTO else self._source
        )
        if glossary is None:
            return ()
        entries = _prepared(glossary.entries)
        found = dict.fromkeys(
            MissingTerm(entry.source_term.strip(), entry.target_term.strip())
            for text in sources
            for _, entry in entries.find(text)
        )
        return tuple(term for term in found if not _is_present(term.target_term, answer))


def split_with_terms(
    text: str, max_units: int, terms: ChosenTerms
) -> tuple[list[Chunk], dict[str, InsertedTerms]]:
    """Split a segment so that every part fits also with the terms in it."""
    budget = max_units
    while True:
        chunks = chunker.split_segment(text, budget)
        inserted = {
            chunk.text: item for chunk in chunks if (item := terms.insert(chunk.text)) is not None
        }
        longest = max((chunker.utf16_len(item.text) for item in inserted.values()), default=0)
        if longest <= max_units:
            return chunks, inserted
        budget = min(budget - 1, budget * max_units // longest)
        if budget < max_units // 2:
            # Small parts would lose their sentence, so the longest ones go without terms.
            return chunks, {
                part: item
                for part, item in inserted.items()
                if chunker.utf16_len(item.text) <= max_units
            }


def inserted_pairs(
    chunks: Iterable[Chunk], inserted: Mapping[str, InsertedTerms]
) -> tuple[tuple[str, str], ...]:
    """Return what the cache key of a segment has to hold."""
    return tuple(
        pair for chunk in chunks if (item := inserted.get(chunk.text)) for pair in item.pairs
    )
