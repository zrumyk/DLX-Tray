"""Translate chunks and publish the processed prefix in input order."""

from __future__ import annotations

import logging
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from itertools import count, islice
from threading import TIMEOUT_MAX, Event
from time import monotonic
from typing import TYPE_CHECKING

from dlx_tray.contracts.ai_models import DEFAULT_AI_CACHE_EPOCH
from dlx_tray.contracts.context_key import is_context_dependent, preceding_context
from dlx_tray.contracts.glossary_match import MAX_BLOCK_TERMS
from dlx_tray.contracts.hyperlinks import plain_hyperlink_text
from dlx_tray.core import chunker
from dlx_tray.core.diagnostics import DiagnosticTimeline, LocalCache, SharedResult
from dlx_tray.core.glossary_terms import (
    ChosenTerms,
    InsertedTerms,
    inserted_pairs,
    split_with_terms,
)
from dlx_tray.core.models import (
    DEFAULT_TRANSLATION_OPTIONS,
    BlankTranslationError,
    Chunk,
    ContextBlock,
    Formality,
    GlossaryEntry,
    IndexedSegment,
    Language,
    MissingTerm,
    PartialTranslationError,
    PhilologicalNote,
    RateLimitedError,
    RequestReport,
    SegmentAnnotation,
    TranslationAnnotations,
    TranslationCancelledError,
    TranslationError,
    TranslationFailure,
    TranslationOptions,
    TranslationResult,
    translated_languages,
)
from dlx_tray.core.parallel import SharedAttempt, Work, ordered_attempts
from dlx_tray.core.profiles import (
    DEEPL_PROFILE,
    DLX_PROFILE,
    ProviderProfile,
    ai_profile,
)
from dlx_tray.core.retry import (
    DEFAULT_REQUEST_DELAY,
    RequestDispatch,
    RequestStartClock,
    RetryCallback,
    RetryPolicy,
    Sleeper,
    call_with_retry,
    event_sleep,
    wait_for_request_start,
)
from dlx_tray.providers.base import AiTranslator, BlockTranslator
from dlx_tray.providers.deepl_official import DeepLOfficialTranslator
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.providers.fallback import FallbackTranslator
from dlx_tray.services.cache import translation_key
from dlx_tray.services.glossary import GlossaryMatcher

if TYPE_CHECKING:
    from dlx_tray.core.single_flight import SingleFlight
    from dlx_tray.providers.base import Translator
    from dlx_tray.services.cache import TranslationCache

log = logging.getLogger(__name__)


class FailureAction(StrEnum):
    CONTINUE = "continue"
    SKIP = "skip"
    CANCEL = "cancel"


type ProgressCallback = Callable[[int, int, str], None]
type FailureCallback = Callable[[Chunk, TranslationError, int], FailureAction]
"""Decide what to do with the first failed chunk and the count of paragraphs that failed with it."""


@dataclass(frozen=True, slots=True)
class JobResult:
    """The processed prefix and the reason the job stopped, if it ended early."""

    text: str
    detected_source: Language | None
    cancelled: bool = False
    error: TranslationError | None = None
    # One entry per translated chunk or cached segment, with None for a skipped chunk.
    chunk_providers: tuple[str | None, ...] = ()
    segment_notes: tuple[tuple[PhilologicalNote, ...], ...] = ()
    annotations: TranslationAnnotations | None = None
    # Chosen glossary terms that the text has in no known form.
    missing_terms: tuple[MissingTerm, ...] = ()
    # The languages of the parts that the answer changed.
    translated_from: frozenset[Language] = field(default=frozenset(), compare=False)


@dataclass(slots=True)
class RequestPacing:
    dispatched: bool = False

    def before_request(self, delay: float, sleep: Sleeper, cancel: Event) -> None:
        if self.dispatched and delay and not sleep(delay, cancel):
            raise TranslationCancelledError("cancelled during request pacing")
        self.dispatched = True


