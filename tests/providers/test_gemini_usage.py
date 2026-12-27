"""Two Gemini keys: which one goes next, what it costs and when it has to rest."""

import json
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import httpx
import pytest
import respx

from dlx_tray.contracts.ai_models import ExtractTermsRequest
from dlx_tray.core.models import (
    AnalysisTier,
    CloudAuthError,
    ContextBlock,
    FreeLimitPause,
    GeminiDailyLimitError,
    GeminiSpendingLimitError,
    GeminiUsageError,
    IndexedSegment,
    Language,
    OwnSpendLimitError,
    ProviderUnavailableError,
    RateLimitedError,
    TranslationError,
    TranslationOptions,
    UnansweredRequestError,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RequestDispatch, RetryPolicy
from dlx_tray.providers.gemini import URL, GeminiTranslator
from dlx_tray.providers.gemini_usage import (
    FREE_PER_MINUTE,
    GeminiLimits,
    GeminiUsage,
    PlanUsage,
    Tokens,
    google_day,
)
from dlx_tray.secrets import GeminiPlan
from dlx_tray.ui.failure_text import reason_for
from tests.fakes.fake_gemini import gemini_answer, translate_all

FREE, PAID = "free-fixture", "paid-fixture"
BOTH: dict[GeminiPlan, str | None] = {"free": FREE, "paid": PAID}
ONLY_FREE: dict[GeminiPlan, str | None] = {"free": FREE, "paid": None}
ONLY_PAID: dict[GeminiPlan, str | None] = {"free": None, "paid": PAID}
SMALL = Tokens(1_000, 1_000)
START = datetime(2026, 12, 26, 20, 0, tzinfo=UTC).timestamp()
MINUTE = "(limit: {} requests per minute on Free Tier). Please retry in {}s"
DAY = "(limit: 20 requests per day on Free Tier). Please retry in 8h31m22s"


class Clock:
    def __init__(self) -> None:
        self.now = START
        self.pauses: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float, cancel: Event) -> bool:
        self.pauses.append(round(seconds, 1))
        self.now += seconds
        return not cancel.is_set()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def usage(tmp_path: Path, clock: Clock) -> GeminiUsage:
    return GeminiUsage(tmp_path / "usage.sqlite3", now=clock)


type Send = Callable[..., str]


@pytest.fixture
def send(usage: GeminiUsage, clock: Clock) -> Send:
    def send(
        keys: dict[GeminiPlan, str | None] = BOTH,
        limits: GeminiLimits | None = None,
        *,
        in_file: bool = False,
    ) -> str:
        block = ContextBlock((IndexedSegment(0, "Text"),))
        dispatch = RequestDispatch(Event(), 0, 1, clock.sleep, in_file=in_file)
        (found,) = GeminiTranslator(keys, usage, limits).translate_block(
            block, Language.EN, Language.UK, TranslationOptions(), dispatch
        )
        return found.result.text

    return send


def _refusal(status: int, message: str = "") -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message}})


def _keys(route: respx.Route) -> list[str]:
    names = {FREE: "free", PAID: "paid"}
    return [names[call.request.headers["x-goog-api-key"]] for call in route.calls]


def test_free_key_goes_first_and_paid_key_when_the_minute_is_full(
    respx_mock: respx.MockRouter, send: Send, usage: GeminiUsage, clock: Clock
) -> None:
    route = respx_mock.post(URL).mock(side_effect=translate_all)
    for _ in range(FREE_PER_MINUTE + 1):
        assert send() == "Translated Text"
    assert _keys(route) == ["free"] * FREE_PER_MINUTE + ["paid"]
    # Google was never asked in vain, and nobody had to wait.
    assert not clock.pauses
    clock.now += 61
    send()
    assert _keys(route)[-1] == "free"
    found = usage.summary(BOTH)
    assert found["free"] == PlanUsage(6, 6, 6 * 1_250)
    cost = 1_000 * 1.5e-6 + 250 * 7.5e-6
    assert found["paid"].requests_month == 1 and found["paid"].tokens_month == 1_250
    assert found["paid"].usd_today == found["paid"].usd_month == pytest.approx(cost)


