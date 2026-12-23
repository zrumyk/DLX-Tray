"""Edit, check and save settings through the controller."""

from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from pydantic import AnyHttpUrl
from pytestqt.qtbot import QtBot

from dlx_tray.config import Settings
from dlx_tray.contracts.cloud_v1 import MeResponse
from dlx_tray.core.models import AuthError, CloudAuthError, Formality, ProviderUnavailableError
from dlx_tray.ui.settings_controller import Credentials, SettingsController


def _wait(qtbot: QtBot, settings: SettingsController) -> None:
    qtbot.waitUntil(lambda: not settings.is_busy)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (None, "DeepL accepted the API key."),
        (AuthError, "DeepL rejected the API key."),
        (ProviderUnavailableError, "Could not verify the key. Check the connection and retry."),
    ],
)
def test_key_check_locks_changes_until_it_finishes(
    qtbot: QtBot, error: type[Exception] | None, message: str
) -> None:
    release = Event()

    def check(key: str) -> None:
        assert key == "test-key" and release.wait(timeout=5)
        if error:
            raise error("sensitive detail")

    save = Mock()
    settings = SettingsController(Settings(), Credentials(), save=save, check_key=check)
    settings.check_key()
    assert not settings.is_busy and not settings.can_check_key and not settings.can_edit_formality
    settings.edit("api_key", " test-key ")
    assert settings.can_edit_formality
    try:
        settings.check_key()
        assert settings.is_busy and settings.key_message == "Checking the API key…"
        assert not settings.can_check_key and not settings.can_clear_cache
        settings.save()
        save.assert_not_called()
    finally:
        release.set()
        settings.wait()
    _wait(qtbot, settings)
    assert settings.key_message == message
    settings.edit("dlx_mode", "dlx_only")
    assert not settings.key_message and not settings.can_edit_formality


def test_invalid_values_are_not_saved() -> None:
    save = Mock(return_value=None)
    settings = SettingsController(Settings(), Credentials(), save=save, check_key=Mock())
    rejected: list[str] = []
    settings.field_rejected.connect(rejected.append)
    for name, bad, good in (("retries", "", "0"), ("history_limit", "0", "7")):
        settings.edit(name, bad)
        settings.save()
        assert settings.message.startswith("Enter a retry count")
        settings.edit(name, good)
    for name, bad, good in (
        ("cloud_url", "http://cloud.example", ""),
        ("selection_hotkey", "Ctrl+Y", "ctrl+shift+k"),
        ("capture_hotkey", "Ctrl+C,C", "ctrl+shift+k"),
        ("capture_hotkey", "ctrl+shift+k", "ctrl+shift+m"),
    ):
        settings.edit(name, bad)
        settings.save()
        assert rejected[-1] == name
        settings.edit(name, good)
    assert "different hotkeys" in settings.message
    save.assert_not_called()
    settings.save()
    updated, key = save.call_args.args
    assert (updated.retries, updated.history_limit) == (0, 7)
    assert updated.selection_hotkey == "Ctrl+Shift+K" and key is None
    assert updated.capture_hotkey == "Ctrl+Shift+M"


def test_overrides_and_unedited_values_survive_saving(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DLX_CHUNK_SIZE", "1500")
    original = Settings.load(tmp_path / "settings.json", env_file=None)
    original.request_delay = 0.0625
    original.history_limit = 125
    save = Mock(return_value=None)
    check = Mock()
    settings = SettingsController(
        original,
        Credentials("env-key", True, "env-token", True),
        save=save,
        check_key=check,
    )
    assert settings.is_overridden("chunk_size")
    assert not settings.values["api_key"] and not settings.values["cloud_token"]
    settings.check_key()
    _wait(qtbot, settings)
    check.assert_called_once_with("env-key")
    # The form shows three decimals. Returning to the shown value keeps the saved one.
    assert settings.values["request_delay"] == 0.063
    settings.edit("request_delay", 0.5)
    settings.edit("request_delay", 0.063)
    settings.edit("history_limit", "")
    settings.edit("history_enabled", False)
    assert settings.values["history_limit"] == "125" and not settings.can_edit_history_limit
    settings.edit("formality", Formality.MORE)
    with qtbot.waitSignal(settings.saved):
        settings.save()
    updated, key = save.call_args.args
    assert updated.is_overridden("chunk_size") and updated.chunk_size == 1500
    assert updated.request_delay == 0.0625 and updated.formality is Formality.MORE
    assert updated.history_limit == 125 and not updated.history_enabled
    assert key == "env-key" and updated.cloud_api_token.get_secret_value() == "env-token"
    assert "env-key" not in repr(settings.credentials)
    assert "env-token" not in repr(settings.credentials)
    settings.edit("request_delay", 0.5)
    settings.save()
    assert save.call_args.args[0].request_delay == 0.5


def test_cloud_check_keeps_the_cache_epoch_for_the_checked_server(qtbot: QtBot) -> None:
    account = MeResponse(
        label="Fixture",
        allow_deep_tier=True,
        daily_chars_remaining=10,
        monthly_chars_remaining=20,
        cache_epoch="b" * 12,
    )
    check = Mock(side_effect=[account, CloudAuthError, OSError])
    save = Mock(return_value=None)
    original = Settings(cloud_url=AnyHttpUrl("https://old.example"))
    settings = SettingsController(
        original, Credentials(), save=save, check_key=Mock(), check_cloud_token=check
    )
    assert not settings.can_check_cloud
    settings.edit("cloud_token", "token")
    settings.edit("cloud_url", "https://new.example")
    settings.check_cloud()
    _wait(qtbot, settings)
    check.assert_called_once_with("https://new.example/", "token")
    assert "10 characters left today and 20 this month" in settings.cloud_message
    settings.save()
    assert save.call_args.args[0].cloud_cache_epoch == "b" * 12
    for message in ("rejected the token", "Could not verify"):
        settings.check_cloud()
        _wait(qtbot, settings)
        assert message in settings.cloud_message
    settings.edit("cloud_url", "")
    assert not settings.cloud_message


def test_autostart_changes_only_after_a_successful_save() -> None:
    save = Mock(side_effect=["Could not save settings.", None, None])
    change = Mock(side_effect=[PermissionError, None])
    settings = SettingsController(
        Settings(),
        Credentials(),
        save=save,
        check_key=Mock(),
        autostart_registered=False,
        set_autostart=change,
    )
    saved: list[bool] = []
    settings.saved.connect(lambda: saved.append(True))
    settings.edit("autostart", True)
    settings.save()
    assert settings.message == "Could not save settings."
    change.assert_not_called()
    settings.save()
    assert "Could not update Windows startup" in settings.message and not saved
    settings.save()
    change.assert_called_with(True)
    assert saved == [True]


def test_cache_clear_reports_the_outcome(qtbot: QtBot) -> None:
    clear = Mock(side_effect=[None, OSError])
    settings = SettingsController(
        Settings(), Credentials(), save=Mock(), check_key=Mock(), clear_cache=clear
    )
    for message in ("Translation cache cleared.", "Could not clear the translation cache."):
        settings.clear_cache()
        _wait(qtbot, settings)
        assert settings.message == message
