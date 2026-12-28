"""HTTP client for the local DLX server's ``POST /translate`` (see .dev/docs/DEEPLX.md)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from threading import Condition, Event
from time import monotonic
from types import TracebackType
from typing import Any, Literal, Self

import httpx

from dlx_tray.config import is_loopback_host
from dlx_tray.core.chunker import DLX_MAX_UNITS, utf16_len
from dlx_tray.core.diagnostics import DiagnosticTimeline, ProviderAttempt
from dlx_tray.core.glossary_terms import InsertedTerms
from dlx_tray.core.models import (
    BlankTranslationError,
    DlxAuthError,
    DlxForbiddenError,
    Formality,
    Language,
    LocalCooldownError,
    PartialTranslationError,
    ProviderUnavailableError,
    RateLimitedError,
    TextTooLongError,
    TranslationCancelledError,
    TranslationError,
    TranslationResult,
)
from dlx_tray.core.retry import DispatchTicket, RequestDispatch, RequestStartClock, event_sleep
from dlx_tray.providers.base import parse_retry_after

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0
PROVIDER_NAME = "dlx"
_INITIAL_COOLDOWN = 15.0
_MAX_COOLDOWN = 120.0
# Match Go's strings.TrimSpace, which uses the Unicode White_Space property.
_DLX_WHITESPACE = (
    "\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


class DeeplxTranslator:
    """Translates through DLX. One request per call: all ``texts`` go in one batch.

    Blank answers raise ``PartialTranslationError`` with the other translations.

    DLX has no formality support, so ``formality`` is ignored. Pass an empty token for a
    server without authentication. Pass ``client`` to share or mock the ``httpx.Client``;
    otherwise the translator owns one and ``close()`` closes it.
    ``on_no_answer`` gets the base URL of a server that left a request without an answer, in the
    thread of the request.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        client: httpx.Client | None = None,
        diagnostics: DiagnosticTimeline | None = None,
        on_no_answer: Callable[[str], None] = lambda _base_url: None,
    ) -> None:
        self._on_no_answer = on_no_answer
        self.use_server(base_url, token)
        self._timeout = timeout
        self._diagnostics = diagnostics
        self._owns_client = client is None
        self._dispatch = Condition()
        self._active = 0
        self.start_clock = RequestStartClock(lambda: monotonic())
        self._cooldown_generation = 0
        self._recovering = False
        self._blocked_until = 0.0
        self._cooldown_origin: DispatchTicket | None = None
        self._next_cooldown = _INITIAL_COOLDOWN
        # trust_env=False: on Windows httpx would pick up the system proxy from the registry and
        # send loopback requests (and the token) through it.
        self._client = (
            client if client is not None else httpx.Client(trust_env=False, follow_redirects=False)
        )

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def use_server(self, base_url: str, token: str) -> None:
        """Send the next requests to this server. A cooldown stays, because DeepL set it."""
        url = httpx.URL(base_url)
        if url.scheme not in ("http", "https"):
            raise ValueError("DLX URL must start with http:// or https://")
        clean_token = token.strip()
        if clean_token and url.scheme != "https" and not is_loopback_host(url.host):
            raise ValueError("Authenticated remote DLX URL must use https://")
        path, separator, query = url.raw_path.partition(b"?")
        address = url.copy_with(
            raw_path=path.rstrip(b"/") + b"/translate" + separator + query,
            fragment=None,
        )
        headers = {"Authorization": f"Bearer {clean_token}"} if clean_token else {}
        # One assignment, because a request can start in another thread.
        self._server = address, headers, base_url

    @property
    def cooldown_deadline(self) -> float:
        with self._dispatch:
            return self._blocked_until

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
        *,
        dispatch: RequestDispatch | None = None,
        minimum_cooldown: float = 0.0,
        inserted: Mapping[str, InsertedTerms] | None = None,
    ) -> list[TranslationResult]:
        """Translate a batch. ``inserted`` maps a text to its version with glossary terms."""
        if not texts:
            return []
        if not target.can_be_target:
            raise ValueError(f"{target.value!r} is not a valid target language")
        if not source.can_be_source:
            raise ValueError(f"{source.value!r} is not a valid source language")
        terms = [inserted.get(text) if inserted else None for text in texts]
        batch = [
            text if item is None else item.text for text, item in zip(texts, terms, strict=True)
        ]
        units = sum(utf16_len(text) for text in batch if text.strip(_DLX_WHITESPACE))
        if units > DLX_MAX_UNITS:
            raise TextTooLongError(
                f"DLX request has {units} UTF-16 units. The limit is {DLX_MAX_UNITS}."
            )
        payload = {
            "text": batch,
            "source_lang": source.value,
            "target_lang": target.value,
        }
        log.debug("DLX request: %d texts, %s -> %s", len(batch), source, target)
        if dispatch is None:
            dispatch = RequestDispatch(Event(), 0, 1, event_sleep)
        generation = self._start(dispatch)
        try:
            results = _clean_all(self._request(payload, batch), terms)
        except RateLimitedError as error:
            with self._dispatch:
                cooldown = max(minimum_cooldown, error.retry_after or self._next_cooldown)
                self._blocked_until = max(self._blocked_until, monotonic() + cooldown)
                self._cooldown_origin = dispatch.ticket
                self._cooldown_generation += 1
                self._recovering = True
                self._next_cooldown = min(self._next_cooldown * 2, _MAX_COOLDOWN)
            if self._diagnostics is not None:
                self._diagnostics.cooldown(cooldown)
            raise RateLimitedError(str(error), retry_after=cooldown) from error
        except PartialTranslationError as partial:
            self._recovered(generation)
            results = _clean_all(partial.results, terms)
            raise PartialTranslationError(results, partial.take_error()) from None
        else:
            self._recovered(generation)
            return results
        finally:
            with self._dispatch:
                self._active -= 1
                self._dispatch.notify_all()

    def _recovered(self, generation: int) -> None:
        with self._dispatch:
            if generation == self._cooldown_generation:
                self._recovering = False
                self._next_cooldown = _INITIAL_COOLDOWN

    def _start(self, dispatch: RequestDispatch) -> int:
        while True:
            with self._dispatch:
                if dispatch.cancel.is_set():
                    raise TranslationCancelledError("cancelled before DLX dispatch")
                if not dispatch.may_start():
                    self._dispatch.wait(0.05)
                    continue
                now = monotonic()
                remaining = self._blocked_until - now
                if remaining > 0:
                    if not dispatch.may_observe_cooldown(self._cooldown_origin):
                        self._dispatch.wait(0.05)
                        continue
                    raise LocalCooldownError("DLX is in rate-limit cooldown", retry_after=remaining)
                limit = 2 if dispatch.concurrency == 2 and not self._recovering else 1
                if self._active >= limit:
                    self._dispatch.wait(0.05)
                    continue
                pause = (dispatch.clock or self.start_clock).reserve(dispatch)
                if pause <= 0:
                    self._active += 1
                    return self._cooldown_generation
            if not dispatch.sleep(pause, dispatch.cancel):
                raise TranslationCancelledError("cancelled during DLX pacing")

    def _request(
        self, payload: dict[str, list[str] | str], texts: Sequence[str]
    ) -> list[TranslationResult]:
        started = monotonic()
        response = None
        url, headers, base_url = self._server
        try:
            response = self._client.post(url, json=payload, headers=headers, timeout=self._timeout)
        except httpx.TimeoutException as exc:
            log.warning("DLX request timed out after %.0f s", self._timeout)
            self._on_no_answer(base_url)
            raise ProviderUnavailableError("DLX did not answer in time") from exc
        except httpx.TransportError as exc:
            log.warning("DLX unreachable: %s", type(exc).__name__)
            self._on_no_answer(base_url)
            raise ProviderUnavailableError("DLX is unreachable") from exc
        finally:
            if self._diagnostics is not None:
                self._record_attempt(started, response, len(texts))

        assert response is not None
        if response.status_code != httpx.codes.OK:
            raise _status_error(response)
        return _parse_success(_json_or_none(response), texts)

    def _record_attempt(self, started: float, response: httpx.Response | None, texts: int) -> None:
        assert self._diagnostics is not None
        elapsed = monotonic() - started
        if response is None:
            self._diagnostics.append(ProviderAttempt(PROVIDER_NAME, elapsed, None, texts=texts))
            return
        cache_header = response.headers.get("X-DLX-Cache", "").strip().lower()
        cache: Literal["hit", "miss"] | None = None
        if cache_header == "hit":
            cache = "hit"
        elif cache_header == "miss":
            cache = "miss"
        self._diagnostics.append(
            ProviderAttempt(
                PROVIDER_NAME,
                elapsed,
                response.status_code,
                parse_retry_after(response.headers.get("Retry-After")),
                cache,
                texts=texts,
            )
        )


