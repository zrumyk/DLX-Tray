"""Verify the privacy filter and packaged binary identity in support reports."""

import hashlib
import importlib
import json
import pkgutil
import re
from pathlib import Path
from threading import Event

import pytest

import dlx_tray
from dlx_tray.core import diagnostics
from dlx_tray.core.diagnostics import (
    DiagnosticSnapshot,
    DiagnosticTimeline,
    ProviderAttempt,
    RequestTotals,
    TrayWait,
)
from dlx_tray.core.models import Language, RateLimitedError
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services.diagnostics import markdown_report
from tests.fakes.fake_dlx import FakeDLXFactory

LEVEL = "2026-12-22 10:00:00,000 WARNING"


def reported(tmp_path: Path, *messages: str, logger: str = "dlx_tray.app") -> list[str]:
    """Log the messages and return their text in the report."""
    log_path = tmp_path / "dlx-tray.log"
    log_path.write_text(
        "".join(f"{LEVEL} {logger} {message}\n" for message in messages), encoding="utf-8"
    )
    report = markdown_report(
        binary=tmp_path / "no-binary",
        dlx_lock=tmp_path / "no-lock",
        log_path=log_path,
        provider=None,
        dlx_status="ready",
        rate_limited=False,
        key_state="not set",
        chunk_size=1500,
        request_delay=0,
        concurrency=None,
        retries=3,
        timeline=DiagnosticSnapshot(),
    )
    lines = report.partition("### Latest log lines\n\n")[2].splitlines()
    return [line.removeprefix(f"    {LEVEL} ") for line in lines]


def project_errors() -> list[str]:
    """Name every exception class defined in the application package."""
    names = set[str]()
    for module in pkgutil.walk_packages(dlx_tray.__path__, "dlx_tray."):
        if module.name == "dlx_tray.__main__":
            continue
        names.update(
            name
            for name, value in vars(importlib.import_module(module.name)).items()
            if isinstance(value, type)
            and issubclass(value, Exception)
            and value.__module__.startswith("dlx_tray.")
        )
    return sorted(names)


def test_report_names_every_project_error(tmp_path: Path) -> None:
    names = project_errors()
    assert {"LocalCooldownError", "CloudQuotaExceededError", "NoTextLayerError"} <= set(names)
    messages = [
        f"{message} ({name})"
        for name in names
        for message in ("Translation failed for chunk 1", "Term extraction failed")
    ]
    assert reported(tmp_path, *messages) == messages


