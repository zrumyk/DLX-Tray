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
    CLOUD_CACHE_EPOCH_HEADER,
    EXTRACT_TERMS_FORMAT_HEADER,
    EXTRACT_TERMS_LEGACY_MAX_UNITS,
    EXTRACT_TERMS_MAX_UNITS,
    ErrorCode,
    ErrorResponse,
    ExtractTermsFormat,
    ExtractTermsRequest,
    ExtractTermsResponse,
    MeResponse,
    PolishRequest,
    PolishResponse,
    SourceSegment,
    TranslateRequest,
    TranslateResponse,
)
from dlx_tray.contracts.context_key import is_context_dependent, preceding_context
from dlx_tray.contracts.glossary_match import matched_glossary
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import AnalysisTier
from dlx_tray.core.profiles import ProviderProfile, cloud_profile
from dlx_tray.services.term_extraction import extraction_request

from .auth import TokenStore, invalid_token
from .cache import SegmentCache, cache_epoch, segment_key, style_context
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


def _next_block_context(request: TranslateRequest, offset: int, budget: int) -> list[str]:
    preceding = request.context_before + [
        segment.visible_text for segment in request.segments[max(0, offset - 2) : offset]
    ]
    return list(preceding_context(preceding[-2:], budget))


def create_app(settings: CloudSettings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or CloudSettings()
    epoch = cache_epoch(settings.model_standard, settings.model_deep)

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

    @instance.get("/v1/me", response_model=MeResponse)
    def me(
        response: Response,
        token: TokenDep,
        services: ServiceDep,
        epoch_request: Annotated[str | None, Header(alias=CLOUD_CACHE_EPOCH_HEADER)] = None,
    ) -> MeResponse | JSONResponse:
        remaining = services.tokens.remaining(token)
        response.headers[CLOUD_CACHE_EPOCH_HEADER] = epoch
        if epoch_request is None:
            # The shipped v3.0 desktop rejects unknown fields in the v1 account payload.
            return JSONResponse(
                remaining.model_dump(mode="json", exclude={"cache_epoch"}),
                headers=dict(response.headers),
            )
        return remaining.model_copy(update={"cache_epoch": epoch})

    @instance.post("/v1/translate", max_body_size=settings.max_body_size)
    def translate(
        request: TranslateRequest, response: Response, token: TokenDep, services: ServiceDep
    ) -> TranslateResponse:
        tier = request.analysis_tier
        services.tokens.check_tier(token, tier)
        model = settings.model_for(tier)
        all_glossaries = {
            segment.index: matched_glossary(segment.visible_text, request.glossary)
            for segment in request.segments
        }
        profile = cloud_profile(tier, request.stylistic_register, request.include_notes)
        planned_blocks = list(_dispatch_blocks(request.segments, profile))
        positions = {segment.index: index for index, segment in enumerate(request.segments)}
        has_request_context = bool(request.context_before or request.document_brief)
        shareable: set[int] = set()
        for planned in planned_blocks:
            offset = positions[planned[0].index]
            context = _next_block_context(request, offset, profile.context_units)
            if not (request.include_notes and (context or request.document_brief)):
                for position, segment in enumerate(planned, start=offset):
                    has_context = has_request_context or position > 0
                    if not segment.hyperlink_markup and (
                        not has_context or not is_context_dependent(segment.text)
                    ):
                        shareable.add(segment.index)
        keys = {
            segment.index: segment_key(request, segment, model, all_glossaries[segment.index])
            for segment in request.segments
            if segment.index in shareable
        }
        results = services.cache.get_many(keys)
        cache_hits = len(results)
        remaining: MeResponse | None = None
        hint = style_context(request)

        for planned in planned_blocks:
            missing = [
                position for position, segment in enumerate(planned) if segment.index not in results
            ]
            if not missing:
                continue
            first, last = missing[0], missing[-1]
            block = [planned[position] for position in missing]
            context = _next_block_context(request, positions[block[0].index], profile.context_units)
            bridges = [segment for segment in planned[first:last] if segment.index in results]
            glossaries = {segment.index: all_glossaries[segment.index] for segment in block}
            units = (
                sum(utf16_len(segment.text) for segment in block)
                + sum(map(utf16_len, context))
                + sum(utf16_len(segment.text) for segment in bridges)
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
                bridge_segments=bridges,
                segment_order=[segment.index for segment in planned[first : last + 1]],
            )
            private_inputs = {segment.text.strip() for segment in block}
            private_inputs.update(segment.visible_text.strip() for segment in block)
            private_inputs.update(text.strip() for text in context)
            private_inputs.update(segment.text.strip() for segment in bridges)
            if request.document_brief:
                private_inputs.add(request.document_brief)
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
            has_context = bool(context or bridges or request.document_brief)
            can_share = not (request.include_notes and has_context)
            for result in translated:
                terms = glossaries[result.index]
                source_text = source_by_index[result.index]
                # Another segment's free-form sense metadata is absent from this cache key.
                if (
                    can_share
                    and result.index in keys
                    and (not has_context or not is_context_dependent(source_text))
                    and batch_sense_terms.issubset(terms)
                ):
                    expected_targets = {term.target for term in terms}
                    source_folded = source_text.strip().casefold()
                    services.cache.put(
                        keys[result.index],
                        result,
                        source_text,
                        tier,
                        (private_inputs - {source_text.strip()})
                        | (batch_targets - expected_targets),
                        identity_term=any(
                            term.source == source_folded == term.target.casefold() for term in terms
                        ),
                    )
                results[result.index] = result
        if remaining is None:
            remaining = services.tokens.remaining(token, tier)

        response.headers["X-Cloud-Cache"] = (
            "miss" if not cache_hits else "hit" if cache_hits == len(request.segments) else "mixed"
        )
        response.headers[CLOUD_CACHE_EPOCH_HEADER] = epoch
        _quota_headers(response, remaining)
        return TranslateResponse(segments=[results[segment.index] for segment in request.segments])

    @instance.post("/v1/polish", max_body_size=settings.max_body_size)
    def polish(
        request: PolishRequest, response: Response, token: TokenDep, services: ServiceDep
    ) -> PolishResponse:
        tier = AnalysisTier.STANDARD
        services.tokens.check_tier(token, tier)
        glossaries = {
            segment.index: matched_glossary(segment.visible_text, request.glossary)
            for segment in request.segments
        }
        units = (
            sum(utf16_len(segment.text) for segment in request.segments)
            + sum(map(utf16_len, request.drafts))
            + sum(map(utf16_len, request.context_before))
            + utf16_len(style_context(request))
            + utf16_len(request.document_brief)
            + sum(
                utf16_len(field)
                for terms in glossaries.values()
                for term in terms
                for field in term
            )
        )
        result, remaining = services.gemini.polish(
            request,
            glossaries,
            settings.model_for(tier),
            partial(services.tokens.reserve, token, tier, dispatch_units(tier, units)),
        )
        _quota_headers(response, remaining)
        return result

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
