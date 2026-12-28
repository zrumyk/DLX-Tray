"""Domain value objects and the translation error hierarchy."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


class Language(StrEnum):
    """DeepL language codes. ``AUTO`` means "detect the source language"."""

    AUTO = "auto"
    AR = "AR"
    BG = "BG"
    CS = "CS"
    DA = "DA"
    DE = "DE"
    EL = "EL"
    EN = "EN"
    EN_GB = "EN-GB"
    EN_US = "EN-US"
    ES = "ES"
    ET = "ET"
    FI = "FI"
    FR = "FR"
    HU = "HU"
    ID = "ID"
    IT = "IT"
    JA = "JA"
    KO = "KO"
    LT = "LT"
    LV = "LV"
    NB = "NB"
    NL = "NL"
    PL = "PL"
    PT = "PT"
    PT_BR = "PT-BR"
    PT_PT = "PT-PT"
    RO = "RO"
    RU = "RU"
    SK = "SK"
    SL = "SL"
    SV = "SV"
    TR = "TR"
    UK = "UK"
    ZH = "ZH"
    ZH_HANS = "ZH-HANS"
    ZH_HANT = "ZH-HANT"

    @classmethod
    def from_code(cls, code: str) -> Language:
        """Parse a code case-insensitively (``"en-us"``, ``"EN_US"``, ``"Auto"``).

        Raises ``ValueError`` for unknown codes.
        """
        normalized = code.strip().replace("_", "-")
        if normalized.lower() == cls.AUTO.value:
            return cls.AUTO
        return cls(normalized.upper())

    @property
    def is_regional(self) -> bool:
        """A regional variant (``EN-GB``, ``PT-BR``, ``ZH-HANT``...), valid only as a target."""
        return "-" in self.value

    @property
    def base(self) -> Language:
        """The language without its region."""
        return Language(self.value.partition("-")[0])

    @property
    def can_be_source(self) -> bool:
        return not self.is_regional

    @property
    def can_be_target(self) -> bool:
        return self is not Language.AUTO


class Formality(StrEnum):
    """DeepL formality levels. Only the official API supports them; DLX ignores formality."""

    DEFAULT = "default"
    MORE = "more"
    LESS = "less"
    PREFER_MORE = "prefer_more"
    PREFER_LESS = "prefer_less"


class StylisticRegister(StrEnum):
    NEUTRAL = "neutral"
    LITERARY = "literary"
    ACADEMIC = "academic"
    JOURNALISTIC = "journalistic"
    OFFICIAL = "official"
    LITERAL = "literal"


class AnalysisTier(StrEnum):
    STANDARD = "standard"
    DEEP = "deep"


class NoteKind(StrEnum):
    ALTERNATIVE = "alternative"
    IDIOM = "idiom"
    GRAMMAR = "grammar"


@dataclass(frozen=True, slots=True)
class PhilologicalNote:
    kind: NoteKind
    text: str


@dataclass(frozen=True, slots=True)
class GlossaryEntry:
    source_term: str
    target_term: str
    priority: int = 0
    pos: str | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class TermGlossary:
    """A glossary that the user chose for a pair of languages. AUTO stands for any source."""

    source: Language
    target: Language
    entries: tuple[GlossaryEntry, ...]


@dataclass(frozen=True, slots=True)
class MissingTerm:
    """A glossary term of the source whose translation is not in the result."""

    source_term: str
    target_term: str


@dataclass(frozen=True, slots=True)
class SegmentAnnotation:
    """Philology details and segment starts in the displayed source and result."""

    source_start: int
    target_start: int
    providers: tuple[str, ...]
    glossary: tuple[GlossaryEntry, ...]
    notes: tuple[PhilologicalNote, ...]


@dataclass(frozen=True, slots=True)
class TranslationAnnotations:
    register: StylisticRegister
    segments: tuple[SegmentAnnotation, ...]


MAX_DOCUMENT_BRIEF_CHARS = 600


def normalize_document_brief(brief: str) -> str:
    brief = " ".join(brief.split())
    if len(brief) > MAX_DOCUMENT_BRIEF_CHARS:
        raise ValueError("document brief must contain at most 600 characters")
    return brief


@dataclass(frozen=True, slots=True)
class TranslationOptions:
    analysis_tier: AnalysisTier = AnalysisTier.STANDARD
    register: StylisticRegister = StylisticRegister.NEUTRAL
    style_context: str = ""
    glossary: tuple[GlossaryEntry, ...] = ()
    include_notes: bool = False
    document_glossary: tuple[GlossaryEntry, ...] = ()
    document_brief: str = ""
    hyperlink_markup: bool = False
    editorial_check: bool = False
    # For DLX and the official API. The glossary of the AI mode is above.
    term_glossaries: tuple[TermGlossary, ...] = ()

    def __post_init__(self) -> None:
        style_context = " ".join(self.style_context.split())
        if len(style_context) > 200:
            raise ValueError("style context must contain at most 200 characters")
        object.__setattr__(self, "style_context", style_context)
        object.__setattr__(self, "document_brief", normalize_document_brief(self.document_brief))


DEFAULT_TRANSLATION_OPTIONS = TranslationOptions()


@dataclass(frozen=True, slots=True)
class IndexedSegment:
    index: int
    text: str
    hyperlink_markup: bool = False


@dataclass(frozen=True, slots=True)
class ContextBlock:
    segments: tuple[IndexedSegment, ...]
    context_before: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Chunk:
    """One piece of a split text.

    ``text`` is what gets translated (no leading or trailing whitespace; empty for a
    whitespace-only piece). ``separator`` is the whitespace that followed it in the original
    text and is re-attached verbatim by ``chunker.join``.
    """

    text: str
    separator: str
    index: int

    @property
    def translatable(self) -> bool:
        """Whether the chunk has text worth sending to a provider."""
        return bool(self.text)


@dataclass(frozen=True, slots=True)
class TranslationResult:
    """A provider's answer for one text."""

    text: str
    detected_source: Language | None
    provider: str
    notes: tuple[PhilologicalNote, ...] = ()
    ai_cache_epoch: str | None = None
    # Whether DLX got the text with glossary terms in it.
    has_terms: bool = False
    # The languages of the parts that the answer changed.
    translated_from: frozenset[Language] = field(default=frozenset(), compare=False)