@pytest.mark.parametrize(
    "message",
    [
        "DLX startup failed: DLX did not answer GET / within 7.5 s",
        "DLX startup failed: DLX exited with code -1 on startup (3 attempts)",
        "DLX startup failed: Bundled DLX failed SHA-256 verification",
        "DLX startup failed: DLX binary not found",
        "DLX startup failed: cannot start DLX (system error 1260)",
        "could not put DLX in a Job Object; it may outlive a crash",
        "DLX returned a blank translation",
        "File operation failed (error)",
        "Update check failed (rate_limited)",
        "Update download failed (mismatch)",
        "Could not start the installer (system error 225)",
        "The installer did not start its work",
        "The update dialog did not appear "
        "(stage offer, dialog without content, window shown, QML fine)",
        "The update dialog did not appear "
        "(stage offer, dialog failed, window hidden, QML other UpdateDialog.qml:-1)",
        "Could not save the update state (PermissionError)",
        "Could not install the capture hotkey (Windows error 5)",
        "Could not stop the selection hotkey thread",
        "The message loop of the capture hotkey failed",
        "Could not capture the screen",
        "Recognised an image of 836 x 540 pixels in 0.4 s (3 lines, confidence 95)",
        "Recognised an image of 836 x 540 pixels in 0.4 s (3 lines, confidence 95, auto)",
        "Could not recognise an image (OcrTimeoutError)",
        "Could not keep an unsaved translation (PermissionError)",
        "Could not read an unsaved translation (JSONDecodeError)",
        "Could not finish the work on a backup (DamagedBackupError)",
        "Could not restore the data (OSError)",
        "Could not start again (OSError)",
        "The restore at this start failed (space)",
        "Could not save the language of the screen (PermissionError)",
        "Settings operation failed (ProviderUnavailableError)",
        "Could not write translation cache (OperationalError)",
        "Could not access translation history (DatabaseError)",
        "Could not persist settings migration (PermissionError)",
        "Could not save window preferences (PermissionError)",
        "Gemini request failed (HTTP 429)",
        "Invalid Gemini answer (attempt 1)",
        "Could not read Windows startup settings (OSError)",
        "Could not update Windows startup settings (OSError)",
        "Could not collect diagnostics (OSError)",
        "Could not compile or read the Ukrainian UI catalog (OSError)",
        "Could not load the Ukrainian UI catalog",
        "Could not load the Ukrainian Qt catalog",
        "Could not restore the previous Gemini keys",
        "DLX unreachable: ConnectError",
        "Could not end DLX: PermissionError",
        "DLX ended by itself",
        "DLX does not answer any more",
        "DLX answers, so only the translation is slow",
        "DLX starts again in 2 s (1)",
        "DeepL key check failed (AuthorizationException)",
        "Translation provider dlx failed (LocalCooldownError), falling back to deepl",
        "Translation provider cloud_ai failed (CloudQuotaExceededError), falling back to deepl",
        "Unexpected translation worker failure (KeyError)",
        "File operation failed (PermissionError)",
        "Glossary operation failed (GlossaryFormatError)",
        "Could not read translation cache (DatabaseError)",
        "Could not save translation history (OperationalError)",
        "Could not save settings (PermissionError)",
        "Could not read deepl_api_key from Windows Credential Manager",
        "Could not update the stored Gemini keys",
        "Could not initialize single-instance control: OSError",
        "Stored gemini_free_key in Windows Credential Manager",
        "Removed deepl_api_key from Windows Credential Manager",
        "gemini_paid_key was not in Windows Credential Manager any more",
        "Keys at the start: DeepL none, free Gemini found, paid Gemini unreadable",
        "Keys after another try: DeepL found, free Gemini none, paid Gemini none",
    ],
)
def test_report_keeps_fixed_application_messages(tmp_path: Path, message: str) -> None:
    assert reported(tmp_path, message, f"{message} PRIVATE_PAYLOAD") == [message, "[redacted]"]


def test_report_keeps_the_message_but_not_an_unknown_error_name(tmp_path: Path) -> None:
    assert reported(
        tmp_path,
        "Unexpected translation worker failure (PRIVATE_PAYLOAD)",
        "DLX unreachable: PRIVATE_PAYLOAD",
    ) == ["Unexpected translation worker failure ([redacted])", "DLX unreachable: [redacted]"]


@pytest.mark.parametrize(
    "message",
    [
        "Translation failed for chunk 1 (KeyError: 'PRIVATE_PAYLOAD')",
        "Translation failed for chunk PRIVATE_PAYLOAD (KeyError)",
        "Translation provider PRIVATE_PAYLOAD failed (KeyError), falling back to deepl",
        "Translation provider dlx failed (KeyError), falling back to PRIVATE_PAYLOAD",
        "DLX startup failed: DLX binary not found: C:\\Users\\PRIVATE_PAYLOAD\\deeplx.exe",
        "DLX unreachable: https://user:PRIVATE_PAYLOAD@dlx.example/translate?token=PRIVATE_PAYLOAD",
        "DLX unreachable: ConnectError https://dlx.example/PRIVATE_PAYLOAD",
        "Could not read PRIVATE_PAYLOAD from Windows Credential Manager",
        "Authorization: Bearer PRIVATE_PAYLOAD",
        "PRIVATE_PAYLOAD:fx",
    ],
)
def test_report_redacts_text_keys_tokens_and_urls(tmp_path: Path, message: str) -> None:
    assert reported(tmp_path, message) == ["[redacted]"]


