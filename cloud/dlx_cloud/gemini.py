"""Stateless Gemini Interactions adapter for translation and term extraction."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Protocol

from google import genai
from google.genai import errors, types
from google.genai._interactions import APIError, APIResponseValidationError
from pydantic import BaseModel, ValidationError

from dlx_tray.contracts.cloud_v1 import (
    ErrorCode,
    ExtractTermsRequest,
    ExtractTermsResponse,
    MeResponse,
    PolishRequest,
    PolishResponse,
    SourceSegment,
    TranslatedSegment,
    TranslateRequest,
)
from dlx_tray.contracts.gemini_requests import (
    GeminiCall,
    extraction_call,
    polish_call,
    translation_call,
)
from dlx_tray.contracts.glossary_match import MatchedTerm
from dlx_tray.core.models import AnalysisTier, Language

from .errors import CloudError

LOGGER = logging.getLogger(__name__)
MIN_STANDARD_DISPATCH_UNITS = 500
MIN_DEEP_DISPATCH_UNITS = 1_500


class TextResult(Protocol):
    @property
    def status(self) -> str: ...

    @property
    def output_text(self) -> str | None: ...


class Interactions(Protocol):
    def create(self, **body: object) -> TextResult: ...


def dispatch_units(tier: AnalysisTier, units: int) -> int:
    floor = MIN_DEEP_DISPATCH_UNITS if tier is AnalysisTier.DEEP else MIN_STANDARD_DISPATCH_UNITS
    return max(floor, units)


def create_client(api_key: str) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        vertexai=False,
        http_options=types.HttpOptions(
            api_version="v1",
            timeout=120_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def unavailable() -> CloudError:
    return CloudError(503, ErrorCode.UPSTREAM_UNAVAILABLE, "Translation service unavailable.")


class Gemini:
    def __init__(self, interactions: Interactions, max_input_bytes: int) -> None:
        self._interactions = interactions
        self._max_input_bytes = max_input_bytes

    def _generate[T: BaseModel](
        self,
        call: GeminiCall[T],
        *,
        model: str,
        tier: AnalysisTier,
        reserve: Callable[[], MeResponse],
    ) -> tuple[T, MeResponse]:
        payload = call.payload
        if len(payload.encode("utf-8")) > self._max_input_bytes:
            raise CloudError(413, ErrorCode.PAYLOAD_TOO_LARGE, "Expanded model input is too large.")
        response_format = call.response_format
        for attempt in range(2):
            remaining = reserve()
            try:
                result = self._interactions.create(
                    model=model,
                    input=payload,
                    system_instruction=call.instruction,
                    store=False,
                    automatic_continuation=False,
                    response_format=response_format,
                    generation_config={
                        "thinking_level": call.thinking_level,
                        "max_output_tokens": 65_536 if tier is AnalysisTier.DEEP else 32_768,
                    },
                )
                if result.status == "incomplete":
                    LOGGER.warning("Incomplete Gemini response")
                    raise CloudError(
                        424, ErrorCode.UPSTREAM_INCOMPLETE, "Gemini did not complete the response."
                    )
                response = call.response_model.model_validate_json(result.output_text or "")
                if call.is_valid(response):
                    return response, remaining
            except (ValidationError, APIResponseValidationError):
                # Retrying a malformed response needs a fresh, quota-accounted dispatch.
                pass
            except (APIError, errors.APIError) as exc:
                status = exc.status_code if isinstance(exc, APIError) else exc.code
                if status is None or not 200 <= status < 300:
                    LOGGER.warning("Gemini request failed (%s)", status)
                    if status == 429:
                        raise CloudError(
                            429, ErrorCode.RATE_LIMITED, "Gemini rate limit reached."
                        ) from None
                    raise unavailable() from None
            LOGGER.warning("Invalid Gemini response (attempt %d)", attempt + 1)
        raise unavailable()

    def translate(
        self,
        request: TranslateRequest,
        segments: list[SourceSegment],
        glossaries: dict[int, tuple[MatchedTerm, ...]],
        model: str,
        reserve: Callable[[], MeResponse],
        *,
        bridge_segments: Sequence[SourceSegment] = (),
        segment_order: Sequence[int] = (),
    ) -> tuple[list[TranslatedSegment], MeResponse]:
        result, remaining = self._generate(
            translation_call(
                request,
                segments,
                glossaries,
                bridge_segments=bridge_segments,
                segment_order=segment_order,
            ),
            model=model,
            tier=request.analysis_tier,
            reserve=reserve,
        )
        return [
            segment.model_copy(
                update={
                    "cached": False,
                    "notes": segment.notes if request.include_notes else [],
                    "detected_source": (
                        segment.detected_source if request.source_lang is Language.AUTO else None
                    ),
                }
            )
            for segment in result.clean_hyperlink_results(segments)
        ], remaining

    def polish(
        self,
        request: PolishRequest,
        glossaries: dict[int, tuple[MatchedTerm, ...]],
        model: str,
        reserve: Callable[[], MeResponse],
    ) -> tuple[PolishResponse, MeResponse]:
        return self._generate(
            polish_call(request, glossaries),
            model=model,
            tier=AnalysisTier.STANDARD,
            reserve=reserve,
        )

    def extract_terms(
        self,
        request: ExtractTermsRequest,
        model: str,
        reserve: Callable[[], MeResponse],
    ) -> tuple[ExtractTermsResponse, MeResponse]:
        return self._generate(
            extraction_call(request), model=model, tier=AnalysisTier.STANDARD, reserve=reserve
        )
