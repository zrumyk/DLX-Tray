"""Anonymous segment cache shared by authorized callers."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING

from google.api_core.exceptions import GoogleAPIError
from pydantic import ValidationError

from dlx_tray.contracts.cloud_v1 import TranslatedSegment, TranslateRequest
from dlx_tray.core.models import AnalysisTier

from .auth import utc_now

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from google.cloud.firestore import Client

    from dlx_tray.contracts.cloud_v1 import SourceSegment
    from dlx_tray.contracts.glossary_match import MatchedTerm

PROMPT_SCHEMA_VERSION = "v4"
LOGGER = logging.getLogger(__name__)


def cache_epoch(model_standard: str, model_deep: str) -> str:
    return sha256(f"{PROMPT_SCHEMA_VERSION}\0{model_standard}\0{model_deep}".encode()).hexdigest()[
        :12
    ]


def style_context(request: TranslateRequest) -> str:
    return request.style_context.strip()


def segment_key(
    request: TranslateRequest,
    segment: SourceSegment,
    model: str,
    glossary: tuple[MatchedTerm, ...],
) -> str:
    hasher = sha256()
    for value in (
        PROMPT_SCHEMA_VERSION,
        model,
        request.analysis_tier,
        request.source_lang,
        request.target_lang,
        request.stylistic_register,
        style_context(request),
        request.document_brief,
        json.dumps(glossary, ensure_ascii=False),
        str(request.include_notes),
        segment.text,
    ):
        data = value.encode("utf-8")
        hasher.update(len(data).to_bytes(8, "big"))
        hasher.update(data)
    return hasher.hexdigest()


class SegmentCache:
    def __init__(self, db: Client, ttl_days: int, *, now: Callable[[], datetime] = utc_now) -> None:
        self._db = db
        self._collection = db.collection("translation_cache")
        self._lifetime = timedelta(days=ttl_days)
        self._now = now

    def _parse_entry(
        self, data: dict[str, object] | None, index: int, now: datetime
    ) -> TranslatedSegment | None:
        if data is None:
            return None
        expires = data.get("expires_at")
        if not isinstance(expires, datetime) or expires.tzinfo is None or expires <= now:
            return None
        try:
            return TranslatedSegment.model_validate(
                {
                    "index": index,
                    "text": data.get("translation"),
                    "detected_source": data.get("detected_source"),
                    "notes": data.get("notes") or [],
                    "cached": True,
                }
            )
        except ValidationError:
            LOGGER.warning("Invalid segment cache entry")
            return None

    def get_many(self, keys_by_index: Mapping[int, str]) -> dict[int, TranslatedSegment]:
        if not keys_by_index:
            return {}
        unique_refs = [
            self._collection.document(key) for key in dict.fromkeys(keys_by_index.values())
        ]
        try:
            snapshots = {
                snapshot.id: snapshot.to_dict() for snapshot in self._db.get_all(unique_refs)
            }
        except GoogleAPIError:
            LOGGER.warning("Segment cache read failed")
            return {}
        now = self._now()
        hits: dict[int, TranslatedSegment] = {}
        for index, key in keys_by_index.items():
            segment = self._parse_entry(snapshots.get(key), index, now)
            if segment is not None:
                hits[index] = segment
        return hits

    def get(self, key: str, index: int) -> TranslatedSegment | None:
        return self.get_many({index: key}).get(index)

    def put(
        self,
        key: str,
        result: TranslatedSegment,
        source_text: str,
        tier: AnalysisTier,
        private_inputs: Iterable[str],
        *,
        identity_term: bool = False,
    ) -> None:
        # A model may echo prompt inputs or expand short segments under prompt injection.
        output = [result.text, *(note.text for note in result.notes)]
        folded_outputs = [field.strip().casefold() for field in output]
        source = source_text.strip().casefold()
        if not identity_term and source in folded_outputs:
            return
        # Notes may quote their own source even when the translation never echoes it.
        if not identity_term and any(
            re.search(rf"(?<!\w){re.escape(source)}(?!\w)", note) for note in folded_outputs[1:]
        ):
            return
        folded_inputs = [
            value.strip().casefold() for value in private_inputs if len(value.strip()) >= 16
        ]
        if not identity_term and len(source_text.strip()) >= 16:
            folded_inputs.append(source)
        if any(value in field for value in folded_inputs for field in folded_outputs):
            return
        if len(result.text) > max(len(source_text) * 6, len(source_text) + 256):
            return
        now = self._now()
        try:
            self._collection.document(key).set(
                {
                    "translation": result.text,
                    "detected_source": (
                        result.detected_source.value if result.detected_source is not None else None
                    ),
                    "notes": [note.model_dump(mode="json") for note in result.notes],
                    "model_tier": tier.value,
                    "created_at": now,
                    "expires_at": now + self._lifetime,
                }
            )
        except GoogleAPIError:
            LOGGER.warning("Segment cache write failed")
