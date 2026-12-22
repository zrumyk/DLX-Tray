"""Desktop HTTP client for the Cloud AI v1 proxy."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from threading import Event, Lock
from time import monotonic

import httpx
from pydantic import BaseModel, ValidationError

from dlx_tray.config import is_loopback_host
from dlx_tray.contracts.cloud_v1 import (
    CLOUD_CACHE_EPOCH_HEADER,
    DEFAULT_CLOUD_CACHE_EPOCH,
    EXTRACT_TERMS_BRIEF_FORMAT,
    EXTRACT_TERMS_FORMAT_HEADER,
    ErrorCode,
    ErrorResponse,
    ExtractTermsRequest,
    ExtractTermsResponse,
    GlossaryTerm,
    MeResponse,
    PolishRequest,
    PolishResponse,
    SourceSegment,
    TranslateRequest,
    TranslateResponse,
)
from dlx_tray.core.diagnostics import DiagnosticTimeline, ProviderAttempt
from dlx_tray.core.models import (
    AnalysisTier,
    CloudAuthError,
    CloudDeepTierForbiddenError,
    CloudEditorialCheckError,
    CloudQuotaExceededError,
    ContextBlock,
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
)
from dlx_tray.core.retry import RequestDispatch, wait_for_request_start
from dlx_tray.providers.base import parse_retry_after

PROVIDER_NAME = "cloud_ai"
# The proxy can make two Gemini attempts, each with a 120-second deadline.
DEFAULT_TIMEOUT = 250.0
_CANCEL_POLL = 0.05


class CloudAiTranslator:
    name = PROVIDER_NAME

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        diagnostics: DiagnosticTimeline | None = None,
        cache_epoch: str = DEFAULT_CLOUD_CACHE_EPOCH,
        on_cache_epoch: Callable[[CloudAiTranslator, str], None] | None = None,
    ) -> None:
        url = httpx.URL(base_url)
        if url.scheme not in ("http", "https") or not url.host:
            raise ValueError("Cloud AI URL must start with https:// or http://localhost")
        if url.scheme != "https" and not is_loopback_host(url.host):
            raise ValueError("Cloud AI URL must use https:// unless targeting localhost")
        self._base_url = base_url
        self._token = token
        self._timeout = httpx.Timeout(timeout, connect=min(timeout, 10.0))
        self._diagnostics = diagnostics
        self._cache_epoch = cache_epoch
        self._on_cache_epoch = on_cache_epoch
        self._epoch_lock = Lock()

    @property
    def cache_epoch(self) -> str:
        with self._epoch_lock:
            return self._cache_epoch

    def _observe_cache_epoch(self, previous: str, epoch: str) -> None:
        with self._epoch_lock:
            # A request started before an observed rollout may finish after it.
            if self._cache_epoch != previous or epoch == previous:
                return
            self._cache_epoch = epoch
        if self._on_cache_epoch is not None:
            self._on_cache_epoch(self, epoch)

    def check_token(
        self, *, cancel: Event | None = None, candidate: str | None = None
    ) -> MeResponse:
        previous = self.cache_epoch
        checker = (
            self
            if candidate is None or candidate == self._token
            else CloudAiTranslator(self._base_url, candidate, timeout=5.0)
        )
        account, _ = checker._request("GET", "v1/me", MeResponse, cancel=cancel)
        self._observe_cache_epoch(previous, account.cache_epoch)
        return account

    def extract_terms(
        self, request: ExtractTermsRequest, *, cancel: Event | None = None
    ) -> ExtractTermsResponse:
        result, _ = self._request("POST", "v1/extract-terms", ExtractTermsResponse, request, cancel)
        return result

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
            raise TranslationError("Invalid Cloud AI translation block") from None
        previous = self.cache_epoch
        response, headers = self._request(
            "POST", "v1/translate", TranslateResponse, request, dispatch.cancel
        )
        if {item.index for item in response.segments} != {
            segment.index for segment in block.segments
        }:
            raise ProviderUnavailableError("Cloud AI returned mismatched segment indexes")
        indexed = {item.index: item for item in response.clean_hyperlink_results(request.segments)}
        if any(not item.text.strip() for item in indexed.values()):
            raise ProviderUnavailableError("Cloud AI returned a blank segment translation")
        epoch = headers.get(CLOUD_CACHE_EPOCH_HEADER, DEFAULT_CLOUD_CACHE_EPOCH)
        if not re.fullmatch(r"v2|[0-9a-f]{12}", epoch):
            raise ProviderUnavailableError("Cloud AI returned an invalid cache epoch")
        self._observe_cache_epoch(previous, epoch)
        repairs = (
            self._editorial_repairs(
                request,
                [indexed[segment.index].text for segment in block.segments],
                dispatch,
            )
            if options.editorial_check
            else {}
        )
        results = []
        for segment in block.segments:
            item = indexed[segment.index]
            text = repairs.get(item.index, item.text)
            # Draft notes can quote or describe wording removed by an editorial repair.
            notes = (
                tuple(PhilologicalNote(note.kind, note.text) for note in item.notes)
                if text == item.text
                else ()
            )
            result = TranslationResult(
                text,
                item.detected_source if item.detected_source is not Language.AUTO else None,
                self.name,
                notes,
                cloud_cache_epoch=epoch,
            )
            results.append(IndexedResult(item.index, result))
        return results

    def _editorial_repairs(
        self, request: TranslateRequest, drafts: list[str], dispatch: RequestDispatch
    ) -> dict[int, str]:
        try:
            review = PolishRequest(**request.model_dump(), drafts=drafts)
            if dispatch.clock is not None:
                wait_for_request_start(replace(dispatch, on_start=lambda: None))
            response, _ = self._request(
                "POST", "v1/polish", PolishResponse, review, dispatch.cancel
            )
        except TranslationCancelledError:
            raise
        except (TranslationError, ValidationError):
            # Retrying through the normal provider policy could rebill a completed draft.
            raise CloudEditorialCheckError("Cloud AI editorial check failed") from None
        if not response.matches(review):
            raise CloudEditorialCheckError("Cloud AI returned invalid editorial repairs")
        return {repair.index: repair.text for repair in response.repairs}

    def _request[T: BaseModel](
        self,
        method: str,
        path: str,
        response_type: type[T],
        body: BaseModel | None = None,
        cancel: Event | None = None,
    ) -> tuple[T, httpx.Headers]:
        if cancel is not None and cancel.is_set():
            raise TranslationCancelledError("Cancelled before Cloud AI request")
        if (
            not self._token
            or not self._token.isascii()
            or not self._token.isprintable()
            or " " in self._token
        ):
            raise CloudAuthError("Cloud AI token must contain only printable ASCII without spaces")
        started = monotonic()
        response = None
        try:
            response = asyncio.run(self._send(method, path, body, cancel))
        except (httpx.HTTPError, UnicodeError):
            if cancel is not None and cancel.is_set():
                raise TranslationCancelledError("Cancelled during Cloud AI request") from None
            raise ProviderUnavailableError("Could not reach Cloud AI") from None
        finally:
            if self._diagnostics is not None:
                headers = response.headers if response is not None else {}
                cache = headers.get("X-Cloud-Cache")
                tier = None
                if isinstance(body, PolishRequest):
                    tier = AnalysisTier.STANDARD
                elif isinstance(body, TranslateRequest):
                    tier = body.analysis_tier
                elif isinstance(body, ExtractTermsRequest):
                    tier = AnalysisTier.STANDARD
                self._diagnostics.append(
                    ProviderAttempt(
                        PROVIDER_NAME,
                        monotonic() - started,
                        response.status_code if response is not None else None,
                        parse_retry_after(headers.get("Retry-After")),
                        cache if cache in ("hit", "miss", "mixed") else None,
                        tier,
                        len(body.segments) if isinstance(body, TranslateRequest) else None,
                    )
                )
        if cancel is not None and cancel.is_set():
            raise TranslationCancelledError("Cancelled during Cloud AI request")
        assert response is not None
        if not response.is_success:
            raise _response_error(response)
        try:
            return response_type.model_validate_json(response.content), response.headers
        except ValidationError:
            raise ProviderUnavailableError("Cloud AI returned an invalid response") from None

    async def _send(
        self, method: str, path: str, body: BaseModel | None, cancel: Event | None
    ) -> httpx.Response:
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=min(self._timeout.read or 5.0, 5.0) if path == "v1/me" else self._timeout,
            trust_env=True,
            follow_redirects=False,
        ) as client:
            headers = {"Authorization": f"Bearer {self._token}"}
            if path == "v1/me":
                headers[CLOUD_CACHE_EPOCH_HEADER] = "1"
            if isinstance(body, ExtractTermsRequest):
                headers[EXTRACT_TERMS_FORMAT_HEADER] = EXTRACT_TERMS_BRIEF_FORMAT
            request = client.request(
                method,
                path,
                headers=headers,
                json=body.model_dump(mode="json", exclude_none=True) if body is not None else None,
            )
            if cancel is None:
                return await request

            task = asyncio.create_task(request)
            try:
                while not task.done():
                    if cancel.is_set():
                        raise TranslationCancelledError("Cancelled during Cloud AI request")
                    await asyncio.wait((task,), timeout=_CANCEL_POLL)
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task


def _response_error(response: httpx.Response) -> TranslationError:
    try:
        code = ErrorResponse.model_validate_json(response.content).code
    except ValidationError:
        code = None
    match response.status_code:
        case 401:
            message = (
                "Cloud AI token was revoked"
                if code is ErrorCode.TOKEN_REVOKED
                else "Cloud AI rejected the token"
            )
            return CloudAuthError(message)
        case 403 if code is ErrorCode.DEEP_TIER_FORBIDDEN:
            return CloudDeepTierForbiddenError("Cloud AI token cannot use deep analysis")
        case 403:
            return CloudAuthError("Cloud AI denied access")
        case 413:
            return TextTooLongError("Cloud AI request is too large")
        case 429 if code is ErrorCode.QUOTA_EXCEEDED:
            return CloudQuotaExceededError("Cloud AI character quota is exhausted")
        case 429:
            return RateLimitedError(
                "Cloud AI rate limit reached",
                parse_retry_after(response.headers.get("Retry-After")),
            )
        case 424 if code is ErrorCode.UPSTREAM_INCOMPLETE:
            return TranslationError("Cloud AI could not complete the response")
        case status if status >= 500:
            return ProviderUnavailableError("Cloud AI is unavailable")
        case _:
            return TranslationError(f"Cloud AI request failed (HTTP {response.status_code})")
