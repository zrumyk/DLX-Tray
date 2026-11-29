"""Cloud AI HTTP endpoints."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from threading import Event
from typing import Annotated, ClassVar, Literal, cast

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.api_core.exceptions import GoogleAPIError
from pydantic import ValidationError
from starlette.middleware.base import RequestResponseEndpoint

from dlx_tray.contracts.cloud_v1 import (
    EXTRACT_TERMS_FORMAT_HEADER,
    EXTRACT_TERMS_LEGACY_MAX_UNITS,
    EXTRACT_TERMS_MAX_UNITS,
    ErrorCode,
    ErrorResponse,
    ExtractTermsFormat,
    ExtractTermsRequest,
    ExtractTermsResponse,
    MeResponse,
    SourceSegment,
    TranslateRequest,
    TranslateResponse,
)
from dlx_tray.contracts.glossary_match import matched_glossary
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import AnalysisTier
from dlx_tray.core.profiles import ProviderProfile, cloud_profile
from dlx_tray.services.term_extraction import extraction_request

from .auth import TokenStore, invalid_token
from .cache import SegmentCache, segment_key, style_context
from .config import CloudSettings
from .errors import CloudError
from .gemini import Gemini, Interactions, create_client, dispatch_units, unavailable

LOGGER = logging.getLogger(__name__)
BEARER = HTTPBearer(auto_error=False)


class _ExtractTermsEnvelope(ExtractTermsRequest):
    # Older v1 clients can send their previous sampling ceiling.
    max_sample_units: ClassVar[int] = EXTRACT_TERMS_LEGACY_MAX_UNITS


@dataclass(frozen=True)
class Services:
    tokens: TokenStore
    cache: SegmentCache
    gemini: Gemini


def _services(request: Request) -> Services:
    services = cast(Services | None, getattr(request.app.state, "services", None))
    if services is None:
        raise unavailable()
    return services


type ServiceDep = Annotated[Services, Depends(_services)]


def _authenticate(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(BEARER)],
    services: ServiceDep,
) -> str:
    if creds is None:
        raise invalid_token()
    return services.tokens.authenticate(creds.scheme, creds.credentials)


type TokenDep = Annotated[str, Depends(_authenticate)]


def _error_response(error: CloudError) -> JSONResponse:
    body = ErrorResponse(code=error.code, message=error.message)
    headers: dict[str, str] = {}
    if error.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    return JSONResponse(
        body.model_dump(mode="json"),
        status_code=error.status,
        headers=headers or None,
    )


def _quota_headers(response: Response, remaining: MeResponse) -> None:
    response.headers["X-Quota-Daily-Remaining"] = str(remaining.daily_chars_remaining)
    response.headers["X-Quota-Monthly-Remaining"] = str(remaining.monthly_chars_remaining)


def _dispatch_blocks(
    segments: list[SourceSegment], profile: ProviderProfile
) -> Iterator[list[SourceSegment]]:
    """Keep the v1 envelope while bounding each Gemini request."""
    block: list[SourceSegment] = []
    units = 0
    for segment in segments:
        size = utf16_len(segment.text)
        if block and (len(block) == profile.max_segments or units + size > profile.max_units):
            yield block
            block = []
            units = 0
        # Legacy clients can send a long, indivisible segment within the v1 hard limit.
        block.append(segment)
        units += size
    if block:
        yield block


def _next_block_context(request: TranslateRequest, index: int, budget: int) -> list[str]:
    offset = next(i for i, segment in enumerate(request.segments) if segment.index == index)
    preceding = request.context_before + [s.text for s in request.segments[:offset]]
    context: list[str] = []
    for text in reversed(preceding[-2:]):
        budget -= utf16_len(text)
        if budget < 0:
            break
        context.append(text)
    return context[::-1]


def create_app(settings: CloudSettings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or CloudSettings()

    @asynccontextmanager
    async def lifespan(instance: FastAPI) -> AsyncIterator[None]:
        if services is not None:
            instance.state.services = services
            yield
            return
        pepper = settings.token_pepper.get_secret_value()
        api_key = settings.gemini_api_key.get_secret_value()
        if not pepper or not api_key:
            LOGGER.warning("Cloud AI credentials are missing")
            yield
            return
        db = settings.firestore()
        try:
            with create_client(api_key) as client:
                instance.state.services = Services(
                    TokenStore(db, pepper, requests_per_minute=settings.requests_per_minute),
                    SegmentCache(db, settings.cache_ttl_days),
                    Gemini(cast(Interactions, client.interactions), settings.max_body_size),
                )
                yield
        finally:
            instance.state.services = None
            db.close()

    instance = FastAPI(
        title="DLX Tray Cloud",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @instance.exception_handler(CloudError)
    async def cloud_error(_request: Request, error: CloudError) -> JSONResponse:
        return _error_response(error)

    @instance.exception_handler(GoogleAPIError)
    async def firestore_error(_request: Request, _error: GoogleAPIError) -> JSONResponse:
        LOGGER.warning("Firestore request failed")
        return _error_response(unavailable())

    @instance.exception_handler(RequestValidationError)
    async def invalid_body(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid request body."}, status_code=422)

    @instance.middleware("http")
    async def format_body_limit(request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        if response.status_code == 413:
            response = _error_response(
                CloudError(413, ErrorCode.PAYLOAD_TOO_LARGE, "Request body is too large.")
            )
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @instance.get("/health")
    @instance.get("/healthz")
    def health() -> dict[str, Literal["ok"]]:
        return {"status": "ok"}

    @instance.get("/v1/me")
    def me(token: TokenDep, services: ServiceDep) -> MeResponse:
        return services.tokens.remaining(token)

    @instance.post("/v1/translate", max_body_size=settings.max_body_size)
    def translate(
        request: TranslateRequest, response: Response, token: TokenDep, services: ServiceDep
    ) -> TranslateResponse:
        tier = request.analysis_tier
        services.tokens.check_tier(token, tier)
        model = settings.model_for(tier)
        all_glossaries = {
            segment.index: matched_glossary(segment.text, request.glossary)
            for segment in request.segments
        }
        keys = {
            segment.index: segment_key(request, segment, model, all_glossaries[segment.index])
            for segment in request.segments
        }
        # A document brief can influence every segment and contain private narrative details.
        results = {} if request.document_brief else services.cache.get_many(keys)
        cache_hits = len(results)
        profile = cloud_profile(tier, request.stylistic_register, request.include_notes)
        remaining: MeResponse | None = None
        hint = style_context(request)

        for block_number, planned in enumerate(_dispatch_blocks(request.segments, profile)):
            block = [segment for segment in planned if segment.index not in results]
            if not block:
                continue
            context = (
                _next_block_context(request, planned[0].index, profile.context_units)
                if block_number
                else request.context_before
            )
            glossaries = {segment.index: all_glossaries[segment.index] for segment in block}
            units = (
                sum(utf16_len(segment.text) for segment in block)
                + sum(map(utf16_len, context))
                + utf16_len(hint)
                + utf16_len(request.document_brief)
                + sum(
                    utf16_len(field)
                    for terms in glossaries.values()
                    for term in terms
                    for field in term
                )
            )
            charged = dispatch_units(tier, units)
            translated, remaining = services.gemini.translate(
                request.model_copy(update={"context_before": context}),
                block,
                glossaries,
                model,
                partial(services.tokens.reserve, token, tier, charged),
            )
            private_inputs = {segment.text.strip() for segment in block}
            private_inputs.update(text.strip() for text in context)
            if hint:
                private_inputs.add(hint)
            private_inputs.update(
                field
                for terms in glossaries.values()
                for term in terms
                for field in (term.source, term.pos, term.note)
                if field
            )
            batch_targets = {term.target for terms in glossaries.values() for term in terms}
            batch_sense_terms = {
                term for terms in glossaries.values() for term in terms if term.pos or term.note
            }
            source_by_index = {segment.index: segment.text for segment in block}
            can_share = not (request.document_brief or (request.include_notes and context))
            for result in translated:
                terms = glossaries[result.index]
                # Another segment's free-form sense metadata is absent from this cache key.
                if can_share and batch_sense_terms.issubset(terms):
                    expected_targets = {term.target for term in terms}
                    services.cache.put(
                        keys[result.index],
                        result,
                        source_by_index[result.index],
                        tier,
                        private_inputs | (batch_targets - expected_targets),
                    )
                results[result.index] = result
        if remaining is None:
            remaining = services.tokens.remaining(token, tier)

        response.headers["X-Cloud-Cache"] = (
            "miss" if not cache_hits else "hit" if cache_hits == len(request.segments) else "mixed"
        )
        _quota_headers(response, remaining)
        return TranslateResponse(segments=[results[segment.index] for segment in request.segments])

    @instance.post(
        "/v1/extract-terms",
        max_body_size=settings.max_body_size,
        response_model=ExtractTermsResponse,
    )
    def extract_terms(
        request: _ExtractTermsEnvelope,
        response: Response,
        token: TokenDep,
        services: ServiceDep,
        terms_format: Annotated[
            ExtractTermsFormat | None, Header(alias=EXTRACT_TERMS_FORMAT_HEADER)
        ] = None,
    ) -> ExtractTermsResponse | JSONResponse:
        tier = AnalysisTier.STANDARD
        sample: ExtractTermsRequest = request
        units = sum(map(utf16_len, request.segments))
        if units > EXTRACT_TERMS_MAX_UNITS:
            if terms_format is not None:
                raise RequestValidationError([])
            try:
                sample = extraction_request(
                    request.segments,
                    request.source_lang,
                    request.target_lang,
                    cancel=Event(),
                    thinking_level=request.thinking_level,
                )
            except ValidationError:
                raise RequestValidationError([]) from None
            units = sum(map(utf16_len, sample.segments))
        charged = dispatch_units(tier, units)
        result, remaining = services.gemini.extract_terms(
            sample,
            settings.model_for(tier),
            lambda: services.tokens.reserve(token, tier, charged),
        )
        _quota_headers(response, remaining)
        if terms_format is None:
            # The shipped v3.0 client rejects unknown fields at both levels.
            return JSONResponse(
                result.model_dump(
                    mode="json", exclude={"document_brief": True, "terms": {"__all__": {"pos"}}}
                ),
                headers=dict(response.headers),
            )
        return result

    return instance


app = create_app()
