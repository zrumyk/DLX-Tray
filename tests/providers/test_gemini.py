"""Exercise the direct Gemini client against the wire format of the Interactions API."""

import asyncio
import json
import logging
import random
from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import Event, Thread, Timer
from time import monotonic
from unittest.mock import ANY

import httpx
import pytest
import respx

from dlx_tray.contracts.ai_models import ExtractTermsRequest
from dlx_tray.contracts.gemini_requests import MODEL, prompt_epoch
from dlx_tray.core.diagnostics import DiagnosticTimeline, ProviderAttempt
from dlx_tray.core.models import (
    AnalysisTier,
    CloudAuthError,
    CloudEditorialCheckError,
    CloudQuotaExceededError,
    ContextBlock,
    GeminiDailyLimitError,
    GeminiSpendingLimitError,
    GlossaryEntry,
    IndexedSegment,
    Language,
    NoteKind,
    PhilologicalNote,
    ProviderUnavailableError,
    RateLimitedError,
    StylisticRegister,
    TextTooLongError,
    TranslationCancelledError,
    TranslationError,
    TranslationOptions,
    UnansweredRequestError,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch, RetryPolicy, call_with_retry, event_sleep
from dlx_tray.providers.base import AiTranslator
from dlx_tray.providers.gemini import MODEL_URL, URL, GeminiTranslator, check_gemini_key
from dlx_tray.providers.gemini_usage import GeminiUsage

type Translate = Callable[..., list[tuple[int, str]]]
KEY = "private-fixture-key"
BLOCK = ContextBlock(
    (IndexedSegment(7, "private source"), IndexedSegment(3, "more source")),
    context_before=("private context",),
)
MINUTE = (
    "Rate limit exceeded for model gemini-helium (limit: 5 requests per minute on Free Tier). "
    "Please retry in 43s or upgrade your tier at https://aistudio.google.com/rate-limit."
)
DAY = (
    "Rate limit exceeded for model gemini-helium (limit: 20 requests per day on Free Tier). "
    "Please retry in 8h31m22s or upgrade your tier at https://aistudio.google.com/rate-limit."
)
SPEND_CAP = (
    "Your project is temporarily rate-limited to prevent exceeding its monthly spending cap. "
    "Please raise your project spend cap or wait before retrying."
)


def _no_wait(seconds: float, cancel: Event) -> bool:
    return not cancel.is_set()


def _dispatch(cancel: Event | None = None) -> RequestDispatch:
    return RequestDispatch(cancel or Event(), 0, 1, event_sleep)


def _answer(data: object, *, status: str = "completed") -> httpx.Response:
    text = data if isinstance(data, str) else json.dumps(data)
    return httpx.Response(
        200,
        json={
            "status": status,
            "steps": [
                {"type": "user_input", "content": [{"type": "text", "text": "echo"}]},
                {"type": "thought", "signature": "opaque"},
                {"type": "model_output", "content": [{"type": "text", "text": text[:9]}]},
                {"type": "thought", "summary": [{"type": "text", "text": "hidden"}]},
                {"type": "model_output", "content": [{"type": "text", "text": text[9:]}]},
            ],
            "usage": {"total_input_tokens": 10, "total_output_tokens": 5},
        },
    )


def _segments(*texts: tuple[int, str], **extra: object) -> dict[str, object]:
    return {"segments": [{"index": index, "text": text, **extra} for index, text in texts]}


def _refusal(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "code": "x"}})


@pytest.fixture
def usage(tmp_path: Path) -> GeminiUsage:
    return GeminiUsage(tmp_path / "usage.sqlite3")


@pytest.fixture
def translate(usage: GeminiUsage) -> Translate:
    return partial(_translate, usage)


def _client(usage: GeminiUsage, key: str = KEY) -> GeminiTranslator:
    return GeminiTranslator({"free": None, "paid": key}, usage)


def _translate(
    usage: GeminiUsage,
    options: TranslationOptions | None = None,
    source: Language = Language.EN,
) -> list[tuple[int, str]]:
    found = _client(usage).translate_block(
        BLOCK, source, Language.UK, options or TranslationOptions(), _dispatch()
    )
    return [(item.index, item.result.text) for item in found]


