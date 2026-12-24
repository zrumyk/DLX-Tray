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
# DLX can answer with these although it got the others.
_SINGLE_MARKS = "\u2018\u2019\u201a\u2039\u203a'"
_ANY_MARK = re.compile(f"[{_MARKS}]")
_USER_MARKS = frozenset(_MARKS + _SINGLE_MARKS)
_QUOTED = re.compile(f"[{_MARKS}]([^{_MARKS}\\n]+)[{_MARKS}]")
_CLOSING = re.compile(rf"[.,;:!?\u2026]*([{_MARKS}{_SINGLE_MARKS}])(?!\w)")
_SENTENCE_START = re.compile(rf"(?:^|[.!?\u2026:\n])[\s{_MARKS}(]*$")

# English nouns whose plural looks like the singular.
_SAME_PLURAL = frozenset(
    ("aircraft", "series", "species", "sheep", "fish", "deer", "means", "offspring")
)
_POSSESSIVE = re.compile(r"['\u2019]s\b")
# An address, a path or code, where every letter counts.
_LITERAL = re.compile(r"@|://|www\.|[\\=<>]")
_JOINING = frozenset("-\u2011@/_&#")
# German nouns with these endings can look the same in the plural.
_UNCLEAR_NUMBER = re.compile(
    r"(?:er|el|en|chen|lein|ge[^\W\d_]{2,}e|ende|amte|ellte|ndte|annte|ierte|nete|sene)$"
)
_GENITIVE = frozenset(("des", "eines", "dieses", "jenes", "jedes", "keines")).union(
    ("meines", "deines", "seines", "ihres", "unseres", "eures")
)
_SINGULAR = _GENITIVE.union(
    ("das", "dem", "ein", "eine", "einen", "einem", "einer"), ("im", "am", "zum", "vom", "beim")
)
# The ending of an adjective between such a word and the noun, "en" after all others.
_ADJECTIVE = {"das": ("e",), "eine": ("e",), "ein": ("er", "es")}
# "Das hatte Fenster" has no adjective.
_VERBS = frozenset(("hatte", "hätte", "wurde", "würde", "wäre", "sollte", "könnte", "brauchte"))
_WORDS_BEFORE = re.compile(rf"(?:(\w+)\s+)?(\w+)\s+[{_MARKS}]?$")


def _family(language: Language) -> Language:
    return Language.EN if language in _ENGLISH else language


def _inserts(source: Language, target: Language) -> bool:
    return (
        source in _INSERTING_SOURCES
        and target in _INSERTING_TARGETS
        and source is not _family(target)
    )


def inserting_sources(target: Language) -> tuple[Language, ...]:
    """The source languages whose terms go into the text for this target language."""
    return tuple(source for source in _INSERTING_SOURCES if _inserts(source, target))


@lru_cache(maxsize=16)
def _finder(terms: tuple[str, ...]) -> TermFinder:
    return TermFinder(terms)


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
def _shared(entries: tuple[GlossaryEntry, ...]) -> _Entries:
    return _Entries(entries)


