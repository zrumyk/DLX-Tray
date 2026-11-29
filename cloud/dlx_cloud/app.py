"""Cloud AI HTTP endpoints."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Literal, cast

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.api_core.exceptions import GoogleAPIError
from starlette.middleware.base import RequestResponseEndpoint

from dlx_tray.contracts.cloud_v1 import (
    ErrorCode,
    ErrorResponse,
    ExtractTermsRequest,
    ExtractTermsResponse,
    MeResponse,
    TranslateRequest,
    TranslateResponse,
)
from dlx_tray.contracts.glossary_match import matched_glossary
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import AnalysisTier

from .auth import TokenStore, invalid_token
from .cache import SegmentCache, segment_key, style_context
from .config import CloudSettings
from .errors import CloudError
from .gemini import Gemini, Interactions, create_client, dispatch_units, unavailable

LOGGER = logging.getLogger(__name__)
BEARER = HTTPBearer(auto_error=False)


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
        results = services.cache.get_many(keys)
        misses = [segment for segment in request.segments if segment.index not in results]

        if misses:
            glossaries = {segment.index: all_glossaries[segment.index] for segment in misses}
            hint = style_context(request)
            units = (
                sum(utf16_len(segment.text) for segment in misses)
                + sum(map(utf16_len, request.context_before))
                + utf16_len(hint)
                + sum(
                    utf16_len(field)
                    for terms in glossaries.values()
                    for term in terms
                    for field in term
                )
            )
            charged = dispatch_units(tier, units)
            translated, remaining = services.gemini.translate(
                request,
                misses,
                glossaries,
                model,
                lambda: services.tokens.reserve(token, tier, charged),
            )
            private_inputs = {segment.text.strip() for segment in misses}
            private_inputs.update(text.strip() for text in request.context_before)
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
            source_by_index = {segment.index: segment.text for segment in misses}
            can_share = not (request.include_notes and request.context_before)
            for result in translated:
                if can_share:
                    expected_targets = {term.target for term in glossaries[result.index]}
                    services.cache.put(
                        keys[result.index],
                        result,
                        source_by_index[result.index],
                        tier,
                        private_inputs | (batch_targets - expected_targets),
                    )
                results[result.index] = result
        else:
            remaining = services.tokens.remaining(token, tier)

        response.headers["X-Cloud-Cache"] = (
            "hit" if not misses else "miss" if len(misses) == len(request.segments) else "mixed"
        )
        _quota_headers(response, remaining)
        return TranslateResponse(segments=[results[segment.index] for segment in request.segments])

    @instance.post("/v1/extract-terms", max_body_size=settings.max_body_size)
    def extract_terms(
        request: ExtractTermsRequest, response: Response, token: TokenDep, services: ServiceDep
    ) -> ExtractTermsResponse:
        tier = AnalysisTier.DEEP
        units = sum(map(utf16_len, request.segments))
        charged = dispatch_units(tier, units)
        result, remaining = services.gemini.extract_terms(
            request,
            settings.model_for(tier),
            lambda: services.tokens.reserve(token, tier, charged),
        )
        _quota_headers(response, remaining)
        return result

    return instance


app = create_app()
