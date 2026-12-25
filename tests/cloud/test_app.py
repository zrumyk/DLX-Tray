import json
from datetime import timedelta
from hashlib import sha256
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google.genai import errors

from dlx_cloud.app import Services, create_app
from dlx_cloud.cache import segment_key
from dlx_cloud.config import CloudSettings
from dlx_cloud.gemini import (
    MIN_STANDARD_DISPATCH_UNITS,
    Gemini,
)
from dlx_tray.contracts.cloud_v1 import CLOUD_CACHE_EPOCH_HEADER, SourceSegment, TranslateRequest
from dlx_tray.contracts.gemini_requests import PROMPT_SCHEMA_VERSION
from dlx_tray.contracts.glossary_match import matched_glossary
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import StylisticRegister

from .conftest import DEFAULT_REQUEST, Harness, Output, headers


def output(*segments: tuple[int, str]) -> str:
    return json.dumps({"segments": [{"index": index, "text": text} for index, text in segments]})


def test_polish_is_metered_uses_hydrogen_and_never_writes_to_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue(allow_deep_tier=False)
    repairs = [{"index": 3, "text": "аудит без купюр", "reason": "Corrects a false friend."}]
    harness.sdk.queue.extend(
        [
            json.dumps({"repairs": [{"index": 99, "text": "Invalid", "reason": "Invalid"}]}),
            json.dumps({"repairs": repairs}),
            json.dumps({"repairs": []}),
        ]
    )
    payload = {
        "target_lang": "UK",
        "analysis_tier": "deep",
        "segments": [{"index": 3, "text": "unredacted audit"}, {"index": 7, "text": "Clean prose"}],
        "drafts": ["невідредагований аудит", "Чистий текст"],
    }
    assert http.post("/v1/polish", json=payload).status_code == 401
    assert (
        http.post(
            "/v1/polish", headers=headers(token), json=payload | {"drafts": ["only one"]}
        ).status_code
        == 422
    )
    response = http.post("/v1/polish", headers=headers(token), json=payload)
    assert response.status_code == 200, response.text
    assert response.json() == {"repairs": repairs}
    assert response.headers["X-Quota-Daily-Remaining"] == str(
        900_000 - 2 * MIN_STANDARD_DISPATCH_UNITS
    )
    assert not harness.db.data.get("translation_cache")
    call = harness.sdk.calls[-1]
    assert call["model"] == harness.settings.model_standard and call["store"] is False
    assert call["generation_config"] == {"thinking_level": "medium", "max_output_tokens": 32_768}
    assert json.loads(str(call["input"]))["pairs"][1] == {
        "index": 7,
        "source": "Clean prose",
        "draft": "Чистий текст",
        "glossary": [],
    }
    clean = http.post("/v1/polish", headers=headers(token), json=payload)
    assert clean.json() == {"repairs": []}


def independent_paragraph(topic: str) -> str:
    return f"{topic} records describe the results of recent renovations. " * 5


def test_mixed_docx_block_cleans_leaked_tags_before_return_and_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue()
    marked = 'See <hl id="1">the appendix</hl>'
    payload = DEFAULT_REQUEST | {
        "segments": [
            {"index": 0, "text": marked, "hyperlink_markup": True},
            {"index": 1, "text": independent_paragraph("Archive") * 2},
        ]
    }
    linked_draft = 'See <hl id="1">annex</hl>'
    leaked = '&lt;hl id="1"&gt;Translated &amp; valid&lt;/hl&gt;'
    harness.sdk.queue.append(output((0, linked_draft), (1, leaked)))
    response = http.post("/v1/translate", headers=headers(token), json=payload)
    assert response.status_code == 200, response.text
    assert [segment["text"] for segment in response.json()["segments"]] == [
        linked_draft,
        "Translated &amp; valid",
    ]
    docs = list(harness.db.data.get("translation_cache", {}).values())
    assert len(docs) == 1
    assert docs[0]["translation"] == "Translated &amp; valid"

    wrong = {"index": 1, "text": '<hl id="1">Repaired</hl>', "reason": "Missing meaning"}
    harness.sdk.queue.extend([json.dumps({"repairs": [wrong]}), json.dumps({"repairs": []})])
    response = http.post(
        "/v1/polish", headers=headers(token), json=payload | {"drafts": [linked_draft, "Valid"]}
    )
    assert response.status_code == 200 and response.json() == {"repairs": []}
    assert len(harness.sdk.calls) == 3


