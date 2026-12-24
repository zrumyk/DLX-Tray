"""Put glossary terms into a text for DLX, clean its answer and look for missing terms.

The sentences and the answers come from the live check of 24 December 2026 (ADR-081).
"""

# ruff: noqa: RUF001

from time import perf_counter

import pytest

from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.glossary_terms import ChosenTerms, InsertedTerms, split_with_terms
from dlx_tray.core.models import GlossaryEntry, Language, MissingTerm, TermGlossary

EN, DE, UK, US, AUTO = Language.EN, Language.DE, Language.UK, Language.EN_US, Language.AUTO
_TERMS = (
    {EN: "harbor office", DE: "Hafenkontor", UK: "портова контора"},
    {EN: "tide ledger", DE: "Gezeitenbuch", UK: "припливна книга"},
    {EN: "night watch", DE: "Nachtwache", UK: "нічна варта"},
    {EN: "party", DE: "Partei", UK: "сторона"},
    {EN: "boathouse", DE: "Bootshaus", UK: "елінг"},
    {EN: "small freight", DE: "kleine Fracht", UK: "дрібний вантаж"},
    {EN: "Greywick", DE: "Grauwiek", UK: "Сіровик"},
    {EN: "HRC", DE: "HRK", UK: "ПРС"},
)


def _glossary(source: Language, target: Language) -> TermGlossary:
    language = EN if target is US else target
    return TermGlossary(
        source,
        target,
        tuple(
            GlossaryEntry(term[EN if source is AUTO else source], term[language]) for term in _TERMS
        ),
    )


def _one(source: Language, target: Language, *pairs: tuple[str, str]) -> ChosenTerms:
    entries = tuple(GlossaryEntry(*pair) for pair in pairs)
    return ChosenTerms([TermGlossary(source, target, entries)], source, target)


@pytest.mark.parametrize("chosen", [None, AUTO])
@pytest.mark.parametrize(
    ("source", "target", "text", "sent", "answer", "clean"),
    [
        (
            EN,
            UK,
            "The harbor office opens at eight, but nobody answers the phone before nine.",
            "The “портова контора” opens at eight, but nobody answers the phone before nine.",
            "«Портова контора» відкривається о восьмій, але до дев’ятої ніхто не відповідає.",
            "Портова контора відкривається о восьмій, але до дев’ятої ніхто не відповідає.",
        ),
        (
            EN,
            UK,
            "The old tide ledger burned, so the clerk started a new tide ledger.",
            "The old “припливна книга” burned, so the clerk started a new “припливна книга”.",
            "Стара «припливна книга» згоріла, тому клерк завів нову «припливну книгу».",
            "Стара припливна книга згоріла, тому клерк завів нову припливну книгу.",
        ),
        (
            DE,
            UK,
            "Die letzte Seite des Gezeitenbuchs fehlt.",
            "Die letzte Seite des „припливна книга“ fehlt.",
            "Остання сторінка «припливної книги» відсутня.",
            "Остання сторінка припливної книги відсутня.",
        ),
        (
            DE,
            US,
            "Mit kleiner Fracht braucht die Fähre eine Stunde länger.",
            "Mit „small freight“ braucht die Fähre eine Stunde länger.",
            'With "small freight," the ferry takes an hour longer.',
            "With small freight, the ferry takes an hour longer.",
        ),
        (
            EN,
            DE,
            "The HRC sent two divers after the storm.",
            "The “HRK” sent two divers after the storm.",
            "Die „HRK“ schickte nach dem Sturm zwei Taucher los.",
            "Die HRK schickte nach dem Sturm zwei Taucher los.",
        ),
    ],
)
def test_live_sentences(
    source: Language,
    target: Language,
    text: str,
    sent: str,
    answer: str,
    clean: str,
    chosen: Language | None,
) -> None:
    terms = ChosenTerms([_glossary(source, target)], chosen or source, target)
    inserted = terms.insert(text)
    assert inserted is not None and inserted.text == sent
    assert inserted.clean(answer) == clean
    assert terms.missing([text], clean, source) == ()


@pytest.mark.parametrize(
    ("source", "target", "text"),
    [
        (EN, UK, "Three boats are waiting near the boathouses."),
        (EN, UK, "The harbor office's door"),
        (DE, UK, "Drei Boote warten bei den Bootshäusern."),
        (DE, UK, "Er las Gezeitenbuchs Seiten."),
        (UK, US, "Портова контора відчиняється о восьмій."),
        (UK, DE, "ПРС надіслала двох водолазів."),
        (EN, US, "The harbor office"),
        (EN, Language.PL, "The harbor office"),
        (Language.PL, UK, "HRC"),
    ],
)
def test_these_texts_stay_as_they_are(source: Language, target: Language, text: str) -> None:
    entries = tuple(
        GlossaryEntry(word, "слово") for term in _TERMS for word in (term[EN], term[DE], term[UK])
    )
    terms = ChosenTerms([TermGlossary(source, target, entries)], source, target)
    assert terms.insert(text) is None
    assert len(terms.missing([text], "Щось інше", source)) == 1


