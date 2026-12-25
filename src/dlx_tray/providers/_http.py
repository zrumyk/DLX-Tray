"""Send one HTTP request that the user can cancel."""

import asyncio
from contextlib import suppress
from threading import Event

import httpx

from dlx_tray.core.models import TranslationCancelledError

_CANCEL_POLL = 0.05


async def _send(request: httpx.Request, timeout: httpx.Timeout, cancel: Event) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout, trust_env=True, follow_redirects=False) as client:
        task = asyncio.create_task(client.send(request))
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
    request: httpx.Request, timeout: httpx.Timeout, cancel: Event
) -> httpx.Response:
    request.extensions["timeout"] = timeout.as_dict()
    return asyncio.run(_send(request, timeout, cancel))