def test_anonymous_cache_hits_misses_and_expiry(harness: Harness, http: TestClient) -> None:
    first, first_key = harness.issue(label="first user")
    second, second_key = harness.issue(label="second user")
    harness.sdk.queue.extend([output((3, "Translation")), output((2, "New translation"))])
    source = independent_paragraph("Archive").strip()
    initial_payload = DEFAULT_REQUEST | {"segments": [{"index": 3, "text": source}]}
    initial = http.post("/v1/translate", headers=headers(first), json=initial_payload)
    assert initial.status_code == 200, initial.text
    assert initial.headers["X-Cloud-Cache"] == "miss"

    text = independent_paragraph("Fresh") + "\U0001f600"
    context = "Private context " + "x" * 520
    mixed = {
        **DEFAULT_REQUEST,
        "segments": [{"index": 2, "text": text}, {"index": 0, "text": source}],
        "context_before": [context],
    }
    batches_before = harness.db.batch_reads
    result = http.post("/v1/translate", headers=headers(second), json=mixed)
    assert result.status_code == 200, result.text
    assert result.headers["X-Cloud-Cache"] == "mixed"
    assert harness.db.batch_reads == batches_before + 1
    charged = utf16_len(text) + utf16_len(context)
    assert charged > MIN_STANDARD_DISPATCH_UNITS
    assert result.headers["X-Quota-Daily-Remaining"] == str(900_000 - charged)
    assert result.headers["X-Quota-Monthly-Remaining"] == str(1_800_000 - charged)
    assert [(s["index"], s["cached"]) for s in result.json()["segments"]] == [(2, False), (0, True)]

    final = http.post("/v1/translate", headers=headers(first), json=mixed)
    assert final.headers["X-Cloud-Cache"] == "hit"
    assert all(s["cached"] for s in final.json()["segments"])
    assert len(harness.sdk.calls) == 2
    assert json.loads(str(harness.sdk.calls[-1]["input"]))["segments"] == [
        {"index": 2, "text": text, "glossary": []}
    ]
    assert harness.services.tokens.inspect(first_key)[1] == (
        MIN_STANDARD_DISPATCH_UNITS,
        MIN_STANDARD_DISPATCH_UNITS,
    )
    assert harness.services.tokens.inspect(second_key)[1] == (charged, charged)
    docs = harness.db.data["translation_cache"]
    assert len(docs) == 2 and all(len(key) == 64 for key in docs)
    for doc in docs.values():
        assert set(doc) == {
            "translation",
            "detected_source",
            "notes",
            "model_tier",
            "created_at",
            "expires_at",
        }
        assert doc["created_at"] == harness.clock.now
        assert doc["expires_at"] == harness.clock.now + timedelta(days=60)
        assert all(
            secret not in repr(doc)
            for secret in (source, text, context, first, first_key, second, second_key)
        )

    harness.clock.now += timedelta(days=60)
    harness.sdk.queue.append(output((3, "Recomputed")))
    assert (
        http.post("/v1/translate", headers=headers(first), json=initial_payload).headers[
            "X-Cloud-Cache"
        ]
        == "miss"
    )
    assert len(harness.sdk.calls) == 3
    assert harness.services.cache.get_many({}) == {}
    assert harness.services.cache.get("nonexistent-key", 0) is None


def test_cache_key_scope() -> None:
    segment = SourceSegment(index=3, text="Magic Source")
    fields: dict[str, Any] = {
        "segments": [segment],
        "source_lang": "EN",
        "target_lang": "UK",
        "style_context": " era ",
        "glossary": [
            {"source_term": "MAGIC", "target_term": "Target", "priority": 2},
            {"source_term": "magic", "target_term": "Ignored priority"},
        ],
    }

    def key(model: str = "model", **changes: object) -> str:
        request = TranslateRequest.model_validate(fields | changes)
        return segment_key(
            request, segment, model, matched_glossary(segment.text, request.glossary)
        )

    baseline = key()
    assert key(context_before=["Other context"], style_context="era") == baseline
    assert key(glossary=[{"source_term": "magic", "target_term": "Target"}]) == baseline
    for changed in (
        key("other-model"),
        key(analysis_tier="deep"),
        key(source_lang="auto"),
        key(target_lang="FR"),
        key(style_context="period"),
        key(register="literal"),
        key(include_notes=True),
        key(glossary=[{"source_term": "magic", "target_term": "Different"}]),
        key(glossary=[{"source_term": "magic", "target_term": "Target", "pos": "noun"}]),
        key(glossary=[{"source_term": "magic", "target_term": "Target", "note": "sense"}]),
    ):
        assert changed != baseline


@pytest.mark.parametrize("style", list(StylisticRegister))
def test_style_prompt_and_notes(
    harness: Harness, http: TestClient, style: StylisticRegister
) -> None:
    token, _ = harness.issue(allow_deep_tier=True)
    harness.sdk.queue.append(
        json.dumps(
            {
                "segments": [
                    {
                        "index": 3,
                        "text": "Translation",
                        "detected_source": "EN",
                        "notes": [{"kind": "idiom", "text": "«Translation» — An explanation"}],
                        "cached": True,
                    }
                ]
            }
        )
    )
    payload = {
        **DEFAULT_REQUEST,
        "register": style,
        "style_context": " middle ages ",
        "analysis_tier": "deep",
        "include_notes": True,
        "glossary": [
            {
                "source_term": "Source",
                "target_term": "Glossary target",
                "pos": "noun",
                "note": "historical sense",
            },
            {"source_term": "unmatched", "target_term": "Do not forward"},
        ],
    }
    response = http.post("/v1/translate", json=payload, headers=headers(token))
    assert response.status_code == 200, response.text
    assert response.json()["segments"][0]["notes"] == [
        {"kind": "idiom", "text": "«Translation» — An explanation"}
    ]
    assert response.json()["segments"][0]["cached"] is False
    call = harness.sdk.calls[0]
    assert call["model"] == "gemini-4-neon"
    assert call["store"] is False
    assert call["generation_config"] == {"thinking_level": "medium", "max_output_tokens": 65_536}
    assert "never copy or translate facts" in str(call["system_instruction"]).lower()
    assert "exact short translated span" in str(call["system_instruction"])
    assert isinstance(call["response_format"], dict)
    schema = call["response_format"]["schema"]
    assert schema["properties"]["segments"]["maxItems"] == 1
    schema_json = json.dumps(schema)
    assert '"maxLength"' not in schema_json
    assert '"maxItems": 12' not in schema_json
    assert "segments" in schema["properties"]
    prompt = json.loads(str(call["input"]))
    assert prompt["register"] == style
    assert prompt["register_guidance"]
    assert prompt["style_context"] == "middle ages"
    assert prompt["segments"][0]["glossary"] == [
        {"source": "source", "target": "Glossary target", "pos": "noun", "note": "historical sense"}
    ]

    other, _ = harness.issue()
    forbidden = http.post("/v1/translate", json=payload, headers=headers(other))
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "deep_tier_forbidden"
    assert len(harness.sdk.calls) == 1


