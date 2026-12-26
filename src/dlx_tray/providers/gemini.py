"""Translate with the Gemini API and a key of the user, without a server in between."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import replace
from threading import Event
from time import monotonic
from typing import Final

import httpx
from pydantic import BaseModel, ValidationError

from dlx_tray.contracts.cloud_v1 import (
    ExtractTermsRequest,
    ExtractTermsResponse,
    GlossaryTerm,
    PolishRequest,
    SourceSegment,
    TranslateRequest,
)
from dlx_tray.contracts.gemini_requests import (
    MODEL,
    GeminiCall,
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
    GeminiSpendingLimitError,
    IndexedResult,
    Language,
    PhilologicalNote,
    ProviderUnavailableError,
    RateLimitedError,
    TextTooLongError,
    TranslationCancelledError,
    TranslationError,
    TranslationOptions,
    TranslationResult,
    UnansweredRequestError,
)
from dlx_tray.core.profiles import ThinkingLevel
from dlx_tray.core.retry import (
    RETRYABLE_ERRORS,
    RequestDispatch,
    event_sleep,
    wait_for_request_start,
)
from dlx_tray.providers._http import send_cancellable
from dlx_tray.providers.base import parse_retry_after
from dlx_tray.providers.gemini_usage import GeminiLimits, GeminiUsage, Ticket, Tokens
from dlx_tray.secrets import GeminiPlan

log = logging.getLogger(__name__)
# The history and the cache of earlier versions know the AI mode by this name.
PROVIDER_NAME: Final = "cloud_ai"
_HOST = "https://generativelanguage.googleapis.com/v1"
URL = f"{_HOST}/interactions"
MODEL_URL = f"{_HOST}/models/{MODEL}"
# The longest answer that is allowed takes about 270 s at the measured speed.
_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
_FLEX_TIMEOUT = httpx.Timeout(900.0, connect=10.0)
_MAX_OUTPUT_TOKENS = {AnalysisTier.STANDARD: 32_768, AnalysisTier.DEEP: 65_536}
# Google names the limit and the wait only in the message: "Please retry in 8h31m22s".
_WAIT = re.compile(r"retry in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?", re.IGNORECASE)

_ALLOWED = re.compile(r"limit: (\d+) requests per (?:minute|day)", re.IGNORECASE)
_EXPECTED_THINKING: dict[ThinkingLevel, int] = {"minimal": 500, "low": 5_000, "medium": 9_000}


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
    def tokens(self) -> Tokens:
        output = (self.total_output_tokens or 0) + (self.total_thought_tokens or 0)
        return Tokens(self.total_input_tokens or 0, output)


class _Interaction(BaseModel):
    status: str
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

    @property
    def cache_epoch(self) -> str:
        return prompt_epoch(MODEL)

    def extract_terms(
        self, request: ExtractTermsRequest, *, cancel: Event | None = None
    ) -> ExtractTermsResponse:
        dispatch = RequestDispatch(cancel or Event(), 0, 1, event_sleep)
        return self._ask(extraction_call(request), AnalysisTier.STANDARD, dispatch, waits=True)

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
        response = self._ask(
            translation_call(request, request.segments, glossaries),
            options.analysis_tier,
            dispatch,
            texts=len(request.segments),
        )
        indexed = {item.index: item for item in response.clean_hyperlink_results(request.segments)}
        repairs: dict[int, str] = {}
        if options.editorial_check:
            drafts = [indexed[segment.index].text for segment in request.segments]
            repairs = self._editorial_repairs(request, drafts, dispatch)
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

    def _editorial_repairs(
        self, request: TranslateRequest, drafts: list[str], dispatch: RequestDispatch
    ) -> dict[int, str]:
        try:
            review = PolishRequest(**request.model_dump(), drafts=drafts)
            glossaries = {
                segment.index: matched_glossary(segment.visible_text, review.glossary)
                for segment in review.segments
            }
            if dispatch.clock is not None:
                wait_for_request_start(replace(dispatch, on_start=lambda: None))
            response = self._ask(
                polish_call(review, glossaries), AnalysisTier.STANDARD, dispatch, waits=True
            )
        except TranslationCancelledError:
            raise
        except (TranslationError, ValidationError):
            # Retrying through the normal provider policy could bill a completed draft again.
            raise CloudEditorialCheckError("The editorial check failed") from None
        return {repair.index: repair.text for repair in response.repairs}

    def _ask[T: BaseModel](
        self,
        call: GeminiCall[T],
        tier: AnalysisTier,
        dispatch: RequestDispatch,
        *,
        texts: int | None = None,
        waits: bool = False,
    ) -> T:
        """Return a checked answer. With ``waits`` a pause of the free key passes in here.

        Otherwise the first pause goes to the retry policy, which shows it to the user.
        """
        payload = call.payload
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
                "max_output_tokens": _MAX_OUTPUT_TOKENS[tier],
            },
        }
        size = utf16_len(payload)
        # More than nearly every measured answer, because the spend limit counts with it.
        expected = Tokens(
            (size + utf16_len(call.instruction)) // 2,
            size // 2 + _EXPECTED_THINKING[call.thinking_level],
        )
        for attempt in range(2):
            while True:
                try:
                    answer = self._send(body, expected, tier, dispatch, texts)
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
        tier: AnalysisTier,
        dispatch: RequestDispatch,
        texts: int | None,
    ) -> _Interaction | None:
        """Send the request with the free key if it can, and else with the paid one."""
        pause = self._limits.file_pause if dispatch.in_file else self._limits.text_pause
        flex = dispatch.in_file and self._limits.flex_files
        failed: TranslationError | None = None
        while True:
            if dispatch.cancel.is_set():
                raise TranslationCancelledError("Cancelled before the Gemini request")
            try:
                ticket = self._usage.reserve(
                    self._keys,
                    self._limits,
                    expected,
                    pause=pause,
                    skip_free=failed is not None,
                    flex=flex,
                )
            except CloudQuotaExceededError as error:
                raise failed or error from None
            try:
                return self._exchange(ticket, body, tier, dispatch.cancel, texts)
            except (GeminiDailyLimitError, RateLimitedError):
                # The usage knows now how long the free key has to rest.
                if ticket.plan == "paid":
                    raise
            except (ProviderUnavailableError, UnansweredRequestError) as error:
                # The free plan costs nothing, so the paid key can take over without paying twice.
                if ticket.plan == "paid" or self._keys["paid"] is None or _is_offline(error):
                    raise
                failed = error

    def _exchange(
        self,
        ticket: Ticket,
        body: dict[str, object],
        tier: AnalysisTier,
        cancel: Event,
        texts: int | None,
    ) -> _Interaction | None:
        """Send one request and write down how it ended."""
        started = monotonic()
        status = None
        if ticket.flex:
            body = body | {"service_tier": "flex"}
        key = self._keys[ticket.plan]
        assert key is not None
        try:
            response = send_cancellable(
                "POST",
                URL,
                headers=_headers(key),
                json=body,
                timeout=_FLEX_TIMEOUT if ticket.flex else _TIMEOUT,
                cancel=cancel,
            )
            status = response.status_code
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError):
            self._usage.forget(ticket)
            raise _OfflineError("Could not reach Gemini") from None
        except httpx.HTTPError:
            self._usage.finish(ticket, None)
            if cancel.is_set():
                raise TranslationCancelledError("Cancelled during the Gemini request") from None
            raise UnansweredRequestError("Gemini did not answer") from None
        except TranslationCancelledError:
            self._usage.finish(ticket, None)
            raise
        except TranslationError:
            # The key or the proxy cannot be used, so nothing was sent.
            self._usage.forget(ticket)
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
            self._usage.refuse(ticket, limited=response.status_code == 429)
            daily = isinstance(error, GeminiDailyLimitError)
            if ticket.plan == "free" and (daily or isinstance(error, RateLimitedError)):
                found = _ALLOWED.search(response.text)
                self._usage.hold(
                    ticket,
                    _named_wait(response),
                    daily=daily,
                    allowed=int(found[1]) if found is not None else None,
                )
            raise error
        try:
            answer = _Interaction.model_validate_json(response.content)
        except ValidationError:
            self._usage.finish(ticket, None)
            return None
        self._usage.finish(ticket, answer.usage.tokens if answer.usage is not None else None)
        return answer


class _OfflineError(ProviderUnavailableError):
    """The request never left, so the other key would not get through either."""


def _is_offline(error: TranslationError) -> bool:
    return isinstance(error, _OfflineError)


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
