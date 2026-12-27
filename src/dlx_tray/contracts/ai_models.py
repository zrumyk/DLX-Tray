"""Pydantic models for the requests to Gemini and its answers.

The names and the order of the fields are a part of each request, so a change needs a new prompt
version.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, ClassVar, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from dlx_tray.contracts.glossary_match import (
    MAX_BLOCK_TERMS,
    MAX_GLOSSARY_NOTE_CHARS,
    MAX_GLOSSARY_POS_CHARS,
    GlossaryPair,
    glossary_sense,
)
from dlx_tray.contracts.hyperlinks import (
    contains_hyperlink_markup,
    hyperlink_ids,
    plain_hyperlink_text,
    strip_model_hyperlink_tags,
    strip_residual_hyperlinks,
)
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import (
    MAX_DOCUMENT_BRIEF_CHARS,
    AnalysisTier,
    Language,
    NoteKind,
    StylisticRegister,
    normalize_document_brief,
)
from dlx_tray.core.profiles import PROVIDER_LIMITS, ThinkingLevel

EXTRACT_TERMS_MAX_UNITS = 45_000
EXTRACT_TERMS_LEGACY_MAX_UNITS = 60_000
EXTRACT_TERMS_MAX_SEGMENTS = 2_000
MAX_SOURCE_TERM_CHARS = 250
MAX_TARGET_TERM_CHARS = 500
MAX_TERM_CATEGORY_CHARS = 80
MAX_TERM_NOTE_CHARS = 500
MAX_EXTRACTED_TERMS = 200
MAX_NOTE_CHARS = 1_000
MAX_SEGMENT_NOTES = 12


def _unicode_text(text: str) -> str:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("text must be valid Unicode") from None
    return text


def _nonblank(text: str) -> str:
    if not text.strip():
        raise ValueError("text must not be blank")
    return _unicode_text(text)


type Nonblank = Annotated[str, AfterValidator(_nonblank)]
type DocumentBrief = Annotated[
    str,
    Field(max_length=MAX_DOCUMENT_BRIEF_CHARS),
    AfterValidator(_unicode_text),
    AfterValidator(normalize_document_brief),
]
type Count = Annotated[int, Field(strict=True, ge=0)]
DEFAULT_AI_CACHE_EPOCH = "v2"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, serialize_by_alias=True)


class SourceSegment(StrictModel):
    index: Count
    text: Nonblank
    hyperlink_markup: bool = Field(default=False, exclude_if=lambda enabled: not enabled)

    @model_validator(mode="after")
    def _valid_markup(self) -> Self:
        if self.hyperlink_markup and not hyperlink_ids(self.text):
            raise ValueError("invalid hyperlink placeholders")
        return self

    @property
    def visible_text(self) -> str:
        return plain_hyperlink_text(self.text) if self.hyperlink_markup else self.text


class GlossaryTerm(StrictModel):
    source_term: Annotated[str, Field(max_length=MAX_SOURCE_TERM_CHARS), AfterValidator(_nonblank)]
    target_term: Annotated[str, Field(max_length=MAX_TARGET_TERM_CHARS), AfterValidator(_nonblank)]
    priority: Annotated[int, Field(strict=True)] = 0
    pos: (
        Annotated[str, Field(max_length=MAX_GLOSSARY_POS_CHARS), AfterValidator(_unicode_text)]
        | None
    ) = None
    note: (
        Annotated[str, Field(max_length=MAX_GLOSSARY_NOTE_CHARS), AfterValidator(_unicode_text)]
        | None
    ) = None

    @property
    def notes(self) -> str | None:
        return self.note

    @classmethod
    def from_entry(cls, entry: GlossaryPair) -> Self:
        pos, note = glossary_sense(entry)
        return cls(
            source_term=entry.source_term,
            target_term=entry.target_term,
            priority=entry.priority,
            pos=pos or None,
            note=note or None,
        )


class Note(StrictModel):
    kind: NoteKind
    text: Annotated[str, Field(max_length=MAX_NOTE_CHARS), AfterValidator(_nonblank)]


class _SourceRequest(StrictModel):
    source_lang: Language = Language.AUTO
    target_lang: Language

    @model_validator(mode="after")
    def _valid_languages(self) -> Self:
        if not self.source_lang.can_be_source or not self.target_lang.can_be_target:
            raise ValueError("invalid source or target language")
        return self


def _validate_indexes(segments: Sequence[SourceSegment | TranslatedSegment]) -> None:
    if len({segment.index for segment in segments}) != len(segments):
        raise ValueError("segment indexes must be unique")


class TranslateRequest(_SourceRequest):
    segments: list[SourceSegment] = Field(min_length=1, max_length=25)
    stylistic_register: StylisticRegister = Field(StylisticRegister.NEUTRAL, alias="register")
    style_context: Annotated[str, Field(max_length=200), AfterValidator(_unicode_text)] = ""
    document_brief: DocumentBrief = Field(default="", exclude_if=lambda brief: not brief)
    context_before: list[Nonblank] = Field(default_factory=list, max_length=2)
    glossary: list[GlossaryTerm] = Field(default_factory=list, max_length=MAX_BLOCK_TERMS)
    include_notes: bool = False
    analysis_tier: AnalysisTier = AnalysisTier.STANDARD

    @model_validator(mode="after")
    def _validate_block(self) -> Self:
        _validate_indexes(self.segments)
        units, _, count, context_units = PROVIDER_LIMITS["cloud_ai", self.analysis_tier]
        if len(self.segments) > count or sum(utf16_len(s.text) for s in self.segments) > units:
            raise ValueError("segments exceed the analysis tier budget")
        if sum(map(utf16_len, self.context_before)) > context_units:
            raise ValueError("context_before exceeds the analysis tier budget")
        return self


class TranslatedSegment(StrictModel):
    index: Count
    text: Nonblank
    detected_source: Language | None = None
    notes: list[Note] = Field(default_factory=list, max_length=MAX_SEGMENT_NOTES)


class TranslateResponse(StrictModel):
    segments: list[TranslatedSegment] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def _unique_indexes(self) -> Self:
        _validate_indexes(self.segments)
        return self

    def clean_hyperlink_results(self, sources: Sequence[SourceSegment]) -> list[TranslatedSegment]:
        if not any(source.hyperlink_markup for source in sources):
            return self.segments
        indexed = {source.index: source for source in sources}
        cleaned = []
        for segment in self.segments:
            source = indexed[segment.index]
            if not source.hyperlink_markup and contains_hyperlink_markup(source.text):
                # A plain source may deliberately discuss literal tags.
                cleaned.append(segment)
                continue
            clean_note = (
                strip_residual_hyperlinks if source.hyperlink_markup else strip_model_hyperlink_tags
            )
            notes = [
                note.model_copy(update={"text": text})
                for note in segment.notes
                if (text := clean_note(note.text)).strip()
            ]
            text = (
                segment.text
                if source.hyperlink_markup
                else strip_model_hyperlink_tags(segment.text)
            )
            cleaned.append(segment.model_copy(update={"text": text, "notes": notes}))
        return cleaned


class PolishRequest(TranslateRequest):
    drafts: list[Nonblank] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def _validate_drafts(self) -> Self:
        if len(self.drafts) != len(self.segments) or sum(map(utf16_len, self.drafts)) > 48_000:
            raise ValueError("drafts must match source segments and fit the editorial budget")
        return self


class EditorialRepair(StrictModel):
    index: Count
    text: Nonblank
    reason: Annotated[str, Field(max_length=500), AfterValidator(_nonblank)]


class PolishResponse(StrictModel):
    repairs: list[EditorialRepair] = Field(max_length=25)

    @model_validator(mode="after")
    def _unique_repairs(self) -> Self:
        if len({repair.index for repair in self.repairs}) != len(self.repairs):
            raise ValueError("repair indexes must be unique")
        return self

    def matches(self, request: PolishRequest) -> bool:
        sources = {segment.index: segment for segment in request.segments}
        projected = any(source.hyperlink_markup for source in request.segments)
        for repair in self.repairs:
            source = sources.get(repair.index)
            if source is None:
                return False
            if source.hyperlink_markup:
                expected = hyperlink_ids(source.text)
                if not expected or hyperlink_ids(repair.text) != expected:
                    return False
            elif (
                projected
                and not contains_hyperlink_markup(source.text)
                and contains_hyperlink_markup(repair.text)
            ):
                return False
        return True


class ExtractTermsRequest(_SourceRequest):
    max_sample_units: ClassVar[int] = EXTRACT_TERMS_MAX_UNITS
    thinking_level: ThinkingLevel = Field(default="low", exclude_if=lambda level: level == "low")
    segments: list[Nonblank] = Field(min_length=1, max_length=EXTRACT_TERMS_MAX_SEGMENTS)

    @model_validator(mode="after")
    def _validate_budget(self) -> Self:
        if sum(map(utf16_len, self.segments)) > self.max_sample_units:
            raise ValueError("term extraction exceeds the UTF-16 budget")
        return self


class ExtractedTerm(StrictModel):
    source_term: Annotated[str, Field(max_length=MAX_SOURCE_TERM_CHARS), AfterValidator(_nonblank)]
    target_term: Annotated[str, Field(max_length=MAX_TARGET_TERM_CHARS), AfterValidator(_nonblank)]
    category: Annotated[str, Field(max_length=MAX_TERM_CATEGORY_CHARS), AfterValidator(_nonblank)]
    count: Annotated[int, Field(strict=True, ge=1)]
    pos: (
        Annotated[str, Field(max_length=MAX_GLOSSARY_POS_CHARS), AfterValidator(_unicode_text)]
        | None
    ) = None
    note: (
        Annotated[str, Field(max_length=MAX_TERM_NOTE_CHARS), AfterValidator(_unicode_text)] | None
    ) = None


class ExtractTermsResponse(StrictModel):
    document_brief: DocumentBrief = ""
    terms: list[ExtractedTerm] = Field(max_length=MAX_EXTRACTED_TERMS)