def test_full_output_token_ceilings_and_quota_units(harness: Harness, http: TestClient) -> None:
    token, key = harness.issue(allow_deep_tier=True)
    # Use the full ceiling even for this short input.
    harness.sdk.queue.append(output((0, "Standard medium")))
    medium = http.post(
        "/v1/translate",
        json={"segments": [{"index": 0, "text": "a" * 1_000}], "target_lang": "UK"},
        headers=headers(token),
    )
    assert medium.status_code == 200
    assert harness.sdk.calls[-1]["generation_config"] == {
        "thinking_level": "low",
        "max_output_tokens": 32_768,
    }
    assert harness.services.tokens.inspect(key)[1] == (1_000, 1_000)

    harness.sdk.queue.append(output((0, "Deep large")))
    large = http.post(
        "/v1/translate",
        json={
            "segments": [{"index": 0, "text": "b" * 6_000}],
            "target_lang": "UK",
            "analysis_tier": "deep",
        },
        headers=headers(token),
    )
    assert large.status_code == 200
    assert harness.sdk.calls[-1]["generation_config"] == {
        "thinking_level": "low",
        "max_output_tokens": 65_536,
    }
    assert harness.services.tokens.inspect(key)[1] == (16_000, 16_000)


@pytest.mark.parametrize(
    ("tier", "register", "notes", "thinking"),
    [
        ("standard", StylisticRegister.NEUTRAL, False, "low"),
        ("standard", StylisticRegister.JOURNALISTIC, False, "low"),
        ("standard", StylisticRegister.OFFICIAL, False, "low"),
        ("standard", StylisticRegister.LITERARY, False, "medium"),
        ("standard", StylisticRegister.ACADEMIC, False, "medium"),
        ("standard", StylisticRegister.LITERAL, False, "medium"),
        ("standard", StylisticRegister.NEUTRAL, True, "medium"),
        ("deep", StylisticRegister.LITERARY, False, "low"),
        ("deep", StylisticRegister.ACADEMIC, False, "low"),
        ("deep", StylisticRegister.LITERAL, False, "medium"),
        ("deep", StylisticRegister.NEUTRAL, True, "medium"),
    ],
)
@pytest.mark.parametrize("auto", [True, False])
def test_thinking_route_and_lean_schema(
    harness: Harness,
    http: TestClient,
    tier: str,
    register: StylisticRegister,
    notes: bool,
    thinking: str,
    auto: bool,
) -> None:
    token, _ = harness.issue(allow_deep_tier=True)
    harness.sdk.queue.append(output((3, "Translation")))
    response = http.post(
        "/v1/translate",
        headers=headers(token),
        json=DEFAULT_REQUEST
        | {
            "source_lang": "auto" if auto else "EN",
            "analysis_tier": tier,
            "register": register,
            "include_notes": notes,
        },
    )
    assert response.status_code == 200
    assert response.json()["segments"][0] == {
        "index": 3,
        "text": "Translation",
        "detected_source": None,
        "notes": [],
        "cached": False,
    }
    (call,) = harness.sdk.calls
    assert call["model"] == ("gemini-4-hydrogen" if tier == "standard" else "gemini-4-neon")
    assert isinstance(call["generation_config"], dict)
    assert call["generation_config"]["thinking_level"] == thinking
    assert isinstance(call["response_format"], dict)
    definitions = call["response_format"]["schema"]["$defs"]
    fields = {"index", "text"}
    if notes:
        fields.add("notes")
    if auto:
        fields.add("detected_source")
    assert set(definitions["TranslatedSegment"]["properties"]) == fields
    assert set(definitions["TranslatedSegment"]["required"]) == fields
    assert ("Language" in definitions) is auto
    assert ("Note" in definitions) is notes
    assert ("exact short translated span" in str(call["system_instruction"])) is notes


def test_incomplete_translation_is_charged_once_and_never_cached(
    harness: Harness, http: TestClient
) -> None:
    token, key = harness.issue(allow_deep_tier=True)
    harness.sdk.queue.append(Output(output((3, "Apparently valid JSON")), "incomplete"))
    response = http.post(
        "/v1/translate",
        headers=headers(token),
        json=DEFAULT_REQUEST | {"analysis_tier": "deep", "register": "literal"},
    )
    assert response.status_code == 424
    assert response.json()["code"] == "upstream_incomplete"
    assert len(harness.sdk.calls) == 1
    assert harness.services.tokens.inspect(key)[1] == (3_750,) * 2
    assert not harness.db.data.get("translation_cache")


@pytest.mark.parametrize(
    ("tier", "register", "notes", "cap"),
    [
        ("standard", "neutral", False, 25),
        ("standard", "academic", False, 20),
        ("deep", "neutral", False, 16),
        ("deep", "neutral", True, 12),
    ],
)
def test_cloud_dispatches_within_selected_block_cap(
    harness: Harness, http: TestClient, tier: str, register: str, notes: bool, cap: int
) -> None:
    token, _ = harness.issue(allow_deep_tier=True)
    wire_cap = 25 if tier == "standard" else 16
    segments = [{"index": index, "text": f"Source {index}"} for index in range(wire_cap)]
    payload = {
        "target_lang": "UK",
        "analysis_tier": tier,
        "register": register,
        "include_notes": notes,
        "segments": segments,
    }
    groups = [list(range(start, min(start + cap, wire_cap))) for start in range(0, wire_cap, cap)]
    for group in groups:
        harness.sdk.queue.append(output(*((index, f"Result {index}") for index in group)))
    response = http.post("/v1/translate", headers=headers(token), json=payload)
    assert response.status_code == 200
    assert [segment["index"] for segment in response.json()["segments"]] == list(range(wire_cap))
    prompts = [json.loads(str(call["input"])) for call in harness.sdk.calls]
    assert [[segment["index"] for segment in prompt["segments"]] for prompt in prompts] == groups
    if len(prompts) == 2:
        assert prompts[1]["context_before"] == [f"Source {cap - 2}", f"Source {cap - 1}"]
    segments.append({"index": wire_cap, "text": "Extra segment"})
    assert http.post("/v1/translate", headers=headers(token), json=payload).status_code == 422
    assert len(harness.sdk.calls) == len(groups)