@dataclass(slots=True)
class _Segment:
    source: Chunk
    scope: ExitStack = field(default_factory=ExitStack)
    first_part: int = 0
    first_provider: int = 0
    detected: Language | None = None
    notes: list[PhilologicalNote] = field(default_factory=list)
    glossary: dict[GlossaryEntry, None] = field(default_factory=dict)
    cache_options: TranslationOptions | None = None
    preceding_source: str = ""
    ai_epochs: set[str] = field(default_factory=set)
    # What DLX gets in place of glossary terms, and whether its answers belong to that text.
    inserted: tuple[tuple[str, str], ...] = ()
    has_terms: set[bool] = field(default_factory=set)
    # What DLX found where the terms did not belong.
    foreign: Language | None = None


@dataclass(frozen=True, slots=True)
class _Piece:
    chunk: Chunk
    segment: _Segment
    first: bool
    last: bool
    cached: TranslationResult | None = None
    request_index: int = 0
    prefix: str = ""
    glossary: tuple[GlossaryEntry, ...] = ()
    inserted: InsertedTerms | None = None

    @property
    def units(self) -> int:
        """The longest text that a provider can get for this piece."""
        units = chunker.utf16_len(self.chunk.text)
        return units if self.inserted is None else max(units, chunker.utf16_len(self.inserted.text))


def _preceding_context(segments: Sequence[Chunk], index: int, budget: int) -> tuple[str, ...]:
    recent = (
        segments[position].text
        for position in range(index - 1, -1, -1)
        if segments[position].text.strip()
    )
    return preceding_context(list(islice(recent, 2))[::-1], budget)