def test_request_and_answer(respx_mock: respx.MockRouter, translate: Translate) -> None:
    route = respx_mock.post(URL).mock(return_value=_answer(_segments((3, "Два"), (7, "Один"))))
    options = TranslationOptions(
        register=StylisticRegister.ACADEMIC,
        glossary=(GlossaryEntry("source", "джерело"),),
    )

    assert translate(options) == [(7, "Один"), (3, "Два")]

    request = route.calls.last.request
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    assert request.headers["user-agent"] and "gzip" in request.headers["accept-encoding"]
    body = json.loads(request.content)
    assert body["model"] == MODEL == "gemini-helium"
    assert body["store"] is False
    assert body["cache_control"] == {"mode": "off"}
    assert body["generation_config"] == {"thinking_level": "low", "max_output_tokens": ANY}
    assert body["response_format"]["mime_type"] == "application/json"
    assert "detected_source" not in json.dumps(body["response_format"])
    assert not {"temperature", "top_p", "top_k", "tools"} & body.keys()
    data = json.loads(body["input"])
    assert data["context_before"] == ["private context"]
    assert data["segments"][0]["glossary"] == [{"source": "source", "target": "джерело"}]


def test_the_model_names_the_speakers_first(
    respx_mock: respx.MockRouter, translate: Translate
) -> None:
    spoken = {"voices": "Mara (f) to Venn (m), V", **_segments((3, "Два"), (7, "Один"))}
    route = respx_mock.post(URL)
    route.side_effect = [_answer(spoken), _answer(_segments((3, "Два"), (7, "Один")))]
    assert translate() == [(7, "Один"), (3, "Два")]
    body = json.loads(route.calls.last.request.content)
    schema = body["response_format"]["schema"]
    assert list(schema["properties"]) == schema["required"] == ["voices", "segments"]
    # A default or an internal text would tell the model that the field may stay empty.
    assert schema["properties"]["voices"] == {"type": "string"}
    assert "description" not in schema and schema["title"] == "TranslateResponse"
    assert "fill voices" in body["system_instruction"]
    # A translation without the field is good and already paid for.
    assert translate() == [(7, "Один"), (3, "Два")]
    assert route.call_count == 2


def test_empty_block_sends_nothing(respx_mock: respx.MockRouter, usage: GeminiUsage) -> None:
    found = _client(usage).translate_block(
        ContextBlock(()), Language.EN, Language.UK, TranslationOptions(), _dispatch()
    )
    assert found == []
    assert not respx_mock.calls


def test_deep_mode_allows_a_longer_answer(
    respx_mock: respx.MockRouter, translate: Translate
) -> None:
    route = respx_mock.post(URL).mock(return_value=_answer(_segments((3, "Два"), (7, "Один"))))
    translate(TranslationOptions(analysis_tier=AnalysisTier.DEEP))
    config = json.loads(route.calls.last.request.content)["generation_config"]
    assert config["thinking_level"] == "medium"
    # A runaway answer must not cost much more than the spend limit expects.
    assert 27_000 < config["max_output_tokens"] < 28_000


def test_detected_language_and_notes(respx_mock: respx.MockRouter, usage: GeminiUsage) -> None:
    note = {"kind": "idiom", "text": "«Один» — примітка"}
    answer = {
        "segments": [
            {"index": 7, "text": "Один", "detected_source": "DE", "notes": [note]},
            {"index": 3, "text": "Два", "detected_source": None, "notes": []},
        ]
    }
    respx_mock.post(URL).mock(return_value=_answer(answer))
    first, second = _client(usage).translate_block(
        BLOCK,
        Language.AUTO,
        Language.UK,
        TranslationOptions(include_notes=True),
        _dispatch(),
    )
    assert first.result.detected_source is Language.DE
    assert first.result.notes == (PhilologicalNote(NoteKind.IDIOM, "«Один» — примітка"),)
    assert first.result.provider == "cloud_ai"
    assert second.result.detected_source is None


def test_saved_translations_depend_on_prompt_and_model(
    monkeypatch: pytest.MonkeyPatch, usage: GeminiUsage
) -> None:
    epoch = _client(usage).cache_epoch
    assert epoch == prompt_epoch(MODEL) != prompt_epoch("gemini-4-hydrogen")
    monkeypatch.setattr("dlx_tray.contracts.gemini_requests.PROMPT_SCHEMA_VERSION", "next")
    assert _client(usage).cache_epoch != epoch


def test_is_an_ai_translator(usage: GeminiUsage) -> None:
    assert isinstance(_client(usage), AiTranslator)