def test_report_reads_logger_names_with_digits(tmp_path: Path) -> None:
    message = "Could not install selection hotkey (Windows error 5)"
    assert reported(tmp_path, message, logger="dlx_tray.ui._win32_hotkey") == [message]


def test_report_keeps_safe_rotated_logs_and_only_attributes_matching_dlx(tmp_path: Path) -> None:
    binary = tmp_path / "deeplx.exe"
    dlx_lock = tmp_path / "deeplx.lock.json"
    log_path = tmp_path / "dlx-tray.log"
    original = b"synthetic original binary"
    digest = hashlib.sha256(original).hexdigest()
    binary.write_bytes(original)
    dlx_lock.write_text(
        json.dumps({"version": "v1.3.1", "source_build": {"sha256": digest}}),
        encoding="utf-8",
    )
    log_prefix = "2026-11-27 10:00:00,000 INFO dlx_tray.app "
    log_path.with_suffix(".log.2").write_text(
        f"{log_prefix}DLX stopped (pid 10)\n", encoding="utf-8"
    )
    log_path.with_suffix(".log.1").write_text(
        f"{log_prefix}DLX stopped (pid 11)\n", encoding="utf-8"
    )
    log_path.write_text(
        f"{log_prefix}DLX stopped (pid 12)\n"
        f"{log_prefix}Translation failed for chunk 1 (DlxAuthError)\n"
        f"{log_prefix}Translation failed for chunk 2 (DlxForbiddenError)\n"
        f"{log_prefix}Translation failed for chunk 3 (DlxForbiddenError) PRIVATE_PAYLOAD\n"
        f"{log_prefix}DLX stopped (pid 13) PRIVATE_PAYLOAD\n"
        f"{log_prefix}Cloud request https://test:CLOUD_PASSWORD@cloud.example/v1/me\n"
        f"{log_prefix}Cloud authorization Bearer CLOUD_BEARER_FIXTURE\n"
        "continuation PRIVATE_PAYLOAD\n",
        encoding="utf-8",
    )

    def report() -> str:
        return markdown_report(
            binary=binary,
            dlx_lock=dlx_lock,
            log_path=log_path,
            provider=None,
            dlx_status="ready",
            rate_limited=False,
            key_state="not set",
            chunk_size=1400,
            request_delay=0,
            concurrency=None,
            retries=3,
            timeline=DiagnosticSnapshot(),
        )

    result = report()
    assert "Bundled DLX version: v1.3.1" in result
    assert f"Bundled DLX SHA-256: {digest}" in result
    assert "DeepL API key: not set" in result
    assert result.index("(pid 10)") < result.index("(pid 11)") < result.index("(pid 12)")
    assert "Translation failed for chunk 1 (DlxAuthError)" in result
    assert "Translation failed for chunk 2 (DlxForbiddenError)" in result
    assert result.count("[redacted]") == 5
    assert "PRIVATE_PAYLOAD" not in result
    assert "CLOUD_PASSWORD" not in result and "CLOUD_BEARER_FIXTURE" not in result

    replacement = b"synthetic replacement binary"
    binary.write_bytes(replacement)
    result = report()
    assert "Bundled DLX version: unknown" in result
    assert f"Bundled DLX SHA-256: {hashlib.sha256(replacement).hexdigest()}" in result


