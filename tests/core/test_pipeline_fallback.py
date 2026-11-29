"""Verify the translation pipeline with ordered and indexed fallback providers."""

from collections.abc import Sequence
from threading import Event
from unittest.mock import Mock

import respx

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