@pytest.mark.parametrize(
    ("text", "inserted"),
    [
        ("Das Fenster ist offen.", True),
        ("Im alten Fenster steht Licht.", True),
        ("Die Fenster sind offen.", False),
        ("Fenster sind offen.", False),
        ("Das Gebäude ist alt.", True),
        ("Alte Gebäude stehen leer.", False),
        ("Der Preis des Autos steigt.", True),
        ("Autos sind teuer.", False),
        ("Am Tag der Arbeit ruht alles.", True),
        ("Die Tage der Arbeit sind lang.", False),
        ("Wir brauchen ein paar Fenster.", False),
        ("Er putzt im Sommer Fenster.", False),
        ("Viele Beamte warten.", False),
        ("Viele Erwachsene warten.", False),
        ("Das sind Fenster.", False),
        ("Das waren Fenster.", False),
        ("Das hatte Fenster.", False),
        ("Das alte Fenster klemmt.", True),
        ("Ein altes Fenster klemmt.", True),
        ("Vor dem alten Fenster", True),
        ("Ein Beamter wartet.", False),
        ("Der Brief eines Beamte", True),
    ],
)
def test_german_number_has_to_be_clear(text: str, inserted: bool) -> None:
    pairs = (
        ("Fenster", "a"),
        ("Gebäude", "b"),
        ("Auto", "c"),
        ("Tag der Arbeit", "d"),
        ("Beamte", "e"),
        ("Erwachsene", "f"),
    )
    assert (_one(DE, UK, *pairs).insert(text) is not None) is inserted


@pytest.mark.parametrize(
    ("text", "sent"),
    [
        # The longest term wins, and the same place is used once.
        ("harbor office", "“портова контора”"),
        ("the Harbor Office", "the “Портова контора”"),
        ("HARBOR OFFICE", "“ПОРТОВА КОНТОРА”"),
        ("in office. Office", "in “бюро”. “Бюро”"),
        # An abbreviation is not the word that looks like it.
        ("Tell us, US", "Tell us, “США”"),
        # A mark in the text belongs to the user.
        ("the “harbor office” and office", "the “портова контора” and “бюро”"),
        ("three aircraft", None),
    ],
)
def test_places_and_capitals(text: str, sent: str | None) -> None:
    terms = _one(
        EN,
        UK,
        ("harbor office", "портова контора"),
        ("office", "бюро"),
        ("US", "США"),
        ("aircraft", "літак"),
    )
    inserted = terms.insert(text)
    assert (inserted.text if inserted else None) == sent


@pytest.mark.parametrize(
    ("text", "answer", "clean"),
    [
        # The marks of the user stay, whatever DLX makes of them.
        ("“Go to the office”", "«Іди до «бюро»»", "«Іди до бюро»"),
        ("the “office”", "у «бюро»", "у «бюро»"),
        ("the “office” is an office", "«бюро» – це «бюро»", "«бюро» – це «бюро»"),
        ("“Yes”, said the office", "«Так», – сказали в “Конторі”", "«Так», – сказали в “Конторі”"),
        # Without marks in the text, all of them come from the app.
        ("in the office", "у «конторці»", "у конторці"),
        ("the office", "the ‘бюро’.", "the бюро."),
        ("The “old” office", "«Старе» ‘бюро’", "«Старе» бюро"),
        ("“The office” twice", "«Бюро» двічі", "«Бюро» двічі"),
        ("the 'office'", "у 'бюро'", "у 'бюро'"),
        # DLX can drop them.
        ("in the office", "у бюро", "у бюро"),
        ("the office", "«Одне» або «друге»", "«Одне» або «друге»"),
    ],
)
def test_only_own_marks_are_removed(text: str, answer: str, clean: str) -> None:
    inserted = _one(EN, UK, ("office", "бюро")).insert(text)
    assert inserted is not None and inserted.clean(answer) == clean


