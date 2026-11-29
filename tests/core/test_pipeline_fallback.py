"""Verify the translation pipeline with ordered and indexed fallback providers."""

import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import httpx
import pytest
import respx

from dlx_tray.contracts.cloud_v1 import CLOUD_CACHE_EPOCH_HEADER
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import (
    CloudAuthError,
    ContextBlock,
    IndexedSegment,
    Language,
    ProviderUnavailableError,
    TranslationOptions,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch, RequestStartClock
from dlx_tray.core.single_flight import SingleFlight
from dlx_tray.providers.base import BlockTranslator, Translator
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.fallback import BlockFallbackTranslator, FallbackTranslator
from tests.fakes.fake_dlx import FakeDLXFactory


def test_short_job_skips_cloud_after_quota_and_preserves_dlx_cooldown(
    respx_mock: respx.MockRouter, fake_dlx: FakeDLXFactory
) -> None:
    cloud_url = "https://cloud.example"
    cloud_mock = respx_mock.post(f"{cloud_url}/v1/translate").respond(
        429, json={"code": "quota_exceeded", "message": "Exhausted"}
    )
    official = Mock(spec=Translator)
    official.name = "deepl"
    official.translate.return_value = [TranslationResult("Translated", Language.EN, "deepl")]
    cloud = CloudAiTranslator(cloud_url, "token")
    with (
        fake_dlx(["429", "reverse"]) as server,
        DeeplxTranslator(server.url, server.token) as dlx,
    ):
        respx_mock.post(f"{server.url}/translate").pass_through()
        route = FallbackTranslator(dlx, cloud, official)
        assert isinstance(route, FallbackTranslator)
        assert route.provider_names() == ("dlx", "cloud_ai", "deepl")
        job = TranslationJob(translator=route, flights=SingleFlight())
        attempts: list[str] = []
        result = job.run("One\n\nTwo", Language.EN, Language.UK, on_provider=attempts.append)
        assert server.next_step() == "reverse"
    assert result.text == "Translated\n\nTranslated"
    assert result.chunk_providers == ("deepl", "deepl")
    assert attempts == ["dlx", "cloud_ai", "deepl", "deepl"]
    assert cloud_mock.call_count == 1


def test_cloud_auth_does_not_fall_through_to_deepl() -> None:
    cloud = Mock(spec=BlockTranslator)
    cloud.name = "cloud_ai"
    cloud.translate_block.side_effect = CloudAuthError("rejected")
    official = Mock(spec=Translator)
    official.name = "deepl"
    route = BlockFallbackTranslator(cloud, official)
    outcome = TranslationJob(translator=route).run("Source", Language.EN, Language.UK)
    assert isinstance(outcome.error, CloudAuthError)
    official.translate.assert_not_called()


def test_block_failover_splits_by_utf16_and_preserves_shape_and_dispatch() -> None:
    cloud = Mock(spec=BlockTranslator)
    cloud.name = "cloud_ai"
    cloud.translate_block.side_effect = ProviderUnavailableError("offline")
    official = Mock(spec=Translator)
    official.name = "deepl"
    starts: list[float] = []
    current = 0.0

    def translate(texts: Sequence[str], *_args: object) -> list[TranslationResult]:
        assert sum(map(utf16_len, texts)) <= 5000
        starts.append(current)
        return [TranslationResult(text.upper(), Language.EN, "deepl") for text in texts]

    def wait(seconds: float, cancel: Event) -> bool:
        nonlocal current
        assert not cancel.is_set()
        current += seconds
        return True

    official.translate.side_effect = translate
    source = "\U0001f600" * 2501 + "  \r\nend"
    block = ContextBlock((IndexedSegment(10, source), IndexedSegment(3, "sentence")), ("context",))
    dispatch = RequestDispatch(Event(), 2, 1, wait, clock=RequestStartClock(lambda: current))
    route = BlockFallbackTranslator(cloud, official)
    outcomes = route.translate_block(
        block, Language.EN, Language.UK, TranslationOptions(), dispatch
    )
    assert [outcome.index for outcome in outcomes] == [10, 3]
    assert [outcome.result.text for outcome in outcomes] == [source.upper(), "SENTENCE"]
    assert all(outcome.result.provider == "deepl" for outcome in outcomes)
    assert starts == [2.0, 4.0, 6.0]
    assert cloud.translate_block.call_args.args[0] is block


@pytest.mark.parametrize("change", ["brief", "epoch"])
def test_cloud_fallback_does_not_share_long_segment_across_cache_namespaces(
    respx_mock: respx.MockRouter, change: str
) -> None:
    first_sent, release_first = Event(), Event()
    base_url = "https://cloud.example"
    epochs = ("0123456789ab", "abcdef987654" if change == "epoch" else "0123456789ab")

    def translate(request: httpx.Request) -> httpx.Response:
        first = request.headers["Authorization"] == "Bearer first"
        if first:
            first_sent.set()
            assert release_first.wait(5)
        (segment,) = json.loads(request.content)["segments"]
        return httpx.Response(
            200,
            json={
                "segments": [{"index": segment["index"], "text": "First" if first else "Second"}]
            },
            headers={CLOUD_CACHE_EPOCH_HEADER: epochs[0 if first else 1]},
        )

    respx_mock.post(f"{base_url}/v1/translate").mock(side_effect=translate)
    official = Mock(spec=Translator)
    official.name = "deepl"
    flights = SingleFlight()
    source = ("Archived records describe the repairs. " * 12).strip()

    def run(index: int) -> str:
        cloud = CloudAiTranslator(base_url, ("first", "second")[index], cache_epoch=epochs[index])
        job = TranslationJob(translator=BlockFallbackTranslator(cloud, official), flights=flights)
        options = TranslationOptions(
            document_brief="Different narrator." if change == "brief" and index else ""
        )
        return job.run(source, Language.EN, Language.UK, options=options).text

    with ThreadPoolExecutor(2) as pool:
        original = pool.submit(run, 0)
        try:
            assert first_sent.wait(5)
            assert pool.submit(run, 1).result(timeout=5) == "Second"
        finally:
            release_first.set()
        assert original.result() == "First"
    official.translate.assert_not_called()