def translated_languages(parts: Iterable[tuple[str, TranslationResult]]) -> frozenset[Language]:
    """The detected languages of the parts whose translation differs from the source."""
    return frozenset(
        result.detected_source
        for source, result in parts
        if result.detected_source is not None and result.text.split() != source.split()
    )


@dataclass(frozen=True, slots=True)
class IndexedResult:
    index: int
    result: TranslationResult


@dataclass(frozen=True, slots=True)
class RequestReport:
    """What one request to an AI service does and costs. It names no text."""

    id: int
    plan: Literal["free", "paid"]
    # A lost request got no usable answer and may be billed. A refused one is free.
    state: Literal["sent", "answered", "lost", "refused"]
    usd: float = 0.0
    # Whether the cost comes from the counts of the service and not from an estimate.
    exact: bool = True
    # After how many silent seconds the paid key is asked instead of a free one.
    gives_way_after: float | None = None


@dataclass(frozen=True, slots=True)
class PriceRange:
    """What requests cost with the paid key: usually, and what the spend limit counts with."""

    usual: float
    guarded: float

    def __add__(self, other: PriceRange) -> PriceRange:
        return PriceRange(self.usual + other.usual, self.guarded + other.guarded)


class TranslationError(Exception):
    """Base class for every translation failure."""


class RateLimitedError(TranslationError):
    """The provider refused the request because of rate limiting (HTTP 429)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class FreeLimitPause(RateLimitedError):  # noqa: N818
    """Nothing failed. The free Gemini key may be used again after ``retry_after`` seconds."""


class LocalCooldownError(RateLimitedError):
    """Tray deferred the request because its provider cooldown is still active."""


class ProviderUnavailableError(TranslationError):
    """The provider is unreachable or failed upstream (connection error, HTTP 503)."""


class GeminiOfflineError(ProviderUnavailableError):
    """A request to Gemini never left, so the other key would not get through either."""


class BlankTranslationError(ProviderUnavailableError):
    """The provider answered a nonblank text with a blank translation."""


class TextTooLongError(TranslationError):
    """The request exceeded the provider's length limit (HTTP 413). Indicates a chunker bug."""


class AuthError(TranslationError):
    """The provider reported an authentication failure."""


class CloudAuthError(AuthError):
    """Google rejected the Gemini key."""

    def __init__(self, message: str = "", *, free: bool | None = None) -> None:
        super().__init__(message)
        # Which of the two keys it was, if that is known.
        self.free = free


class CloudQuotaExceededError(TranslationError):
    """The Gemini key cannot be used for now."""


class GeminiDailyLimitError(CloudQuotaExceededError):
    """The Gemini key has no requests left for today."""

    def __init__(self, message: str, resets_at: float | None = None) -> None:
        super().__init__(message)
        # In seconds since 1970.
        self.resets_at = resets_at


class OwnSpendLimitError(CloudQuotaExceededError):
    """The next request could cost more than the user allows."""

    def __init__(self, message: str = "", *, monthly: bool = False) -> None:
        super().__init__(message)
        # The limit of the month, or else the one of the day.
        self.monthly = monthly


class GeminiUsageError(TranslationError):
    """The use of a Gemini key could not be recorded, so nothing was sent."""


class GeminiSpendingLimitError(CloudQuotaExceededError):
    """The Google project has reached its spend cap or has no credit left."""


class UnansweredRequestError(TranslationError):
    """A sent request got no answer. It may have been billed, so it is not sent again by itself."""

    def __init__(self, message: str = "", *, free: bool = False) -> None:
        super().__init__(message)
        # A request with the free key costs nothing.
        self.free = free


class CloudEditorialCheckError(TranslationError):
    """The optional editorial check failed after the translation."""


class DlxAuthError(AuthError):
    """DLX returned HTTP 401."""


class DlxForbiddenError(TranslationError):
    """DLX returned HTTP 403, which may have originated upstream."""


class TranslationCancelledError(Exception):
    """The user cancelled the operation. Not a ``TranslationError``: cancelling is no failure."""


type TranslationFailure = TranslationError | TranslationCancelledError


class PartialTranslationError(TranslationError):
    """Some texts of a request were translated before an error stopped the others.

    ``results`` matches the request by position, with None for each missing translation.
    """

    def __init__(
        self, results: Sequence[TranslationResult | None], error: TranslationFailure
    ) -> None:
        super().__init__("only part of the request was translated")
        self.results = tuple(results)
        self._error: TranslationFailure | None = error

    def take_error(self) -> TranslationFailure:
        """Hand over the error once. Keeping it here would form a cycle when it is raised."""
        error, self._error = self._error, None
        assert error is not None
        return error