def test_completed_legacy_block_survives_a_later_incomplete_dispatch(
    harness: Harness, http: TestClient
) -> None:
    token, key = harness.issue()
    text = "a" * 13_000  # Accepted by v1 as a single, indivisible segment.
    payload = DEFAULT_REQUEST | {
        "segments": [{"index": 7, "text": text}, *DEFAULT_REQUEST["segments"]]
    }
    harness.sdk.queue.extend([output((7, "First result")), Output(None, "incomplete")])
    failed = http.post("/v1/translate", headers=headers(token), json=payload)
    assert failed.status_code == 424
    harness.sdk.queue.append(output((3, "Second result")))
    retried = http.post("/v1/translate", headers=headers(token), json=payload)
    assert retried.status_code == 200
    assert retried.headers["X-Cloud-Cache"] == "mixed"
    assert [(s["index"], s["cached"]) for s in retried.json()["segments"]] == [
        (7, True),
        (3, False),
    ]
    assert [
        [s["index"] for s in json.loads(str(call["input"]))["segments"]]
        for call in harness.sdk.calls
    ] == [[7], [3], [3]]
    assert (
        harness.services.tokens.inspect(key)[1] == (13_000 + 2 * MIN_STANDARD_DISPATCH_UNITS,) * 2
    )


def test_matched_glossary_metadata_is_metered_and_an_echo_is_not_cached(
    harness: Harness, http: TestClient
) -> None:
    token, key = harness.issue()
    note = "Historical sense " + "\U0001f600" * 245
    term = {"source_term": "ledger", "target_term": "Book", "pos": "noun", "note": note}
    text = "The ledgers were missing."
    harness.sdk.queue.append(output((3, note)))
    response = http.post(
        "/v1/translate",
        headers=headers(token),
        json=DEFAULT_REQUEST | {"glossary": [term], "segments": [{"index": 3, "text": text}]},
    )
    assert response.status_code == 200
    assert response.headers["X-Cloud-Cache"] == "miss"
    units = utf16_len(text) + sum(map(utf16_len, term.values()))
    assert units > MIN_STANDARD_DISPATCH_UNITS
    assert harness.services.tokens.inspect(key)[1] == (units, units)
    assert not harness.db.data["translation_cache"]


def test_foreign_glossary_sense_cannot_leak_through_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue()
    request = DEFAULT_REQUEST | {
        "segments": [{"index": 3, "text": "ledger"}, {"index": 5, "text": "Separate text"}],
        "glossary": [
            {
                "source_term": "ledger",
                "target_term": "record",
                "note": "A confidential town archive",
            }
        ],
    }
    harness.sdk.queue.append(output((3, "A record"), (5, "Secret municipal files")))
    response = http.post("/v1/translate", headers=headers(token), json=request)
    assert response.status_code == 200
    assert [doc["translation"] for doc in harness.db.data["translation_cache"].values()] == [
        "A record"
    ]
    other, _ = harness.issue()
    unrelated = DEFAULT_REQUEST | {"segments": [{"index": 0, "text": "Separate text"}]}
    harness.sdk.queue.append(output((0, "Fresh translation")))
    response = http.post("/v1/translate", headers=headers(other), json=unrelated)
    assert response.headers["X-Cloud-Cache"] == "miss"
    assert response.json()["segments"][0]["text"] == "Fresh translation"


@pytest.mark.parametrize("thinking_level", [None, "medium"])
def test_extract_terms_uses_hydrogen_without_deep_permission(
    harness: Harness, http: TestClient, thinking_level: str | None
) -> None:
    request: dict[str, object] = {"segments": ["Source term", "\U0001f600"], "target_lang": "UK"}
    if thinking_level is not None:
        request["thinking_level"] = thinking_level
    token, key = harness.issue()
    terms = {
        "document_brief": "The narrator is female.",
        "terms": [
            {
                "source_term": "tide-ledger",
                "target_term": "припливний журнал",
                "category": "terminology",
                "pos": "noun",
                "count": 2,
                "note": "Harbor records",
            }
        ],
    }
    harness.sdk.queue.append(json.dumps(terms))
    result = http.post(
        "/v1/extract-terms",
        json=request,
        headers=headers(token) | {"X-DLX-Terms-Format": "brief"},
    )
    assert result.status_code == 200, result.text
    assert result.json() == terms
    assert "X-Cloud-Cache" not in result.headers
    assert harness.services.tokens.inspect(key)[1] == (MIN_STANDARD_DISPATCH_UNITS,) * 2
    (call,) = harness.sdk.calls
    assert call["model"] == "gemini-4-hydrogen"
    assert call["store"] is False
    assert call["generation_config"] == {
        "thinking_level": thinking_level or "low",
        "max_output_tokens": 32_768,
    }
    assert "thinking_level" not in json.loads(str(call["input"]))
    extract_format = call["response_format"]
    assert isinstance(extract_format, dict)
    schema = extract_format["schema"]
    assert set(schema["required"]) == {"document_brief", "terms"}
    assert {"pos", "note"} <= set(schema["$defs"]["ExtractedTerm"]["required"])
    assert '"maxItems"' not in json.dumps(schema)
    assert '"maxLength"' not in json.dumps(schema)
    assert "dictionary citation forms" in str(call["system_instruction"])
    assert not harness.db.data["translation_cache"]


