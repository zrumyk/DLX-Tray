"""Translate a short text with at most one DLX request."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event
from typing import TYPE_CHECKING

from dlx_tray.core import chunker
from dlx_tray.core.diagnostics import LocalCache
from dlx_tray.core.glossary_terms import (
    ChosenTerms,
    InsertedTerms,
    inserted_pairs,
    split_with_terms,
)
from dlx_tray.core.models import (
    Chunk,
    Formality,
    Language,
    PartialTranslationError,
    TranslationCancelledError,
    TranslationResult,
    translated_languages,
)
from dlx_tray.core.profiles import DLX_PROFILE
from dlx_tray.core.retry import RequestDispatch, event_sleep
from dlx_tray.services.cache import translation_key

if TYPE_CHECKING:
    from dlx_tray.core.diagnostics import DiagnosticTimeline
    from dlx_tray.providers.deeplx import DeeplxTranslator
    from dlx_tray.services.cache import TranslationCache


NO_TERMS = ChosenTerms((), Language.AUTO, Language.AUTO)


@dataclass(frozen=True, slots=True)
class SingleRequest:
    """What a request needs. It has no fallback provider and no retries."""

    translator: DeeplxTranslator
    max_units: int = chunker.DEFAULT_MAX_UNITS
    delay: float = 0.0
    cache: TranslationCache | None = None
    diagnostics: DiagnosticTimeline | None = None

    def fits(self, text: str, terms: ChosenTerms = NO_TERMS) -> bool:
        """Whether the whole text fits one request, even if nothing is cached."""
        parts: dict[str, str] = {}
        for paragraph in chunker.paragraphs(text):
            chunks, inserted = split_with_terms(paragraph.text, self.max_units, terms)
            for chunk in chunks:
                if chunk.translatable:
                    item = inserted.get(chunk.text)
                    parts[chunk.text] = chunk.text if item is None else item.text
        return (
            len(parts) <= DLX_PROFILE.max_segments
            and sum(map(chunker.utf16_len, parts.values())) <= DLX_PROFILE.max_units
        )

    def translate(
        self,
        text: str,
        source: Language,
        target: Language,
        formality: Formality,
        cancel: Event,
        terms: ChosenTerms = NO_TERMS,
    ) -> TranslationResult:
        """Translate what the cache lacks. A sent request finishes even after a cancellation.

        The terms must be made for a fixed source language. Another detected language would need
        a second request.
        """
        keys: dict[str, bytes] = {}
        inserted: dict[str, InsertedTerms] = {}
        segments = chunker.paragraphs(text)
        known: dict[str, TranslationResult] = {}
        missing: dict[str, list[Chunk]] = {}
        for segment in segments:
            content = segment.text
            if not content.strip() or content in known or content in missing:
                continue
            chunks, items = split_with_terms(content, self.max_units, terms)
            # DLX ignores the formality, but the key must match the one of a translation job.
            keys[content] = translation_key(
                self.translator.name,
                source,
                target,
                formality,
                content,
                inserted_terms=inserted_pairs(chunks, items),
            )
            hit = self.cache.lookup(keys[content], self.translator.name) if self.cache else None
            if self.cache is not None and self.diagnostics is not None:
                self.diagnostics.append(LocalCache(hit is not None))
            if hit is not None:
                known[content] = hit
            else:
                missing[content] = chunks
                inserted.update(items)

        # Send a repeated part only once.
        parts = list(
            dict.fromkeys(
                chunk.text for chunks in missing.values() for chunk in chunks if chunk.translatable
            )
        )
        answers = dict(
            zip(parts, self._request(parts, source, target, cancel, inserted), strict=True)
        )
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
                self.cache.store(keys[content], result)

        return TranslationResult(
            "".join(
                (known[segment.text].text if segment.text.strip() else segment.text)
                + segment.separator
                for segment in segments
            ),
            next((item.detected_source for item in known.values() if item.detected_source), None),
            self.translator.name,
            translated_from=translated_languages(known.items()),
        )

    def _request(
        self,
        parts: list[str],
        source: Language,
        target: Language,
        cancel: Event,
        inserted: dict[str, InsertedTerms],
    ) -> list[TranslationResult]:
        if cancel.is_set():
            raise TranslationCancelledError("cancelled before the request")
        try:
            return self.translator.translate(
                parts,
                source,
                target,
                dispatch=RequestDispatch(cancel, self.delay, 1, event_sleep),
                inserted=inserted,
            )
        except PartialTranslationError as partial:
            raise partial.take_error() from None
