"""Cover Cloud AI v1 payload limits and round trips."""

from collections.abc import Mapping

import pytest
from pydantic import BaseModel, ValidationError

from dlx_tray.contracts.cloud_v1 import (
    EXTRACT_TERMS_MAX_SEGMENTS,
    EXTRACT_TERMS_MAX_UNITS,
    MAX_EXTRACTED_TERMS,
    MAX_NOTE_CHARS,
    MAX_SEGMENT_NOTES,
    MAX_SOURCE_TERM_CHARS,
    MAX_TARGET_TERM_CHARS,
    MAX_TERM_CATEGORY_CHARS,
    MAX_TERM_NOTE_CHARS,
    ErrorResponse,
    ExtractTermsRequest,
    ExtractTermsResponse,
    GlossaryTerm,
    MeResponse,
    TranslateRequest,
    TranslateResponse,
)


def test_document_brief_normalizes_and_has_a_wire_limit() -> None:
    fields = {"target_lang": "UK", "segments": [{"index": 0, "text": "I was ready."}]}
    legacy = TranslateRequest.model_validate(fields)
    assert "document_brief" not in legacy.model_dump()
    request = TranslateRequest.model_validate(
        fields | {"document_brief": "  Narrator\nis female. "}
    )
    assert request.model_dump()["document_brief"] == "Narrator is female."
    with pytest.raises(ValidationError, match="document_brief"):
        TranslateRequest.model_validate(fields | {"document_brief": "a" * 601})
    with pytest.raises(ValidationError, match="document_brief"):
        ExtractTermsResponse.model_validate({"document_brief": "a" * 601, "terms": []})


def test_extraction_accepts_only_hydrogen_thinking_and_caps_utf16() -> None:
    segments = ["😀" * (EXTRACT_TERMS_MAX_UNITS // 2)]
    sample = {"target_lang": "UK", "segments": segments}
    assert ExtractTermsRequest.model_validate(sample).thinking_level == "low"
    with pytest.raises(ValidationError, match="thinking_level"):
        ExtractTermsRequest.model_validate(sample | {"thinking_level": "high"})
    with pytest.raises(ValidationError, match="UTF-16 budget"):
        ExtractTermsRequest.model_validate(sample | {"segments": [*segments, "a"]})


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (
            MeResponse,
            dict(
                label="test",
                allow_deep_tier=True,
                daily_chars_remaining=0,
                monthly_chars_remaining=100,
            ),
        ),
        (
            TranslateRequest,
            dict(
                target_lang="UK",
                segments=[{"index": 3, "text": "Source"}],
                context_before=["Previous paragraph"],
                register="academic",
                analysis_tier="deep",
                glossary=[{"source_term": "Source", "target_term": "Джерело", "priority": 2}],
                include_notes=True,
            ),
        ),
        (
            TranslateResponse,
            dict(
                segments=[
                    dict(
                        index=3,
                        text="Джерело",
                        detected_source="EN",
                        cached=True,
                        notes=[{"kind": "alternative", "text": "Витік"}],
                    )
                ]
            ),
        ),
        (ExtractTermsRequest, dict(target_lang="UK", segments=["Source"])),
        (
            ExtractTermsResponse,
            dict(
                terms=[dict(source_term="Source", target_term="Джерело", category="term", count=2)]
            ),
        ),
        (ErrorResponse, dict(code="quota_exceeded", message="Quota exceeded")),
    ],
)
def test_cloud_model_round_trip(model: type[BaseModel], payload: Mapping[str, object]) -> None:
    instance = model.model_validate(payload)
    assert model.model_validate_json(instance.model_dump_json()) == instance
    with pytest.raises(ValidationError, match="extra_forbidden"):
        model.model_validate(dict(payload) | {"unexpected": True})