def _clean_all[T: TranslationResult | None](
    results: Sequence[T], terms: Sequence[InsertedTerms | None]
) -> list[T | TranslationResult]:
    return [
        result
        if result is None or item is None
        else replace(result, text=item.clean(result.text), has_terms=True)
        for result, item in zip(results, terms, strict=True)
    ]


def _json_or_none(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _status_error(response: httpx.Response) -> TranslationError:
    status = response.status_code
    too_large = status == httpx.codes.REQUEST_ENTITY_TOO_LARGE
    # A 413 means the server rejected a request that passed local validation.
    log.log(logging.ERROR if too_large else logging.WARNING, "DLX answered HTTP %d", status)
    if status == httpx.codes.UNAUTHORIZED:
        return DlxAuthError("DLX authentication failed (HTTP 401)")
    if status == httpx.codes.FORBIDDEN:
        return DlxForbiddenError("Access to the translation request was denied (HTTP 403)")
    if status == httpx.codes.TOO_MANY_REQUESTS:
        retry_after = parse_retry_after(response.headers.get("Retry-After"))
        return RateLimitedError("The DLX request was rate-limited (HTTP 429)", retry_after)
    if too_large:
        return TextTooLongError("DLX rejected the request as too large (HTTP 413)")
    if status >= httpx.codes.INTERNAL_SERVER_ERROR:
        return ProviderUnavailableError(f"DLX error (HTTP {status})")
    return TranslationError(f"DLX error (HTTP {status})")


def _parse_success(body: Any, texts: Sequence[str]) -> list[TranslationResult]:
    if not isinstance(body, dict):
        raise ProviderUnavailableError("DLX sent a response that is not a JSON object")
    data: Any = body.get("data")
    if isinstance(data, str):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(t, str) for t in data):
        raise ProviderUnavailableError("DLX sent a response without translations")
    translations: list[str] = data
    if len(translations) != len(texts):
        raise ProviderUnavailableError(
            f"DLX returned {len(translations)} translations for {len(texts)} texts"
        )
    detected = _detected_language(body.get("source_lang"))
    results = [TranslationResult(t, detected, PROVIDER_NAME) for t in translations]
    answers = [
        None if text.strip() and not result.text.strip() else result
        for text, result in zip(texts, results, strict=True)
    ]
    if None in answers:
        log.warning("DLX returned a blank translation")
        error = BlankTranslationError("DLX returned a blank translation")
        if any(result is not None and result.text.strip() for result in answers):
            raise PartialTranslationError(answers, error)
        raise error
    return results


def _detected_language(code: Any) -> Language | None:
    if not isinstance(code, str) or not code:
        return None
    try:
        language = Language.from_code(code)
    except ValueError:
        log.debug("DLX reported an unknown source language")
        return None
    return None if language is Language.AUTO else language
