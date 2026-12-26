"""Describe a part of a text that could not be translated."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QDateTime, QLocale

from dlx_tray.core.models import (
    AuthError,
    CloudAuthError,
    CloudEditorialCheckError,
    DlxAuthError,
    DlxForbiddenError,
    GeminiDailyLimitError,
    GeminiSpendingLimitError,
    GeminiUsageError,
    LocalCooldownError,
    OwnSpendLimitError,
    ProviderUnavailableError,
    RateLimitedError,
    TextTooLongError,
    TranslationError,
    UnansweredRequestError,
)

if TYPE_CHECKING:
    from dlx_tray.ui.translation_controller import ChunkFailure


@dataclass(frozen=True, slots=True)
class FailureText:
    heading: str
    reason: str
    choices: str


def clock_time(moment: float) -> str:
    """Write a time of the next 24 hours on the clock of the user."""
    return QLocale().toString(
        QDateTime.fromSecsSinceEpoch(round(moment)).time(), QLocale.FormatType.ShortFormat
    )


def describe_failure(failure: ChunkFailure) -> FailureText:
    translate = QCoreApplication.translate
    count = failure.count
    if not failure.in_file:
        heading = (
            translate("ErrorDialog", "Translation failed in paragraph {number} of {total}.")
            if count == 1
            else translate(
                "ErrorDialog",
                "Translation failed. Affected paragraphs: {count}, "
                "starting with {number} of {total}.",
            )
        )
    else:
        heading = (
            translate("ErrorDialog", "Translation failed in file segment {number} of {total}.")
            if count == 1
            else translate(
                "ErrorDialog",
                "Translation failed. Affected file segments: {count}, "
                "starting with {number} of {total}.",
            )
        )
    choices = (
        translate(
            "ErrorDialog",
            "Continue retries this chunk. Skip keeps its original text. "
            "Cancel stops and keeps the result so far.",
        )
        if count == 1
        else translate(
            "ErrorDialog",
            "Continue retries all of them in one request. Skip keeps their original text. "
            "Cancel stops and keeps the result so far.",
        )
    )
    return FailureText(
        heading.format(number=failure.number, total=failure.total, count=count),
        reason_for(failure.error),
        choices,
    )


def reason_for(error: TranslationError) -> str:
    translate = QCoreApplication.translate
    if isinstance(error, DlxAuthError):
        return translate(
            "ErrorDialog", "DLX authentication failed (HTTP 401). Check the DLX access token."
        )
    if isinstance(error, DlxForbiddenError):
        return translate(
            "ErrorDialog", "DLX returned HTTP 403. The server or an upstream service denied access."
        )
    if isinstance(error, CloudEditorialCheckError):
        return translate("ErrorDialog", "Gemini could not complete the editorial check.")
    if isinstance(error, GeminiDailyLimitError):
        if error.resets_at is None:
            return translate("ErrorDialog", "The Gemini key has no requests left for today.")
        return translate(
            "ErrorDialog",
            "The free Gemini key has no requests left for today. It works again at {time}.",
        ).format(time=clock_time(error.resets_at))
    if isinstance(error, OwnSpendLimitError):
        return translate(
            "ErrorDialog",
            "The next request could pass your spend limit for the paid Gemini key. "
            "You can change it in Settings.",
        )
    if isinstance(error, GeminiUsageError):
        return translate(
            "ErrorDialog",
            "The use of the Gemini key could not be recorded, so nothing was sent.",
        )
    if isinstance(error, GeminiSpendingLimitError):
        return translate(
            "ErrorDialog", "The Google project has reached its spend cap or has no credit left."
        )
    if isinstance(error, UnansweredRequestError) and error.free:
        return translate(
            "ErrorDialog", "Gemini did not answer the free key. Another try costs nothing."
        )
    if isinstance(error, UnansweredRequestError):
        return translate(
            "ErrorDialog",
            "Gemini did not answer. The request may have been billed, so it was not repeated.",
        )
    if isinstance(error, CloudAuthError) and error.free is not None:
        return (
            translate("ErrorDialog", "Google rejected the free Gemini key. Check it in Settings.")
            if error.free
            else translate(
                "ErrorDialog", "Google rejected the paid Gemini key. Check it in Settings."
            )
        )
    if isinstance(error, AuthError):
        return translate("ErrorDialog", "The translation provider rejected its credentials.")
    if isinstance(error, LocalCooldownError):
        return translate("ErrorDialog", "Tray paused DLX requests after a rate limit.")
    if isinstance(error, RateLimitedError):
        return translate("ErrorDialog", "The translation provider is rate-limited.")
    if isinstance(error.__cause__, GeminiSpendingLimitError):
        return translate(
            "ErrorDialog",
            "Gemini is overloaded for the free key, and the Google project of the paid key "
            "has reached its spend cap or has no credit left.",
        )
    if isinstance(error, ProviderUnavailableError):
        return translate("ErrorDialog", "The translation provider is unavailable.")
    if isinstance(error, TextTooLongError):
        return translate(
            "ErrorDialog", "The translation provider rejected the chunk because it was too long."
        )
    return translate("ErrorDialog", "The translation provider could not complete the request.")
