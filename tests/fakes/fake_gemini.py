"""Answer requests to Gemini in the wire format of its Interactions API."""

import json
from pathlib import Path
from typing import Any, Literal

import httpx
import respx

from dlx_tray.contracts.gemini_requests import (
    EXTRACT_INSTRUCTION,
    V31_EDITORIAL_REPAIR_INSTRUCTION,
    VOICES_INSTRUCTION,
)
from dlx_tray.providers.gemini import URL, GeminiTranslator
from dlx_tray.providers.gemini_usage import GeminiUsage
from dlx_tray.secrets import GeminiPlan

type Task = Literal["translate", "polish", "extract"]
# All tasks go to one address. The instruction tells them apart.
_MARKS: dict[Task, str] = {
    "translate": VOICES_INSTRUCTION,
    "polish": V31_EDITORIAL_REPAIR_INSTRUCTION,
    "extract": EXTRACT_INSTRUCTION,
}


def gemini_route(router: Any, task: Task) -> respx.Route:
    mark = json.dumps(_MARKS[task].strip()[:60], ensure_ascii=False)[1:-1]
    return router.post(URL, content__contains=mark)


def gemini_answer(data: object) -> httpx.Response:
    text = data if isinstance(data, str) else json.dumps(data)
    return httpx.Response(
        200,
        json={
            "status": "completed",
            "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}],
            "usage": {
                "total_input_tokens": 1_000,
                "total_cached_tokens": 0,
                "total_output_tokens": 200,
                "total_thought_tokens": 50,
            },
        },
    )


def gemini_input(source: respx.Route | httpx.Request) -> dict[str, Any]:
    """Return what the model gets to read, of a request or of the last one of a route."""
    request = source.calls.last.request if isinstance(source, respx.Route) else source
    return json.loads(json.loads(request.content)["input"])


def translate_all(request: httpx.Request, prefix: str = "Translated ") -> httpx.Response:
    segments = gemini_input(request)["segments"]
    return gemini_answer(
        {"segments": [{"index": item["index"], "text": prefix + item["text"]} for item in segments]}
    )


def gemini_client(folder: Path, **keys: str) -> GeminiTranslator:
    """A client with one or both keys, whose use is counted in the folder."""
    plans: dict[GeminiPlan, str | None] = {"free": keys.get("free"), "paid": keys.get("paid")}
    return GeminiTranslator(plans, GeminiUsage(folder / "gemini-usage.sqlite3"))
