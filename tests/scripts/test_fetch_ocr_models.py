"""Check the pinned OCR models and their download."""

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from dlx_tray.services.ocr import MODELS
from scripts import fetch_ocr_models


@pytest.fixture
def lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "lock.json"
    models = {"eng": hashlib.sha256(b"model").hexdigest()}
    path.write_text(
        json.dumps({"base_url": "https://example.org", "target": "models", "models": models}),
        encoding="utf-8",
    )
    monkeypatch.setattr(fetch_ocr_models, "ROOT", tmp_path)
    monkeypatch.setattr(fetch_ocr_models, "LOCK_FILE", path)
    monkeypatch.setattr(sys, "argv", ["fetch_ocr_models.py"])
    return path


def test_the_lock_pins_exactly_the_models_of_the_app() -> None:
    lock = json.loads(fetch_ocr_models.LOCK_FILE.read_text(encoding="utf-8"))

    used = {name for names in MODELS.values() for name in names.split("+")}
    assert set(lock["models"]) == used
    assert lock["revision"] in lock["base_url"]


def test_a_missing_model_is_downloaded_once(
    lock: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    download = Mock(side_effect=lambda _url, part, _sha256: part.write_bytes(b"model"))
    monkeypatch.setattr(fetch_ocr_models, "download", download)

    assert fetch_ocr_models.main() == 0
    assert fetch_ocr_models.main() == 0

    download.assert_called_once()
    assert download.call_args.args[0] == "https://example.org/eng.traineddata"
    assert [path.name for path in (tmp_path / "models").iterdir()] == ["eng.traineddata"]


def test_a_failed_download_keeps_the_present_model(
    lock: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "models" / "eng.traineddata"
    model.parent.mkdir()
    model.write_bytes(b"older")
    monkeypatch.setattr(fetch_ocr_models, "download", Mock(side_effect=ValueError("mismatch")))

    assert fetch_ocr_models.main() == 1
    assert model.read_bytes() == b"older"
