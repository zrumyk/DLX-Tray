"""Send one HTTP request that the user can cancel."""

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from threading import Event

import httpx

from dlx_tray.core.models import TranslationCancelledError, TranslationError

_CANCEL_POLL = 0.05


def _client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    try:
        return httpx.AsyncClient(timeout=timeout, trust_env=True, follow_redirects=False)
    except (ImportError, ValueError):
        # Windows can name a SOCKS proxy, which httpx cannot use here.
        raise TranslationError("The proxy of the system is not supported") from None


async def _send(
    method: str,
    url: str,
    headers: Mapping[str, str],
    json: object,
    timeout: httpx.Timeout,
    cancel: Event,
) -> httpx.Response:
    async with _client(timeout) as client:
        task = asyncio.create_task(client.request(method, url, headers=headers, json=json))
        try:
            while not task.done():
                if cancel.is_set():
                    raise TranslationCancelledError("Cancelled during the request")
                await asyncio.wait((task,), timeout=_CANCEL_POLL)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


def send_cancellable(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    json: object,
    timeout: httpx.Timeout,
    cancel: Event,
) -> httpx.Response:
    return asyncio.run(_send(method, url, headers, json, timeout, cancel))