def test_legacy_term_request_keeps_wire_shape_and_resamples_large_inputs(
    harness: Harness, http: TestClient
) -> None:
    token, key = harness.issue()
    term = {
        "source_term": "term",
        "target_term": "термін",
        "category": "terminology",
        "count": 1,
        "note": "A sense note",
    }
    harness.sdk.queue.append(
        json.dumps({"document_brief": "A private brief.", "terms": [term | {"pos": "noun"}]})
    )
    passages = [letter * 20_000 for letter in "abc"]
    body = {"target_lang": "UK", "segments": passages}
    too_large = http.post(
        "/v1/extract-terms", json=body, headers=headers(token) | {"X-DLX-Terms-Format": "brief"}
    )
    assert too_large.status_code == 422
    assert not harness.sdk.calls
    response = http.post("/v1/extract-terms", json=body, headers=headers(token))
    assert response.status_code == 200, response.text
    assert response.json() == {"terms": [term]}
    sampled = json.loads(str(harness.sdk.calls[0]["input"]))["segments"]
    assert {segment[0] for segment in sampled} == set("abc")
    units = sum(map(utf16_len, sampled))
    assert units == 45_000
    assert harness.services.tokens.inspect(key)[1] == (units, units)
    assert response.headers["X-Quota-Daily-Remaining"] == str(900_000 - units)
    oversized = http.post(
        "/v1/extract-terms",
        json={"target_lang": "UK", "segments": [*passages, "d"]},
        headers=headers(token),
    )
    assert oversized.status_code == 422
    assert len(harness.sdk.calls) == 1


