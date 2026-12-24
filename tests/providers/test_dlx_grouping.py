"""Exercise grouped DLX requests over loopback HTTP."""

import gc
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from dlx_tray.core.models import (
    BlankTranslationError,
    Chunk,
    Language,
    ProviderUnavailableError,
    TranslationError,
    TranslationResult,
)
from dlx_tray.core.pipeline import FailureAction, TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.core.single_flight import SegmentFlights, SingleFlight
from dlx_tray.providers import deeplx, fallback
from dlx_tray.providers.base import Translator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.fallback import FallbackTranslator
from dlx_tray.services.cache import TranslationCache
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory

NO_WAIT = RetryPolicy(max_attempts=2, initial_delay=0)


def record(server: FakeDLX) -> list[list[str]]:
    requests: list[list[str]] = []

    def receive(texts: list[str], step: str) -> str:
        requests.append(texts)
        return step

    server.on_request = receive
    return requests


def official_api(requests: list[list[str]], failures: Sequence[int] = ()) -> Mock:
    """Fail the numbered calls and uppercase the texts of the others."""

    def translate(texts: list[str], *_args: object) -> list[TranslationResult]:
        requests.append(texts)
        if len(requests) in failures:
            raise ProviderUnavailableError("offline")
        return [TranslationResult(text.upper(), Language.EN, "deepl") for text in texts]

    official = Mock(spec=Translator)
    official.name = "deepl"
    official.translate.side_effect = translate
    return official


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("file_mode", [False, True], ids=["editor", "file"])
def test_short_paragraphs_fill_each_request(
    fake_dlx: FakeDLXFactory, tmp_path: Path, concurrency: int, file_mode: bool
) -> None:
    paragraphs = [f"{index:03}".ljust(150, "x") for index in range(60)]
    text = "\n\n".join(paragraphs)
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests = record(server)
        job = TranslationJob(
            translator=translator,
            concurrency=concurrency,
            cache=TranslationCache(tmp_path / "cache.db"),
            flights=SingleFlight(),
        )
        for _ in range(2):
            translated: list[str] = []
            result = job.run(
                "" if file_mode else text,
                Language.EN,
                Language.UK,
                file_segments=paragraphs if file_mode else None,
                on_segment=translated.append,
            )
            assert translated == [f"[UK] {paragraph}" for paragraph in paragraphs]
            if not file_mode:
                assert result.text == "\n\n".join(translated)
    # The second run is served from the cache.
    assert sorted(requests) == [paragraphs[start : start + 10] for start in range(0, 60, 10)]


def test_request_holds_at_most_fifty_texts(fake_dlx: FakeDLXFactory) -> None:
    words = [f"w{index}" for index in range(51)]
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests = record(server)
        TranslationJob(translator=translator).run("\n\n".join(words), Language.EN, Language.UK)
    assert requests == [words[:50], words[50:]]


def test_later_copy_without_single_flight_comes_from_the_cache(
    fake_dlx: FakeDLXFactory, tmp_path: Path
) -> None:
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests = record(server)
        job = TranslationJob(translator=translator, cache=TranslationCache(tmp_path / "cache.db"))
        result = job.run("One\n\nTwo\n\nOne\n\nSix", Language.EN, Language.UK)
    assert requests == [["One", "Two"], ["Six"]]
    assert result.text == "[UK] One\n\n[UK] Two\n\n[UK] One\n\n[UK] Six"


