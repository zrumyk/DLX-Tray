"""Exercise the Cloud AI client against its HTTP contract."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import httpx
import pytest
import respx

from dlx_tray.contracts.cloud_v1 import CLOUD_CACHE_EPOCH_HEADER, ExtractTermsRequest
from dlx_tray.core.diagnostics import DiagnosticTimeline, ProviderAttempt
from dlx_tray.core.models import (
    AnalysisTier,
    CloudAuthError,
    CloudDeepTierForbiddenError,
    CloudQuotaExceededError,
    ContextBlock,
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
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import (
    RequestDispatch,
    RequestStartClock,
    event_sleep,
    wait_for_request_start,
)
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.services.cache import TranslationCache

URL = "https://cloud.example/run"
SECRET = "private-fixture-token"
BLOCK = ContextBlock((IndexedSegment(7, "private source"), IndexedSegment(3, "more source")))


def _dispatch(cancel: Event | None = None) -> RequestDispatch:
    return RequestDispatch(cancel or Event(), 0, 1, event_sleep)


def test_opt_in_editorial_check_applies_only_listed_repairs(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    drafts = respx_mock.post(f"{URL}/v1/translate").respond(
        200,
        json={
            "segments": [
                {
                    "index": 1,
                    "text": "Clean draft",
                    "notes": [{"kind": "grammar", "text": "Clean note"}],
                },
                {"index": 0, "text": "Defect", "notes": [{"kind": "idiom", "text": "Stale note"}]},
            ]
        },
    )
    polish = respx_mock.post(f"{URL}/v1/polish").respond(
        200, json={"repairs": [{"index": 0, "text": "Repaired", "reason": "Wrong meaning"}]}
    )
    job = TranslationJob(
        translator=CloudAiTranslator(URL, SECRET),
        request_delay=0,
        cache=TranslationCache(tmp_path / "cache.db"),
    )
    text = "Source one\n\nSource two"
    options = TranslationOptions(include_notes=True)
    default = job.run(text, Language.EN, Language.UK, options=options)
    assert default.text == "Defect\n\nClean draft"
    assert not polish.called
    checked = job.run(
        text, Language.EN, Language.UK, options=replace(options, editorial_check=True)
    )
    assert checked.text == "Repaired\n\nClean draft"
    assert checked.segment_notes == ((), (PhilologicalNote(NoteKind.GRAMMAR, "Clean note"),))
    assert drafts.call_count == 2 and polish.call_count == 1
    assert job.run(text, Language.EN, Language.UK, options=options).text == default.text
    assert drafts.call_count == 2
    assert json.loads(polish.calls.last.request.content)["drafts"] == ["Defect", "Clean draft"]


def test_polish_cannot_drop_link_ids_or_introduce_markup(respx_mock: respx.MockRouter) -> None:
    text = 'See <hl id="1">example</hl>'
    block = ContextBlock((IndexedSegment(3, text, hyperlink_markup=True),))
    draft = respx_mock.post(f"{URL}/v1/translate").respond(
        200, json={"segments": [{"index": 3, "text": text}]}
    )
    respx_mock.post(f"{URL}/v1/polish").respond(
        200, json={"repairs": [{"index": 3, "text": "Missing links", "reason": "Wrong meaning"}]}
    )
    with pytest.raises(TranslationError, match="invalid editorial repairs"):
        CloudAiTranslator(URL, SECRET).translate_block(
            block, Language.EN, Language.UK, TranslationOptions(editorial_check=True), _dispatch()
        )
    assert json.loads(draft.calls.last.request.content)["segments"][0]["hyperlink_markup"] is True


@pytest.mark.parametrize("cancelled", [False, True])
def test_polish_respects_the_request_start_clock(
    respx_mock: respx.MockRouter, cancelled: bool
) -> None:
    respx_mock.post(f"{URL}/v1/translate").respond(
        200, json={"segments": [{"index": 7, "text": "First"}, {"index": 3, "text": "Second"}]}
    )
    polish = respx_mock.post(f"{URL}/v1/polish").respond(200, json={"repairs": []})
    now, pauses, starts = [100.0], [], []

    def sleep(seconds: float, cancel: Event) -> bool:
        pauses.append(seconds)
        if cancelled:
            cancel.set()
            return False
        now[0] += seconds
        return True

    dispatch = replace(
        _dispatch(),
        delay=1.25,
        clock=RequestStartClock(lambda: now[0]),
        on_start=lambda: starts.append(now[0]),
        sleep=sleep,
    )
    wait_for_request_start(dispatch)
    client = CloudAiTranslator(URL, SECRET)
    options = TranslationOptions(editorial_check=True)
    if cancelled:
        with pytest.raises(TranslationCancelledError):
            client.translate_block(BLOCK, Language.EN, Language.UK, options, dispatch)
    else:
        client.translate_block(BLOCK, Language.EN, Language.UK, options, dispatch)
    assert starts == [100.0]
    assert pauses == [1.25]
    assert polish.call_count == (0 if cancelled else 1)


def test_pipeline_does_not_redispatch_incomplete_cloud_result(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post(f"{URL}/v1/translate").respond(
        424, json={"code": "upstream_incomplete", "message": "Incomplete response"}
    )
    job = TranslationJob(
        translator=CloudAiTranslator(URL, SECRET), sleep=lambda seconds, cancel: True
    )
    result = job.run("source", Language.EN, Language.UK)
    assert isinstance(result.error, TranslationError)
    assert str(result.error) == "Cloud AI could not complete the response"
    assert route.call_count == 1


def test_batch_preserves_indexes_and_sends_notes_glossary_and_context(
    respx_mock: respx.MockRouter,
) -> None:
    response = {
        "segments": [
            {"index": 3, "text": "Translated second", "cached": True, "detected_source": "auto"},
            {
                "index": 7,
                "text": "Translated first",
                "detected_source": "EN",
                "notes": [{"kind": "grammar", "text": "Illustrative note"}],
            },
        ]
    }
    route = respx_mock.post(f"{URL}/v1/translate").respond(
        200, json=response, headers={"X-Cloud-Cache": "mixed"}
    )
    diagnostics = DiagnosticTimeline()
    block = ContextBlock(BLOCK.segments, ("previous paragraph",))
    options = TranslationOptions(
        analysis_tier=AnalysisTier.DEEP,
        register=StylisticRegister.LITERARY,
        style_context="Book chapter",
        glossary=(GlossaryEntry("private source", "private target", 3, "noun", "sense"),),
        include_notes=True,
    )
    client = CloudAiTranslator(URL, SECRET, diagnostics=diagnostics)
    results = client.translate_block(block, Language.AUTO, Language.UK, options, _dispatch())
    assert [item.index for item in results] == [7, 3]
    assert results[0].result.text == "Translated first"
    assert results[0].result.notes == (PhilologicalNote(NoteKind.GRAMMAR, "Illustrative note"),)
    assert results[0].result.detected_source is Language.EN
    assert results[1].result.detected_source is None
    assert results[1].result.provider == "cloud_ai"
    request = route.calls.last.request
    assert request.headers["Authorization"] == f"Bearer {SECRET}"
    assert json.loads(request.content) == {
        "source_lang": "auto",
        "target_lang": "UK",
        "segments": [{"index": 7, "text": "private source"}, {"index": 3, "text": "more source"}],
        "context_before": ["previous paragraph"],
        "register": "literary",
        "style_context": "Book chapter",
        "glossary": [
            {
                "source_term": "private source",
                "target_term": "private target",
                "priority": 3,
                "pos": "noun",
                "note": "sense",
            }
        ],
        "include_notes": True,
        "analysis_tier": "deep",
    }
    (event,) = diagnostics.snapshot().events
    assert isinstance(event, ProviderAttempt)
    assert (event.status, event.cache, event.analysis_tier) == (200, "mixed", AnalysisTier.DEEP)


def test_check_token_and_extract_terms(respx_mock: respx.MockRouter) -> None:
    me = respx_mock.get(f"{URL}/v1/me").respond(
        200,
        json={
            "label": "tester",
            "allow_deep_tier": True,
            "daily_chars_remaining": 900,
            "monthly_chars_remaining": 5000,
            "cache_epoch": "0123456789ab",
        },
    )
    terms = respx_mock.post(f"{URL}/v1/extract-terms").respond(
        200,
        json={
            "terms": [
                {
                    "source_term": "source",
                    "target_term": "target",
                    "category": "phrase",
                    "count": 2,
                    "note": "note",
                }
            ]
        },
    )
    client = CloudAiTranslator(URL, SECRET)
    assert client.check_token().daily_chars_remaining == 900
    assert client.cache_epoch == "0123456789ab"
    assert me.calls.last.request.headers[CLOUD_CACHE_EPOCH_HEADER] == "1"
    terms_response = client.extract_terms(
        ExtractTermsRequest(target_lang=Language.UK, segments=["source"])
    )
    assert terms_response.terms[0].count == 2
    assert all(
        route.calls.last.request.headers["Authorization"] == f"Bearer {SECRET}"
        for route in (me, terms)
    )
    assert json.loads(terms.calls.last.request.content)["segments"] == ["source"]
    assert terms.calls.last.request.headers["X-DLX-Terms-Format"] == "brief"
    assert "X-DLX-Terms-Format" not in me.calls.last.request.headers


def test_first_cloud_response_after_rollout_invalidates_sqlite_cache(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    old_epoch = "0123456789ab"
    new_epoch = "abcdef987654"
    epoch = old_epoch

    def translate(request: httpx.Request) -> httpx.Response:
        segments = json.loads(request.content)["segments"]
        return httpx.Response(
            200,
            json={
                "segments": [
                    {"index": item["index"], "text": f"{epoch} {item['text']}"} for item in segments
                ]
            },
            headers={CLOUD_CACHE_EPOCH_HEADER: epoch},
        )

    route = respx_mock.post(f"{URL}/v1/translate").mock(side_effect=translate)
    observed = []

    def observe(_client: CloudAiTranslator, value: str) -> None:
        observed.append(value)

    client = CloudAiTranslator(URL, SECRET, cache_epoch=old_epoch, on_cache_epoch=observe)
    cache = TranslationCache(tmp_path / "cache.db")
    job = TranslationJob(translator=client, cache=cache)
    assert job.run("Earlier", Language.EN, Language.UK).text == f"{old_epoch} Earlier"
    epoch = new_epoch
    assert job.run("Earlier", Language.EN, Language.UK).text == f"{old_epoch} Earlier"
    assert route.call_count == 1
    assert job.run("Fresh", Language.EN, Language.UK).text == f"{new_epoch} Fresh"
    assert client.cache_epoch == new_epoch and observed == [new_epoch]
    assert job.run("Earlier", Language.EN, Language.UK).text == f"{new_epoch} Earlier"
    assert job.run("Fresh", Language.EN, Language.UK).text == f"{new_epoch} Fresh"
    assert route.call_count == 3


def test_slow_previous_epoch_response_preserves_new_cache_namespace(
    respx_mock: respx.MockRouter,
) -> None:
    old_started, release_old = Event(), Event()
    old_epoch, new_epoch = "0123456789ab", "abcdef987654"
    client = CloudAiTranslator(URL, SECRET, cache_epoch=old_epoch)

    def translate(request: httpx.Request) -> httpx.Response:
        segment = json.loads(request.content)["segments"][0]
        is_old = segment["index"] == 0
        if is_old:
            old_started.set()
            assert release_old.wait(5)
        return httpx.Response(
            200,
            json={"segments": [{"index": segment["index"], "text": "Translation"}]},
            headers={CLOUD_CACHE_EPOCH_HEADER: old_epoch if is_old else new_epoch},
        )

    respx_mock.post(f"{URL}/v1/translate").mock(side_effect=translate)

    def send(index: int) -> str | None:
        block = ContextBlock((IndexedSegment(index, "Source"),))
        (translated,) = client.translate_block(
            block, Language.EN, Language.UK, TranslationOptions(), _dispatch()
        )
        return translated.result.cloud_cache_epoch

    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(send, 0)
        try:
            assert old_started.wait(5)
            assert pool.submit(send, 1).result(timeout=5) == new_epoch
        finally:
            release_old.set()
        assert pending.result() == old_epoch
    assert client.cache_epoch == new_epoch


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (401, "invalid_token", CloudAuthError),
        (401, "token_revoked", CloudAuthError),
        (403, "deep_tier_forbidden", CloudDeepTierForbiddenError),
        (403, None, CloudAuthError),
        (413, "payload_too_large", TextTooLongError),
        (429, "rate_limited", RateLimitedError),
        (429, "quota_exceeded", CloudQuotaExceededError),
        (503, "upstream_unavailable", ProviderUnavailableError),
        (422, None, TranslationError),
    ],
)
def test_errors_and_diagnostics_redact_untrusted_values(
    respx_mock: respx.MockRouter,
    status: int,
    code: str | None,
    expected: type[TranslationError],
) -> None:
    proxy_echo = f"{SECRET} private source private target"
    respx_mock.post(f"{URL}/v1/translate").respond(
        status,
        json={"code": code, "message": proxy_echo},
        headers={"Retry-After": "11", "X-Cloud-Cache": proxy_echo},
    )
    diagnostics = DiagnosticTimeline()
    client = CloudAiTranslator(URL, SECRET, diagnostics=diagnostics)
    with pytest.raises(expected) as error:
        client.translate_block(BLOCK, Language.AUTO, Language.UK, TranslationOptions(), _dispatch())
    assert type(error.value) is expected
    if isinstance(error.value, RateLimitedError):
        assert error.value.retry_after == 11
    (event,) = diagnostics.snapshot().events
    assert isinstance(event, ProviderAttempt)
    assert (event.status, event.retry_after, event.cache) == (status, 11, None)
    assert all(
        secret not in f"{error.value!r} {event!r}"
        for secret in (SECRET, "private source", "private target")
    )


@pytest.mark.parametrize("phase", ["before", "during"])
def test_cancellation(respx_mock: respx.MockRouter, phase: str) -> None:
    cancel = Event()

    def respond(_request: httpx.Request) -> httpx.Response:
        cancel.set()
        return httpx.Response(503)

    route = respx_mock.get(f"{URL}/v1/me").mock(side_effect=respond)
    if phase == "before":
        cancel.set()
    client = CloudAiTranslator(URL, SECRET)
    with pytest.raises(TranslationCancelledError):
        client.check_token(cancel=cancel)
    assert route.call_count == int(phase == "during")


def test_cancellation_interrupts_a_stalled_response(respx_mock: respx.MockRouter) -> None:
    entered, cancel, cleaned_up = Event(), Event(), Event()

    async def stalled(_request: httpx.Request) -> httpx.Response:
        entered.set()
        try:
            await asyncio.sleep(5)
            return httpx.Response(503)
        finally:
            cleaned_up.set()

    respx_mock.post(f"{URL}/v1/translate").mock(side_effect=stalled)
    client = CloudAiTranslator(URL, SECRET)
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(
            client.translate_block,
            BLOCK,
            Language.AUTO,
            Language.UK,
            TranslationOptions(),
            _dispatch(cancel),
        )
        try:
            assert entered.wait(2)
        finally:
            cancel.set()
        with pytest.raises(TranslationCancelledError):
            result.result(timeout=1)
    assert cleaned_up.is_set()


@pytest.mark.parametrize("indices", [None, [7, 7], [7], [7, 99]])
def test_invalid_responses_fail_the_entire_batch(
    respx_mock: respx.MockRouter,
    indices: list[int] | None,
) -> None:
    route = respx_mock.post(f"{URL}/v1/translate")
    if indices is None:
        route.mock(side_effect=httpx.ConnectError(f"echoed {SECRET}"))
    else:
        route.respond(200, json={"segments": [{"index": i, "text": "x"} for i in indices]})
    client = CloudAiTranslator(URL, SECRET)
    with pytest.raises(ProviderUnavailableError) as error:
        client.translate_block(BLOCK, Language.AUTO, Language.UK, TranslationOptions(), _dispatch())
    assert SECRET not in str(error.value)


@pytest.mark.parametrize(
    "bad_url",
    ["http://cloud.example/run", "http://0.0.0.0:8080", "ftp://localhost:8080", ""],
)
def test_rejects_cleartext_remote_urls_and_refuses_redirects(
    respx_mock: respx.MockRouter, bad_url: str
) -> None:
    with pytest.raises(ValueError, match="Cloud AI URL"):
        CloudAiTranslator(bad_url, SECRET)

    for loopback in ("http://127.0.0.1:8080", "http://localhost:8080", "http://[::1]:8080"):
        assert CloudAiTranslator(loopback, SECRET).name == "cloud_ai"

    redirect_target = respx_mock.get("http://attacker.example/v1/me").respond(200)
    respx_mock.get(f"{URL}/v1/me").respond(
        302, headers={"Location": "http://attacker.example/v1/me"}
    )
    client = CloudAiTranslator(URL, SECRET)
    with pytest.raises(TranslationError, match="HTTP 302"):
        client.check_token()
    assert not redirect_target.called
