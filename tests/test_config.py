"""Exercise settings defaults, source priority, and JSON persistence."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from dlx_tray import APP_NAME, config
from dlx_tray.config import PageStyle, Settings, portable_preferences
from dlx_tray.core.models import AnalysisTier, Formality, Language, StylisticRegister
from dlx_tray.core.retry import RetryPolicy


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in os.environ:
        if key.upper().startswith("DLX_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    ("system_language", "expected"),
    [("uk_UA", "uk"), ("Ukrainian_Ukraine", "uk"), ("en_US", "en"), ("de_DE", "en"), (None, "en")],
)
def test_missing_file_uses_defaults(
    monkeypatch: pytest.MonkeyPatch, system_language: str | None, expected: str
) -> None:
    monkeypatch.setattr(config.locale, "getlocale", lambda: (system_language, None))
    settings = Settings.load()
    assert settings.source_lang is Language.AUTO
    assert settings.target_lang is Language.UK
    assert settings.chunk_size == 1500
    assert settings.request_delay == 0
    assert settings.retries == 3
    assert RetryPolicy(max_attempts=settings.max_attempts).max_attempts == 4
    assert settings.history_enabled and settings.history_limit == 500
    assert settings.theme == "system"
    assert settings.ui_language == expected


def test_load_applies_environment_then_dotenv_then_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "custom.json"
    path.write_text(
        '{"chunk_size": 900, "request_delay": 4, "target_lang": "en-gb", "retries": 0}',
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "DLX_CHUNK_SIZE=1100\nDLX_REQUEST_DELAY=2.5\nUNRELATED=1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DLX_CHUNK_SIZE", "1200")
    settings = Settings.load(path)
    assert settings.chunk_size == 1200
    assert settings.request_delay == 2.5
    assert settings.target_lang is Language.EN_GB
    assert settings.max_attempts == 1


def test_legacy_profile_term_budget_is_capped_without_losing_settings(tmp_path: Path) -> None:
    path = tmp_path / "legacy.json"
    path.write_text('{"term_extraction_budget": 60000, "target_lang": "FR"}', encoding="utf-8")
    settings = Settings.load(path)
    assert settings.term_extraction_budget == 45_000
    assert settings.target_lang is Language.FR


def test_frozen_app_ignores_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("DLX_CHUNK_SIZE=300\n", encoding="utf-8")
    monkeypatch.setattr(config.sys, "frozen", True, raising=False)
    assert Settings.load().chunk_size == 1500


@pytest.mark.parametrize(
    ("stored_delay", "expected"), [(None, 0), (2.5, 0), (1.0, 1.0), (5.0, 5.0)]
)
def test_migrate_unversioned_profile(
    tmp_path: Path, stored_delay: float | None, expected: float
) -> None:
    path = tmp_path / "settings.json"
    data: dict[str, object] = {}
    if stored_delay is not None:
        data = {"request_delay": stored_delay, "theme": "dark"}
        path.write_text(json.dumps(data), encoding="utf-8")
        data["request_delay"] = expected

    assert Settings.load(path, migrate=True).request_delay == expected
    assert json.loads(path.read_text(encoding="utf-8")) == data | {
        "settings_version": 3,
        "dlx_mode": "dlx_with_deepl_fallback",
    }


def test_migration_uses_json_and_preserves_override_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"request_delay": 2.5}', encoding="utf-8")
    (tmp_path / ".env").write_text("DLX_REQUEST_DELAY=1\n", encoding="utf-8")
    monkeypatch.setenv("DLX_REQUEST_DELAY", "5")
    monkeypatch.setenv("DLX_SETTINGS_VERSION", "99")

    settings = Settings.load(path, migrate=True)
    assert settings.request_delay == 5
    assert settings.is_overridden("request_delay")
    assert settings.settings_version == 3
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "request_delay": 0,
        "settings_version": 3,
        "dlx_mode": "dlx_with_deepl_fallback",
    }

    monkeypatch.delenv("DLX_REQUEST_DELAY")
    assert Settings.load(path, migrate=True).request_delay == 1
    assert Settings.load(path, env_file=None, migrate=True).request_delay == 0


def test_v1_settings_migrate_without_changing_explicit_delay_or_persisting_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        '{"settings_version": 1, "request_delay": 2.5, "provider_mode": "official_only", '
        '"cloud_api_token": "legacy-stray-value"}',
        encoding="utf-8",
    )
    monkeypatch.setenv("DLX_GEMINI_PAID_KEY", "environment-override")
    settings = Settings.load(path, env_file=None, migrate=True)
    assert settings.settings_version == 3
    assert settings.request_delay == 2.5
    assert settings.dlx_mode == "official_only"
    assert settings.stylistic_register == "neutral"
    assert settings.gemini_paid_key is not None
    assert settings.gemini_paid_key.get_secret_value() == "environment-override"
    assert "cloud_api_token" not in json.loads(path.read_text(encoding="utf-8"))
    settings.save(path)
    assert "cloud_api_token" not in json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("legacy_mode", "dlx_mode"),
    [
        ("automatic", "dlx_with_deepl_fallback"),
        ("cloud_only", "dlx_with_deepl_fallback"),
        ("dlx_only", "dlx_only"),
        ("official_only", "official_only"),
    ],
)
def test_v2_migration_retires_hybrid_routing_and_keeps_preferences(
    tmp_path: Path, legacy_mode: str, dlx_mode: str
) -> None:
    path = tmp_path / "settings.json"
    preserved = {
        "request_delay": 2.5,
        "stylistic_register": "academic",
        "style_context": "historical sources",
        "include_notes": True,
        "history_limit": 17,
    }
    data = preserved | {
        "settings_version": 2,
        "provider_mode": legacy_mode,
        "hybrid_dlx_threshold": 630,
    }
    path.write_text(json.dumps(data), encoding="utf-8")

    preview = Settings.load(path, env_file=None)
    assert preview.dlx_mode == dlx_mode
    assert json.loads(path.read_text(encoding="utf-8")) == data
    migrated = Settings.load(path, env_file=None, migrate=True)
    assert migrated.settings_version == 3 and migrated.dlx_mode == dlx_mode
    assert migrated.model_dump(mode="json").items() >= preserved.items()
    assert json.loads(path.read_text(encoding="utf-8")) == preserved | {
        "dlx_mode": dlx_mode,
        "settings_version": 3,
    }


@pytest.mark.parametrize("saved_delay", [0, 2.5])
def test_failed_migration_uses_migrated_delay_and_can_be_persisted_later(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, saved_delay: float
) -> None:
    path = tmp_path / "settings.json"
    legacy = '{"request_delay": 2.5, "theme": "dark"}'
    path.write_text(legacy, encoding="utf-8")

    def fail_replace(source: Path, target: Path) -> Path:
        raise PermissionError("destination is read-only")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_replace)
        settings = Settings.load(path, migrate=True)
        assert settings.request_delay == 0
        assert settings.migration_error == "PermissionError"
        assert path.read_text(encoding="utf-8") == legacy

    updated = settings.model_copy(update={"request_delay": saved_delay, "history_enabled": False})
    updated.save(path, changes_from=settings)
    restarted = Settings.load(path, migrate=True)
    assert restarted.request_delay == saved_delay
    assert restarted.theme == "dark"
    assert not restarted.history_enabled
    assert restarted.migration_error is None
    assert json.loads(path.read_text(encoding="utf-8"))["settings_version"] == 3


def test_save_preserves_preferences_shadowed_by_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"chunk_size": 900}', encoding="utf-8")
    (tmp_path / ".env").write_text("DLX_REQUEST_DELAY=6\nTHEME=light\n", encoding="utf-8")
    monkeypatch.setenv("DLX_CHUNK_SIZE", "1200")
    settings = Settings.load(path)
    assert settings.chunk_size == 1200
    assert settings.request_delay == 6
    assert settings.theme == "system"
    settings.history_enabled = False
    settings.save(path)

    monkeypatch.delenv("DLX_CHUNK_SIZE")
    loaded = Settings.load(path, env_file=None)
    assert loaded.chunk_size == 900
    assert loaded.request_delay == 0
    assert not loaded.history_enabled
    assert "request_delay" not in json.loads(path.read_text(encoding="utf-8"))


def test_partial_saves_merge_edits_from_two_settings_snapshots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"chunk_size": 900, "retries": 2, "deepl_api_key": "stale"}', encoding="utf-8")
    monkeypatch.setenv("DLX_RETRIES", "1")
    first, second = Settings.load(path), Settings.load(path)
    first.model_copy(update={"chunk_size": 200}).save(path, changes_from=first)
    second.model_copy(update={"request_delay": 2.5}).save(path, changes_from=second)

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "chunk_size": 200,
        "dlx_mode": "dlx_with_deepl_fallback",
        "settings_version": 3,
        "request_delay": 2.5,
        "retries": 2,
    }


def test_round_trip_keeps_preferences_and_excludes_runtime_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = {
        "deepl_api_key": "test-key",
        "deeplx_token": "test-token",
        "deeplx_url": "http://localhost:1234/",
        "log_level": "DEBUG",
    }
    path = tmp_path / APP_NAME / "settings.json"
    for field, value in runtime.items():
        monkeypatch.setenv(f"DLX_{field.upper()}", value)

    settings = Settings.load()
    assert settings.deepl_api_key is not None
    assert settings.deepl_api_key.get_secret_value() == "test-key"
    assert settings.deeplx_token is not None
    assert settings.deeplx_token.get_secret_value() == "test-token"
    assert str(settings.deeplx_url) == runtime["deeplx_url"]
    assert settings.log_level == "DEBUG"
    settings.formality = Formality.MORE
    settings.save()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert not runtime.keys() & data.keys()

    for field in runtime:
        monkeypatch.delenv(f"DLX_{field.upper()}")
    path.write_text(json.dumps(data | runtime), encoding="utf-8")
    loaded = Settings.load()
    assert loaded.model_dump() == settings.model_dump()
    assert loaded.deepl_api_key is loaded.deeplx_token is loaded.deeplx_url is None
    assert loaded.log_level == "INFO"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CHUNK_SIZE", "1501"),
        ("REQUEST_DELAY", "nan"),
        ("RETRIES", "-1"),
        ("TARGET_LANG", "auto"),
        ("SOURCE_LANG", "EN-US"),
        ("DEEPLX_URL", "ftp://localhost"),
        ("LOG_LEVEL", "verbose"),
    ],
)
def test_invalid_override_is_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(f"DLX_{name}", value)
    with pytest.raises(ValidationError, match=name.lower()):
        Settings.load()


def test_address_of_the_former_ai_server_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    old = {"settings_version": 3, "cloud_url": "not even an address", "history_limit": 17}
    path.write_text(json.dumps(old), encoding="utf-8")
    settings = Settings.load(path, env_file=None, migrate=True)
    settings.save(path, changes_from=settings)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["history_limit"] == 17 and "cloud_url" not in saved


def test_remote_deeplx_with_a_token_needs_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DLX_DEEPLX_URL", "http://remote.example:1188")
    monkeypatch.setenv("DLX_DEEPLX_TOKEN", "secret-token")
    with pytest.raises(ValidationError, match="https://"):
        Settings.load()

    monkeypatch.setenv("DLX_DEEPLX_URL", "https://remote.example:1188")
    assert Settings.load().deeplx_url is not None


def test_invalid_language_is_not_echoed_in_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DLX_TARGET_LANG", "private-sentinel")
    with pytest.raises(ValidationError, match="Unknown language code") as error:
        Settings.load()
    assert "private-sentinel" not in str(error.value)


@pytest.mark.parametrize("content", ["[", "[]"])
def test_invalid_file_is_preserved(tmp_path: Path, content: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        Settings.load(path)
    assert path.read_text(encoding="utf-8") == content


def test_failed_save_preserves_previous_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"chunk_size": 700}', encoding="utf-8")
    settings = Settings.load(path)
    settings.chunk_size = 999

    def fail_replace(source: Path, target: Path) -> Path:
        raise PermissionError("destination locked")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(PermissionError, match="destination locked"):
        settings.save(path)
    assert Settings.load(path).chunk_size == 700
    assert set(tmp_path.iterdir()) == {path, tmp_path / "settings.json.lock"}


def test_capture_hotkey_gives_way_to_the_selection_of_an_older_profile(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"selection_hotkey": "Ctrl+Shift+Y"}', encoding="utf-8")
    assert Settings.load(path, env_file=None).capture_hotkey == ""

    path.write_text('{"selection_hotkey": "Ctrl+C,C"}', encoding="utf-8")
    assert Settings.load(path, env_file=None).capture_hotkey == "Ctrl+Shift+Y"

    path.write_text(
        '{"selection_hotkey": "Ctrl+Shift+K", "capture_hotkey": "ctrl+shift+k"}', encoding="utf-8"
    )
    settings = Settings.load(path, env_file=None)
    assert settings.capture_hotkey == "Ctrl+Shift+K" and settings.usable_capture_hotkey == ""
    with pytest.raises(ValueError, match="invalid hotkey"):
        settings.capture_hotkey = "Ctrl+C,C"


def test_a_cleared_capture_hotkey_does_not_come_back(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"selection_hotkey": "Ctrl+Shift+Y"}', encoding="utf-8")
    settings = Settings.load(path, env_file=None)
    updated = settings.model_copy()
    updated.selection_hotkey = "Ctrl+C,C"
    updated.save(path, changes_from=settings)

    assert Settings.load(path, env_file=None).capture_hotkey == ""


@pytest.mark.parametrize(
    ("saved", "expected"),
    [([3, 5], (3, 5)), (None, ()), ("3", ()), ([3, "x", True, -1, 2.5], (3,)), ({}, ())],
)
def test_chosen_glossaries_survive_a_damaged_list(
    tmp_path: Path, saved: object, expected: tuple[int, ...]
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"settings_version": 3, "chosen_glossaries": saved}), "utf-8")
    settings = Settings.load(path, env_file=None)
    assert settings.chosen_glossaries == expected
    settings.save(path)
    assert Settings.load(path, env_file=None).chosen_glossaries == expected


@pytest.mark.parametrize(("saved", "expected"), [(True, True), (False, False), ("yes?", False)])
def test_paused_glossaries_survive_damage(tmp_path: Path, saved: object, expected: bool) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"settings_version": 3, "glossaries_paused": saved}), "utf-8")
    assert Settings.load(path, env_file=None).glossaries_paused is expected


def test_styles_of_the_other_pages_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    # Written by 4.8.0, which kept the careful mode and had one style for every page.
    old = {"settings_version": 3, "stylistic_register": "literary", "analysis_tier": "deep"}
    path.write_text(json.dumps(old), encoding="utf-8")
    settings = Settings.load(path, env_file=None)
    assert settings.stylistic_register == "literary"
    assert settings.file_style is None and settings.image_style is None

    chosen = PageStyle(style=StylisticRegister.OFFICIAL, style_context="  A   contract ")
    updated = settings.model_copy(update={"file_style": chosen})
    updated.save(path, changes_from=settings)
    restarted = Settings.load(path, env_file=None)
    assert restarted.file_style == chosen and restarted.image_style is None
    assert chosen.options.style_context == "A contract"
    assert PageStyle.of(replace(chosen.options, analysis_tier=AnalysisTier.DEEP)) == chosen


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (
            ["Game.EXE", r"C:\Apps\Other.exe", "game.exe", " x.exe "],
            ("game.exe", "other.exe", "x.exe"),
        ),
        (["notes.txt", ".exe", 3, None, ""], ()),
        ("game.exe; Other.exe", ("game.exe", "other.exe")),
        (7, ()),
        (None, ()),
        ([f"{number}.exe" for number in range(200)], tuple(f"{n}.exe" for n in range(100))),
    ],
)
def test_a_damaged_list_of_apps_does_not_stop_the_start(
    saved: object, expected: tuple[str, ...]
) -> None:
    assert Settings.model_validate({"ignored_apps": saved}).ignored_apps == expected


def test_the_apps_and_the_languages_of_the_popup_are_in_a_backup() -> None:
    data: dict[str, object] = {
        "ignored_apps": ["game.exe"],
        "second_lang": "DE",
        "popup_lang": "PL",
    }
    assert portable_preferences(data) == data
    # A backup of an earlier version, and one with a language that nobody can translate into.
    assert Settings.model_validate(portable_preferences({"second_lang": "DE"})).popup_lang is None
    assert portable_preferences({"theme": "dark", "popup_lang": "AUTO"}) == {"theme": "dark"}


def test_the_apps_can_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DLX_IGNORED_APPS", "game.exe;Other.exe")
    settings = Settings.load()
    assert settings.ignored_apps == ("game.exe", "other.exe")
    assert settings.is_overridden("ignored_apps")
