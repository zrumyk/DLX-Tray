"""Send glossary terms to a scripted DLX server and keep the cache of 4.4.0 valid."""

# ruff: noqa: RUF001

import logging
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.glossary_terms import ChosenTerms
from dlx_tray.core.models import (
    Formality,
    GlossaryEntry,
    Language,
    MissingTerm,
    TermGlossary,
    TranslationOptions,
    TranslationResult,
)
from dlx_tray.core.pipeline import JobResult, TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.core.single_flight import SingleFlight
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.providers.deepl_official import DeepLOfficialTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.fallback import FallbackTranslator
from dlx_tray.services.cache import TranslationCache
from tests.fakes.fake_dlx import FakeDLXFactory

EN, DE, UK, AUTO = Language.EN, Language.DE, Language.UK, Language.AUTO
ENGLISH = TermGlossary(EN, UK, (GlossaryEntry("boathouse", "елінг"),))
GERMAN = TermGlossary(
    DE, UK, (GlossaryEntry("Bootshaus", "елінг"), GlossaryEntry("Lager", "склад"))
)
SENT = "The “елінг” is old."
TEXT = "The boathouse is old."


class Desk:
    def __init__(self, stack: ExitStack, fake_dlx: FakeDLXFactory, folder: Path) -> None:
        self.server = stack.enter_context(fake_dlx([]))
        self.server.answers = {
            SENT: "«Елінг» старий.",
            TEXT: "Човновий сарай старий.",
        }
        self.steps: list[str] = []
        self.requests: list[list[str]] = []
        self.server.on_request = self._receive
        self.dlx = stack.enter_context(DeeplxTranslator(self.server.url, self.server.token))
        self.cache = TranslationCache(folder / "cache.db")

    def _receive(self, texts: list[str], step: str) -> str:
        self.requests.append(texts)
        return self.steps.pop(0) if self.steps else step

    def job(
        self, translator: DeeplxTranslator | FallbackTranslator | None = None
    ) -> TranslationJob:
        return TranslationJob(
            translator=translator or self.dlx,
            request_delay=0,
            cache=self.cache,
            flights=SingleFlight(),
            retry_policy=RetryPolicy(max_attempts=2),
            sleep=lambda seconds, cancel: not cancel.is_set(),
        )

    def run(self, text: str, source: Language, *glossaries: TermGlossary) -> JobResult:
        options = TranslationOptions(term_glossaries=glossaries)
        return self.job().run(text, source, UK, options=options)


@pytest.fixture
def desk(fake_dlx: FakeDLXFactory, tmp_path: Path) -> Iterator[Desk]:
    with ExitStack() as stack:
        yield Desk(stack, fake_dlx, tmp_path)


