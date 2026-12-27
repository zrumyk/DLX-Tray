"""Do the same invented work in two versions, to compare its requests and its saved data.

``tests/fixtures/v4.9.0`` holds what v4.9.0 has sent and saved. To write such a folder with another
version, copy this file into a checkout of it and run ``python -m tests.fakes.saved_data FOLDER``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from threading import Event
from typing import Any

import httpx
import respx

from dlx_tray.core.models import (
    AnalysisTier,
    Formality,
    GlossaryEntry,
    Language,
    NoteKind,
    PhilologicalNote,
    SegmentAnnotation,
    StylisticRegister,
    TranslationAnnotations,
    TranslationOptions,
)
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.providers.gemini import URL, GeminiTranslator
from dlx_tray.providers.gemini_usage import GeminiUsage
from dlx_tray.services import backup
from dlx_tray.services.cache import TranslationCache, translation_key
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryStore, SavedStore, Translation
from dlx_tray.services.term_extraction import extraction_request

NOW = 1_798_200_000.0
KEYS: Any = {"free": "invented-free-key", "paid": "invented-paid-key"}
CACHE = "cache.sqlite3"
USAGE = "gemini-usage.sqlite3"
BACKUP = "data.dlxbackup"
HARBOUR = GlossaryEntry("harbour", "гавань", 2, "noun", "a place for ships")
NOTE = PhilologicalNote(NoteKind.IDIOM, "«Harbour» is an invented note")
ANNOTATIONS = TranslationAnnotations(
    StylisticRegister.LITERARY, (SegmentAnnotation(0, 0, ("cloud_ai",), (HARBOUR,), (NOTE,)),)
)
SEGMENTS = [
    "The harbour was quiet, and I waited for the ferry.",
    "“You are late,” she said.",
    'Read the <hl id="1">old timetable</hl> first.',
    "A long day ends. " * 30,
]
JOBS: dict[str, tuple[Language, Language, TranslationOptions]] = {
    "plain": (Language.EN, Language.UK, TranslationOptions()),
    "literary": (
        Language.AUTO,
        Language.UK,
        TranslationOptions(
            register=StylisticRegister.LITERARY,
            style_context="A sea story",
            glossary=(HARBOUR,),
            include_notes=True,
            document_brief="The narrator is a woman.",
            editorial_check=True,
        ),
    ),
    # Without the editorial check, so that the cache keeps its notes and the found language.
    "noted": (
        Language.AUTO,
        Language.UK,
        TranslationOptions(register=StylisticRegister.JOURNALISTIC, include_notes=True),
    ),
    "deep": (
        Language.DE,
        Language.EN_GB,
        TranslationOptions(
            analysis_tier=AnalysisTier.DEEP,
            register=StylisticRegister.ACADEMIC,
            glossary=(HARBOUR,),
        ),
    ),
}


def _answer(request: httpx.Request) -> httpx.Response:
    data = json.loads(json.loads(request.content)["input"])
    if "pairs" in data:
        first = data["pairs"][0]
        answer: object = {
            "repairs": [{"index": first["index"], "text": "Repaired", "reason": "Invented"}]
        }
    elif isinstance(data["segments"][0], str):
        answer = {"document_brief": "Invented", "terms": []}
    else:
        notes = [{"kind": NOTE.kind, "text": NOTE.text}] if data["include_notes"] else None
        answer = {
            "voices": "-",
            "segments": [
                {"index": item["index"], "text": f"T {item['text']}"}
                | ({"notes": notes} if notes else {})
                | ({"detected_source": "EN"} if data["source_lang"] == "auto" else {})
                for item in data["segments"]
            ],
        }
    content = [{"type": "text", "text": json.dumps(answer)}]
    return httpx.Response(
        200,
        json={
            "status": "completed",
            "steps": [{"type": "model_output", "content": content}],
            "usage": {
                "total_input_tokens": 1_000,
                "total_output_tokens": 200,
                "total_thought_tokens": 50,
            },
        },
    )


def translate(folder: Path) -> tuple[list[bytes], dict[str, list[str]]]:
    """Run every job with the cache and the usage of the folder. Return the requests and texts."""
    usage = GeminiUsage(folder / USAGE, now=lambda: NOW)
    client = GeminiTranslator(KEYS, usage)
    texts: dict[str, list[str]] = {}
    with respx.mock(assert_all_called=False) as router:
        route = router.post(URL).mock(side_effect=_answer)
        for name, (source, target, options) in JOBS.items():
            job = TranslationJob(
                translator=client, cache=TranslationCache(folder / CACHE), request_delay=0
            )
            parts: list[str] = []
            result = job.run(
                "",
                source,
                target,
                file_segments=SEGMENTS,
                file_hyperlinks=frozenset({2}),
                on_segment=parts.append,
                options=options,
            )
            notes = [note.text for segment in result.segment_notes for note in segment]
            texts[name] = [*parts, *notes]
        return [call.request.content for call in route.calls], texts


def search_terms(folder: Path) -> bytes:
    """Search for terms with the paid key. No cache answers that."""
    client = GeminiTranslator(KEYS | {"free": None}, GeminiUsage(folder / USAGE, now=lambda: NOW))
    with respx.mock as router:
        route = router.post(URL).mock(side_effect=_answer)
        client.extract_terms(
            extraction_request(SEGMENTS[:2], Language.EN, Language.UK, cancel=Event())
        )
        return route.calls.last.request.content


def cache_keys() -> dict[str, str]:
    keys = {
        f"{name}, {provider}": translation_key(
            provider,
            source,
            target,
            Formality.MORE,
            SEGMENTS[0],
            options,
            preceding_source="Before.",
        )
        for name, (source, target, options) in JOBS.items()
        for provider in ("cloud_ai", "dlx", "deepl")
    }
    keys["terms in DLX"] = translation_key(
        "dlx",
        Language.EN,
        Language.UK,
        Formality.DEFAULT,
        SEGMENTS[0],
        inserted_terms=[("harbour", "гавань")],
    )
    return {name: key.hex() for name, key in keys.items()}


def digests(requests: list[bytes]) -> list[str]:
    return [hashlib.sha256(request).hexdigest() for request in requests]


def write(folder: Path) -> None:
    folder.mkdir(parents=True)
    requests, texts = translate(folder)
    requests.append(search_terms(folder))
    expected = {"requests": digests(requests), "texts": texts, "cache_keys": cache_keys()}
    (folder / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    glossary = Glossary("Sea", Language.EN, Language.UK, "Invented")
    GlossaryStore(folder / backup.GLOSSARIES).save(glossary, [HARBOUR])
    entry = Translation(
        source_lang=Language.EN,
        target_lang=Language.UK,
        source_text="harbour",
        target_text="гавань",
        provider="cloud_ai",
        annotations=ANNOTATIONS,
    )
    history = HistoryStore(folder / backup.HISTORY, 10)
    history.add(
        source_lang=entry.source_lang,
        target_lang=entry.target_lang,
        source_text=entry.source_text,
        target_text=entry.target_text,
        provider=entry.provider,
        annotations=entry.annotations,
    )
    SavedStore(folder / backup.HISTORY).add(entry)
    (folder / backup.SETTINGS).write_text('{"settings_version": 3}\n', encoding="utf-8")
    backup.create(folder, folder / BACKUP, version="4.9.0", with_history=True)
    with closing(sqlite3.connect(folder / CACHE)) as connection, connection:
        # The entries must not end after 30 days.
        connection.execute("UPDATE translations SET expires = ?", (2**62,))


if __name__ == "__main__":
    write(Path(sys.argv[1]))