@pytest.mark.parametrize(
    ("response", "error", "wait"),
    [
        (_refusal(429, MINUTE), RateLimitedError, 43.0),
        (_refusal(429, "Please retry in 1m2.5s."), RateLimitedError, 62.5),
        (_refusal(429, "Too many requests"), RateLimitedError, None),
        (_refusal(429, "Please retry in 500ms."), RateLimitedError, None),
        (
            httpx.Response(429, text="Too many requests", headers={"Retry-After": "7"}),
            RateLimitedError,
            7.0,
        ),
        (_refusal(429, DAY), GeminiDailyLimitError, None),
        (_refusal(429, SPEND_CAP), GeminiSpendingLimitError, None),
        (_refusal(402, "Prepay credit is used up"), GeminiSpendingLimitError, None),
        (_refusal(401, ""), CloudAuthError, None),
        (_refusal(403, ""), CloudAuthError, None),
        # The gateway sends a list for this one.
        (
            httpx.Response(400, json=[{"error": {"message": "API key not valid. Please pass"}}]),
            CloudAuthError,
            None,
        ),
        (_refusal(413, ""), TextTooLongError, None),
        (_refusal(503, "high demand"), ProviderUnavailableError, None),
        (httpx.Response(500, text="<html>"), ProviderUnavailableError, None),
    ],
)
def test_refusals(
    respx_mock: respx.MockRouter,
    response: httpx.Response,
    error: type[TranslationError],
    wait: float | None,
    translate: Translate,
) -> None:
    route = respx_mock.post(URL).mock(return_value=response)
    with pytest.raises(error) as caught:
        translate()
    assert type(caught.value) is error
    assert getattr(caught.value, "retry_after", None) == wait
    assert route.call_count == 1


def test_other_refusal_is_final(respx_mock: respx.MockRouter, translate: Translate) -> None:
    respx_mock.post(URL).mock(return_value=_refusal(400, "private source is bad"))
    with pytest.raises(TranslationError, match=r"HTTP 400") as caught:
        translate()
    assert type(caught.value) is TranslationError


@pytest.mark.parametrize(
    ("failure", "error", "requests"),
    [
        # Nothing was sent, so another try is free.
        (httpx.ConnectError("x"), ProviderUnavailableError, 3),
        (httpx.ConnectTimeout("x"), ProviderUnavailableError, 3),
        # The request may have run and may have been billed.
        (httpx.ReadTimeout("x"), UnansweredRequestError, 1),
        (httpx.RemoteProtocolError("x"), UnansweredRequestError, 1),
        (httpx.ReadError("x"), UnansweredRequestError, 1),
    ],
)
def test_only_a_free_failure_is_repeated(
    respx_mock: respx.MockRouter,
    failure: httpx.HTTPError,
    error: type[TranslationError],
    requests: int,
    translate: Translate,
) -> None:
    route = respx_mock.post(URL).mock(side_effect=failure)
    with pytest.raises(error):
        call_with_retry(
            translate,
            RetryPolicy(max_attempts=3),
            sleep=_no_wait,
            rng=random.Random(1),
        )
    assert route.call_count == requests


@pytest.mark.parametrize("message", [DAY, SPEND_CAP])
def test_a_used_up_key_is_not_asked_again(
    respx_mock: respx.MockRouter, message: str, translate: Translate
) -> None:
    route = respx_mock.post(URL).mock(return_value=_refusal(429, message))
    with pytest.raises(CloudQuotaExceededError):
        call_with_retry(translate, sleep=_no_wait)
    assert route.call_count == 1