@pytest.mark.parametrize("source", [EN, AUTO])
def test_terms_are_sent_once(
    desk: Desk, source: Language, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    first = desk.run(TEXT, source, ENGLISH)
    assert (first.text, first.missing_terms) == ("Елінг старий.", ())
    assert desk.run(TEXT, source, ENGLISH).text == first.text
    assert desk.requests == [[SENT]]
    # Another term is another translation. No glossary gives the plain one.
    other = TermGlossary(EN, UK, (GlossaryEntry("boathouse", "човнярня"),))
    desk.run(TEXT, source, other)
    assert desk.run(TEXT, source).text == "Човновий сарай старий."
    assert desk.requests == [[SENT], [SENT.replace("елінг", "човнярня")], [TEXT]]
    assert "елінг" not in caplog.text and "boathouse" not in caplog.text


@pytest.mark.parametrize("source", [EN, AUTO])
def test_a_hint_needs_no_request(desk: Desk, source: Language) -> None:
    text = "Two boathouses."
    # As version 4.4.0 stored it.
    plain = desk.run(text, source)
    hinted = desk.run(text, source, ENGLISH)
    assert hinted.text == plain.text and desk.requests == [[text]]
    assert hinted.missing_terms == (MissingTerm("boathouse", "елінг"),)
    assert not plain.missing_terms


def test_another_detected_language_sends_the_plain_text_once(desk: Desk) -> None:
    result = desk.run("Das Lager.\n\nNothing else.", AUTO, GERMAN)
    # The server says that this is English.
    assert desk.requests == [["Das „склад“.", "Nothing else."], ["Das Lager."]]
    assert result.text == "[UK] Das Lager.\n\n[UK] Nothing else."
    assert result.detected_source is EN and result.missing_terms == ()
    assert desk.run("Das Lager.\n\nNothing else.", AUTO, GERMAN).text == result.text
    assert len(desk.requests) == 2
    # The plain answer is also the one without a glossary.
    assert desk.run("Das Lager.", AUTO).text == "[UK] Das Lager."
    assert len(desk.requests) == 2


def test_a_failed_second_request_does_not_repeat_the_first(desk: Desk) -> None:
    desk.steps = ["ok", "503"]
    assert desk.run("Das Lager.", AUTO, GERMAN).text == "[UK] Das Lager."
    assert desk.requests == [["Das „склад“."], ["Das Lager."], ["Das Lager."]]


def test_plain_entry_of_a_fitting_language_is_not_used(desk: Desk) -> None:
    assert desk.run(TEXT, AUTO).detected_source is EN
    assert desk.run(TEXT, AUTO, ENGLISH).text == "Елінг старий."
    # Two glossaries for one target give only the hint, from the detected language.
    result = desk.run(TEXT, AUTO, ENGLISH, GERMAN)
    assert result.text == "Човновий сарай старий."
    assert result.missing_terms == (MissingTerm("boathouse", "елінг"),)
    assert desk.requests == [[TEXT], [SENT]]


def test_blank_answers_and_partial_results_keep_their_terms(desk: Desk) -> None:
    desk.steps = ["blank-last"]
    result = desk.run(f"{TEXT}\n\nAnother boathouse", EN, ENGLISH)
    assert result.text == "Елінг старий.\n\n[UK] Another елінг"
    assert desk.requests == [[SENT, "Another “елінг”"], ["Another “елінг”"]]


def test_official_api_gets_the_original_text(desk: Desk) -> None:
    official = Mock(spec=DeepLOfficialTranslator)
    official.name = "deepl"
    official.translate.return_value = [TranslationResult("Сарай старий.", EN, "deepl")]
    options = TranslationOptions(term_glossaries=(ENGLISH,))
    desk.steps = ["503"]
    job = desk.job(FallbackTranslator(desk.dlx, official))
    result = job.run(TEXT + " ", EN, UK, options=options)
    assert desk.requests == [[SENT]] and official.translate.call_args.args[0] == [TEXT]
    assert result.missing_terms == (MissingTerm("boathouse", "елінг"),)
    # DLX is asked again, and its failure does not use the quota of that API twice.
    desk.steps = ["503"]
    names: list[str] = []
    again = desk.job(FallbackTranslator(desk.dlx, official)).run(
        TEXT + " ", EN, UK, options=options, on_provider=names.append
    )
    assert again.text == "Сарай старий. " and names == ["dlx", "deepl"]
    assert len(desk.requests) == 2 and official.translate.call_count == 1
    job = desk.job(FallbackTranslator(desk.dlx, official))
    assert job.run(TEXT + " ", EN, UK, options=options).text == "Елінг старий. "


@pytest.mark.parametrize("noun", ["Depot", "Haus"])
def test_paragraph_in_two_languages_is_stored(desk: Desk, noun: str) -> None:
    """The first part has the language of the glossary, the second one has not."""
    first, second = f"Das {noun}. " + "x " * 740 + "y.", "Vom Depot. " + "z " * 700 + "w."
    detected = iter(["DE", "EN", "EN"])

    def receive(texts: list[str], step: str) -> str:
        desk.requests.append(texts)
        desk.server.detected = next(detected)
        return step

    desk.server.on_request = receive
    text = f"{first} {second}"
    german = TermGlossary(DE, UK, (GlossaryEntry("Depot", "склад"),))
    result = desk.run(text, AUTO, german)
    assert len(desk.requests) == 3 and result.error is None
    assert desk.run(text, AUTO, german).text == result.text
    assert len(desk.requests) == 3


def test_no_request_exceeds_the_limit(desk: Desk) -> None:
    long = TermGlossary(EN, UK, (GlossaryEntry("pier", "дуже довга назва старого причалу"),))
    text = (
        "We met at the pier by noon. " * 200
        + "\n\n"
        + "\n\n".join(f"Pier number {number}, then the next pier." for number in range(80))
    )
    result = desk.run(text, EN, long)
    assert not result.missing_terms and result.error is None
    assert len(desk.requests) > 4
    assert max(sum(map(utf16_len, texts)) for texts in desk.requests) <= 1500
    assert "“" not in result.text


def test_file_segments_get_terms(desk: Desk) -> None:
    texts: list[str] = []
    options = TranslationOptions(term_glossaries=(ENGLISH,))
    segments: Sequence[str] = (TEXT, "", "Two boathouses.")
    result = desk.job().run(
        "", EN, UK, file_segments=segments, on_segment=texts.append, options=options
    )
    assert texts == ["Елінг старий.", "", "[UK] Two boathouses."]
    # The term is there once, so no hint is needed.
    assert result.missing_terms == ()


def test_single_request_shares_the_cache(desk: Desk) -> None:
    request = SingleRequest(desk.dlx, cache=desk.cache)
    terms = ChosenTerms((ENGLISH,), EN, UK)
    assert request.fits(TEXT, terms)
    result = request.translate(TEXT, EN, UK, Formality.DEFAULT, Event(), terms)
    assert result.text == "Елінг старий."
    assert desk.run(TEXT, EN, ENGLISH).text == result.text
    assert desk.requests == [[SENT]]
    long = ChosenTerms((TermGlossary(EN, UK, (GlossaryEntry("a", "б" * 100),)),), EN, UK)
    assert request.fits("a. " * 10) and not request.fits("a. " * 10 + "\n\n" + "a? " * 10, long)