@dataclass(frozen=True, slots=True, kw_only=True)
class TranslationJob:
    translator: Translator | BlockTranslator
    max_units: int | None = None
    request_delay: float = DEFAULT_REQUEST_DELAY
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    sleep: Sleeper = event_sleep
    cache: TranslationCache | None = None
    flights: SingleFlight | None = None
    concurrency: int = 1
    diagnostics: DiagnosticTimeline | None = None
    profile: ProviderProfile | None = None
    default_options: TranslationOptions = DEFAULT_TRANSLATION_OPTIONS

    def __post_init__(self) -> None:
        if not 0 <= self.request_delay <= TIMEOUT_MAX:
            raise ValueError(f"request_delay must be between 0 and {TIMEOUT_MAX} seconds")
        limit = chunker.DLX_MAX_UNITS if self._has_dlx else chunker.HARD_MAX_UNITS
        if self.max_units is not None and not chunker.MIN_MAX_UNITS <= self.max_units <= limit:
            raise ValueError("invalid maximum chunk size")
        if self.concurrency not in (1, 2):
            raise ValueError("concurrency must be 1 or 2")
        if self.profile is not None:
            provider = "dlx" if self._has_dlx else self.translator.name
            if self.profile.provider != provider:
                raise ValueError("the provider profile must match the translator")

    def _profile_for(self, options: TranslationOptions) -> ProviderProfile | None:
        if self.profile is not None:
            return self.profile
        if isinstance(self.translator, BlockTranslator):
            return ai_profile(options.analysis_tier)
        if isinstance(self.translator, DeepLOfficialTranslator):
            return DEEPL_PROFILE
        if self._has_dlx:
            return replace(DLX_PROFILE, max_concurrency=self.concurrency)
        return None

    @property
    def chunk_budget(self) -> int:
        profile = self._profile_for(self.default_options)
        return self.max_units or (profile.max_units if profile else chunker.DEFAULT_MAX_UNITS)

    @property
    def _has_dlx(self) -> bool:
        return isinstance(self.translator, DeeplxTranslator) or (
            isinstance(self.translator, FallbackTranslator) and self.translator.has_dlx
        )

    @property
    def effective_concurrency(self) -> int:
        profile = self._profile_for(self.default_options)
        return profile.max_concurrency if profile else 1

    def run(
        self,
        text: str,
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
        *,
        cancel: Event | None = None,
        on_progress: ProgressCallback | None = None,
        on_failure: FailureCallback | None = None,
        on_retry: RetryCallback | None = None,
        on_retry_finished: Callable[[], None] | None = None,
        on_provider: Callable[[str], None] | None = None,
        on_rate_limit: Callable[[str], None] | None = None,
        on_request: Callable[[RequestReport], None] | None = None,
        file_segments: Sequence[str] | None = None,
        file_hyperlinks: frozenset[int] = frozenset(),
        on_segment: Callable[[str], None] | None = None,
        options: TranslationOptions | None = None,
    ) -> JobResult:
        """Count paragraphs or file segments and report partial text after each chunk.

        Continue retries everything that failed together as one request with a fresh retry
        budget. Skip keeps the source text of all of it. Without a failure callback, the
        result carries the error and processed prefix.
        An in-flight request can finish after cancellation and its result is kept.
        """
        options = options if options is not None else self.default_options
        if cancel is None:
            cancel = Event()
        pacing = RequestPacing()
        translator = self.translator
        dlx = self._has_dlx
        block_translator = isinstance(translator, BlockTranslator)
        glossary_matcher = (
            GlossaryMatcher(options.glossary, options.document_glossary)
            if block_translator and (options.glossary or options.document_glossary)
            else None
        )
        wire_options = (
            replace(options, glossary=(), document_glossary=()) if glossary_matcher else options
        )
        terms = ChosenTerms(() if block_translator else options.term_glossaries, source, target)
        profile = self._profile_for(options)
        if (
            profile is not None
            and profile.analysis_tier != options.analysis_tier
            and block_translator
        ):
            raise ValueError("the provider profile must match the requested analysis tier")
        max_units = self.max_units or (profile.max_units if profile else chunker.DEFAULT_MAX_UNITS)
        if profile is not None and max_units > profile.max_units:
            raise ValueError("max_units exceeds the provider profile budget")
        concurrency = profile.max_concurrency if profile is not None else self.effective_concurrency
        diagnostics = self.diagnostics
        pacing_sleep = retry_sleep = self.sleep
        if diagnostics is not None:
            pacing_sleep = partial(diagnostics.wait, sleep=self.sleep, kind="pacing")
            retry_sleep = partial(diagnostics.wait, sleep=self.sleep, kind="retry")
        dispatch = RequestDispatch(
            cancel,
            self.request_delay,
            concurrency,
            pacing_sleep,
            clock=RequestStartClock(monotonic) if block_translator else None,
            in_file=file_segments is not None,
        )
        if on_request is not None:
            dispatch = replace(dispatch, on_request=on_request)
        batch_size = profile.max_segments if profile is not None else 1
        # What the official API has answered before, in case DLX fails.
        known_answers: dict[str, TranslationResult] = {}
        provider_names = (
            translator.provider_names()
            if isinstance(translator, FallbackTranslator)
            else (translator.name,)
        )
        route = (
            translator.name
            if len(provider_names) == 1 and block_translator
            else repr(provider_names)
        )
        uses_ai = "cloud_ai" in provider_names

        def ai_epoch() -> str:
            if uses_ai and isinstance(translator, AiTranslator):
                return translator.cache_epoch
            return DEFAULT_AI_CACHE_EPOCH

        def flight_key(
            text: str,
            options: TranslationOptions,
            epoch: str,
            inserted: Sequence[tuple[str, str]] = (),
        ) -> bytes:
            return translation_key(
                route,
                source,
                target,
                formality,
                text,
                options,
                ai_cache_epoch=epoch,
                inserted_terms=inserted,
            )

        parts: list[str] = []
        providers: list[str | None] = []
        segment_notes: list[tuple[PhilologicalNote, ...]] = []
        annotations: list[SegmentAnnotation] = []
        source_start = target_start = 0
        detected_source: Language | None = None
        translated_from: set[Language] = set()

        def shared_result(provider: str) -> None:
            if diagnostics is not None:
                diagnostics.append(SharedResult())
            if on_provider is not None:
                on_provider(provider)

        def record(chunk: Chunk, result: TranslationResult | None) -> None:
            nonlocal detected_source
            if result is None:
                parts.append(chunk.text + chunk.separator)
                providers.append(None)
            else:
                parts.append(result.text + chunk.separator)
                providers.append(result.provider)
                detected_source = detected_source or result.detected_source
                translated_from.update(translated_languages([(chunk.text, result)]))

        def request(
            pieces: Sequence[_Piece], attempt: RequestDispatch, *, plain: bool = False
        ) -> list[TranslationResult]:
            texts = [piece.chunk.text for piece in pieces]
            inserted = {
                piece.chunk.text: piece.inserted
                for piece in pieces
                if piece.inserted is not None and not plain
            }
            if isinstance(translator, FallbackTranslator):
                return translator.translate(
                    texts,
                    source,
                    target,
                    formality,
                    cancel=attempt.cancel,
                    on_provider=on_provider,
                    on_rate_limit=on_rate_limit,
                    dispatch=attempt if dlx else None,
                    inserted=inserted,
                    known_answers=known_answers,
                )
            if on_provider is not None:
                on_provider(translator.name)
            try:
                if isinstance(translator, BlockTranslator):
                    assert profile is not None and attempt.clock is not None
                    block = ContextBlock(
                        tuple(
                            IndexedSegment(
                                piece.request_index,
                                piece.chunk.text,
                                piece.segment.source.index in file_hyperlinks,
                            )
                            for piece in pieces
                        ),
                        _preceding_context(
                            visible_segments, pieces[0].segment.source.index, profile.context_units
                        ),
                    )
                    block_options = (
                        replace(
                            wire_options,
                            glossary=tuple(
                                dict.fromkeys(entry for piece in pieces for entry in piece.glossary)
                            ),
                        )
                        if glossary_matcher
                        else wire_options
                    )
                    wait_for_request_start(attempt)
                    output = translator.translate_block(
                        block, source, target, block_options, attempt
                    )
                    indexed = {item.index: item.result for item in output}
                    if len(output) != len(pieces) or indexed.keys() != {
                        segment.index for segment in block.segments
                    }:
                        raise TranslationError("provider returned mismatched segment indexes")
                    if any(not result.text.strip() for result in indexed.values()):
                        raise TranslationError("provider returned a blank segment translation")
                    return [indexed[segment.index] for segment in block.segments]
                if isinstance(translator, DeeplxTranslator):
                    return translator.translate(
                        texts, source, target, formality, dispatch=attempt, inserted=inserted
                    )
                if isinstance(translator, DeepLOfficialTranslator):
                    return translator.translate(texts, source, target, formality, dispatch=attempt)
                return translator.translate(texts, source, target, formality)
            except RateLimitedError:
                if on_rate_limit is not None:
                    on_rate_limit(translator.name)
                raise

        def request_with_retry(
            pieces: Sequence[_Piece], control: RequestDispatch
        ) -> list[TranslationResult | TranslationFailure]:
            """Retry only the texts still missing, within one retry budget."""
            translated: dict[int, TranslationResult] = {}
            # DLX found another language than the glossary has, so these go without terms.
            foreign: set[int] = set()

            def keep(indexes: Sequence[int], results: Sequence[TranslationResult | None]) -> None:
                for index, result in zip(indexes, results, strict=True):
                    if result is None:
                        continue
                    if result.has_terms and not terms.fits(result.detected_source):
                        foreign.add(index)
                    else:
                        translated[index] = result

            def send_part(indexes: Sequence[int], *, plain: bool) -> None:
                if not indexes:
                    return
                try:
                    results = request([pieces[index] for index in indexes], control, plain=plain)
                except PartialTranslationError as partial:
                    keep(indexes, partial.results)
                    raise partial.take_error() from None
                keep(indexes, results)

            def send() -> None:
                missing = [index for index in range(len(pieces)) if index not in translated]
                send_part([index for index in missing if index not in foreign], plain=False)
                send_part([index for index in missing if index in foreign], plain=True)

            try:
                call_with_retry(
                    send,
                    self.retry_policy,
                    cancel=control.cancel,
                    sleep=retry_sleep,
                    on_retry=on_retry,
                    on_retry_finished=on_retry_finished,
                )
            except (TranslationError, TranslationCancelledError) as exc:
                if not translated:
                    raise
                # The traceback would keep this request's finished flights alive.
                exc.__context__ = None
                exc.__traceback__ = None
                # Texts sharing an error are resolved together. A blank answer concerns one text.
                blank = isinstance(exc, BlankTranslationError)
                return [
                    translated.get(index) or (BlankTranslationError(str(exc)) if blank else exc)
                    for index in range(len(pieces))
                ]
            return [translated[index] for index in range(len(pieces))]

        def attempt(piece: _Piece, control: RequestDispatch) -> TranslationResult:
            (result,) = request_with_retry([piece], control)
            assert isinstance(result, TranslationResult)
            return result

        def can_pack(pieces: Sequence[_Piece], candidate: _Piece) -> bool:
            if (
                glossary_matcher
                and len({entry for piece in (*pieces, candidate) for entry in piece.glossary})
                > MAX_BLOCK_TERMS
            ):
                return False
            texts = [piece.chunk.text for piece in pieces]
            budget = profile.max_units if dlx and profile is not None else max_units
            return (not dlx or candidate.chunk.text not in texts) and (
                sum(piece.units for piece in pieces) + candidate.units <= budget
            )

        def serial(
            work: Iterator[Work[_Piece]],
        ) -> Generator[tuple[_Piece, TranslationResult | None]]:
            for item in work:
                if item.attempt is None:
                    yield item.item, None
                    continue
                yield (
                    item.item,
                    self._serial_attempt(
                        item,
                        dispatch,
                        pacing,
                        cancel,
                        on_failure,
                        shared_result,
                        provider_pacing=dlx
                        or isinstance(translator, DeepLOfficialTranslator | BlockTranslator),
                    ),
                )

        def report(processed: int) -> None:
            if on_progress is not None:
                on_progress(processed, total, "".join(parts) if file_segments is None else "")

        if file_segments is not None:
            segments = [Chunk(content, "", index) for index, content in enumerate(file_segments)]
        else:
            segments = chunker.paragraphs(text)
        visible_segments = (
            [
                replace(segment, text=plain_hyperlink_text(segment.text))
                if segment.index in file_hyperlinks
                else segment
                for segment in segments
            ]
            if file_hyperlinks
            else segments
        )
        total = sum(bool(segment.text.strip()) for segment in segments)
        processed = 0
        editorial = block_translator and options.editorial_check
        cache = None if editorial else self.cache
        flights = None if editorial else self.flights

        def plan(scopes: ExitStack) -> Iterator[Work[_Piece]]:
            # Keep original indexes for intact segments. Split continuations get their own IDs.
            continuation_indexes = count(len(segments))
            previous_source = ""
            requested: set[str] = set()
            for segment_index, segment in enumerate(segments):
                group = _Segment(segment)
                if not segment.text.strip():
                    blank = Chunk("", segment.text + segment.separator, segment.index)
                    yield Work(_Piece(blank, group, first=True, last=True))
                    continue
                group.preceding_source = previous_source
                visible_text = visible_segments[segment_index].text
                previous_source = visible_text
                context_dependent = uses_ai and is_context_dependent(visible_text)
                segment_options: TranslationOptions | None = options
                if glossary_matcher is not None:
                    if chunker.utf16_len(segment.text.strip()) <= max_units:
                        segment_options = replace(
                            wire_options, glossary=glossary_matcher.for_block((visible_text,))
                        )
                    else:
                        # A split segment has separate glossary caps for each continuation.
                        segment_options = None
                if segment_options is not None and segment.index in file_hyperlinks:
                    segment_options = replace(segment_options, hyperlink_markup=True)
                group.cache_options = segment_options
                chunks: list[Chunk] | None = None
                inserted: dict[str, InsertedTerms] = {}
                if dlx and terms:
                    chunks, inserted = split_with_terms(segment.text, max_units, terms)
                    group.inserted = inserted_pairs(chunks, inserted)
                shared = None
                epoch = ai_epoch()
                if flights is not None and segment_options is not None and not context_dependent:
                    scopes.callback(group.scope.close)
                    shared = group.scope.enter_context(
                        flights.segment(
                            flight_key(segment.text, segment_options, epoch, group.inserted)
                        )
                    )
                hit = None
                if cache is not None and segment_options is not None and not cancel.is_set():
                    hit = self._cached_segment(
                        segment.text,
                        source,
                        target,
                        formality,
                        cache,
                        provider_names,
                        segment_options,
                        epoch,
                        group.preceding_source,
                        terms,
                        group.inserted,
                    )
                    if diagnostics is not None:
                        diagnostics.append(LocalCache(hit is not None))
                if hit is not None:
                    yield Work(_Piece(segment, group, first=True, last=True, cached=hit))
                    continue
                requested.add(segment.text)
                sent = [chunk.text for chunk in chunks or () if chunk.translatable]
                if cache is not None and group.inserted and len(provider_names) > 1 == len(sent):
                    answer = self._cached_segment(
                        segment.text,
                        source,
                        target,
                        formality,
                        cache,
                        provider_names[1:],
                        options,
                        epoch,
                        group.preceding_source,
                    )
                    if answer is not None:
                        # The space around the text comes back later.
                        known_answers[sent[0]] = replace(answer, text=answer.text.strip())
                # Let a serial job store this segment before looking up a later copy.
                next_segment_can_hit_cache = (
                    batch_size > 1
                    and concurrency == 1
                    and cache is not None
                    and not context_dependent
                    and segment_index + 1 < len(segments)
                    and segments[segment_index + 1].text in requested
                )
                if chunks is None:
                    chunks = chunker.split_segment(segment.text, max_units)
                if segment.separator:
                    last = chunks[-1]
                    chunks[-1] = replace(last, separator=last.separator + segment.separator)
                prefix = ""
                if block_translator and not chunks[0].translatable:
                    prefix = chunks.pop(0).separator
                keys = {}
                if flights is not None and shared is not None and segment_options is not None:
                    for chunk in chunks:
                        if (
                            chunk.translatable
                            and chunk.text not in keys
                            and not (uses_ai and is_context_dependent(chunk.text))
                        ):
                            item = inserted.get(chunk.text)
                            key = flight_key(
                                chunk.text, segment_options, epoch, item.pairs if item else ()
                            )
                            flights.reserve(key, shared)
                            keys[chunk.text] = key
                for index, chunk in enumerate(chunks):
                    matched: tuple[GlossaryEntry, ...] = ()
                    if glossary_matcher is not None and chunk.translatable:
                        matched = (
                            segment_options.glossary
                            if segment_options is not None
                            else glossary_matcher.for_block((chunk.text,))
                        )
                    piece = _Piece(
                        chunk,
                        group,
                        first=index == 0,
                        last=index == len(chunks) - 1,
                        request_index=segment.index if index == 0 else next(continuation_indexes),
                        prefix=prefix if index == 0 else "",
                        glossary=matched,
                        inserted=inserted.get(chunk.text),
                    )
                    if not chunk.translatable:
                        yield Work(piece)
                        continue
                    reservation = (
                        SharedAttempt(flights, shared, keys[chunk.text])
                        if flights is not None and shared is not None and chunk.text in keys
                        else None
                    )

                    def translate(
                        control: RequestDispatch, piece: _Piece = piece
                    ) -> TranslationResult:
                        return attempt(piece, control)

                    yield Work(
                        piece,
                        translate,
                        reservation,
                        pair_with_next=not (piece.last and next_segment_can_hit_cache),
                    )

        def finish_segment(piece: _Piece) -> None:
            nonlocal source_start, target_start
            group = piece.segment
            notes = tuple(group.notes)
            segment_notes.append(notes)
            if (
                block_translator
                or on_segment is not None
                or (cache is not None and not cancel.is_set())
            ):
                translated = "".join(parts[group.first_part :])
                next_target = target_start + len(translated)
                if group.source.separator:
                    translated = translated[: -len(group.source.separator)]
                if block_translator:
                    matched = (
                        group.cache_options.glossary
                        if group.cache_options is not None
                        else tuple(group.glossary)
                    )
                    annotations.append(
                        SegmentAnnotation(
                            source_start,
                            target_start,
                            tuple(
                                dict.fromkeys(
                                    name
                                    for name in providers[group.first_provider :]
                                    if name is not None
                                )
                            ),
                            matched,
                            notes,
                        )
                    )
                    source_start += len(group.source.text) + len(group.source.separator)
                    target_start = next_target
                if on_segment is not None:
                    on_segment(translated)
                if (
                    cache is not None
                    and group.cache_options is not None
                    and not cancel.is_set()
                    and piece.cached is None
                    and len(group.ai_epochs) <= 1
                ):
                    names = set(providers[group.first_provider :])
                    if len(names) == 1:
                        (provider,) = names
                        if provider is not None:
                            key = translation_key(
                                provider,
                                source,
                                target,
                                formality,
                                group.source.text,
                                group.cache_options,
                                ai_cache_epoch=next(iter(group.ai_epochs), DEFAULT_AI_CACHE_EPOCH),
                                preceding_source=group.preceding_source,
                                inserted_terms=group.inserted if True in group.has_terms else (),
                            )
                            detected = group.detected
                            if True in group.has_terms and not terms.fits(detected):
                                # Only some parts have the language of the glossary.
                                detected = terms.language
                            elif group.has_terms == {False} and terms.fits(detected):
                                detected = group.foreign or detected
                            cache.store(
                                key, TranslationResult(translated, detected, provider, notes)
                            )
            group.scope.close()

        def resolve(
            piece: _Piece,
            translate: Callable[[], TranslationResult],
            failed_together: Callable[[], Sequence[_Piece]],
        ) -> TranslationResult | None:
            return self._translate_chunk(
                translate,
                piece.chunk,
                cancel,
                on_failure,
                lambda: len({item.segment.source.index for item in failed_together()}),
            )

        failure: TranslationError | None = None
        cancelled = False
        try:
            with ExitStack() as scopes:
                tasks = plan(scopes)
                results = (
                    ordered_attempts(
                        tasks,
                        dispatch,
                        resolve,
                        shared_result,
                        can_pack=can_pack,
                        batch=request_with_retry if batch_size > 1 else None,
                        batch_size=batch_size,
                        wait_for_first_result=dlx and file_segments is not None,
                    )
                    if (concurrency > 1 or batch_size > 1) and total
                    else serial(tasks)
                )
                scopes.callback(results.close)
                for piece, result in results:
                    chunk = piece.chunk
                    group = piece.segment
                    if piece.first:
                        group.first_part = len(parts)
                        group.first_provider = len(providers)
                    if chunk.translatable:
                        result = piece.cached or result
                        if piece.prefix:
                            parts.append(piece.prefix)
                        record(chunk, result)
                        if result is not None:
                            if result.ai_cache_epoch is not None:
                                group.ai_epochs.add(result.ai_cache_epoch)
                            group.detected = group.detected or result.detected_source
                            group.notes.extend(result.notes)
                            if piece.inserted is not None:
                                group.has_terms.add(result.has_terms)
                                if not result.has_terms:
                                    group.foreign = result.detected_source
                            if group.cache_options is None:
                                group.glossary.update(dict.fromkeys(piece.glossary))
                        if piece.cached is not None and on_provider is not None:
                            on_provider(piece.cached.provider)
                        if piece.last:
                            processed += 1
                        report(processed)
                    else:
                        parts.append(chunk.text + chunk.separator)
                    if piece.last:
                        finish_segment(piece)
        except TranslationCancelledError:
            cancelled = processed < total
        except TranslationError as exc:
            failure = exc
        translated_text = "".join(parts)
        return JobResult(
            translated_text,
            detected_source,
            cancelled,
            failure,
            tuple(providers),
            tuple(segment_notes) if any(segment_notes) else (),
            TranslationAnnotations(options.register, tuple(annotations)) if annotations else None,
            terms.missing((segment.text for segment in segments), translated_text, detected_source)
            if terms and failure is None and not cancelled
            else (),
            frozenset(translated_from),
        )

    def _serial_attempt(
        self,
        item: Work[_Piece],
        dispatch: RequestDispatch,
        pacing: RequestPacing,
        cancel: Event,
        on_failure: FailureCallback | None,
        on_shared: Callable[[str], None],
        *,
        provider_pacing: bool,
    ) -> TranslationResult | None:
        attempt = item.attempt
        assert attempt is not None
        started = False

        def run() -> TranslationResult:
            nonlocal started
            if not started and not provider_pacing:
                pacing.before_request(dispatch.delay, dispatch.sleep, cancel)
                started = True
            return attempt(dispatch)

        def translate() -> TranslationResult:
            nonlocal started
            shared = item.shared
            if shared is None:
                return run()
            try:
                result, leader = shared.flights.run(shared.key, shared.segment, run, cancel)
            except TranslationError:
                started = pacing.dispatched = True
                raise
            pacing.dispatched = True
            if not leader:
                on_shared(result.provider)
            return result

        return self._translate_chunk(translate, item.item.chunk, cancel, on_failure)

    @staticmethod
    def _cached_segment(
        text: str,
        source: Language,
        target: Language,
        formality: Formality,
        cache: TranslationCache,
        provider_names: tuple[str, ...],
        options: TranslationOptions,
        ai_cache_epoch: str,
        preceding_source: str,
        terms: ChosenTerms | None = None,
        inserted: tuple[tuple[str, str], ...] = (),
    ) -> TranslationResult | None:
        def lookup(provider: str, pairs: tuple[tuple[str, str], ...]) -> TranslationResult | None:
            key = translation_key(
                provider,
                source,
                target,
                formality,
                text,
                options,
                ai_cache_epoch=ai_cache_epoch,
                preceding_source=preceding_source,
                inserted_terms=pairs,
            )
            return cache.lookup(key, provider)

        if terms is not None and inserted:
            result = lookup(DLX_PROFILE.provider, inserted)
            if result is not None and terms.fits(result.detected_source):
                return result
        for provider in provider_names:
            result = lookup(provider, ())
            # A plain entry has no terms. It counts only if they do not belong into this text.
            if result is not None and not (
                terms is not None and inserted and terms.fits(result.detected_source)
            ):
                return result
        return None

    def _translate_chunk(
        self,
        translate: Callable[[], TranslationResult],
        chunk: Chunk,
        cancel: Event,
        on_failure: FailureCallback | None,
        failed_paragraphs: Callable[[], int] = lambda: 1,
    ) -> TranslationResult | None:
        while True:
            try:
                return translate()
            except TranslationError as exc:
                log.warning("Translation failed for chunk %d (%s)", chunk.index, type(exc).__name__)
                if cancel.is_set():
                    raise TranslationCancelledError("cancelled during the request") from exc
                if on_failure is None:
                    raise
                action = on_failure(chunk, exc, failed_paragraphs())
                if cancel.is_set() or action is FailureAction.CANCEL:
                    cancel.set()
                    raise TranslationCancelledError("cancelled on chunk failure") from exc
                if action is FailureAction.SKIP:
                    return None
                if action is not FailureAction.CONTINUE:
                    raise ValueError("invalid failure action") from exc