def test_rate_limited_group_goes_to_the_official_api_in_its_own_groups(
    fake_dlx: FakeDLXFactory,
) -> None:
    words = [f"w{index}" for index in range(50)]
    sent: list[list[str]] = []
    with fake_dlx(["429"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        requests = record(server)
        job = TranslationJob(translator=FallbackTranslator(dlx, official_api(sent)))
        result = job.run("\n\n".join(words), Language.EN, Language.UK)
    assert requests == [words]
    assert sent == [words[:20], words[20:40], words[40:]]
    assert result.text == "\n\n".join(words).upper()


def test_official_retry_sends_only_the_untranslated_rest(fake_dlx: FakeDLXFactory) -> None:
    words = [f"w{index}" for index in range(50)]
    sent: list[list[str]] = []
    with fake_dlx(["429"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        route = FallbackTranslator(dlx, official_api(sent, failures=[3]))
        job = TranslationJob(translator=route, flights=SingleFlight(), retry_policy=NO_WAIT)
        result = job.run("\n\n".join(words), Language.EN, Language.UK)
        assert result.text == "\n\n".join(words).upper()
        assert sent == [words[:20], words[20:40], words[40:], words[40:]]
        # Nothing keeps the finished requests alive for the next job.
        job.run(words[0], Language.EN, Language.UK)
        assert sent[4:] == [[words[0]]]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_blank_entry_fails_only_its_own_text(
    fake_dlx: FakeDLXFactory, tmp_path: Path, concurrency: int
) -> None:
    failures: list[tuple[str, type[TranslationError], int]] = []
    prefixes: list[str] = []

    def decide(chunk: Chunk, error: TranslationError, paragraphs: int) -> FailureAction:
        failures.append((chunk.text, type(error), paragraphs))
        return FailureAction.CONTINUE if len(failures) == 1 else FailureAction.SKIP

    with (
        fake_dlx(["blank-last", *["blank"] * 3]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        requests = record(server)
        job = TranslationJob(
            translator=translator,
            concurrency=concurrency,
            cache=TranslationCache(tmp_path / "cache.db"),
            flights=SingleFlight(),
            retry_policy=NO_WAIT,
        )
        result = job.run(
            "One\n\nTwo\n\nSix",
            Language.EN,
            Language.UK,
            on_failure=decide,
            on_progress=lambda _done, _total, text: prefixes.append(text),
        )
        # One budget covers the group and the retry of its blank entry. Continue adds a fresh one.
        assert requests == [["One", "Two", "Six"], ["Six"], ["Six"], ["Six"]]
        assert failures == [("Six", BlankTranslationError, 1)] * 2
        assert result.text == "[UK] One\n\n[UK] Two\n\nSix"
        assert prefixes[:2] == ["[UK] One\n\n", "[UK] One\n\n[UK] Two\n\n"]
        assert job.run("One\n\nTwo\n\nSix", Language.EN, Language.UK).text.endswith("[UK] Six")
    assert requests[4:] == [["Six"]]


def test_each_blank_entry_gets_its_own_decision(fake_dlx: FakeDLXFactory) -> None:
    failures: list[tuple[str, int]] = []

    def decide(chunk: Chunk, _error: TranslationError, paragraphs: int) -> FailureAction:
        failures.append((chunk.text, paragraphs))
        return FailureAction.SKIP if chunk.text == "Two" else FailureAction.CONTINUE

    with (
        fake_dlx(["blank-rest", "blank", "ok"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        requests = record(server)
        result = TranslationJob(translator=translator, retry_policy=NO_WAIT).run(
            "One\n\nTwo\n\nSix", Language.EN, Language.UK, on_failure=decide
        )
    assert requests == [["One", "Two", "Six"], ["Two", "Six"], ["Six"]]
    assert failures == [("Two", 1), ("Six", 1)]
    assert result.text == "[UK] One\n\nTwo\n\n[UK] Six"


def test_blank_entry_alone_falls_back(fake_dlx: FakeDLXFactory) -> None:
    sent: list[list[str]] = []
    with fake_dlx(["blank-last"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        result = TranslationJob(translator=FallbackTranslator(dlx, official_api(sent))).run(
            "One\n\nTwo\n\nSix", Language.EN, Language.UK
        )
    assert sent == [["Six"]]
    assert result.text == "[UK] One\n\n[UK] Two\n\nSIX"
    assert result.chunk_providers == ("dlx", "dlx", "deepl")


def test_failed_fallback_keeps_the_translated_entries(fake_dlx: FakeDLXFactory) -> None:
    sent: list[list[str]] = []
    with fake_dlx(["blank-last"]) as server, DeeplxTranslator(server.url, server.token) as dlx:
        result = TranslationJob(
            translator=FallbackTranslator(dlx, official_api(sent, failures=[1])),
            retry_policy=RetryPolicy(max_attempts=1),
        ).run("One\n\nTwo\n\nSix", Language.EN, Language.UK)
    assert result.text == "[UK] One\n\n[UK] Two\n\n"
    assert isinstance(result.error, ProviderUnavailableError)


def test_duplicate_of_a_retried_group_member_is_not_requested_again(
    fake_dlx: FakeDLXFactory,
) -> None:
    with (
        fake_dlx(["503"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
    ):
        requests = record(server)
        result = TranslationJob(
            translator=translator,
            concurrency=2,
            flights=SingleFlight(),
            retry_policy=RetryPolicy(max_attempts=1),
        ).run(
            "One\n\nTwo\n\nTwo",
            Language.EN,
            Language.UK,
            on_failure=lambda *_: FailureAction.CONTINUE,
        )
    assert requests == [["One", "Two"]] * 2
    assert result.text == "[UK] One\n\n[UK] Two\n\n[UK] Two"


@pytest.mark.parametrize("concurrency", [1, 2])
def test_later_group_waits_for_the_cooldown_of_an_earlier_one(
    fake_dlx: FakeDLXFactory, monkeypatch: pytest.MonkeyPatch, concurrency: int
) -> None:
    now = 100.0
    monkeypatch.setattr(deeplx, "monotonic", lambda: now)
    monkeypatch.setattr(fallback, "monotonic", lambda: now)
    paragraphs = [f"{index}".ljust(300, "x") for index in range(8)]
    first, second = paragraphs[:5], paragraphs[5:]
    order: list[object] = []

    def receive(texts: list[str], _step: str) -> str:
        limited = texts == first and first not in order
        order.append(texts)
        return "429-retry-after" if limited else "ok"

    def sleep(seconds: float, cancel: Event) -> bool:
        nonlocal now
        order.append(seconds)
        now += seconds
        return not cancel.is_set()

    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        server.on_request = receive
        result = TranslationJob(
            translator=translator,
            concurrency=concurrency,
            retry_policy=RetryPolicy(max_attempts=5, jitter=0),
            sleep=sleep,
        ).run("\n\n".join(paragraphs), Language.EN, Language.UK)

    assert result.text == "\n\n".join(f"[UK] {paragraph}" for paragraph in paragraphs)
    assert sorted(item for item in order if isinstance(item, list)) == [first, first, second]
    if concurrency == 1:
        assert order == [first, 9.0, first, second]


def test_cancel_keeps_the_finished_group_and_sends_no_more(fake_dlx: FakeDLXFactory) -> None:
    cancel = Event()
    paragraphs = [f"{index}".ljust(300, "x") for index in range(8)]
    with fake_dlx([]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests: list[list[str]] = []

        def receive(texts: list[str], step: str) -> str:
            requests.append(texts)
            cancel.set()
            return step

        server.on_request = receive
        result = TranslationJob(translator=translator).run(
            "\n\n".join(paragraphs), Language.EN, Language.UK, cancel=cancel
        )
    assert requests == [paragraphs[:5]]
    assert result.cancelled
    assert result.text == "".join(f"[UK] {paragraph}\n\n" for paragraph in paragraphs[:5])


def test_overlapping_job_takes_over_a_cancelled_group(fake_dlx: FakeDLXFactory) -> None:
    backoff, follower_ready = Event(), Event()
    cancel = Event()
    flights = SingleFlight()

    def sleep(seconds: float, cancel: Event) -> bool:
        assert seconds > 0
        backoff.set()
        assert cancel.wait(5)
        return False

    with (
        fake_dlx(["503"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
        ThreadPoolExecutor(2) as jobs,
    ):
        requests = record(server)
        text = "One\n\nTwo\n\nSix"
        first = jobs.submit(
            TranslationJob(translator=translator, flights=flights, sleep=sleep).run,
            text,
            Language.EN,
            Language.UK,
            cancel=cancel,
        )
        try:
            assert backoff.wait(5)
            second = jobs.submit(
                TranslationJob(translator=translator, flights=flights).run,
                text,
                Language.EN,
                Language.UK,
                on_provider=lambda _name: follower_ready.set(),
            )
            assert not follower_ready.wait(0.3)
        finally:
            cancel.set()
        assert first.result(5).cancelled
        assert second.result(5).text == "[UK] One\n\n[UK] Two\n\n[UK] Six"
    assert requests[0] == ["One", "Two", "Six"]
    # The jobs publish independently, so the second one may see the cancellation in parts.
    assert [text for texts in requests[1:] for text in texts] == ["One", "Two", "Six"]


@pytest.mark.parametrize(
    "groups",
    [[["One"]], [["One", "Two", "Six"]], [["One", "Two"], ["x" * 1500], ["y" * 1500]]],
    ids=["single", "group", "several"],
)
@pytest.mark.parametrize("concurrency", [1, 2])
def test_retried_request_is_not_shared_with_a_later_job(
    fake_dlx: FakeDLXFactory, groups: list[list[str]], concurrency: int
) -> None:
    text = "\n\n".join(text for group in groups for text in group)
    with fake_dlx(["503"]) as server, DeeplxTranslator(server.url, server.token) as translator:
        requests: list[list[str]] = []
        refused: list[list[str]] = []

        def receive(texts: list[str], step: str) -> str:
            requests.append(texts)
            if step == "503":
                refused.append(texts)
            return step

        server.on_request = receive
        job = TranslationJob(
            translator=translator,
            concurrency=concurrency,
            flights=SingleFlight(),
            retry_policy=RetryPolicy(max_attempts=1),
        )
        # Reference cycles must not keep the finished flights until the next collection.
        gc.disable()
        try:
            for _ in range(2):
                job.run(
                    text,
                    Language.EN,
                    Language.UK,
                    on_failure=lambda *_: FailureAction.CONTINUE,
                )
        finally:
            gc.enable()
    # Of two requests at the same time either can come first and get the error.
    assert len(refused) == 1 and refused[0] in groups[:concurrency]
    assert sorted(requests) == sorted([*refused, *groups, *groups])


def test_skip_keeps_the_group_when_a_duplicate_is_retried(fake_dlx: FakeDLXFactory) -> None:
    started, joined, release = Event(), Event(), Event()
    followers: list[bool] = []
    flights = SingleFlight()
    claim = flights.claim

    def observe(key: bytes, segment: SegmentFlights) -> tuple[Future[TranslationResult], bool]:
        future, leader = claim(key, segment)
        followers.append(leader)
        if followers.count(False) == 3:
            joined.set()
        return future, leader

    requests: list[list[str]] = []

    def receive(texts: list[str], step: str) -> str:
        requests.append(texts)
        started.set()
        assert release.wait(5)
        return step

    with (
        pytest.MonkeyPatch.context() as patch,
        fake_dlx(["503"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
        ThreadPoolExecutor(2) as jobs,
    ):
        patch.setattr(flights, "claim", observe)
        server.on_request = receive
        job = TranslationJob(
            translator=translator,
            concurrency=2,
            flights=flights,
            retry_policy=RetryPolicy(max_attempts=1),
        )
        first = jobs.submit(job.run, "One\n\nTwo", Language.EN, Language.UK)
        try:
            assert started.wait(5)
            second = jobs.submit(
                job.run,
                "One\n\nOne\n\nTwo",
                Language.EN,
                Language.UK,
                on_failure=lambda *_: FailureAction.SKIP,
            )
            assert joined.wait(5)
        finally:
            release.set()
        assert first.result(5).error is not None
        assert second.result(5).text == "One\n\n[UK] One\n\nTwo"
    assert requests == [["One", "Two"], ["One"]]


def test_continue_sends_the_whole_group_after_another_job_failed_again(
    fake_dlx: FakeDLXFactory,
) -> None:
    """Both jobs share a failed group. The second continues after the first one's retry failed."""
    text = "One\n\nTwo\n\nSix"
    asked, retried = Event(), Event()
    decisions: list[tuple[str, int]] = []

    def first_decision(*_: object) -> FailureAction:
        if not asked.is_set():
            assert asked.wait(5)
            return FailureAction.CONTINUE
        retried.set()
        return FailureAction.CANCEL

    def second_decision(chunk: Chunk, _error: TranslationError, count: int) -> FailureAction:
        decisions.append((chunk.text, count))
        asked.set()
        assert retried.wait(5)
        return FailureAction.CONTINUE

    started, release = Event(), Event()
    requests: list[list[str]] = []

    def receive(texts: list[str], step: str) -> str:
        requests.append(texts)
        started.set()
        assert release.wait(5)
        return step

    with (
        fake_dlx(["503", "503"]) as server,
        DeeplxTranslator(server.url, server.token) as translator,
        ThreadPoolExecutor(2) as jobs,
    ):
        server.on_request = receive
        job = TranslationJob(
            translator=translator,
            concurrency=2,
            flights=SingleFlight(),
            retry_policy=RetryPolicy(max_attempts=1),
        )
        first = jobs.submit(job.run, text, Language.EN, Language.UK, on_failure=first_decision)
        try:
            assert started.wait(5)
            second = jobs.submit(
                job.run, text, Language.EN, Language.UK, on_failure=second_decision
            )
            # Let the second job join all three flights before they fail.
            assert not asked.wait(0.3)
        finally:
            release.set()
        assert first.result(10).cancelled
        assert second.result(10).text == "[UK] One\n\n[UK] Two\n\n[UK] Six"
    assert decisions == [("One", 3)]
    assert requests == [["One", "Two", "Six"]] * 3
