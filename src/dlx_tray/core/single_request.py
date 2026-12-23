"""Translate a short text with at most one DLX request."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event
from typing import TYPE_CHECKING

from dlx_tray.core import chunker
from dlx_tray.core.diagnostics import LocalCache
from dlx_tray.core.models import (
    Chunk,
    Formality,
    Language,
    PartialTranslationError,
    TranslationCancelledError,
    TranslationResult,
)
from dlx_tray.core.profiles import DLX_PROFILE
from dlx_tray.core.retry import RequestDispatch, event_sleep
from dlx_tray.services.cache import translation_key

if TYPE_CHECKING:
    from dlx_tray.core.diagnostics import DiagnosticTimeline
    from dlx_tray.providers.deeplx import DeeplxTranslator
    from dlx_tray.services.cache import TranslationCache


@dataclass(frozen=True, slots=True)
class SingleRequest:
    """What a request needs. It has no fallback provider and no retries."""

    translator: DeeplxTranslator
    max_units: int = chunker.DEFAULT_MAX_UNITS
    delay: float = 0.0
    cache: TranslationCache | None = None
    diagnostics: DiagnosticTimeline | None = None

    def fits(self, text: str) -> bool:
        """Whether the whole text fits one request, even if nothing is cached."""
        parts = {
            chunk.text
            for paragraph in chunker.paragraphs(text)
            for chunk in chunker.split_segment(paragraph.text, self.max_units)
            if chunk.translatable
        }
        return (
            len(parts) <= DLX_PROFILE.max_segments
            and sum(map(chunker.utf16_len, parts)) <= DLX_PROFILE.max_units
        )

    def translate(
        self,
        text: str,
        source: Language,
        target: Language,
        formality: Formality,
        cancel: Event,
    ) -> TranslationResult:
        """Translate what the cache lacks. A sent request finishes even after a cancellation."""

        def key(segment: str) -> bytes:
            # DLX ignores the formality, but the key must match the one of a translation job.
            return translation_key(self.translator.name, source, target, formality, segment)

        segments = chunker.paragraphs(text)
        known: dict[str, TranslationResult] = {}
        missing: dict[str, list[Chunk]] = {}
        for segment in segments:
            content = segment.text
            if not content.strip() or content in known or content in missing:
                continue
            hit = self.cache.lookup(key(content), self.translator.name) if self.cache else None
            if self.cache is not None and self.diagnostics is not None:
                self.diagnostics.append(LocalCache(hit is not None))
            if hit is not None:
                known[content] = hit
            else:
                missing[content] = chunker.split_segment(content, self.max_units)

        # Send a repeated part only once.
        parts = list(
            dict.fromkeys(
                chunk.text for chunks in missing.values() for chunk in chunks if chunk.translatable
            )
        )
        answers = dict(zip(parts, self._request(parts, source, target, cancel), strict=True))
        for content, chunks in missing.items():
            used = [answers[chunk.text] for chunk in chunks if chunk.translatable]
            result = TranslationResult(
                "".join(
                    (answers[chunk.text].text if chunk.translatable else "") + chunk.separator
                    for chunk in chunks
                ),
                next((item.detected_source for item in used if item.detected_source), None),
                self.translator.name,
            )
            known[content] = result
            if self.cache is not None:
                self.cache.store(key(content), result)

        return TranslationResult(
            "".join(
                (known[segment.text].text if segment.text.strip() else segment.text)
                + segment.separator
                for segment in segments
            ),
            next((item.detected_source for item in known.values() if item.detected_source), None),
            self.translator.name,
        )

    def _request(
        self, parts: list[str], source: Language, target: Language, cancel: Event
    ) -> list[TranslationResult]:
        if cancel.is_set():
            raise TranslationCancelledError("cancelled before the request")
        try:
            return self.translator.translate(
                parts, source, target, dispatch=RequestDispatch(cancel, self.delay, 1, event_sleep)
            )
        except PartialTranslationError as partial:
            raise partial.take_error() from None