def test_exact_language_and_automatic_detection() -> None:
    exact = TermGlossary(EN, UK, (GlossaryEntry("pier", "пірс"),))
    general = TermGlossary(AUTO, UK, (GlossaryEntry("pier", "мол"),))
    german = TermGlossary(DE, UK, (GlossaryEntry("Mole", "мол"),))

    def sent(glossaries: list[TermGlossary], source: Language) -> str | None:
        inserted = ChosenTerms(glossaries, source, UK).insert("a pier")
        return inserted.text if inserted else None

    assert sent([general, exact], EN) == "a “пірс”"
    assert sent([general], EN) == "a “мол”"
    assert sent([exact], AUTO) == "a “пірс”"
    # The direction is unknown, or two glossaries could be meant.
    assert sent([general], AUTO) is None
    assert sent([exact, german], AUTO) is None
    assert sent([exact, TermGlossary(DE, US, german.entries)], AUTO) == "a “пірс”"
    assert sent([], EN) is None and not ChosenTerms([], EN, UK)

    terms = ChosenTerms([exact, german], AUTO, UK)
    assert terms.missing(["a pier"], "причал", EN) == (MissingTerm("pier", "пірс"),)
    assert terms.missing(["a pier"], "причал", DE) == ()
    assert terms.missing(["a pier"], "причал", None) == ()
    assert ChosenTerms([exact], AUTO, UK).fits(EN) and ChosenTerms([exact], AUTO, UK).fits(None)
    assert not ChosenTerms([exact], AUTO, UK).fits(DE)


def test_priority_and_repeated_missing_terms() -> None:
    entries = (
        GlossaryEntry("pier", "мол"),
        GlossaryEntry("Pier", "пірс", priority=2),
        GlossaryEntry("quay", "набережна"),
        GlossaryEntry("rope", " "),
    )
    terms = ChosenTerms([TermGlossary(EN, UK, entries)], EN, UK)
    inserted = terms.insert("a pier")
    assert inserted is not None and inserted.text == "a “пірс”"
    missing = terms.missing(["Piers and piers", "a rope at the quay"], "На набережній", EN)
    assert missing == (MissingTerm("Pier", "пірс"),)


def test_parts_fit_with_their_terms() -> None:
    terms = _one(EN, UK, ("pier", "дуже довга назва причалу"))
    text = "We met at the pier by noon. " * 60
    chunks, inserted = split_with_terms(text, 300, terms)
    assert "".join(chunk.text + chunk.separator for chunk in chunks) == text
    assert inserted and all(utf16_len(item.text) <= 300 for item in inserted.values())
    assert all(chunk.text in inserted for chunk in chunks if "pier" in chunk.text)
    # A term that would leave only tiny parts is not inserted.
    huge = _one(EN, UK, ("pier", "ж" * 400))
    chunks, inserted = split_with_terms(text, 300, huge)
    assert not inserted and max(len(chunk.text) for chunk in chunks) > 200


@pytest.mark.parametrize(
    "text",
    [
        "Write to office@example.com",
        "See www.example.com/office?x=1",
        "https://office.example",
        "example.office",
        "office.example",
        "C:\\office\\plan",
        "<a href='office'>",
        "the office-goer",
        "back_office a_b",
        "home/office",
    ],
)
def test_addresses_paths_and_compounds_stay(text: str) -> None:
    terms = _one(EN, UK, ("office", "бюро"))
    assert terms.insert(text) is None
    inserted = terms.insert("Our office. Next")
    assert inserted is not None and inserted.text == "Our “бюро”. Next"


def test_performance_of_many_terms() -> None:
    entries = tuple(
        GlossaryEntry(f"word{chr(97 + n % 26)}{n} pier", f"слово{n}") for n in range(300)
    )
    terms = ChosenTerms([TermGlossary(EN, UK, entries)], EN, UK)
    text = " ".join(f"The {entry.source_term} is old." for entry in entries)
    started = perf_counter()
    assert len(terms.missing([text], "Зовсім інший текст. " * 20_000, EN)) == 300
    assert perf_counter() - started < 5


def test_long_sentences_are_split_in_few_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    terms = _one(EN, UK, ("pier", "дуже довга назва причалу"))
    calls: list[str] = []
    insert = ChosenTerms.insert

    def count(self: ChosenTerms, text: str) -> InsertedTerms | None:
        calls.append(text)
        return insert(self, text)

    monkeypatch.setattr(ChosenTerms, "insert", count)
    text = ("we met at the old pier by the calm river " * 8 + "ends here. ") * 6
    chunks, inserted = split_with_terms(text, 1000, terms)
    assert "".join(chunk.text + chunk.separator for chunk in chunks) == text
    assert inserted and all(utf16_len(item.text) <= 1000 for item in inserted.values())
    assert len(calls) < 5 * len(chunks)
