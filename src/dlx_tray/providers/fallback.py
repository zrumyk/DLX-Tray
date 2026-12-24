"""Translate with an ordered chain of compatible providers."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from threading import Event, Lock
from time import monotonic

from dlx_tray.contracts.cloud_v1 import DEFAULT_CLOUD_CACHE_EPOCH
from dlx_tray.core import chunker
from dlx_tray.core.glossary_terms import InsertedTerms
from dlx_tray.core.models import (
    DEFAULT_TRANSLATION_OPTIONS,
    CloudQuotaExceededError,
    ContextBlock,
    Formality,
    IndexedResult,
    IndexedSegment,
    Language,
    PartialTranslationError,
    RateLimitedError,
    TranslationCancelledError,
    TranslationError,
    TranslationFailure,
    TranslationResult,
)
from dlx_tray.core.profiles import DEEPL_PROFILE, DLX_PROFILE, ProviderProfile
from dlx_tray.core.retry import (
    RETRYABLE_ERRORS,
    RequestDispatch,
    RequestStartClock,
    event_sleep,
    wait_for_request_start,
)
from dlx_tray.providers.base import BlockTranslator, Translator
from dlx_tray.providers.cloud_ai import CloudAiTranslator
from dlx_tray.providers.deepl_official import DeepLOfficialTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator

log = logging.getLogger(__name__)
_MIN_COOLDOWN = 5.0
FALLBACK_ERRORS = (*RETRYABLE_ERRORS, CloudQuotaExceededError)
type Provider = Translator | BlockTranslator


class FallbackTranslator:
    name = "fallback"

    def __init__(
        self, primary: Provider, secondary: Provider, tertiary: Provider | None = None
    ) -> None:
        self._providers = (
            (primary, secondary) if tertiary is None else (primary, secondary, tertiary)
        )
        self._lock = Lock()
        self._blocked_until: dict[str, float] = {}
        self._quota_exhausted = False
        self._clock = (
            primary.start_clock
            if isinstance(primary, DeeplxTranslator)
            else RequestStartClock(monotonic)
        )

    def provider_names(self) -> tuple[str, ...]:
        return tuple(provider.name for provider in self._providers)

    @property
    def cache_epoch(self) -> str:
        return next(
            (
                provider.cache_epoch
                for provider in self._providers
                if isinstance(provider, CloudAiTranslator)
            ),
            DEFAULT_CLOUD_CACHE_EPOCH,
        )

    @property
    def has_dlx(self) -> bool:
        return isinstance(self._providers[0], DeeplxTranslator)

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
        *,
        cancel: Event | None = None,
        on_provider: Callable[[str], None] | None = None,
        on_rate_limit: Callable[[str], None] | None = None,
        dispatch: RequestDispatch | None = None,
        inserted: Mapping[str, InsertedTerms] | None = None,
        known_answers: Mapping[str, TranslationResult] | None = None,
    ) -> list[TranslationResult]:
        """Translate a batch. Only DLX gets the glossary terms in ``inserted``.

        A provider after it is not asked again for a text in ``known_answers``.
        """
        if not texts:
            return []
        block = ContextBlock(tuple(IndexedSegment(index, text) for index, text in enumerate(texts)))
        dispatch = dispatch or RequestDispatch(cancel or Event(), 0, 1, event_sleep)
        translated: dict[int, TranslationResult] = {}
        for index, provider in enumerate(self._providers):
            if dispatch.cancel.is_set():
                raise TranslationCancelledError("cancelled before provider request")
            last = index == len(self._providers) - 1
            name = provider.name
            if index and known_answers:
                known = {
                    segment.index: answer
                    for segment in block.segments
                    if (answer := known_answers.get(segment.text)) and answer.provider == name
                }
                if known:
                    translated.update(known)
                    block = ContextBlock(
                        tuple(item for item in block.segments if item.index not in known)
                    )
                    if on_provider is not None:
                        on_provider(name)
                    if not block.segments:
                        return [translated[position] for position in range(len(texts))]

            def started(name: str = name) -> None:
                if on_provider is not None:
                    on_provider(name)
                dispatch.on_start()

            control = replace(dispatch, clock=dispatch.clock or self._clock, on_start=started)
            with self._lock:
                quota_exhausted = name == "cloud_ai" and self._quota_exhausted
                cooldown = self._blocked_until.get(name, 0.0) - monotonic()
            try:
                if quota_exhausted:
                    raise CloudQuotaExceededError("Cloud AI character quota is exhausted")
                if cooldown > 0:
                    raise RateLimitedError("provider cooldown is active", cooldown)
                if isinstance(provider, BlockTranslator):
                    wait_for_request_start(control)
                    output = provider.translate_block(
                        block, source, target, DEFAULT_TRANSLATION_OPTIONS, control
                    )
                else:
                    output = _translate_segments(
                        provider, block, source, target, formality, control, inserted
                    )
                translated.update((item.index, item.result) for item in output)
                return [translated[position] for position in range(len(texts))]
            except (TranslationError, TranslationCancelledError) as exc:
                if isinstance(exc, PartialTranslationError):
                    # Keep what this provider translated. The next one gets only the rest.
                    translated.update(
                        (segment.index, result)
                        for segment, result in zip(block.segments, exc.results, strict=True)
                        if result is not None
                    )
                    block = ContextBlock(
                        tuple(item for item in block.segments if item.index not in translated)
                    )
                    exc = exc.take_error()
                if not isinstance(exc, FALLBACK_ERRORS):
                    raise _stopped(translated, len(texts), exc) from None
                if isinstance(exc, CloudQuotaExceededError):
                    with self._lock:
                        self._quota_exhausted = True
                elif isinstance(exc, RateLimitedError) and not last:
                    if not isinstance(provider, DeeplxTranslator) and cooldown <= 0:
                        deadline = monotonic() + max(_MIN_COOLDOWN, exc.retry_after or 0.0)
                        with self._lock:
                            self._blocked_until[name] = max(
                                self._blocked_until.get(name, 0.0), deadline
                            )
                    if on_rate_limit is not None:
                        on_rate_limit(name)
                if last:
                    raise _stopped(translated, len(texts), exc) from None
                log.info(
                    "Translation provider %s failed (%s), falling back to %s",
                    name,
                    type(exc).__name__,
                    self._providers[index + 1].name,
                )
        raise AssertionError("fallback chain did not dispatch")


def _stopped(
    translated: dict[int, TranslationResult], count: int, error: TranslationFailure
) -> TranslationFailure:
    if not translated:
        return error
    return PartialTranslationError([translated.get(index) for index in range(count)], error)


def _translate_segments(
    provider: Translator,
    block: ContextBlock,
    source: Language,
    target: Language,
    formality: Formality,
    dispatch: RequestDispatch,
    inserted: Mapping[str, InsertedTerms] | None,
) -> list[IndexedResult]:
    def send(texts: list[str]) -> list[TranslationResult]:
        if isinstance(provider, DeeplxTranslator):
            return provider.translate(
                texts,
                source,
                target,
                formality,
                dispatch=dispatch,
                minimum_cooldown=_MIN_COOLDOWN,
                inserted=inserted,
            )
        if isinstance(provider, DeepLOfficialTranslator):
            return provider.translate(texts, source, target, formality, dispatch=dispatch)
        wait_for_request_start(dispatch)
        return provider.translate(texts, source, target, formality)

    profile: ProviderProfile | None = {"dlx": DLX_PROFILE, "deepl": DEEPL_PROFILE}.get(
        provider.name
    )
    groups = [block.segments] if profile is None else _request_groups(block.segments, profile)
    translated: dict[int, TranslationResult] = {}
    try:
        for group in groups:
            try:
                if profile is not None and chunker.utf16_len(group[0].text) > profile.max_units:
                    results = [_translate_pieces(group[0].text, profile, send)]
                else:
                    results = send([segment.text for segment in group])
            except PartialTranslationError as partial:
                translated.update(
                    (segment.index, result)
                    for segment, result in zip(group, partial.results, strict=True)
                    if result is not None
                )
                raise partial.take_error() from None
            if len(results) != len(group):
                raise TranslationError("provider returned mismatched segment count")
            translated.update(
                (segment.index, result) for segment, result in zip(group, results, strict=True)
            )
    except (TranslationError, TranslationCancelledError) as exc:
        if not translated:
            raise
        raise PartialTranslationError(
            [translated.get(segment.index) for segment in block.segments], exc
        ) from None
    return [IndexedResult(segment.index, translated[segment.index]) for segment in block.segments]


def _request_groups(
    segments: Sequence[IndexedSegment], profile: ProviderProfile
) -> Iterator[tuple[IndexedSegment, ...]]:
    """Pack adjacent segments into the provider's budget. An oversized one stays alone."""
    group: list[IndexedSegment] = []
    units = 0
    for segment in segments:
        size = chunker.utf16_len(segment.text)
        if group and (len(group) == profile.max_segments or units + size > profile.max_units):
            yield tuple(group)
            group, units = [], 0
        group.append(segment)
        units += size
    if group:
        yield tuple(group)


def _translate_pieces(
    text: str, profile: ProviderProfile, send: Callable[[list[str]], list[TranslationResult]]
) -> TranslationResult:
    """Translate an oversized segment in pieces and keep its separators."""
    parts = []
    detected = None
    for chunk in chunker.split_segment(text, profile.max_units):
        if chunk.translatable:
            results = send([chunk.text])
            if len(results) != 1:
                raise TranslationError("provider returned mismatched segment count")
            parts.append(results[0].text)
            detected = detected or results[0].detected_source
        parts.append(chunk.separator)
    return TranslationResult("".join(parts), detected, profile.provider)
