"""Translate with the Gemini API and a key of the user, without a server in between."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from threading import Event, Lock
from time import monotonic
from typing import Any, Final

import httpx
from pydantic import BaseModel, ValidationError

from dlx_tray.contracts.cloud_v1 import (
    ExtractTermsRequest,
    ExtractTermsResponse,
    GlossaryTerm,
    PolishRequest,
    PolishResponse,
    SourceSegment,
    TranslateRequest,
)
from dlx_tray.contracts.gemini_requests import (
    MODEL,
    GeminiCall,
    Glossaries,
    extraction_call,
    polish_call,
    prompt_epoch,
    translation_call,
)
from dlx_tray.contracts.glossary_match import matched_glossary
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.diagnostics import DiagnosticTimeline, ProviderAttempt
from dlx_tray.core.models import (
    AnalysisTier,
    CloudAuthError,
    CloudEditorialCheckError,
    CloudQuotaExceededError,
    ContextBlock,
    FreeLimitPause,
    GeminiDailyLimitError,
    GeminiOfflineError,
    GeminiSpendingLimitError,
    GeminiUsageError,
    IndexedResult,
    Language,
    PhilologicalNote,
    PriceRange,
    ProviderUnavailableError,
    RateLimitedError,
    RequestReport,
    StylisticRegister,
    TextTooLongError,
    TranslationCancelledError,
    TranslationError,
    TranslationOptions,
    TranslationResult,
    UnansweredRequestError,
)
from dlx_tray.core.profiles import ProviderProfile, ThinkingLevel, cloud_profile
from dlx_tray.core.retry import (
    RETRYABLE_ERRORS,
    RequestDispatch,
    event_sleep,
    wait_for_request_start,
)
from dlx_tray.providers._http import send_cancellable
from dlx_tray.providers.base import parse_retry_after
from dlx_tray.providers.gemini_usage import (
    FLEX_SHARE,
    GeminiLimits,
    GeminiUsage,
    PlanUsage,
    Ticket,
    Tokens,
)
from dlx_tray.secrets import GeminiPlan

log = logging.getLogger(__name__)
# The history and the cache of earlier versions know the AI mode by this name.
PROVIDER_NAME: Final = "cloud_ai"
_HOST = "https://generativelanguage.googleapis.com/v1"
URL = f"{_HOST}/interactions"
MODEL_URL = f"{_HOST}/models/{MODEL}"
# The longest answer that is allowed takes about 270 s at the measured speed.
_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
# The free plan can stay silent. It bills nothing, so the paid key can take over sooner.
# Someone waits for a text, so it gets less time, but a long one needs more than a short one.
_FREE_FILE_SECONDS = 90.0
# The deep analysis thinks longer.
_FREE_TEXT_SECONDS: dict[ThinkingLevel, float] = {"minimal": 20.0, "low": 20.0, "medium": 30.0}
_SHORT_PAYLOAD = 4_000
_UNITS_PER_SECOND = 200
_FLEX_TIMEOUT = httpx.Timeout(900.0, connect=10.0)
_MAX_OUTPUT_TOKENS = {AnalysisTier.STANDARD: 32_768, AnalysisTier.DEEP: 65_536}
# Google names the limit and the wait only in the message: "Please retry in 8h31m22s".
_WAIT = re.compile(r"retry in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?", re.IGNORECASE)

_ALLOWED = re.compile(r"limit: (\d+) requests per (?:minute|day)", re.IGNORECASE)
# So often Google may refuse the free key in a row before that is a failure and no pause.
_MAX_REFUSALS = 3
# How often an editorial check is asked for again after a refusal, which costs nothing.
_CHECK_PAUSES = (2.0, 8.0, 30.0)
_EXPECTED_THINKING: dict[ThinkingLevel, int] = {"minimal": 500, "low": 5_000, "medium": 9_000}
# What the answers of the acceptance on 26 December 2026 had, for the price before a request.
_USUAL_THINKING: dict[ThinkingLevel, int] = {"minimal": 0, "low": 700, "medium": 2_800}
_USUAL_INPUT = 1_000
# The names and numbers around each paragraph.
_SEGMENT_UNITS = 40
_CHECK_INSTRUCTION = 2_600
_SEARCH_INSTRUCTION = 950
# How long the text is whose translation would be as long as a usual list of terms.
_TERMS_ANSWER = 900


class _Content(BaseModel):
    type: str = ""
    text: str | None = None


class _Step(BaseModel):
    type: str
    content: list[_Content] | None = None


class _Usage(BaseModel):
    total_input_tokens: int | None = None
    total_output_tokens: int | None = None
    total_thought_tokens: int | None = None

    @property
    def tokens(self) -> Tokens | None:
        """Return nothing if Google did not say, so that the answer never counts as free."""
        if not self.total_input_tokens or self.total_output_tokens is None:
            return None
        return self.known

    @property
    def known(self) -> Tokens:
        return Tokens(
            self.total_input_tokens or 0,
            (self.total_output_tokens or 0) + (self.total_thought_tokens or 0),
        )


class _Interaction(BaseModel):
    status: str
    # How Google served and billed the request. It can be another tier than the wanted one.
    service_tier: object = None
    usage: _Usage | None = None
    steps: list[_Step] | None = None

    @property
    def output_text(self) -> str:
        """The text after the last step that is neither a thought nor an answer."""
        parts: list[str] = []
        for step in reversed(self.steps or []):
            if step.type == "thought":
                continue
            if step.type != "model_output":
                break
            parts.append(
                "".join(item.text or "" for item in step.content or [] if item.type == "text")
            )
        return "".join(reversed(parts))


@dataclass(slots=True)
class _Check:
    """The editorial check that has to follow a draft, and the money that is kept for it."""

    expected: Tokens
    held: int | None = None


@lru_cache(maxsize=16)
def _fixed_part(
    register: StylisticRegister, style_context: str, include_notes: bool, tier: AnalysisTier
) -> tuple[int, int, ThinkingLevel]:
    """The length of a request without a text, of its instruction, and how long AI thinks."""
    request = TranslateRequest(
        source_lang=Language.EN,
        target_lang=Language.UK,
        segments=[SourceSegment(index=0, text="x")],
        register=register,
        style_context=style_context,
        include_notes=include_notes,
        analysis_tier=tier,
    )
    call = translation_call(request, request.segments, {0: []})
    return utf16_len(call.payload), utf16_len(call.instruction), call.thinking_level


def expected_price(
    lengths: Sequence[int], options: TranslationOptions, *, flex: bool = False
) -> PriceRange:
    """What a translation of paragraphs with these lengths costs with the paid key.

    The spend limit counts a Flex request with the full price. Terms and the text around a block
    are not known yet. They add a few tenths of a cent at most.
    """
    lengths = [length for length in lengths if length]
    if not lengths:
        return PriceRange(0.0, 0.0)
    profile = cloud_profile(options.analysis_tier)
    fixed, instruction, level = _fixed_part(
        options.register, options.style_context, options.include_notes, options.analysis_tier
    )
    total = PriceRange(0.0, 0.0)
    for units, segments in _blocks(lengths, profile):
        payload = fixed + units + segments * _SEGMENT_UNITS
        total += _price(units, payload, instruction, level)
        if options.editorial_check:
            # It gets the drafts too, and answers only with repairs.
            check = payload + units
            total += _price(units, check, _CHECK_INSTRUCTION, "low")
    return PriceRange(total.usual * FLEX_SHARE, total.guarded) if flex else total


def search_price(length: int, *, deep: bool) -> PriceRange:
    """What the search for terms costs with the paid key."""
    level: ThinkingLevel = "medium" if deep else "low"
    return _price(_TERMS_ANSWER, length, _SEARCH_INSTRUCTION, level)


def _blocks(lengths: Sequence[int], profile: ProviderProfile) -> Iterator[tuple[int, int]]:
    units = segments = 0
    for length in lengths:
        whole, rest = divmod(length, profile.max_units)
        for _ in range(whole):
            yield profile.max_units, 1
        if not rest:
            continue
        if segments and (units + rest > profile.max_units or segments == profile.max_segments):
            yield units, segments
            units = segments = 0
        units, segments = units + rest, segments + 1
    if segments:
        yield units, segments


def _price(units: int, payload: int, instruction: int, level: ThinkingLevel) -> PriceRange:
    usual = Tokens(_USUAL_INPUT + payload // 4, 60 + units * 2 // 5 + _USUAL_THINKING[level])
    guarded = Tokens((payload + instruction) // 2, payload // 2 + _EXPECTED_THINKING[level])
    return PriceRange(min(usual.usd, guarded.usd), guarded.usd)


class GeminiTranslator:
    name = PROVIDER_NAME

    def __init__(
        self,
        keys: Mapping[GeminiPlan, str | None],
        usage: GeminiUsage,
        limits: GeminiLimits | None = None,
        *,
        diagnostics: DiagnosticTimeline | None = None,
    ) -> None:
        self._keys = keys
        self._usage = usage
        self._limits = limits or GeminiLimits()
        self._diagnostics = diagnostics
        self._refusals = 0
        self._lock = Lock()

    def summary(self) -> dict[GeminiPlan, PlanUsage]:
        """What the keys have done."""
        return self._usage.summary(self._keys)

    @property
    def plans(self) -> frozenset[GeminiPlan]:
        """The keys that the user has."""
        return frozenset(plan for plan, key in self._keys.items() if key is not None)

    @property
    def cache_epoch(self) -> str:
        return prompt_epoch(MODEL)

    def extract_terms(
        self,
        request: ExtractTermsRequest,
        *,
        cancel: Event | None = None,
        in_file: bool = False,
    ) -> ExtractTermsResponse:
        dispatch = RequestDispatch(cancel or Event(), 0, 1, event_sleep, in_file=in_file)
        try:
            return self._ask(extraction_call(request), AnalysisTier.STANDARD, dispatch, waits=True)
        except ProviderUnavailableError as error:
            # Nothing repeats this search, so the user has to know why the paid key did not help.
            if isinstance(error.__cause__, GeminiSpendingLimitError):
                raise error.__cause__ from None
            raise

    def translate_block(
        self,
        block: ContextBlock,
        source: Language,
        target: Language,
        options: TranslationOptions,
        dispatch: RequestDispatch,
    ) -> list[IndexedResult]:
        if not block.segments:
            return []
        try:
            request = TranslateRequest(
                source_lang=source,
                target_lang=target,
                segments=[
                    SourceSegment(index=s.index, text=s.text, hyperlink_markup=s.hyperlink_markup)
                    for s in block.segments
                ],
                context_before=list(block.context_before),
                register=options.register,
                style_context=options.style_context,
                document_brief=options.document_brief,
                glossary=[GlossaryTerm.from_entry(term) for term in options.glossary],
                include_notes=options.include_notes,
                analysis_tier=options.analysis_tier,
            )
        except ValidationError:
            raise TranslationError("Invalid AI translation block") from None
        glossaries = {
            segment.index: matched_glossary(segment.visible_text, request.glossary)
            for segment in request.segments
        }
        check = (
            _Check(self._expected_check(request, glossaries)) if options.editorial_check else None
        )
        try:
            response = self._ask(
                translation_call(request, request.segments, glossaries),
                options.analysis_tier,
                dispatch,
                texts=len(request.segments),
                before=check,
            )
            indexed = {
                item.index: item for item in response.clean_hyperlink_results(request.segments)
            }
            repairs: dict[int, str] = {}
            if check is not None:
                drafts = [indexed[segment.index].text for segment in request.segments]
                repairs = self._editorial_repairs(request, drafts, dispatch, check)
        finally:
            if check is not None and (held := check.held) is not None:
                self._record(lambda: self._usage.release(held))
        results = []
        for segment in block.segments:
            item = indexed[segment.index]
            text = repairs.get(item.index, item.text)
            # Draft notes can quote or describe wording removed by an editorial repair.
            notes = (
                tuple(PhilologicalNote(note.kind, note.text) for note in item.notes)
                if options.include_notes and text == item.text
                else ()
            )
            detected = item.detected_source if source is Language.AUTO else None
            result = TranslationResult(
                text,
                detected if detected is not Language.AUTO else None,
                self.name,
                notes,
                cloud_cache_epoch=self.cache_epoch,
            )
            results.append(IndexedResult(item.index, result))
        return results

    @staticmethod
    def _expected_check(request: TranslateRequest, glossaries: Glossaries) -> Tokens:
        """What the editorial check will need, so that no draft is paid for without its check."""
        # The drafts are not known yet. A translation is about as long as its source.
        drafts = [segment.text for segment in request.segments]
        review = PolishRequest.model_construct(**dict(request), drafts=drafts)
        return _expected(polish_call(review, glossaries))

    def _editorial_repairs(
        self,
        request: TranslateRequest,
        drafts: list[str],
        dispatch: RequestDispatch,
        check: _Check | None = None,
    ) -> dict[int, str]:
        try:
            review = PolishRequest(**request.model_dump(), drafts=drafts)
            glossaries = {
                segment.index: matched_glossary(segment.visible_text, review.glossary)
                for segment in review.segments
            }
            if dispatch.clock is not None:
                wait_for_request_start(replace(dispatch, on_start=lambda: None))
            response = self._check(polish_call(review, glossaries), dispatch, check)
        except (TranslationCancelledError, CloudQuotaExceededError):
            # The reason for a used-up key must reach the user and the queue.
            raise
        except (TranslationError, ValidationError):
            # Retrying through the normal provider policy could bill a completed draft again.
            raise CloudEditorialCheckError("The editorial check failed") from None
        return {repair.index: repair.text for repair in response.repairs}

    def _check(
        self,
        call: GeminiCall[PolishResponse],
        dispatch: RequestDispatch,
        check: _Check | None,
    ) -> PolishResponse:
        """Ask only for the check again after a refusal, because the draft is already paid for."""
        for pause in (*_CHECK_PAUSES, None):
            try:
                return self._ask(call, AnalysisTier.STANDARD, dispatch, waits=True, check=check)
            except RETRYABLE_ERRORS as error:
                named = error.retry_after if isinstance(error, RateLimitedError) else None
                if pause is None or (named is not None and named > _CHECK_PAUSES[-1] * 2):
                    raise
                if not dispatch.sleep(max(pause, named or 0.0), dispatch.cancel):
                    raise TranslationCancelledError("Cancelled during a pause") from None
        raise AssertionError("the last try returns or raises")

    def _ask[T: BaseModel](
        self,
        call: GeminiCall[T],
        tier: AnalysisTier,
        dispatch: RequestDispatch,
        *,
        texts: int | None = None,
        waits: bool = False,
        before: _Check | None = None,
        check: _Check | None = None,
    ) -> T:
        """Return a checked answer. With ``waits`` a pause of the free key passes in here.

        Otherwise the first pause goes to the retry policy, which shows it to the user.
        ``before`` keeps money for the check after this request, and ``check`` uses it.
        """
        payload = call.payload
        expected = _expected(call)
        free_wait = _free_wait(call, in_file=dispatch.in_file)
        body = {
            "model": MODEL,
            "input": payload,
            "system_instruction": call.instruction,
            "store": False,
            # The fixed part is too short for the cache of Google, and writing to it costs money.
            "cache_control": {"mode": "off"},
            "response_format": call.response_format,
            "generation_config": {
                "thinking_level": call.thinking_level,
                # An answer without an end must not cost much more than the spend limit expects.
                "max_output_tokens": min(_MAX_OUTPUT_TOKENS[tier], 3 * expected.output),
            },
        }
        for attempt in range(2):
            while True:
                try:
                    answer = self._send(
                        body, expected, free_wait, tier, dispatch, texts, before, check
                    )
                    break
                except FreeLimitPause as pause:
                    if not (waits or attempt):
                        raise
                    if not dispatch.sleep(pause.retry_after or 0.0, dispatch.cancel):
                        raise TranslationCancelledError("Cancelled during a pause") from None
                except RETRYABLE_ERRORS:
                    if attempt:
                        # The first answer is paid for, so the retry policy must not start over.
                        raise TranslationError("Gemini returned an invalid answer") from None
                    raise
            if answer is not None:
                if answer.status != "completed":
                    raise TranslationError("Gemini did not complete the answer")
                try:
                    result = call.response_model.model_validate_json(answer.output_text)
                except ValidationError:
                    pass
                else:
                    if call.is_valid(result):
                        return result
            log.warning("Invalid Gemini answer (attempt %d)", attempt + 1)
        # Both answers were billed, so the retry policy must not ask again.
        raise TranslationError("Gemini returned an invalid answer")

    def _send(
        self,
        body: dict[str, object],
        expected: Tokens,
        free_wait: float,
        tier: AnalysisTier,
        dispatch: RequestDispatch,
        texts: int | None,
        before: _Check | None,
        check: _Check | None,
    ) -> _Interaction | None:
        """Send the request with the free key if it can, and else with the paid one."""
        pause = self._limits.file_pause if dispatch.in_file else self._limits.text_pause
        flex = dispatch.in_file and self._limits.flex_files
        room = before or check
        failed: TranslationError | None = None
        keys: Mapping[GeminiPlan, str | None] = self._keys
        no_money: GeminiSpendingLimitError | None = None
        while True:
            if dispatch.cancel.is_set():
                raise TranslationCancelledError("Cancelled before the Gemini request")
            try:
                ticket = self._usage.reserve(
                    keys,
                    self._limits,
                    expected,
                    pause=pause,
                    skip_free=failed is not None,
                    flex=flex,
                    later=before.expected if before is not None else None,
                    release=room.held if room is not None else None,
                )
                if room is not None:
                    room.held = ticket.held
            except CloudQuotaExceededError as error:
                raise failed or no_money or error from None
            try:
                return self._exchange(ticket, body, free_wait, tier, dispatch, texts)
            except (GeminiDailyLimitError, RateLimitedError) as error:
                if ticket.plan == "paid":
                    raise
                # The usage knows now how long the free key has to rest.
                if self._refusals >= _MAX_REFUSALS and isinstance(error, RateLimitedError):
                    failed = error
            except (
                GeminiSpendingLimitError,
                ProviderUnavailableError,
                UnansweredRequestError,
            ) as error:
                if isinstance(error, GeminiOfflineError):
                    raise
                if ticket.plan == "free":
                    # It costs nothing, so the paid key can take over without paying twice.
                    failed = error
                elif isinstance(error, GeminiSpendingLimitError) and keys["free"] is not None:
                    # Google refused for want of money, so only the free key is left.
                    no_money = error
                    keys = {"free": keys["free"], "paid": None}
                    if isinstance(failed, GeminiSpendingLimitError):
                        raise
                else:
                    raise
            if failed is None or keys["paid"] is not None:
                continue
            if no_money is None or not isinstance(failed, UnansweredRequestError):
                raise failed from no_money
            if ticket.plan == "free":
                raise no_money
            # The free key had little time, because the paid one was to take over. Now it gets all.
            failed = None

    @staticmethod
    def _tell(dispatch: RequestDispatch, report: RequestReport) -> None:
        """Name the key and the cost. A listener that fails must not lose a paid answer."""
        try:
            dispatch.on_request(report)
        except Exception as exc:
            log.warning("Could not report a Gemini request (%s)", type(exc).__name__)

    def _finish(
        self,
        ticket: Ticket,
        dispatch: RequestDispatch,
        tokens: Tokens | None = None,
        *,
        flex: bool = False,
        at_least: Tokens | None = None,
    ) -> None:
        """Write down and tell what a request has cost, or may have cost without counts."""
        usd, exact = ticket.usd, False

        def step() -> None:
            nonlocal usd, exact
            usd = self._usage.finish(ticket, tokens, flex=flex, at_least=at_least)
            exact = tokens is not None

        self._record(step)
        state = "answered" if at_least is not None else "lost"
        self._tell(dispatch, RequestReport(ticket.id, ticket.plan, state, usd, exact=exact))

    def _record(self, step: Callable[[], None]) -> None:
        """Write down how a request ended. A failure must not hide an answer that is paid for.

        The request then keeps its expected cost, so the spend limit stays safe.
        """
        try:
            step()
        except GeminiUsageError:
            log.warning("Could not record the end of a Gemini request")

    def _timeout(self, ticket: Ticket, free_wait: float) -> httpx.Timeout:
        if ticket.flex:
            return _FLEX_TIMEOUT
        return httpx.Timeout(free_wait, connect=10.0) if ticket.replaceable else _TIMEOUT

    def _exchange(
        self,
        ticket: Ticket,
        body: dict[str, object],
        free_wait: float,
        tier: AnalysisTier,
        dispatch: RequestDispatch,
        texts: int | None,
    ) -> _Interaction | None:
        """Send one request and write down how it ended."""
        cancel = dispatch.cancel
        timeout = self._timeout(ticket, free_wait)
        started = monotonic()
        status = None
        if ticket.flex:
            body = body | {"service_tier": "flex"}
        key = self._keys[ticket.plan]
        assert key is not None
        self._tell(
            dispatch,
            RequestReport(
                ticket.id,
                ticket.plan,
                "sent",
                ticket.usd,
                exact=False,
                gives_way_after=free_wait if ticket.replaceable else None,
            ),
        )
        refused = RequestReport(ticket.id, ticket.plan, "refused")
        try:
            response = send_cancellable(
                "POST",
                URL,
                headers=_headers(key),
                json=body,
                timeout=timeout,
                cancel=cancel,
            )
            status = response.status_code
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError):
            self._record(lambda: self._usage.forget(ticket))
            self._tell(dispatch, refused)
            raise GeminiOfflineError("Could not reach Gemini") from None
        except httpx.HTTPError:
            self._finish(ticket, dispatch)
            if cancel.is_set():
                raise TranslationCancelledError("Cancelled during the Gemini request") from None
            free = ticket.plan == "free"
            raise UnansweredRequestError("Gemini did not answer", free=free) from None
        except TranslationCancelledError:
            self._finish(ticket, dispatch)
            raise
        except TranslationError:
            # The key or the proxy cannot be used, so nothing was sent.
            self._record(lambda: self._usage.forget(ticket))
            self._tell(dispatch, refused)
            raise
        finally:
            if self._diagnostics is not None:
                self._diagnostics.append(
                    ProviderAttempt(
                        PROVIDER_NAME,
                        monotonic() - started,
                        status,
                        analysis_tier=tier,
                        texts=texts,
                    )
                )
        if not response.is_success:
            error = _response_error(response)
            self._record(lambda: self._usage.refuse(ticket, limited=response.status_code == 429))
            self._tell(dispatch, refused)
            if isinstance(error, CloudAuthError):
                error.free = ticket.plan == "free"
            daily = isinstance(error, GeminiDailyLimitError)
            if ticket.plan == "free" and (daily or isinstance(error, RateLimitedError)):
                found = _ALLOWED.search(response.text)
                # Without this record the key would be asked again at once, so a failure ends it.
                self._usage.hold(
                    ticket,
                    _named_wait(response),
                    daily=daily,
                    allowed=int(found[1]) if found is not None else None,
                )
                with self._lock:
                    self._refusals += not daily
            raise error
        try:
            answer = _Interaction.model_validate_json(response.content)
        except ValidationError:
            self._finish(ticket, dispatch)
            return None
        if ticket.plan == "free":
            with self._lock:
                self._refusals = 0
        usage = answer.usage or _Usage()
        flex = isinstance(answer.service_tier, str) and answer.service_tier.casefold() == "flex"
        self._finish(ticket, dispatch, usage.tokens, flex=flex, at_least=usage.known)
        return answer


def _expected(call: GeminiCall[Any]) -> Tokens:
    """More than nearly every measured answer, because the spend limit counts with it."""
    size = utf16_len(call.payload)
    return Tokens(
        (size + utf16_len(call.instruction)) // 2,
        size // 2 + _EXPECTED_THINKING[call.thinking_level],
    )


def _free_wait(call: GeminiCall[Any], *, in_file: bool) -> float:
    """How long the free key may stay silent before the paid one takes over."""
    if in_file:
        return _FREE_FILE_SECONDS
    extra = max(0, utf16_len(call.payload) - _SHORT_PAYLOAD) / _UNITS_PER_SECOND
    return min(_FREE_TEXT_SECONDS[call.thinking_level] + extra, _FREE_FILE_SECONDS)


def check_gemini_key(key: str) -> None:
    """Ask for the description of the model, which is free and uses no limit."""
    try:
        response = send_cancellable(
            "GET",
            MODEL_URL,
            headers=_headers(key),
            json=None,
            timeout=httpx.Timeout(5.0),
            cancel=Event(),
        )
    except httpx.HTTPError:
        raise ProviderUnavailableError("Could not reach Gemini") from None
    if not response.is_success:
        raise _response_error(response)


def _headers(key: str) -> dict[str, str]:
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise CloudAuthError("The Gemini key must be printable ASCII without spaces")
    return {"x-goog-api-key": key}


def _response_error(response: httpx.Response) -> TranslationError:
    # The gateway answers with a list and the API with an object, so only the text is compared.
    message = response.text.casefold()
    log.warning("Gemini request failed (HTTP %d)", response.status_code)
    match response.status_code:
        case 401 | 403:
            return CloudAuthError("Gemini rejected the key")
        case 400 if "api key" in message:
            return CloudAuthError("Gemini rejected the key")
        case 402:
            return GeminiSpendingLimitError("The Google project has no credit left")
        case 413:
            return TextTooLongError("The Gemini request is too large")
        case 429 if "spending cap" in message or "spend cap" in message:
            return GeminiSpendingLimitError("The Google project has reached its spend cap")
        case 429 if "per day" in message:
            return GeminiDailyLimitError("The Gemini key has no requests left today")
        case 429:
            return RateLimitedError("Gemini rate limit reached", _named_wait(response))
        case status if status >= 500:
            return ProviderUnavailableError("Gemini is unavailable")
        case _:
            return TranslationError(f"Gemini request failed (HTTP {response.status_code})")


def _named_wait(response: httpx.Response) -> float | None:
    found = _WAIT.search(response.text)
    if found is None or not any(found.groups()):
        return parse_retry_after(response.headers.get("Retry-After"))
    hours, minutes, seconds = (float(value or 0) for value in found.groups())
    return hours * 3600 + minutes * 60 + seconds
