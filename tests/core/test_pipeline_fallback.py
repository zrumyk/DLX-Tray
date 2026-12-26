"""Verify the translation pipeline with ordered and indexed fallback providers."""

from collections.abc import Sequence
from threading import Event
from unittest.mock import Mock

from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import (
    Language,
    ProviderUnavailableError,
    TranslationResult,
)
from dlx_tray.core.retry import RequestDispatch, RequestStartClock
from dlx_tray.providers.base import Translator
from dlx_tray.providers.fallback import FallbackTranslator


def test_failover_splits_by_utf16_and_preserves_shape_and_dispatch() -> None:
    first = Mock(spec=Translator)
    first.name = "first"
    first.translate.side_effect = ProviderUnavailableError("offline")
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
    dispatch = RequestDispatch(Event(), 2, 1, wait, clock=RequestStartClock(lambda: current))
    route = FallbackTranslator(first, official)
    outcomes = route.translate([source, "sentence"], Language.EN, Language.UK, dispatch=dispatch)
    assert [outcome.text for outcome in outcomes] == [source.upper(), "SENTENCE"]
    assert all(outcome.provider == "deepl" for outcome in outcomes)
    assert starts == [2.0, 4.0, 6.0]
    first.translate.assert_called_once()