@pytest.mark.parametrize(
    "bad",
    [
        lambda: _answer("not json"),
        lambda: _answer(_segments((3, "Два"))),
        lambda: _answer(_segments((3, "Два"), (7, " "))),
        lambda: httpx.Response(200, text="not json"),
    ],
)
def test_invalid_answer_is_asked_for_twice_at_most(
    respx_mock: respx.MockRouter, bad: Callable[[], httpx.Response], translate: Translate
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [bad(), _answer(_segments((3, "Два"), (7, "Один")))]
    assert translate() == [(7, "Один"), (3, "Два")]
    route.side_effect = [bad(), bad()]
    with pytest.raises(TranslationError) as caught:
        call_with_retry(translate, sleep=_no_wait)
    assert type(caught.value) is TranslationError
    assert route.call_count == 4


@pytest.mark.parametrize(
    "second", [_refusal(503, ""), _refusal(429, MINUTE), httpx.ConnectError("x")]
)
def test_a_paid_invalid_answer_ends_the_retries(
    respx_mock: respx.MockRouter, second: httpx.Response | httpx.HTTPError, translate: Translate
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_answer("not json"), second] * 3
    with pytest.raises(TranslationError) as caught:
        call_with_retry(translate, sleep=_no_wait)
    assert type(caught.value) is TranslationError
    assert route.call_count == 2


@pytest.mark.parametrize("steps", [None, [{"type": "model_output", "content": None}]])
def test_failed_answer_with_empty_fields_is_not_repeated(
    respx_mock: respx.MockRouter, steps: object, translate: Translate
) -> None:
    route = respx_mock.post(URL).mock(
        return_value=httpx.Response(200, json={"status": "failed", "steps": steps})
    )
    with pytest.raises(TranslationError, match="did not complete"):
        translate()
    assert route.call_count == 1


@pytest.mark.parametrize("proxy", ["socks4://127.0.0.1:1", "socks5://127.0.0.1:1"])
def test_unusable_proxy_is_a_translation_error(
    monkeypatch: pytest.MonkeyPatch, proxy: str, translate: Translate
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    with pytest.raises(TranslationError, match="proxy"):
        translate()


@pytest.mark.parametrize("status", ["incomplete", "failed"])
def test_unfinished_answer_is_not_repeated(
    respx_mock: respx.MockRouter, status: str, translate: Translate
) -> None:
    route = respx_mock.post(URL).mock(return_value=_answer("{", status=status))
    with pytest.raises(TranslationError, match="did not complete"):
        translate()
    assert route.call_count == 1


@pytest.mark.parametrize("key", ["", "two words", "ключ", "line\n"])
def test_unusable_key_is_never_sent(
    respx_mock: respx.MockRouter, key: str, usage: GeminiUsage
) -> None:
    with pytest.raises(CloudAuthError):
        _client(usage, key).translate_block(
            BLOCK, Language.EN, Language.UK, TranslationOptions(), _dispatch()
        )
    assert not respx_mock.calls


def test_invalid_block_is_never_sent(respx_mock: respx.MockRouter, usage: GeminiUsage) -> None:
    block = ContextBlock(tuple(IndexedSegment(index, "text") for index in range(26)))
    with pytest.raises(TranslationError, match="Invalid"):
        _client(usage).translate_block(
            block, Language.EN, Language.UK, TranslationOptions(), _dispatch()
        )
    assert not respx_mock.calls


def test_editorial_check_repairs_and_drops_stale_notes(
    respx_mock: respx.MockRouter, usage: GeminiUsage
) -> None:
    notes = [{"kind": "grammar", "text": "note"}]
    route = respx_mock.post(URL)
    route.side_effect = [
        _answer(_segments((7, "Чернетка"), (3, "Чисто"), notes=notes)),
        _answer({"repairs": [{"index": 7, "text": "Краще", "reason": "Wrong meaning"}]}),
    ]
    first, second = _client(usage).translate_block(
        BLOCK,
        Language.EN,
        Language.UK,
        TranslationOptions(include_notes=True, editorial_check=True),
        _dispatch(),
    )
    assert (first.result.text, first.result.notes) == ("Краще", ())
    assert second.result.text == "Чисто" and second.result.notes
    pairs = json.loads(json.loads(route.calls.last.request.content)["input"])["pairs"]
    assert [pair["draft"] for pair in pairs] == ["Чернетка", "Чисто"]


def test_only_the_check_is_repeated_after_a_refusal(
    respx_mock: respx.MockRouter, usage: GeminiUsage
) -> None:
    pauses: list[float] = []

    def sleep(seconds: float, cancel: Event) -> bool:
        pauses.append(seconds)
        return not cancel.is_set()

    route = respx_mock.post(URL)
    draft = _answer(_segments((7, "Один"), (3, "Два")))
    route.side_effect = [draft, _refusal(503, ""), _refusal(429, MINUTE), _answer({"repairs": []})]
    options = TranslationOptions(editorial_check=True)
    dispatch = RequestDispatch(Event(), 0, 1, sleep)

    def run() -> None:
        _client(usage).translate_block(BLOCK, Language.EN, Language.UK, options, dispatch)

    run()
    assert route.call_count == 4 and pauses == [2, 43]
    # A lost answer of the check may be billed, so it ends at once.
    route.side_effect = [draft, httpx.ReadTimeout("x")]
    with pytest.raises(CloudEditorialCheckError):
        run()
    route.side_effect = [draft] + [_refusal(503, "")] * 4
    with pytest.raises(CloudEditorialCheckError):
        run()
    route.side_effect = [draft, _refusal(429, SPEND_CAP)]
    with pytest.raises(GeminiSpendingLimitError):
        run()


def test_term_extraction(respx_mock: respx.MockRouter, usage: GeminiUsage) -> None:
    term = {
        "source_term": "tide",
        "target_term": "приплив",
        "category": "sea",
        "count": 2,
        "pos": None,
        "note": None,
    }
    respx_mock.post(URL).mock(return_value=_answer({"document_brief": "A story.", "terms": [term]}))
    found = _client(usage).extract_terms(
        ExtractTermsRequest(target_lang=Language.UK, segments=["tide and tide"])
    )
    assert found.document_brief == "A story."
    assert found.terms[0].target_term == "приплив"


def test_cancel_stops_a_running_request(respx_mock: respx.MockRouter, usage: GeminiUsage) -> None:
    async def slow(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("not cancelled")

    respx_mock.post(URL).mock(side_effect=slow)
    cancel = Event()
    timer = Timer(0.1, cancel.set)
    timer.start()
    started = monotonic()
    with pytest.raises(TranslationCancelledError):
        _client(usage).translate_block(
            BLOCK, Language.EN, Language.UK, TranslationOptions(), _dispatch(cancel)
        )
    timer.join()
    assert monotonic() - started < 5
    with pytest.raises(TranslationCancelledError):
        _client(usage).translate_block(
            BLOCK, Language.EN, Language.UK, TranslationOptions(), _dispatch(cancel)
        )


def test_neither_key_nor_text_reaches_the_log(
    respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture, usage: GeminiUsage
) -> None:
    caplog.set_level(logging.DEBUG)
    timeline = DiagnosticTimeline()
    route = respx_mock.post(URL)
    route.side_effect = [
        _refusal(400, f"private source {KEY}"),
        _answer("private answer"),
        _answer("private answer"),
    ]
    for _ in range(2):
        with pytest.raises(TranslationError) as caught:
            GeminiTranslator(
                {"free": None, "paid": KEY}, usage, diagnostics=timeline
            ).translate_block(BLOCK, Language.EN, Language.UK, TranslationOptions(), _dispatch())
        assert "private" not in str(caught.value)
        assert caught.value.__cause__ is None
    assert "private" not in caplog.text
    events = [event for event in timeline.snapshot().events if isinstance(event, ProviderAttempt)]
    assert [(event.provider, event.status, event.texts) for event in events] == [
        ("cloud_ai", 400, 2),
        ("cloud_ai", 200, 2),
        ("cloud_ai", 200, 2),
    ]


def test_a_whole_text_goes_through_the_pipeline(
    respx_mock: respx.MockRouter, usage: GeminiUsage
) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        data = json.loads(json.loads(request.content)["input"])
        return _answer(_segments(*((s["index"], s["text"].upper()) for s in data["segments"])))

    respx_mock.post(URL).mock(side_effect=reply)
    job = TranslationJob(translator=_client(usage), request_delay=0)
    result: list[str] = []
    thread = Thread(
        target=lambda: result.append(job.run("one\n\ntwo", Language.EN, Language.UK).text)
    )
    thread.start()
    thread.join(20)
    assert result == ["ONE\n\nTWO"]


def test_key_check_reads_only_the_description_of_the_model(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(MODEL_URL)
    route.side_effect = [
        httpx.Response(200, json={}),
        httpx.Response(400, json=[{"error": {"message": "API key not valid."}}]),
        httpx.ConnectError("x"),
        _refusal(503, ""),
    ]
    check_gemini_key(KEY)
    assert route.calls.last.request.headers["x-goog-api-key"] == KEY
    with pytest.raises(CloudAuthError):
        check_gemini_key(KEY)
    for _ in range(2):
        with pytest.raises(ProviderUnavailableError):
            check_gemini_key(KEY)
    with pytest.raises(CloudAuthError):
        check_gemini_key("ключ")
    assert route.call_count == 4