@dataclass(frozen=True, slots=True)
class InsertedTerms:
    """A text with target terms in it, and how to get a clean answer."""

    text: str
    # The source and the target of each inserted term, in the order of the text.
    pairs: tuple[tuple[str, str], ...]
    # How many of them got quotation marks from the app.
    _marked: int
    # The quotation marks in the text itself.
    _own_marks: int
    # Terms that the user has quoted in one of their places.
    _quoted_by_user: frozenset[str]

    def clean(self, answer: str) -> str:
        """Remove the quotation marks that the app has added."""
        pairs = [match.span() for match in _QUOTED.finditer(answer)]
        if self._own_marks or len(pairs) != self._marked:
            ours = {target for _, target in self.pairs} - self._quoted_by_user
            pairs = sorted({pair for target in ours for pair in _marks_around(target, answer)})
            if self._own_marks:
                # DLX can drop one of two nested pairs. The rest is what the user wrote.
                added = max(0, (len(_ANY_MARK.findall(answer)) - self._own_marks) // 2)
                double = [pair for pair in pairs if answer[pair[0]] in _MARKS]
                pairs = [pair for pair in pairs if pair not in double[added:]]
        for position in sorted({edge for start, end in pairs for edge in (start, end - 1)})[::-1]:
            answer = answer[:position] + answer[position + 1 :]
        return answer


def _marks_around(target_term: str, text: str) -> Iterator[tuple[int, int]]:
    """Find the forms of a term in quotation marks. Some languages put a comma inside."""
    for place in _finder((canonical_term(target_term),)).places(text):
        closing = _CLOSING.match(text, place.end)
        if closing is None or not place.start:
            continue
        opening = text[place.start - 1]
        kind = _MARKS if closing[1] in _MARKS else _SINGLE_MARKS
        if opening in kind:
            yield place.start - 1, closing.end()


def _is_literal(text: str, place: TermPlace) -> bool:
    """Whether the place is a part of an address, a path, code or a compound with a hyphen."""
    before, after = text[: place.start][-1:], text[place.end : place.end + 2]
    if (
        before in _JOINING
        or after[:1] in _JOINING
        or before == "."
        or (after[:1] == "." and after[1:].isalnum())
    ):
        return True
    start, end = place.start, place.end
    while start and not text[start - 1].isspace():
        start -= 1
    while end < len(text) and not text[end].isspace():
        end += 1
    return _LITERAL.search(text, start, end) is not None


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
    near = set[str]()
    if before is not None:
        near.add(before[2].casefold())
        # "Ein altes Fenster", but not "ein paar Fenster", "das sind Fenster", "im Sommer Fenster".
        first, second = (before[1] or "").casefold(), before[2]
        if (
            second.islower()
            and second.endswith(_ADJECTIVE.get(first, ("en",)))
            and second not in _VERBS
        ):
            near.add(first)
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
        # The cache reads every entry to find them, which is too slow for each paragraph.
        self._ready: dict[int, _Entries] = {}

    def _prepared(self, glossary: TermGlossary) -> _Entries:
        ready = self._ready.get(id(glossary))
        if ready is None:
            ready = self._ready[id(glossary)] = _shared(glossary.entries)
        return ready

    def __bool__(self) -> bool:
        return bool(self._glossaries)

    @property
    def inserts(self) -> bool:
        """Whether terms go into the text. Otherwise there is only the hint."""
        return self._inserting is not None

    def _for(self, source: Language) -> TermGlossary | None:
        """An exact source language wins over any language."""
        return next(
            (item for item in self._glossaries if item.source == source),
            next((item for item in self._glossaries if item.source is Language.AUTO), None),
        )

    @property
    def language(self) -> Language:
        """The source language of the inserted terms."""
        return self._language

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
        for place, entry in self._prepared(self._inserting).find(text):
            if _is_literal(text, place) or not _has_dictionary_form(
                self._language, entry, text, place
            ):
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
            if (
                text[: place.start][-1:] in _USER_MARKS
                and text[place.end : place.end + 1] in _USER_MARKS
            ):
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
            len(_ANY_MARK.findall(text)),
            frozenset(quoted),
        )

    def missing(
        self, sources: Iterable[str], answer: str | Iterable[str], detected: Language | None
    ) -> tuple[MissingTerm, ...]:
        """Return the terms of the source that the answer, or its parts, have in no known form."""
        glossary = self._for(
            detected or Language.AUTO if self._source is Language.AUTO else self._source
        )
        if glossary is None:
            return ()
        entries = self._prepared(glossary)
        found = dict.fromkeys(
            MissingTerm(entry.source_term.strip(), entry.target_term.strip())
            for text in sources
            for _, entry in entries.find(text)
        )
        targets = {term: canonical_term(term.target_term) for term in found}
        if not targets:
            return ()
        finder = TermFinder(targets.values())
        parts = (answer,) if isinstance(answer, str) else answer
        present = {place.term for part in parts for place in finder.places(part)}
        return tuple(term for term, target in targets.items() if target not in present)


def split_with_terms(
    text: str, max_units: int, terms: ChosenTerms
) -> tuple[list[Chunk], dict[str, InsertedTerms]]:
    """Split a segment so that every part fits also with the terms in it."""
    budget = max_units
    known: dict[str, InsertedTerms | None] = {}
    while True:
        chunks = chunker.split_segment(text, budget)
        for chunk in chunks:
            if chunk.text not in known:
                known[chunk.text] = terms.insert(chunk.text)
        inserted = {chunk.text: item for chunk in chunks if (item := known[chunk.text])}
        units, longest = max(
            ((chunker.utf16_len(item.text), part) for part, item in inserted.items()),
            default=(0, ""),
        )
        if units <= max_units:
            return chunks, inserted
        budget = min(budget * max_units // units, chunker.utf16_len(longest) - 1)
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