def test_reports_active_retry_once_before_and_after_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeline = DiagnosticTimeline()
    now = 100.0
    monkeypatch.setattr(diagnostics, "monotonic", lambda: now)

    def cancel_during_retry(seconds: float, cancel: Event) -> bool:
        nonlocal now
        now += 2.0
        snapshot = timeline.snapshot()
        assert snapshot.events == (TrayWait(seconds, 2.0, "retry", in_progress=True),)
        assert snapshot.retry_waits == 1
        assert snapshot.retry_elapsed == 2.0
        report = markdown_report(
            binary=tmp_path / "no-binary",
            dlx_lock=tmp_path / "no-lock",
            log_path=tmp_path / "no-log",
            provider="dlx",
            dlx_status="external",
            rate_limited=True,
            key_state="not set",
            chunk_size=1500,
            request_delay=0,
            concurrency=2,
            retries=1,
            timeline=snapshot,
        )
        assert "Retry waits (session): 1, 2.000 s total elapsed" in report
        assert "Retry wait: 30 s scheduled, 2.000 s elapsed (in progress)" in report
        now += 1.0
        cancel.set()
        return False

    assert not timeline.wait(30, Event(), sleep=cancel_during_retry, kind="retry")
    snapshot = timeline.snapshot()
    assert snapshot.events == (TrayWait(30, 3.0, "retry"),)
    assert snapshot.retry_waits == 1
    assert snapshot.retry_elapsed == 3.0


def test_counts_requests_texts_and_overlapping_cooldowns(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr(diagnostics, "monotonic", lambda: now)
    timeline = DiagnosticTimeline()
    # More attempts than the event list keeps.
    for texts in (*[1] * 29, 31):
        timeline.append(ProviderAttempt("dlx", 0.5, 200, texts=texts))
    timeline.append(ProviderAttempt("cloud_ai", 0.5, 200))
    timeline.cooldown(15)
    now += 5
    timeline.cooldown(20)
    now += 1
    snapshot = timeline.snapshot()
    assert snapshot.requests == {"dlx": RequestTotals(30, 60, 31)}
    assert (snapshot.cooldowns, snapshot.cooldown_elapsed, snapshot.cooldown_remaining) == (
        2,
        6,
        19,
    )
    now += 100
    snapshot = timeline.snapshot()
    assert (snapshot.cooldown_elapsed, snapshot.cooldown_remaining) == (25, 0)


def test_report_shows_grouping_and_cooldown_without_user_text(
    tmp_path: Path, fake_dlx: FakeDLXFactory
) -> None:
    timeline = DiagnosticTimeline()
    with (
        fake_dlx(["ok", "429-retry-after"]) as server,
        DeeplxTranslator(server.url, server.token, diagnostics=timeline) as translator,
    ):
        job = TranslationJob(
            translator=translator, retry_policy=RetryPolicy(max_attempts=1), diagnostics=timeline
        )
        job.run("PRIVATE one\n\nPRIVATE two\n\nPRIVATE six", Language.EN, Language.UK)
        result = job.run("PRIVATE last", Language.EN, Language.UK)
        assert isinstance(result.error, RateLimitedError)
    report = markdown_report(
        binary=tmp_path / "no-binary",
        dlx_lock=tmp_path / "no-lock",
        log_path=tmp_path / "no-log",
        provider="dlx",
        dlx_status="external",
        rate_limited=True,
        key_state="not set",
        chunk_size=1500,
        request_delay=0,
        concurrency=2,
        retries=0,
        timeline=timeline.snapshot(),
    )
    assert (
        "- DLX translation requests (session): 2, texts per request: 2.0 average, 3 maximum"
        in report
    )
    assert re.search(
        r"- DLX cooldowns \(session\): 1, 0\.\d{3} s elapsed, 8\.\d{3} s remaining", report
    )
    assert "DLX cache header: unknown, texts: 3" in report
    assert "PRIVATE" not in report


def test_report_without_requests(tmp_path: Path) -> None:
    timeline = DiagnosticTimeline()
    # A quota check is no translation request.
    timeline.append(ProviderAttempt("cloud_ai", 0.1, 200))
    report = markdown_report(
        binary=tmp_path / "no-binary",
        dlx_lock=tmp_path / "no-lock",
        log_path=tmp_path / "no-log",
        provider=None,
        dlx_status="ready",
        rate_limited=False,
        key_state="not set",
        chunk_size=1500,
        request_delay=0,
        concurrency=None,
        retries=0,
        timeline=timeline.snapshot(),
    )
    assert "- Translation requests (session): none" in report
    assert "- DLX cooldowns (session): 0, 0.000 s elapsed, 0.000 s remaining" in report