def test_short_pause_is_cheaper_than_the_paid_key(usage: GeminiUsage, clock: Clock) -> None:
    limits = GeminiLimits()
    for _ in range(FREE_PER_MINUTE):
        usage.reserve(BOTH, limits, SMALL, pause=15)
        clock.now += 10
    # The first request leaves the minute in 10.5 s.
    with pytest.raises(FreeLimitPause) as caught:
        usage.reserve(BOTH, limits, SMALL, pause=15)
    assert caught.value.retry_after == pytest.approx(10.5)
    assert usage.reserve(BOTH, limits, SMALL, pause=5).plan == "paid"
    clock.now += 10.6
    assert usage.reserve(BOTH, limits, SMALL, pause=15).plan == "free"


@pytest.mark.parametrize(
    ("keys", "limits"),
    [(ONLY_FREE, GeminiLimits()), (BOTH, GeminiLimits(daily_usd=0.0))],
)
def test_without_usable_paid_key_every_pause_is_taken(
    usage: GeminiUsage, keys: dict[GeminiPlan, str | None], limits: GeminiLimits
) -> None:
    for _ in range(FREE_PER_MINUTE):
        usage.reserve(keys, limits, SMALL, pause=0)
    with pytest.raises(FreeLimitPause) as caught:
        usage.reserve(keys, limits, SMALL, pause=0)
    assert caught.value.retry_after == pytest.approx(60.5)


def test_job_shows_planned_pauses_and_spends_no_retry_on_them(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock
) -> None:
    route = respx_mock.post(URL).mock(side_effect=translate_all)
    job = TranslationJob(
        translator=GeminiTranslator(ONLY_FREE, usage),
        request_delay=0,
        sleep=clock.sleep,
        retry_policy=RetryPolicy(max_attempts=1),
    )
    shown: list[type[TranslationError]] = []
    segments = [f"Paragraph {number} " + "x" * 11_000 for number in range(FREE_PER_MINUTE + 1)]
    result = job.run(
        "",
        Language.EN,
        Language.UK,
        file_segments=segments,
        on_retry=lambda _attempt, _delay, error: shown.append(type(error)),
    )
    assert result.error is None
    assert route.call_count == FREE_PER_MINUTE + 1
    assert set(shown) == {FreeLimitPause}
    assert max(clock.pauses) <= 60.5


@pytest.mark.parametrize("in_file", [False, True])
def test_refusal_of_the_minute_waits_or_pays(
    respx_mock: respx.MockRouter, send: Send, in_file: bool
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_refusal(429, MINUTE.format(3, 43)), gemini_answer(_one("Ok"))]
    if in_file:
        with pytest.raises(FreeLimitPause) as caught:
            send(in_file=True)
        assert caught.value.retry_after == pytest.approx(43)
        assert _keys(route) == ["free"]
    else:
        assert send() == "Ok"
        assert _keys(route) == ["free", "paid"]


def _one(text: str) -> dict[str, object]:
    return {"segments": [{"index": 0, "text": text}]}


def test_named_limit_of_the_minute_is_remembered(
    respx_mock: respx.MockRouter, send: Send, clock: Clock
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_refusal(429, MINUTE.format(2, 30))] + [gemini_answer(_one("Ok"))] * 5
    send()
    clock.now += 31
    for _ in range(3):
        send()
    assert _keys(route) == ["free", "paid", "free", "free", "paid"]


def test_used_up_day_moves_to_the_paid_key_until_the_reset(
    respx_mock: respx.MockRouter, send: Send, usage: GeminiUsage, clock: Clock
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_refusal(429, DAY)] + [gemini_answer(_one("Ok"))] * 3
    send()
    send()
    assert _keys(route) == ["free", "paid", "paid"]
    wait = 8 * 3600 + 31 * 60 + 22
    assert usage.summary(BOTH)["free"].resets_at == START + wait
    clock.now += wait + 1
    send()
    assert _keys(route)[-1] == "free"
    assert usage.summary(BOTH)["free"].resets_at is None


def test_used_up_day_without_a_paid_key_says_when_it_ends(
    respx_mock: respx.MockRouter, send: Send
) -> None:
    route = respx_mock.post(URL).mock(return_value=_refusal(429, DAY))
    for _ in range(2):
        with pytest.raises(GeminiDailyLimitError) as caught:
            send(ONLY_FREE)
        assert caught.value.resets_at == START + 8 * 3600 + 31 * 60 + 22
    # Google is not asked again before that.
    assert route.call_count == 1