def test_brief_applies_to_independent_blocks_without_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    token, key = harness.issue()
    brief = "Mara narrates in the first person. She addresses Finch with ти and the warden with ви."
    context = "Rain filled the harbor." * 25
    first = "I stood alone. Can you see the jetty, Finch?"
    second = "I was ready. Do you have the keys, Warden?"
    # Populate a shared hit for the same source to prove brief jobs bypass it.
    harness.sdk.queue.append(output((0, "Я був сам.")))
    response = http.post(
        "/v1/translate",
        headers=headers(token),
        json={"target_lang": "UK", "segments": [{"index": 0, "text": first}]},
    )
    assert response.status_code == 200
    cache_before = harness.db.data["translation_cache"].copy()
    batch_reads_before = harness.db.batch_reads
    harness.sdk.queue.extend(
        [
            output((0, "Я стояла сама. Ти бачиш причал, Фінчу?")),
            output((1, "Я була готова. Ви маєте ключі, наглядачу?")),
        ]
    )
    for index, source in enumerate((first, second)):
        response = http.post(
            "/v1/translate",
            headers=headers(token),
            json={
                "target_lang": "UK",
                "document_brief": brief,
                "context_before": [context],
                "segments": [{"index": index, "text": source}],
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["X-Cloud-Cache"] == "miss"
        payload = json.loads(str(harness.sdk.calls[-1]["input"]))
        assert payload["document_brief"] == brief
        assert payload["context_before"] == [context]
        instruction = str(harness.sdk.calls[-1]["system_instruction"])
        assert "narrator gender" in instruction and "T/V address (ти/ви)" in instruction
        assert instruction.index("3. Style context") < instruction.index("4. Document brief")
        assert instruction.index("4. Document brief") < instruction.index("5. Register")
        translated = response.json()["segments"][0]["text"]
        assert ("стояла сама", "була готова")[index] in translated
        assert ("Ти бачиш", "Ви маєте")[index] in translated
    charged = MIN_STANDARD_DISPATCH_UNITS + sum(
        utf16_len(source) + utf16_len(context) + utf16_len(brief) for source in (first, second)
    )
    assert harness.services.tokens.inspect(key)[1] == (charged, charged)
    assert harness.db.batch_reads == batch_reads_before
    assert harness.db.data["translation_cache"] == cache_before


def test_standard_book_fits_one_daily_quota(harness: Harness, http: TestClient) -> None:
    token, key = harness.issue()
    brief = "The narrator describes a coastal village."
    paragraph = " ".join(["harbor wind waves road stone"] * 80)
    assert len(paragraph.split()) * 200 == 80_000
    # Pass 1 may use the full sample budget even when the book is much larger.
    harness.sdk.queue.append(json.dumps({"document_brief": brief, "terms": []}))
    result = http.post(
        "/v1/extract-terms",
        headers=headers(token) | {"X-DLX-Terms-Format": "brief"},
        json={"target_lang": "UK", "segments": ["a" * 45_000]},
    )
    assert result.status_code == 200, result.text
    assert result.json()["document_brief"] == brief

    segments_per_block = 12_000 // utf16_len(paragraph)
    for start in range(0, 200, segments_per_block):
        indexes = range(start, min(start + segments_per_block, 200))
        harness.sdk.queue.append(output(*[(index, f"Переклад {index}.") for index in indexes]))
        result = http.post(
            "/v1/translate",
            headers=headers(token),
            json={
                "target_lang": "UK",
                "document_brief": brief,
                "context_before": [paragraph[-1500:]] if start else [],
                "segments": [{"index": index, "text": paragraph} for index in indexes],
            },
        )
        assert result.status_code == 200, result.text
    used, _ = harness.services.tokens.inspect(key)[1]
    assert 45_000 + 200 * utf16_len(paragraph) < used < 900_000
    assert result.headers["X-Quota-Daily-Remaining"] == str(900_000 - used)


@pytest.mark.parametrize(
    "malformed", [None, "not JSON", output((7, "Wrong index")), output((3, " "))]
)
def test_malformed_output_retried_once_and_charged_per_dispatch(
    harness: Harness, http: TestClient, malformed: str | None
) -> None:
    token, key = harness.issue()
    harness.sdk.queue.extend([malformed, output((3, "Corrected"))])
    response = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert response.status_code == 200
    assert response.json()["segments"][0]["text"] == "Corrected"
    assert harness.services.tokens.inspect(key)[1] == (
        MIN_STANDARD_DISPATCH_UNITS * 2,
        MIN_STANDARD_DISPATCH_UNITS * 2,
    )
    assert len(harness.sdk.calls) == 2


def test_repeated_malformed_output_is_not_cached(harness: Harness, http: TestClient) -> None:
    token, _ = harness.issue()
    harness.sdk.queue.extend(["{", "}"])
    failed = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert failed.status_code == 503
    assert failed.json()["code"] == "upstream_unavailable"
    assert not harness.db.data["translation_cache"]


@pytest.mark.parametrize("status", [429, 503])
def test_upstream_error_mapping_and_redaction(
    harness: Harness, http: TestClient, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    token, _ = harness.issue()
    cls = errors.ClientError if status == 429 else errors.ServerError
    private = "Sensitive user source and glossary"
    harness.sdk.queue.append(cls(status, {"error": {"message": f"{private} {token}"}}))
    response = http.post(
        "/v1/translate",
        json={"segments": [{"index": 1, "text": private}], "target_lang": "UK"},
        headers=headers(token),
    )
    assert response.status_code == status
    assert response.json()["code"] == ("rate_limited" if status == 429 else "upstream_unavailable")
    assert private not in response.text + caplog.text
    assert token not in response.text + caplog.text
    assert len(harness.sdk.calls) == 1


def test_quota_gate_applies_to_retry_but_not_cache_hits(harness: Harness, http: TestClient) -> None:
    token, key = harness.issue(daily_char_limit=MIN_STANDARD_DISPATCH_UNITS)
    harness.sdk.queue.append("malformed")
    result = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert result.status_code == 429
    assert result.json()["code"] == "quota_exceeded"
    assert len(harness.sdk.calls) == 1
    assert harness.services.tokens.inspect(key)[1] == (
        MIN_STANDARD_DISPATCH_UNITS,
        MIN_STANDARD_DISPATCH_UNITS,
    )

    other, _ = harness.issue()
    harness.sdk.queue.append(output((3, "Cached result")))
    assert (
        http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(other)).status_code == 200
    )
    result = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert result.status_code == 200
    assert result.headers["X-Cloud-Cache"] == "hit"
    assert result.headers["X-Quota-Daily-Remaining"] == "0"
    assert len(harness.sdk.calls) == 2


def test_expanded_glossary_input_is_limited_and_metered(harness: Harness) -> None:
    token, key = harness.issue(daily_char_limit=510)
    settings = CloudSettings(max_body_size=4_096)
    services = Services(
        harness.services.tokens,
        harness.services.cache,
        Gemini(harness.sdk, 1_100),
    )
    payload = {
        "target_lang": "UK",
        "segments": [{"index": 0, "text": "S"}],
        "glossary": [{"source_term": "S", "target_term": "X" * 500}],
    }
    with TestClient(create_app(settings, services)) as client:
        # 1 + 1 + 500 = 502 UTF-16 units (> 500 floor), exceeding daily_char_limit=501 if lowered.
        low_token, _ = harness.issue(daily_char_limit=501)
        exceeded = client.post("/v1/translate", json=payload, headers=headers(low_token))
        assert exceeded.status_code == 429
        assert exceeded.json()["code"] == "quota_exceeded"

        brief_payload = payload | {"document_brief": "z" * 600}
        response = client.post("/v1/translate", json=brief_payload, headers=headers(token))
        assert response.status_code == 413
        assert response.json()["code"] == "payload_too_large"

        # Fanning out the 500-char glossary target across two segments exceeds max_input_bytes.
        payload["segments"].append({"index": 1, "text": "Second S"})
        too_large = client.post("/v1/translate", json=payload, headers=headers(token))
        assert too_large.status_code == 413
        assert too_large.json()["code"] == "payload_too_large"
    assert harness.services.tokens.inspect(key)[1] == (0, 0)
    assert not harness.sdk.calls


@pytest.mark.parametrize("path", ["/v1/translate", "/v1/extract-terms"])
def test_body_limits_for_declared_and_streamed_payloads(harness: Harness, path: str) -> None:
    settings = CloudSettings(max_body_size=64)
    token, _ = harness.issue()
    with TestClient(create_app(settings, harness.services)) as client:
        for body in (b"x" * 100, iter((b"x" * 40, b"x" * 60))):
            response = client.post(
                path, content=body, headers={**headers(token), "Content-Type": "application/json"}
            )
            assert response.status_code == 413
            assert response.json()["code"] == "payload_too_large"
            assert response.headers["Cache-Control"] == "no-store"
            assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert not harness.sdk.calls
    assert not harness.db.data["translation_cache"]


def test_openapi_routes_disabled_and_security_headers_applied(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue()
    for doc_path in ("/docs", "/redoc", "/openapi.json"):
        doc_resp = http.get(doc_path)
        assert doc_resp.status_code == 404
        assert doc_resp.headers["Cache-Control"] == "no-store"
        assert doc_resp.headers["X-Content-Type-Options"] == "nosniff"
        assert doc_resp.headers["Referrer-Policy"] == "no-referrer"

    ok_resp = http.get("/v1/me", headers=headers(token))
    assert ok_resp.status_code == 200
    assert ok_resp.headers["Cache-Control"] == "no-store"
    assert ok_resp.headers["X-Content-Type-Options"] == "nosniff"
    assert ok_resp.headers["Referrer-Policy"] == "no-referrer"

    unauth = http.get("/v1/me")
    assert unauth.status_code == 401
    assert unauth.headers["Cache-Control"] == "no-store"


def test_bad_request_is_redacted(harness: Harness, http: TestClient) -> None:
    token, _ = harness.issue()
    response = http.post("/v1/translate", json={"private": "Sensitive"}, headers=headers(token))
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "Sensitive" not in response.text
    assert not harness.sdk.calls


@pytest.mark.parametrize(
    "changes",
    [
        {"style_context": "\ud800"},
        {"segments": [{"index": 3, "text": "\ud800"}]},
    ],
)
def test_lone_surrogates_are_rejected(
    harness: Harness, http: TestClient, changes: dict[str, object]
) -> None:
    token, _ = harness.issue()
    response = http.post(
        "/v1/translate",
        content=json.dumps(DEFAULT_REQUEST | changes),
        headers={**headers(token), "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert not harness.sdk.calls


def test_case_insensitive_echo_and_abnormal_expansion_bypass_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue()
    harness.sdk.queue.extend(
        [
            output((3, "SOURCE")),
            json.dumps(
                {
                    "segments": [
                        {
                            "index": 3,
                            "text": "Translated",
                            "notes": [{"kind": "grammar", "text": "Details about sOuRcE"}],
                        }
                    ]
                }
            ),
            output((3, "Injected " + "Z" * 300)),
        ]
    )
    for options in ({}, {"include_notes": True}, {}):
        response = http.post(
            "/v1/translate", json=DEFAULT_REQUEST | options, headers=headers(token)
        )
        assert response.status_code == 200
    assert not harness.db.data["translation_cache"]


def test_notes_with_context_before_never_write_to_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    first, _ = harness.issue()
    second, _ = harness.issue()
    # Model translates/paraphrases private context into Ukrainian without echoing English text.
    harness.sdk.queue.extend(
        [
            json.dumps(
                {
                    "segments": [
                        {
                            "index": 0,
                            "text": "Він погодився.",
                            "notes": [
                                {
                                    "kind": "grammar",
                                    "text": "Займенник стосується Івана Петренка з контракту.",
                                }
                            ],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "segments": [
                        {
                            "index": 0,
                            "text": "Він погодився.",
                            "notes": [{"kind": "grammar", "text": "Загальне зауваження."}],
                        }
                    ]
                }
            ),
        ]
    )
    shared_segment = {"index": 0, "text": "He agreed."}
    first_resp = http.post(
        "/v1/translate",
        headers=headers(first),
        json={
            "target_lang": "UK",
            "include_notes": True,
            "context_before": ["Confidential contract for Ivan Petrenko"],
            "segments": [shared_segment],
        },
    )
    assert first_resp.status_code == 200
    assert not harness.db.data["translation_cache"]

    second_resp = http.post(
        "/v1/translate",
        headers=headers(second),
        json={"target_lang": "UK", "include_notes": True, "segments": [shared_segment]},
    )
    assert second_resp.status_code == 200
    assert second_resp.headers["X-Cloud-Cache"] == "miss"
    assert "Петренк" not in second_resp.text
    assert len(harness.db.data["translation_cache"]) == 1


@pytest.mark.parametrize(
    "private",
    [independent_paragraph("A neighbouring segment").strip(), "Private glossary target"],
)
def test_mixed_batch_echo_without_context_does_not_leak_to_another_token(
    harness: Harness, http: TestClient, private: str
) -> None:
    first, _ = harness.issue()
    second, _ = harness.issue()
    harness.sdk.queue.extend(
        [
            output((1, "Previous translation")),
            json.dumps(
                {
                    "segments": [
                        {
                            "index": 3,
                            "text": "Initial translation",
                            "notes": [{"kind": "grammar", "text": f"Details about {private}"}],
                        },
                        {"index": 4, "text": "Private glossary target"},
                    ]
                }
            ),
            output((3, "Independent translation")),
        ]
    )
    cached_segment = {"index": 1, "text": independent_paragraph("Geology").strip()}
    anchor = {"index": 3, "text": independent_paragraph("Shared anchor").strip()}
    options = {"target_lang": "UK", "include_notes": True}
    warm = http.post(
        "/v1/translate", headers=headers(first), json={**options, "segments": [cached_segment]}
    )
    assert warm.status_code == 200
    payload = {
        **options,
        "segments": [
            anchor,
            {"index": 4, "text": independent_paragraph("A neighbouring segment").strip()},
            cached_segment,
        ],
        "glossary": [
            {"source_term": "neighbouring segment", "target_term": "Private glossary target"}
        ],
    }
    initial = http.post("/v1/translate", headers=headers(first), json=payload)
    assert initial.status_code == 200
    assert initial.headers["X-Cloud-Cache"] == "mixed"
    assert private in initial.json()["segments"][0]["notes"][0]["text"]
    assert len(harness.db.data["translation_cache"]) == 2
    response = http.post(
        "/v1/translate", headers=headers(second), json={**options, "segments": [anchor]}
    )
    assert response.status_code == 200
    assert response.headers["X-Cloud-Cache"] == "miss"
    assert response.json()["segments"][0]["text"] == "Independent translation"
    assert private not in response.text


@pytest.mark.parametrize(
    "short,translation", [("I", "Розділ I"), ("1", "Число 1"), ("Kant", "Kant")]
)
def test_short_private_inputs_do_not_drop_shared_batch(
    harness: Harness, http: TestClient, short: str, translation: str
) -> None:
    token, _ = harness.issue()
    options = {
        "target_lang": "UK",
        "segments": [
            {"index": 2, "text": short},
            {"index": 3, "text": independent_paragraph("Architecture").strip()},
        ],
        "glossary": [{"source_term": "Kant", "target_term": "Kant"}] if short == "Kant" else [],
    }
    harness.sdk.queue.append(output((2, translation), (3, f"Illustration of {short} 1")))
    assert http.post("/v1/translate", headers=headers(token), json=options).status_code == 200
    again = http.post("/v1/translate", headers=headers(token), json=options)
    assert again.headers["X-Cloud-Cache"] == "hit"
    assert all(segment["cached"] for segment in again.json()["segments"])


def test_context_dependent_segments_ignore_warm_shared_cache(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue()
    payload = {"target_lang": "UK", "segments": [{"index": 3, "text": "I was ready."}]}
    harness.sdk.queue.extend(
        [output((3, "Я готовий.")), output((3, "Я була готова.")), output((3, "Я був готовий."))]
    )
    first = http.post("/v1/translate", headers=headers(token), json=payload)
    assert first.status_code == 200
    for context, expected in (
        ("Elena spoke.", "Я була готова."),
        ("Maksym spoke.", "Я був готовий."),
    ):
        result = http.post(
            "/v1/translate", headers=headers(token), json=payload | {"context_before": [context]}
        )
        assert result.headers["X-Cloud-Cache"] == "miss"
        assert result.json()["segments"][0]["text"] == expected
    assert len(harness.db.data["translation_cache"]) == 1


@pytest.mark.parametrize("notes", [False, True])
def test_partial_hits_preserve_context_and_bridge_and_meter_dispatched_text(
    harness: Harness, http: TestClient, notes: bool
) -> None:
    token, key = harness.issue()
    texts = [
        independent_paragraph(topic).strip()
        for topic in ("Maritime", "Railway", "Municipal", "Factory", "Medical")
    ]
    indexes = [5, 4, 3, 8, 2]  # Request order need not match index order.
    segments = [{"index": index, "text": text} for index, text in zip(indexes, texts, strict=True)]
    opts = {"target_lang": "UK", "include_notes": notes}
    harness.sdk.queue.append(output(*[(index, "Qualified translation") for index in (5, 4, 8)]))
    warm = http.post(
        "/v1/translate",
        headers=headers(token),
        json=opts | {"segments": [segments[i] for i in (0, 1, 3)]},
    )
    assert warm.status_code == 200
    before = harness.services.tokens.inspect(key)[1][0]

    # A bridge echo disqualifies an otherwise shareable translation.
    harness.sdk.queue.append(output((3, f"We saw {texts[3]} here"), (2, "Qualified translation")))
    result = http.post(
        "/v1/translate",
        headers=headers(token),
        json=opts
        | {
            "segments": segments,
            "context_before": [] if notes else ["Stale external context"],
        },
    )
    assert result.headers["X-Cloud-Cache"] == "mixed"
    assert [segment["cached"] for segment in result.json()["segments"]] == [
        True,
        True,
        False,
        True,
        False,
    ]
    prompt = json.loads(str(harness.sdk.calls[-1]["input"]))
    assert prompt["context_before"] == texts[:2]
    assert prompt["bridge_segments"] == [segments[3]]
    assert prompt["segment_order"] == [3, 8, 2]
    assert [segment["index"] for segment in prompt["segments"]] == [3, 2]
    assert harness.services.tokens.inspect(key)[1][0] - before == sum(map(utf16_len, texts))
    assert len(harness.db.data["translation_cache"]) == (3 if notes else 4)


def test_cloud_cache_epoch_is_advertised_without_breaking_legacy_me(
    harness: Harness, http: TestClient
) -> None:
    token, _ = harness.issue()
    models = (harness.settings.model_standard, harness.settings.model_deep)
    expected = sha256("\0".join((PROMPT_SCHEMA_VERSION, *models)).encode()).hexdigest()[:12]
    legacy = http.get("/v1/me", headers=headers(token))
    assert "cache_epoch" not in legacy.json()
    assert legacy.headers[CLOUD_CACHE_EPOCH_HEADER] == expected
    account = http.get("/v1/me", headers=headers(token) | {CLOUD_CACHE_EPOCH_HEADER: "1"})
    assert account.json()["cache_epoch"] == expected
    harness.sdk.queue.append(output((3, "Translated")))
    for cache in ("miss", "hit"):
        result = http.post("/v1/translate", headers=headers(token), json=DEFAULT_REQUEST)
        assert result.headers[CLOUD_CACHE_EPOCH_HEADER] == expected
        assert result.headers["X-Cloud-Cache"] == cache


def test_cache_faults_are_safe_misses(
    harness: Harness, http: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    token, _ = harness.issue()
    harness.db.read_errors.add("translation_cache")
    harness.db.write_errors.add("translation_cache")
    harness.sdk.queue.extend([output((3, "Translation")), output((3, "Fresh"))])
    response = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert response.status_code == 200
    assert not harness.db.data["translation_cache"]
    harness.db.read_errors.clear()
    harness.db.write_errors.clear()
    request = TranslateRequest.model_validate(DEFAULT_REQUEST)
    key = segment_key(request, request.segments[0], harness.settings.model_standard, ())
    harness.db.data["translation_cache"][key] = {
        "translation": [],
        "expires_at": harness.clock.now + timedelta(days=1),
    }
    response = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert response.json()["segments"][0]["text"] == "Fresh"
    assert "private upstream error" not in caplog.text


def test_unconfigured_service_can_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DLX_CLOUD_TOKEN_PEPPER", raising=False)
    monkeypatch.delenv("DLX_CLOUD_GEMINI_API_KEY", raising=False)
    with TestClient(create_app(CloudSettings())) as client:
        for path in ("/health", "/healthz"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}
        assert client.get("/v1/me").status_code == 503
        assert client.get("/unknown").status_code == 404
