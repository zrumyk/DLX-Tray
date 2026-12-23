"""Translate short texts with one request to a scripted DLX server."""

from pathlib import Path
from threading import Event

import pytest

from dlx_tray.core.diagnostics import DiagnosticTimeline
from dlx_tray.core.models import (
    BlankTranslationError,
    Formality,
    Language,
    RateLimitedError,
    TranslationCancelledError,
    TranslationResult,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.single_request import SingleRequest
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.cache import TranslationCache
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory


def _record(server: FakeDLX) -> list[list[str]]:
    requests: list[list[str]] = []
    server.on_request = lambda texts, step: requests.append(texts) or step
    return requests


def _translate(request: SingleRequest, text: str) -> TranslationResult:
    return request.translate(text, Language.AUTO, Language.UK, Formality.DEFAULT, Event())


@pytest.mark.parametrize(
    ("text", "fits"),
    [
        ("", True),
        ("a" * 1500, True),
        ("a" * 1501, False),
        ("\U0001f642" * 750, True),
        ("\U0001f642" * 751, False),
        ("\n\n".join(str(number) for number in range(50)), True),
        ("\n\n".join(str(number) for number in range(51)), False),
        ("\n\n".join(["refrain"] * 51), True),
    ],
)
def test_fits_one_request(text: str, fits: bool) -> None:
    with DeeplxTranslator("http://127.0.0.1:9", "unused") as translator:
        assert SingleRequest(translator).fits(text) is fits


def test_only_missing_and_different_parts_are_sent_once(
    fake_dlx: FakeDLXFactory, tmp_path: Path
) -> None:
    cache = TranslationCache(tmp_path / "cache.db")
    timeline = DiagnosticTimeline()
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests = _record(server)
        request = SingleRequest(translator, cache=cache, diagnostics=timeline)
        assert _translate(request, "two").text == "[UK] two"
        # The cached paragraph stands between the others and must not split the request.
        text = "  one\r\n\r\ntwo\n\nthree\u00a0x\n\none \n"
        result = _translate(request, text)
        assert result.text == "  [UK] one\r\n\r\n[UK] two\n\n[UK] three\u00a0x\n\n[UK] one \n"
        assert result.detected_source == Language.EN
        assert _translate(request, text) == result
        assert requests == [["two"], ["one", "three\u00a0x"]]
        # A translation started with the button finds the same entries.
        job = TranslationJob(translator=translator, cache=cache)
        assert job.run(text, Language.AUTO, Language.UK).text == result.text
        assert len(requests) == 2


def test_long_paragraph_is_split_within_one_request(fake_dlx: FakeDLXFactory) -> None:
    text = "One sentence here. " * 30
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests = _record(server)
        result = _translate(SingleRequest(translator, 200), text)
    assert len(requests) == 1 and len(requests[0]) == 1
    assert result.text.count("[UK]") == 3 and result.text.replace("[UK] ", "") == text


def test_errors_are_raised_without_a_retry(fake_dlx: FakeDLXFactory, tmp_path: Path) -> None:
    steps = ["429-retry-after", "blank-last"]
    with fake_dlx(steps) as server:
        requests = _record(server)
        for error in (RateLimitedError, BlankTranslationError):
            with DeeplxTranslator(server.url, server.token) as translator, pytest.raises(error):
                _translate(SingleRequest(translator), "one\n\ntwo")
        assert len(requests) == 2


def test_cancelled_request_is_not_sent(fake_dlx: FakeDLXFactory) -> None:
    cancel = Event()
    cancel.set()
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests = _record(server)
        with pytest.raises(TranslationCancelledError):
            SingleRequest(translator).translate(
                "one", Language.AUTO, Language.UK, Formality.DEFAULT, cancel
            )
        assert requests == []