def test_minute_refusal_does_not_shorten_a_used_up_day(usage: GeminiUsage) -> None:
    ticket = usage.reserve(ONLY_FREE, GeminiLimits(), SMALL, pause=0)
    usage.hold(ticket, None, daily=True, allowed=None)
    usage.hold(ticket, 40, daily=False, allowed=None)
    assert usage.summary(ONLY_FREE)["free"].resets_at == google_day(START)[1]


@pytest.mark.parametrize("failure", [_refusal(503), httpx.ReadTimeout("x")])
def test_paid_key_takes_over_when_the_free_plan_is_overloaded(
    respx_mock: respx.MockRouter,
    send: Send,
    usage: GeminiUsage,
    failure: httpx.Response | httpx.HTTPError,
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [failure, gemini_answer(_one("Ok"))]
    assert send() == "Ok"
    assert _keys(route) == ["free", "paid"]
    # The lost request of the free plan costs nothing, but Google counts it.
    found = usage.summary(BOTH)
    assert found["free"].requests_today == 1 and found["free"].usd_month == 0
    route.side_effect = [failure]
    error = UnansweredRequestError if isinstance(failure, httpx.HTTPError) else None
    with pytest.raises(error or ProviderUnavailableError):
        send(ONLY_FREE)


def test_original_failure_is_shown_when_the_paid_key_may_not_help(
    respx_mock: respx.MockRouter, send: Send
) -> None:
    route = respx_mock.post(URL).mock(return_value=_refusal(503))
    with pytest.raises(ProviderUnavailableError):
        send(BOTH, GeminiLimits(monthly_usd=0.0))
    assert _keys(route) == ["free"]


NO_MONEY = [_refusal(402, "prepayment credits are depleted"), _refusal(429, "monthly spending cap")]


@pytest.mark.parametrize("no_money", NO_MONEY)
def test_overloaded_free_key_is_tried_again_if_the_paid_one_has_no_money(
    respx_mock: respx.MockRouter, send: Send, no_money: httpx.Response
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_refusal(503), no_money, gemini_answer(_one("Ok"))]
    # The failure of the free key goes to the retry policy, which starts over.
    with pytest.raises(ProviderUnavailableError) as caught:
        send()
    # The window can say why the paid key did not help.
    assert isinstance(caught.value.__cause__, GeminiSpendingLimitError)
    assert send() == "Ok"
    assert _keys(route) == ["free", "paid", "free"]


def test_silent_free_key_gets_all_its_time_if_the_paid_one_has_no_money(
    respx_mock: respx.MockRouter, send: Send
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [httpx.ReadTimeout("x"), NO_MONEY[0], gemini_answer(_one("Ok"))]
    assert send() == "Ok"
    assert _keys(route) == ["free", "paid", "free"]
    waits = [call.request.extensions["timeout"]["read"] for call in route.calls]
    assert waits == [20, 300, 300]
    # A second silence ends it, and the user learns what is missing.
    route.side_effect = [httpx.ReadTimeout("x"), NO_MONEY[0], httpx.ReadTimeout("x")]
    with pytest.raises(GeminiSpendingLimitError):
        send()
    assert route.call_count == 6


def test_search_for_terms_names_the_missing_money(
    respx_mock: respx.MockRouter, usage: GeminiUsage
) -> None:
    respx_mock.post(URL).side_effect = [_refusal(503), NO_MONEY[0]]
    request = ExtractTermsRequest(target_lang=Language.UK, segments=["A lease."])
    with pytest.raises(GeminiSpendingLimitError):
        GeminiTranslator(BOTH, usage, GeminiLimits()).extract_terms(request)


@pytest.mark.parametrize("no_money", NO_MONEY)
def test_resting_free_key_is_waited_for_if_the_paid_one_has_no_money(
    respx_mock: respx.MockRouter,
    send: Send,
    usage: GeminiUsage,
    clock: Clock,
    no_money: httpx.Response,
) -> None:
    usage.hold(
        usage.reserve(ONLY_FREE, GeminiLimits(), SMALL, pause=0), 40, daily=False, allowed=None
    )
    route = respx_mock.post(URL)
    route.side_effect = [no_money, gemini_answer(_one("Ok"))]
    with pytest.raises(FreeLimitPause) as caught:
        send()
    assert caught.value.retry_after == pytest.approx(40, abs=1)
    clock.now += 41
    assert send() == "Ok"
    assert _keys(route) == ["paid", "free"]
    assert usage.summary(BOTH)["paid"].usd_month == 0


@pytest.mark.parametrize("no_money", NO_MONEY)
def test_missing_money_is_shown_if_the_free_key_cannot_help_today(
    respx_mock: respx.MockRouter, send: Send, clock: Clock, no_money: httpx.Response
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_refusal(429, DAY), no_money]
    with pytest.raises(GeminiSpendingLimitError):
        send()
    # Nor can a free project that has a spend cap of its own.
    clock.now += 9 * 3600
    route.side_effect = [_refusal(429, "monthly spending cap"), no_money]
    with pytest.raises(GeminiSpendingLimitError):
        send()
    assert _keys(route) == ["free", "paid", "free", "paid"]


def test_offline_request_uses_no_limit_and_no_second_key(
    respx_mock: respx.MockRouter, send: Send, usage: GeminiUsage
) -> None:
    route = respx_mock.post(URL).mock(side_effect=httpx.ConnectError("x"))
    with pytest.raises(ProviderUnavailableError):
        send()
    assert _keys(route) == ["free"]
    assert usage.summary(BOTH)["free"].requests_today == 0


@pytest.mark.parametrize(
    ("failure", "error", "billed"),
    [
        (httpx.ReadTimeout("x"), UnansweredRequestError, True),
        (_refusal(503), ProviderUnavailableError, False),
        (_refusal(429, MINUTE.format(1_000, 9)), RateLimitedError, False),
        (_refusal(429, "exceeding its monthly spending cap"), GeminiSpendingLimitError, False),
        (_refusal(403), CloudAuthError, False),
    ],
)
def test_paid_failure_is_never_repeated_here_and_only_a_lost_answer_costs(
    respx_mock: respx.MockRouter,
    send: Send,
    usage: GeminiUsage,
    failure: httpx.Response | httpx.HTTPError,
    error: type[TranslationError],
    billed: bool,
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [failure]
    with pytest.raises(error):
        send(ONLY_PAID)
    assert route.call_count == 1
    assert (usage.summary(ONLY_PAID)["paid"].usd_month > 0) is billed


def test_rejected_free_key_is_an_error_even_with_a_paid_one(
    respx_mock: respx.MockRouter, send: Send
) -> None:
    route = respx_mock.post(URL).mock(return_value=_refusal(400, "API key not valid"))
    with pytest.raises(CloudAuthError):
        send()
    assert _keys(route) == ["free"]


@pytest.mark.parametrize("limits", [GeminiLimits(daily_usd=0.055), GeminiLimits(monthly_usd=0.055)])
def test_spend_limit_counts_running_and_lost_requests(
    usage: GeminiUsage, clock: Clock, limits: GeminiLimits
) -> None:
    expected = Tokens(1_000, 2_000)  # $0.0165
    tickets = [usage.reserve(ONLY_PAID, limits, expected, pause=0) for _ in range(3)]
    with pytest.raises(OwnSpendLimitError):
        usage.reserve(ONLY_PAID, limits, expected, pause=0)
    usage.finish(tickets[0], None)
    with pytest.raises(OwnSpendLimitError):
        usage.reserve(ONLY_PAID, limits, expected, pause=0)
    # The real cost of an answer is lower and gives room again.
    usage.finish(tickets[1], Tokens(1_000, 100))
    assert usage.reserve(ONLY_PAID, limits, expected, pause=0).plan == "paid"
    clock.now += 40 * 86_400
    assert usage.reserve(ONLY_PAID, limits, expected, pause=0).plan == "paid"


def test_answer_is_counted_once(usage: GeminiUsage) -> None:
    ticket = usage.reserve(ONLY_PAID, GeminiLimits(), SMALL, pause=0)
    usage.finish(ticket, Tokens(1_000, 1_000))
    usage.finish(ticket, Tokens(9_000, 9_000))
    usage.refuse(ticket, limited=False)
    usage.forget(ticket)
    paid = usage.summary(ONLY_PAID)["paid"]
    assert (paid.requests_month, paid.tokens_month) == (1, 2_000)
    assert paid.usd_month == pytest.approx(0.009)


def test_parallel_requests_never_pass_the_limits(tmp_path: Path) -> None:
    limits = GeminiLimits(daily_usd=0.1, monthly_usd=0.1)
    expected = Tokens(0, 2_000)  # $0.015

    def reserve(_number: int) -> str:
        store = GeminiUsage(tmp_path / "usage.sqlite3", now=lambda: START)
        try:
            return store.reserve(BOTH, limits, expected, pause=0).plan
        except (FreeLimitPause, OwnSpendLimitError):
            return "none"

    with ThreadPoolExecutor(8) as pool:
        plans = list(pool.map(reserve, range(24)))
    assert plans.count("free") == FREE_PER_MINUTE
    assert plans.count("paid") == 6


def test_editorial_check_and_extraction_wait_inside(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(FREE_PER_MINUTE - 1):
        usage.reserve(ONLY_FREE, GeminiLimits(), SMALL, pause=0)
    route = respx_mock.post(URL)
    route.side_effect = [
        gemini_answer(_one("Draft")),
        gemini_answer({"repairs": []}),
        *[gemini_answer({"document_brief": "", "terms": []})] * 5,
    ]
    client = GeminiTranslator(ONLY_FREE, usage)
    dispatch = RequestDispatch(Event(), 0, 1, clock.sleep)
    block = ContextBlock((IndexedSegment(0, "Text"),))
    options = TranslationOptions(editorial_check=True)
    client.translate_block(block, Language.EN, Language.UK, options, dispatch)
    assert clock.pauses == [60.5]
    monkeypatch.setattr("dlx_tray.providers.gemini.event_sleep", clock.sleep)
    for _ in range(5):
        client.extract_terms(ExtractTermsRequest(target_lang=Language.UK, segments=["Text"]))
    assert clock.pauses == [60.5, 60.5]


def test_nothing_is_sent_when_the_use_cannot_be_recorded(
    respx_mock: respx.MockRouter, send: Send, tmp_path: Path
) -> None:
    route = respx_mock.post(URL)
    (tmp_path / "usage.sqlite3").write_bytes(b"not a database" * 100)
    with pytest.raises(GeminiUsageError):
        send()
    assert not route.called


def test_later_version_of_the_file_is_left_alone(tmp_path: Path, usage: GeminiUsage) -> None:
    connection = sqlite3.connect(tmp_path / "usage.sqlite3")
    connection.execute("PRAGMA user_version = 9")
    connection.close()
    with pytest.raises(GeminiUsageError):
        usage.reserve(BOTH, GeminiLimits(), SMALL, pause=0)


def test_file_holds_neither_key_nor_text(
    respx_mock: respx.MockRouter, send: Send, tmp_path: Path
) -> None:
    respx_mock.post(URL).mock(side_effect=translate_all)
    send()
    data = (tmp_path / "usage.sqlite3").read_bytes()
    assert not any(word in data for word in (b"fixture", b"Text", b"Translated"))


@pytest.mark.parametrize(
    ("moment", "start", "end"),
    [
        # Winter: Pacific time is 8 hours behind.
        ("2026-12-26T20:00", "2026-12-26T08:00", "2026-12-27T08:00"),
        ("2026-12-27T07:59", "2026-12-26T08:00", "2026-12-27T08:00"),
        ("2026-07-01T07:00", "2026-07-01T07:00", "2026-07-02T07:00"),
        # The clocks change on 14 March and 7 November 2027.
        ("2027-03-14T12:00", "2027-03-14T08:00", "2027-03-15T07:00"),
        ("2027-11-07T12:00", "2027-11-07T07:00", "2027-11-08T08:00"),
    ],
)
def test_day_of_google_ends_at_midnight_in_california(moment: str, start: str, end: str) -> None:
    def seconds(text: str) -> float:
        return datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()

    assert google_day(seconds(moment)) == (seconds(start), seconds(end))


def test_usage_of_an_answer_includes_thinking(
    respx_mock: respx.MockRouter, send: Send, usage: GeminiUsage
) -> None:
    answer = gemini_answer(_one("Ok"))
    body = json.loads(answer.content)
    body["usage"] = {
        "total_input_tokens": 100,
        "total_output_tokens": 20,
        "total_thought_tokens": 7,
    }
    respx_mock.post(URL).mock(return_value=httpx.Response(200, json=body))
    send(ONLY_PAID)
    paid = usage.summary(ONLY_PAID)["paid"]
    assert paid.tokens_month == 127
    assert paid.usd_month == pytest.approx((100 * 1.5 + 27 * 7.5) / 1e6)


@pytest.mark.parametrize("in_file", [False, True])
@pytest.mark.parametrize("served", ["flex", "standard", None, {"name": "flex"}])
def test_flex_is_asked_for_files_and_counted_as_google_served_it(
    respx_mock: respx.MockRouter,
    send: Send,
    usage: GeminiUsage,
    in_file: bool,
    served: object,
) -> None:
    body = json.loads(gemini_answer(_one("Ok")).content) | {"service_tier": served}
    route = respx_mock.post(URL).mock(return_value=httpx.Response(200, json=body))
    limits = GeminiLimits(flex_files=True)
    send(ONLY_PAID, limits, in_file=in_file)
    request = route.calls.last.request
    assert json.loads(request.content).get("service_tier") == ("flex" if in_file else None)
    assert request.extensions["timeout"]["read"] == (900 if in_file else 300)
    full = (1_000 * 1.5 + 250 * 7.5) / 1e6
    cost = usage.summary(ONLY_PAID)["paid"].usd_month
    assert cost == pytest.approx(full / 2 if served == "flex" else full)
    # The free plan has no Flex.
    send(ONLY_FREE, limits, in_file=in_file)
    assert "service_tier" not in json.loads(route.calls.last.request.content)


def test_paid_answer_survives_a_failed_record(
    respx_mock: respx.MockRouter,
    send: Send,
    usage: GeminiUsage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx_mock.post(URL).mock(side_effect=translate_all)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise GeminiUsageError("scripted")

    with monkeypatch.context() as broken:
        broken.setattr(GeminiUsage, "finish", fail)
        assert send(ONLY_PAID) == "Translated Text"
    assert "Could not record" in caplog.text
    # The request keeps its estimate, which is higher than the real cost.
    assert usage.summary(ONLY_PAID)["paid"].usd_month > 0.0075


@pytest.mark.parametrize("counts", [{}, {"total_input_tokens": None}, {"tokens": 9}, None])
def test_answer_without_counts_never_counts_as_free(
    respx_mock: respx.MockRouter, send: Send, counts: object
) -> None:
    body = json.loads(gemini_answer(_one("Ok")).content) | {"usage": counts}
    route = respx_mock.post(URL).mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(OwnSpendLimitError):
        for _ in range(20):
            send(ONLY_PAID, GeminiLimits(daily_usd=0.05))
    assert route.call_count == 6


def _run(usage: GeminiUsage, clock: Clock, keys: dict[GeminiPlan, str | None]) -> object:
    job = TranslationJob(
        translator=GeminiTranslator(keys, usage),
        request_delay=0,
        sleep=clock.sleep,
        retry_policy=RetryPolicy(max_attempts=2),
    )
    return job.run("Text", Language.EN, Language.UK, file_segments=["Text"]).error


def test_refusals_without_an_end_become_a_failure(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock
) -> None:
    route = respx_mock.post(URL).mock(return_value=_refusal(429, MINUTE.format(5, 43)))
    assert type(_run(usage, clock, ONLY_FREE)) is RateLimitedError
    assert route.call_count <= 6


def test_refusals_without_an_end_lead_to_the_paid_key(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.headers["x-goog-api-key"] == FREE:
            return _refusal(429, MINUTE.format(5, 43))
        return translate_all(request)

    route = respx_mock.post(URL).mock(side_effect=answer)
    assert _run(usage, clock, BOTH) is None
    assert _keys(route) == ["free", "free", "free", "paid"]


@pytest.mark.parametrize("message", [MINUTE.format(0, 43), "Please retry in 3h."])
def test_key_without_any_free_requests_is_left_alone(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock, message: str
) -> None:
    route = respx_mock.post(URL).mock(return_value=_refusal(429, message))
    assert isinstance(_run(usage, clock, ONLY_FREE), GeminiDailyLimitError)
    assert route.call_count == 1 and not clock.pauses


@pytest.mark.parametrize("daily", [True, False])
def test_hold_of_a_wrong_clock_is_ignored(usage: GeminiUsage, clock: Clock, daily: bool) -> None:
    clock.now += 200 * 86_400
    ticket = usage.reserve(ONLY_FREE, GeminiLimits(), SMALL, pause=0)
    usage.hold(ticket, 60, daily=daily, allowed=None)
    clock.now = START
    assert usage.reserve(ONLY_FREE, GeminiLimits(), SMALL, pause=0).plan == "free"
    assert usage.summary(ONLY_FREE)["free"].resets_at is None
    # A new hold replaces it.
    usage.hold(ticket, 30, daily=False, allowed=None)
    with pytest.raises(FreeLimitPause) as caught:
        usage.reserve(ONLY_FREE, GeminiLimits(), SMALL, pause=0)
    assert caught.value.retry_after == pytest.approx(30)


def test_draft_is_not_paid_for_when_its_check_cannot_follow(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock
) -> None:
    route = respx_mock.post(URL).mock(side_effect=translate_all)
    client = GeminiTranslator(ONLY_PAID, usage, GeminiLimits(daily_usd=0.04))
    dispatch = RequestDispatch(Event(), 0, 1, clock.sleep)
    block = ContextBlock((IndexedSegment(0, "Text"),))
    options = TranslationOptions(editorial_check=True)
    with pytest.raises(OwnSpendLimitError):
        client.translate_block(block, Language.EN, Language.UK, options, dispatch)
    assert not route.called
    client.translate_block(block, Language.EN, Language.UK, TranslationOptions(), dispatch)
    assert route.call_count == 1


def test_rejected_key_is_named(respx_mock: respx.MockRouter, send: Send) -> None:
    respx_mock.post(URL).mock(return_value=_refusal(400, "API key not valid"))
    for keys, free in ((BOTH, True), (ONLY_PAID, False)):
        with pytest.raises(CloudAuthError) as caught:
            send(keys)
        assert caught.value.free is free


def test_spend_cap_on_the_free_key_leads_to_the_paid_one(
    respx_mock: respx.MockRouter, send: Send
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [_refusal(429, "its monthly spending cap"), gemini_answer(_one("Ok"))]
    assert send() == "Ok"
    assert _keys(route) == ["free", "paid"]


def test_money_for_the_check_is_kept_while_blocks_run_side_by_side(usage: GeminiUsage) -> None:
    limits = GeminiLimits(daily_usd=0.05)
    draft, check = Tokens(0, 1_000), Tokens(0, 2_000)  # $0.0075 and $0.015
    first = usage.reserve(ONLY_PAID, limits, draft, pause=0, later=check)
    second = usage.reserve(ONLY_PAID, limits, draft, pause=0, later=check)
    with pytest.raises(OwnSpendLimitError):
        usage.reserve(ONLY_PAID, limits, draft, pause=0)
    assert usage.summary(ONLY_PAID)["paid"].requests_month == 2
    # The check takes over the money that was kept for it.
    assert usage.reserve(ONLY_PAID, limits, check, pause=0, release=first.held).held is None
    assert second.held is not None
    usage.release(second.held)
    assert usage.reserve(ONLY_PAID, limits, check, pause=0).plan == "paid"


def test_money_that_a_crash_left_behind_comes_back(usage: GeminiUsage, clock: Clock) -> None:
    limits = GeminiLimits(daily_usd=0.03)
    usage.reserve(ONLY_PAID, limits, Tokens(0, 1_000), pause=0, later=Tokens(0, 2_000))
    with pytest.raises(OwnSpendLimitError):
        usage.reserve(ONLY_PAID, limits, Tokens(0, 2_000), pause=0)
    clock.now += 3601
    assert usage.reserve(ONLY_PAID, limits, Tokens(0, 2_000), pause=0).plan == "paid"


@pytest.mark.parametrize("fails", [False, True])
def test_no_money_stays_kept_after_a_block(
    respx_mock: respx.MockRouter, usage: GeminiUsage, clock: Clock, fails: bool
) -> None:
    route = respx_mock.post(URL)
    route.side_effect = [gemini_answer(_one("Draft")), gemini_answer({"repairs": []})]
    if fails:
        route.side_effect = [_refusal(503)]
    client = GeminiTranslator(ONLY_PAID, usage)
    dispatch = RequestDispatch(Event(), 0, 1, clock.sleep)
    options = TranslationOptions(editorial_check=True)
    block = ContextBlock((IndexedSegment(0, "Text"),))
    try:
        client.translate_block(block, Language.EN, Language.UK, options, dispatch)
    except ProviderUnavailableError:
        assert fails
    real = 0.0 if fails else 2 * (1_000 * 1.5 + 250 * 7.5) / 1e6
    assert usage.summary(ONLY_PAID)["paid"].usd_month == pytest.approx(real)


def test_known_part_of_an_answer_counts_if_it_is_more_than_expected(
    respx_mock: respx.MockRouter, send: Send, usage: GeminiUsage
) -> None:
    body = json.loads(gemini_answer(_one("Ok")).content)
    body["usage"] = {"total_input_tokens": 1_000, "total_thought_tokens": 45_000}
    respx_mock.post(URL).mock(return_value=httpx.Response(200, json=body))
    send(ONLY_PAID)
    assert usage.summary(ONLY_PAID)["paid"].usd_month == pytest.approx(0.339)


def test_refusal_that_cannot_be_recorded_ends_the_request(
    respx_mock: respx.MockRouter, send: Send, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise GeminiUsageError("scripted")

    route = respx_mock.post(URL).mock(return_value=_refusal(429, DAY))
    monkeypatch.setattr(GeminiUsage, "hold", fail)
    with pytest.raises(GeminiUsageError):
        send()
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("keys", "limits", "in_file", "seconds"),
    [
        (BOTH, GeminiLimits(), False, 20),
        (BOTH, GeminiLimits(), True, 90),
        # Nobody takes over, so the free key gets all the time it needs.
        (BOTH, GeminiLimits(daily_usd=0.0), False, 300),
        (ONLY_FREE, GeminiLimits(), False, 300),
        (ONLY_PAID, GeminiLimits(), False, 300),
    ],
)
def test_silent_free_key_is_left_sooner_if_the_paid_one_can_take_over(
    respx_mock: respx.MockRouter,
    send: Send,
    keys: dict[GeminiPlan, str | None],
    limits: GeminiLimits,
    in_file: bool,
    seconds: float,
) -> None:
    route = respx_mock.post(URL).mock(side_effect=translate_all)
    send(keys, limits, in_file=in_file)
    assert route.calls.last.request.extensions["timeout"]["read"] == seconds


@pytest.mark.parametrize(
    ("length", "tier", "least", "most"),
    [
        (3_000, AnalysisTier.STANDARD, 20, 20),
        (8_000, AnalysisTier.STANDARD, 40, 43),
        (11_900, AnalysisTier.STANDARD, 59, 63),
        (3_000, AnalysisTier.DEEP, 30, 30),
        (7_900, AnalysisTier.DEEP, 49, 53),
    ],
)
def test_long_or_deep_text_gives_the_free_key_more_time(
    respx_mock: respx.MockRouter,
    usage: GeminiUsage,
    length: int,
    tier: AnalysisTier,
    least: float,
    most: float,
) -> None:
    route = respx_mock.post(URL).mock(side_effect=translate_all)
    GeminiTranslator(BOTH, usage, GeminiLimits()).translate_block(
        ContextBlock((IndexedSegment(0, "t" * length),)),
        Language.EN,
        Language.UK,
        TranslationOptions(analysis_tier=tier),
        RequestDispatch(Event(), 0, 1, Clock().sleep),
    )
    assert least <= route.calls.last.request.extensions["timeout"]["read"] <= most


def test_lost_free_request_is_named(respx_mock: respx.MockRouter, send: Send) -> None:
    respx_mock.post(URL).mock(side_effect=httpx.ReadTimeout("x"))
    for keys, free in ((ONLY_FREE, True), (ONLY_PAID, False)):
        with pytest.raises(UnansweredRequestError) as caught:
            send(keys)
        assert caught.value.free is free


def test_window_names_an_overloaded_key_and_the_missing_money(
    respx_mock: respx.MockRouter, send: Send
) -> None:
    respx_mock.post(URL).side_effect = [_refusal(503), NO_MONEY[0]]
    with pytest.raises(ProviderUnavailableError) as caught:
        send()
    assert "no credit left" in reason_for(caught.value)
