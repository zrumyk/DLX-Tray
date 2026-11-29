"""Exercise Unicode term boundaries and deterministic glossary priority."""

import pytest

from dlx_tray.contracts.cloud_v1 import GlossaryTerm
from dlx_tray.contracts.glossary_match import matched_glossary
from dlx_tray.core.models import GlossaryEntry
from dlx_tray.services.glossary import GlossaryMatcher


def test_matches_whole_folded_terms_with_priority() -> None:
    entries = (
        GlossaryEntry("кіт", "cat"),
        GlossaryEntry("кот".upper(), "lower priority"),
        GlossaryEntry("кот", "cat", priority=1),
        GlossaryEntry("Кот", "tomcat", priority=1),
        GlossaryEntry("Straße", "street"),
        GlossaryEntry("café", "coffeehouse"),
        GlossaryEntry("bar", "bar"),
        GlossaryEntry("", "blank"),
    )
    text = f"кіт2, підкіт, коти, {'кот'.upper()}, STRASSE, cafe\u0301, foobar, bar_1."  # noqa: RUF001
    expected = (
        ("café", "coffeehouse", "", ""),
        ("strasse", "street", "", ""),
        ("кот", "cat", "", ""),
    )
    assert matched_glossary(text, entries) == expected
    assert matched_glossary(text, reversed(entries)) == expected


def test_combining_mark_still_counts_toward_word_boundary() -> None:
    assert matched_glossary("x\u0301", [GlossaryEntry("x", "letter")]) == ()


def test_wire_glossary_matches_like_domain_glossary() -> None:
    entries = [GlossaryTerm(source_term="Term", target_term="Equivalent")]
    assert matched_glossary("term.", entries) == (("term", "Equivalent", "", ""),)


@pytest.mark.parametrize(
    ("term", "inflection"),
    [
        ("parish register", "parish registers"),
        ("Begriff", "Begriffe"),
        ("Lebenswelt", "Lebenswelten"),
        ("tide-ledger", "tide-ledgers"),
        ("метрична книга", "метричні книги"),
        ("метрична книга", "метричними книгами"),
    ],
)
def test_inflections_keep_the_same_glossary_metadata_across_the_wire(
    term: str, inflection: str
) -> None:
    entry = GlossaryEntry(term, "Equivalent", pos=" noun ", notes=" historical sense ")
    (selected,) = GlossaryMatcher([entry]).for_block([inflection])
    wire = GlossaryTerm.from_entry(selected)
    expected = ((term.casefold(), "Equivalent", "noun", "historical sense"),)
    assert matched_glossary(inflection, [selected]) == expected
    assert matched_glossary(inflection, [wire]) == expected


def test_requires_complete_words_and_preserves_acronyms() -> None:
    entries = [GlossaryEntry(term, "x") for term in ("AI", "EU", "register", "foo foo")]
    assert matched_glossary("aided EUs AI2 pre-registering2 registers_2 preregister", entries) == ()
    assert [term.source for term in matched_glossary("(AI), EU, zfoo foo foo.", entries)] == [
        "ai",
        "eu",
        "foo foo",
    ]
