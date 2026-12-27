"""An update must neither change what goes to Gemini nor lose what v4.9.0 has saved."""

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from dlx_tray.contracts.gemini_requests import MODEL, prompt_epoch
from dlx_tray.core.models import Formality, Language
from dlx_tray.providers.gemini_usage import GeminiUsage
from dlx_tray.services import backup
from dlx_tray.services.cache import TranslationCache, translation_key
from dlx_tray.services.glossary import GlossaryStore
from dlx_tray.services.history import HistoryStore, SavedStore
from tests.fakes import saved_data

SAVED = Path(__file__).parent / "fixtures" / "v4.9.0"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return Path(shutil.copytree(SAVED, tmp_path / "data"))


@pytest.fixture
def expected() -> dict[str, Any]:
    return json.loads((SAVED / "expected.json").read_text(encoding="utf-8"))


def test_the_requests_to_gemini_are_the_same_bytes(
    tmp_path: Path, expected: dict[str, Any]
) -> None:
    """After a wanted change of a prompt, also change its version and write the folder again."""
    requests, texts = saved_data.translate(tmp_path)
    requests.append(saved_data.search_terms(tmp_path))
    assert saved_data.digests(requests) == expected["requests"]
    assert texts == expected["texts"]


def test_the_cache_keys_are_the_same(expected: dict[str, Any]) -> None:
    assert saved_data.cache_keys() == expected["cache_keys"]


def test_the_saved_cache_still_answers(folder: Path, expected: dict[str, Any]) -> None:
    requests, texts = saved_data.translate(folder)
    # Only the job with an editorial check asks again, for its draft and its check.
    assert saved_data.digests(requests) == expected["requests"][1:3]
    assert texts == expected["texts"]


def test_the_saved_usage_still_counts(folder: Path) -> None:
    usage = GeminiUsage(folder / saved_data.USAGE, now=lambda: saved_data.NOW)
    plans = usage.summary(saved_data.KEYS)
    # The jobs used the free key and the search for terms the paid one.
    assert (plans["free"].requests_month, plans["free"].tokens_month) == (5, 5 * 1_250)
    assert (plans["paid"].requests_month, plans["paid"].tokens_month) == (1, 1_250)
    assert plans["paid"].usd_month == pytest.approx(0.003375)


def test_the_saved_cache_keeps_notes_and_the_found_language(folder: Path) -> None:
    source, target, options = saved_data.JOBS["noted"]
    key = translation_key(
        "cloud_ai",
        source,
        target,
        Formality.DEFAULT,
        saved_data.SEGMENTS[0],
        options,
        ai_cache_epoch=prompt_epoch(MODEL),
    )
    result = TranslationCache(folder / saved_data.CACHE).lookup(key, "cloud_ai")
    assert result is not None
    assert result.notes == (saved_data.NOTE,) and result.detected_source is Language.EN


def test_the_saved_history_and_glossaries_are_readable(folder: Path) -> None:
    (entry,) = HistoryStore(folder / backup.HISTORY, 10).list()
    (saved,) = SavedStore(folder / backup.HISTORY).search("")
    for item in (entry, saved):
        assert (item.source_lang, item.target_lang) == (Language.EN, Language.UK)
        assert (item.source_text, item.target_text) == ("harbour", "гавань")
        assert item.provider == "cloud_ai" and item.annotations == saved_data.ANNOTATIONS
    store = GlossaryStore(folder / backup.GLOSSARIES)
    (glossary,) = store.list()
    assert glossary.id is not None and glossary.languages == (Language.EN, Language.UK)
    assert store.entries(glossary.id) == (saved_data.HARBOUR,)


def test_the_saved_backup_is_readable(folder: Path) -> None:
    result = backup.read(folder / saved_data.BACKUP)
    assert result.version == "4.9.0" and result.history is not None
    assert [replace(item, id=0) for item in result.history] == [
        replace(item, id=0) for item in HistoryStore(folder / backup.HISTORY, 10).list()
    ]
    assert result.saved[0].annotations == saved_data.ANNOTATIONS
    assert result.glossaries == backup.read_glossaries(folder / backup.GLOSSARIES)
