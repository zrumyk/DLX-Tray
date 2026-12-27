"""What the app learns about the key and the cost of a request, and the price before it."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from threading import Event

import httpx
import pytest
import respx

from dlx_tray.contracts.ai_models import (
    ExtractTermsRequest,
    PolishRequest,
    SourceSegment,
    TranslateRequest,
)
from dlx_tray.contracts.gemini_requests import extraction_call, polish_call, translation_call
from dlx_tray.core.models import (
    AnalysisTier,
    ContextBlock,
    GeminiUsageError,
    IndexedSegment,
    Language,
    RequestReport,
    StylisticRegister,
    TranslationCancelledError,
    TranslationError,
    TranslationOptions,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch, event_sleep
from dlx_tray.providers.gemini import (
    URL,
    GeminiTranslator,
    _expected,
    expected_price,
    search_price,
)
from dlx_tray.providers.gemini_usage import GeminiUsage
from dlx_tray.secrets import GeminiPlan
from tests.fakes.fake_gemini import gemini_answer, translate_all

BOTH: dict[GeminiPlan, str | None] = {"free": "free-key", "paid": "paid-key"}
PAID: dict[GeminiPlan, str | None] = {"free": None, "paid": "paid-key"}
COST = 1_000 * 1.5e-6 + 250 * 7.5e-6
type Ask = Callable[..., list[RequestReport]]


@pytest.fixture
def usage(tmp_path: Path) -> GeminiUsage:
    return GeminiUsage(tmp_path / "usage.sqlite3")


@pytest.fixture
def ask(usage: GeminiUsage) -> Ask:
    def ask(
        keys: dict[GeminiPlan, str | None], *, cancel: Event | None = None, check: bool = False
    ) -> list[RequestReport]:
        reports: list[RequestReport] = []
        dispatch = RequestDispatch(cancel or Event(), 0, 1, event_sleep, on_request=reports.append)
        block = ContextBlock((IndexedSegment(0, "Text"),))
        options = TranslationOptions(editorial_check=check)
        with contextlib.suppress(TranslationError, TranslationCancelledError):
            GeminiTranslator(keys, usage).translate_block(
                block, Language.EN, Language.UK, options, dispatch
            )
        return reports

    return ask


def _states(reports: list[RequestReport]) -> list[tuple[str, str]]:
    return [(report.plan, report.state) for report in reports]


def _recorded(usage: GeminiUsage) -> float:
    return usage.summary(PAID)["paid"].usd_month


def test_an_answer_reports_its_key_and_its_cost(
    respx_mock: respx.MockRouter, ask: Ask, usage: GeminiUsage
) -> None:
    respx_mock.post(URL).mock(side_effect=translate_all)
    sent, answered = ask(PAID)
    assert _states([sent, answered]) == [("paid", "sent"), ("paid", "answered")]
    # Until the answer only the estimate is known.
    assert sent.usd > answered.usd and not sent.exact
    assert answered.usd == pytest.approx(COST) == pytest.approx(_recorded(usage))
    assert answered.exact and sent.id == answered.id

    free = ask(BOTH)
    assert _states(free) == [("free", "sent"), ("free", "answered")] and free[-1].usd == 0


def test_a_silent_free_key_and_the_paid_one_are_both_named(
    respx_mock: respx.MockRouter, ask: Ask
) -> None:
    respx_mock.post(URL).mock(
        side_effect=[httpx.ReadTimeout("silent"), gemini_answer({"segments": [_segment()]})]
    )
    assert _states(ask(BOTH)) == [
        ("free", "sent"),
        ("free", "lost"),
        ("paid", "sent"),
        ("paid", "answered"),
    ]


def _segment() -> dict[str, object]:
    return {"index": 0, "text": "Текст"}


@pytest.mark.parametrize(
    "case", ["refused", "offline", "lost", "no_counts", "unreadable", "stopped"]
)
def test_only_what_google_may_bill_has_a_cost(
    respx_mock: respx.MockRouter, ask: Ask, usage: GeminiUsage, case: str
) -> None:
    cancel = Event()
    body = json.loads(gemini_answer({"segments": [_segment()]}).content)

    def respond(_request: httpx.Request) -> httpx.Response:
        if case == "offline":
            raise httpx.ConnectError("offline")
        if case == "lost":
            raise httpx.ReadTimeout("silent")
        if case == "stopped":
            cancel.set()
            raise TranslationCancelledError("cancelled")
        if case == "refused":
            return httpx.Response(429, json={"error": {"message": "Please retry in 1s."}})
        if case == "unreadable":
            return httpx.Response(200, text="no JSON")
        return httpx.Response(200, json=body | {"usage": None})

    respx_mock.post(URL).mock(side_effect=respond)
    last = ask(PAID, cancel=cancel)[-1]
    free = case in ("refused", "offline")
    assert last.state == ("refused" if free else "answered" if case == "no_counts" else "lost")
    assert last.exact == free and (last.usd == 0) == free
    assert _recorded(usage) >= last.usd


def test_an_answer_that_cannot_be_recorded_is_reported_as_an_estimate(
    respx_mock: respx.MockRouter, ask: Ask, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx_mock.post(URL).mock(side_effect=translate_all)

    def fail(*_args: object, **_kwargs: object) -> float:
        raise GeminiUsageError("scripted")

    monkeypatch.setattr(GeminiUsage, "finish", fail)
    sent, answered = ask(PAID)
    assert answered.usd == sent.usd > COST and not answered.exact


def test_a_job_passes_the_reports_on(respx_mock: respx.MockRouter, usage: GeminiUsage) -> None:
    respx_mock.post(URL).mock(side_effect=translate_all)
    reports: list[RequestReport] = []
    job = TranslationJob(translator=GeminiTranslator(PAID, usage), request_delay=0)
    job.run("One\n\nTwo", Language.EN, Language.UK, on_request=reports.append)
    assert _states(reports) == [("paid", "sent"), ("paid", "answered")]


@pytest.mark.parametrize("lengths", [[106, 106], [400] * 5, [60] * 25, [6_000, 5_000]])
@pytest.mark.parametrize(
    "options",
    [
        TranslationOptions(),
        TranslationOptions(register=StylisticRegister.LITERARY, include_notes=True),
        TranslationOptions(register=StylisticRegister.OFFICIAL, editorial_check=True),
    ],
)
def test_the_price_before_a_request_is_what_the_limit_counts_with(
    lengths: list[int], options: TranslationOptions
) -> None:
    segments = [
        SourceSegment(index=number, text=("слово " * length)[:length].strip() + ".")
        for number, length in enumerate(lengths)
    ]
    request = TranslateRequest(
        source_lang=Language.EN,
        target_lang=Language.UK,
        segments=segments,
        register=options.register,
        include_notes=options.include_notes,
    )
    glossaries = {segment.index: [] for segment in segments}
    guarded = _expected(translation_call(request, segments, glossaries)).usd
    if options.editorial_check:
        review = PolishRequest.model_construct(**dict(request), drafts=[s.text for s in segments])
        guarded += _expected(polish_call(review, glossaries)).usd
    price = expected_price(lengths, options)
    assert price.guarded == pytest.approx(guarded, rel=0.06)
    assert 0 < price.usual < price.guarded


def test_the_usual_price_fits_the_acceptance() -> None:
    """The medians of short texts on 26 December 2026, in cents."""
    literary = StylisticRegister.LITERARY
    for length, options, cents in (
        (476, TranslationOptions(), 0.37),
        (500, TranslationOptions(register=literary), 0.91),
        (500, TranslationOptions(register=literary, analysis_tier=AnalysisTier.DEEP), 2.51),
        (6_086, TranslationOptions(), 2.06),
    ):
        assert expected_price([length], options).usual * 100 == pytest.approx(cents, rel=0.25)


def test_a_long_text_is_priced_by_its_requests() -> None:
    one = expected_price([12_000], TranslationOptions())
    assert expected_price([12_000, 12_000], TranslationOptions()).guarded == pytest.approx(
        2 * one.guarded
    )
    # A paragraph that is longer than a request is divided.
    assert expected_price([24_000], TranslationOptions()).guarded == pytest.approx(2 * one.guarded)
    many = expected_price([10] * 26, TranslationOptions())
    assert many.guarded > 1.8 * expected_price([10] * 13, TranslationOptions()).guarded
    assert expected_price([], TranslationOptions()).guarded == 0


@pytest.mark.parametrize("deep", [False, True])
def test_the_search_for_terms_has_a_price(deep: bool) -> None:
    text = "слово " * 300
    request = ExtractTermsRequest(
        source_lang=Language.EN,
        target_lang=Language.UK,
        segments=[text],
        thinking_level="medium" if deep else "low",
    )
    price = search_price(len(text), deep=deep)
    assert price.guarded == pytest.approx(_expected(extraction_call(request)).usd, rel=0.06)


def test_a_listener_that_fails_loses_no_paid_answer(
    respx_mock: respx.MockRouter, usage: GeminiUsage, caplog: pytest.LogCaptureFixture
) -> None:
    respx_mock.post(URL).mock(side_effect=translate_all)

    def fail(_report: RequestReport) -> None:
        raise RuntimeError("private")

    job = TranslationJob(translator=GeminiTranslator(PAID, usage), request_delay=0)
    result = job.run("One", Language.EN, Language.UK, on_request=fail)
    assert result.text == "Translated One" and "private" not in caplog.text


def test_flex_halves_only_the_usual_price() -> None:
    full = expected_price([5_000], TranslationOptions())
    half = expected_price([5_000], TranslationOptions(), flex=True)
    assert half.usual == pytest.approx(full.usual / 2) and half.guarded == full.guarded