@pytest.mark.parametrize(
    "changes",
    [
        {"target_lang": "auto"},
        {"source_lang": "EN-US"},
        {"register": "unknown"},
        {"segments": []},
        {"segments": [{"index": -1, "text": "Source"}]},
        {"segments": [{"index": "1", "text": "Source"}]},
        {"segments": [{"index": 0, "text": " "}]},
        {"segments": [{"index": 0, "text": "Source"}] * 2},
        {"segments": [{"index": i, "text": "Source"} for i in range(26)]},
        {"analysis_tier": "deep", "segments": [{"index": 0, "text": "x" * 12_001}]},
        {"segments": [{"index": 0, "text": "\U0001f600" * 10_001}]},
        {"context_before": ["\U0001f600" * 751]},
        {"context_before": ["a", "b", "c"]},
        {"style_context": "x" * 201},
        {"glossary": [{"source_term": "s" * (MAX_SOURCE_TERM_CHARS + 1), "target_term": "t"}]},
        {"glossary": [{"source_term": "s", "target_term": "t" * (MAX_TARGET_TERM_CHARS + 1)}]},
    ],
)
def test_translate_request_rejects_invalid_payload(changes: dict[str, object]) -> None:
    payload = {"target_lang": "UK", "segments": [{"index": 2, "text": "Source"}]}
    with pytest.raises(ValidationError):
        TranslateRequest.model_validate(payload | changes)


def test_glossary_term_accepts_exact_bounds() -> None:
    term = GlossaryTerm(
        source_term="s" * MAX_SOURCE_TERM_CHARS,
        target_term="t" * MAX_TARGET_TERM_CHARS,
    )
    assert len(term.source_term) == MAX_SOURCE_TERM_CHARS
    assert len(term.target_term) == MAX_TARGET_TERM_CHARS


def test_extraction_rejects_over_budget_or_too_many_segments() -> None:
    with pytest.raises(ValidationError, match="UTF-16 budget"):
        ExtractTermsRequest.model_validate(
            {"target_lang": "UK", "segments": ["\U0001f600" * 30_001]}
        )
    with pytest.raises(ValidationError, match="too_long"):
        ExtractTermsRequest.model_validate(
            {"target_lang": "UK", "segments": ["a"] * (EXTRACT_TERMS_MAX_SEGMENTS + 1)}
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"segments": [{"index": 0, "text": " "}]},
        {
            "segments": [
                {
                    "index": 0,
                    "text": "ok",
                    "notes": [{"kind": "grammar", "text": "x" * (MAX_NOTE_CHARS + 1)}],
                }
            ]
        },
        {
            "segments": [
                {
                    "index": 0,
                    "text": "ok",
                    "notes": [{"kind": "grammar", "text": "n"}] * (MAX_SEGMENT_NOTES + 1),
                }
            ]
        },
    ],
)
def test_translation_response_rejects_blank_or_oversized_fields(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        TranslateResponse.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "terms": [
                {
                    "source_term": "s" * (MAX_SOURCE_TERM_CHARS + 1),
                    "target_term": "t",
                    "category": "noun",
                    "count": 1,
                }
            ]
        },
        {
            "terms": [
                {
                    "source_term": "s",
                    "target_term": "t" * (MAX_TARGET_TERM_CHARS + 1),
                    "category": "noun",
                    "count": 1,
                }
            ]
        },
        {
            "terms": [
                {
                    "source_term": "s",
                    "target_term": "t",
                    "category": "c" * (MAX_TERM_CATEGORY_CHARS + 1),
                    "count": 1,
                }
            ]
        },
        {
            "terms": [
                {
                    "source_term": "s",
                    "target_term": "t",
                    "category": "noun",
                    "count": 1,
                    "note": "n" * (MAX_TERM_NOTE_CHARS + 1),
                }
            ]
        },
        {
            "terms": [
                {
                    "source_term": "s",
                    "target_term": "t",
                    "category": "noun",
                    "count": 1,
                    "note": "\ud800",
                }
            ]
        },
        {
            "terms": [
                {"source_term": f"s{i}", "target_term": "t", "category": "noun", "count": 1}
                for i in range(MAX_EXTRACTED_TERMS + 1)
            ]
        },
    ],
)
def test_extract_terms_response_rejects_oversized_or_invalid_fields(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ExtractTermsResponse.model_validate(payload)
