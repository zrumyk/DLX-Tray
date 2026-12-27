"""Say what stopped a translation with AI, and what helps."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QCoreApplication

from dlx_tray.core.models import (
    CloudAuthError,
    GeminiDailyLimitError,
    GeminiOfflineError,
    GeminiSpendingLimitError,
    OwnSpendLimitError,
    TranslationError,
    UnansweredRequestError,
)
from dlx_tray.providers.gemini_usage import GeminiLimits, PlanUsage
from dlx_tray.secrets import GeminiPlan
from dlx_tray.ui.ai_cost import JobCost, dollars
from dlx_tray.ui.failure_text import clock_time, reason_for
from dlx_tray.ui.translation_controller import ChunkFailure

type Action = Literal[
    # Answers for the job that waits.
    "continue",
    "skip",
    "cancel",
    # These first end the job.
    "standard",
    "daily_limit",
    "monthly_limit",
    "free_key",
    "paid_key",
]


@dataclass(frozen=True, slots=True)
class Problem:
    title: str
    text: str
    # The first one helps.
    actions: tuple[Action, ...]
    # Whether the button that goes on sends the same again.
    repeats: bool = False


def action_label(action: Action, problem: Problem) -> str:
    translate = QCoreApplication.translate
    return {
        "continue": translate("AiProblem", "Try again")
        if problem.repeats
        else translate("AiProblem", "Continue"),
        "skip": translate("AiProblem", "Skip this part"),
        "cancel": translate("AiProblem", "Leave it so"),
        "standard": translate("AiProblem", "Standard translation"),
        "daily_limit": translate("AiProblem", "Change the limit…"),
        "monthly_limit": translate("AiProblem", "Change the limit…"),
        "free_key": translate("AiProblem", "Add a key…"),
        "paid_key": translate("AiProblem", "Check the keys…"),
    }[action]


def missing_key() -> Problem:
    """The page before anybody has entered a key."""
    translate = QCoreApplication.translate
    return Problem(
        translate("AiProblem", "AI needs a Gemini key"),
        translate(
            "AiProblem",
            "A free key gives about 20 requests a day, and Google may use your texts and let "
            "people read them. With a paid key it does not, but you pay Google.",
        ),
        ("free_key", "standard"),
    )


def unreadable_key() -> Problem:
    """There can be a key, but Windows does not hand it out."""
    translate = QCoreApplication.translate
    return Problem(
        translate("AiProblem", "The Gemini key could not be read"),
        translate(
            "AiProblem",
            "Windows did not hand out the stored key. The app tries again when you open Settings.",
        ),
        ("paid_key", "standard"),
    )


def describe_problem(
    failure: ChunkFailure,
    *,
    usage: Mapping[GeminiPlan, PlanUsage],
    limits: GeminiLimits,
    price: str,
    has_paid_key: bool,
) -> Problem:
    """Name what happened to a part of a text or a file. ``price`` is the one of another try."""
    translate = QCoreApplication.translate
    # An image is drawn only from a whole translation, so its finished parts go too.
    done = failure.number - 1 if failure.page != "images" else 0
    partly = (
        translate("AiProblem", "{done} of {total} parts are translated and stay.").format(
            done=done, total=failure.total
        )
        if done
        else ""
    )
    later: tuple[Action, ...] = (
        ("skip",) if failure.number + failure.count - 1 < failure.total else ()
    )
    end: Action = "cancel" if done else "standard"
    problem = _describe(failure.error, usage, limits, price, has_paid_key, failure.cost, end, later)
    return Problem(
        problem.title,
        " ".join(filter(None, (problem.text, partly))),
        problem.actions,
        repeats=problem.repeats,
    )


def _describe(
    error: TranslationError,
    usage: Mapping[GeminiPlan, PlanUsage],
    limits: GeminiLimits,
    price: str,
    has_paid_key: bool,
    cost: JobCost | None,
    end: Action,
    later: tuple[Action, ...],
) -> Problem:
    translate = QCoreApplication.translate
    if isinstance(error, GeminiDailyLimitError):
        return Problem(
            translate("AiProblem", "No free requests are left today"),
            translate("AiProblem", "They return at {time}.").format(
                time=clock_time(error.resets_at)
            )
            if error.resets_at is not None
            else "",
            ("standard",) if has_paid_key else ("standard", "paid_key"),
        )
    if isinstance(error, OwnSpendLimitError):
        paid = usage.get("paid")
        if error.monthly:
            title = translate("AiProblem", "The request could pass your limit for the month")
            spent = translate("AiProblem", "{spent} of {limit} is spent this month.")
            amount = paid.usd_month if paid is not None else None
            limit = limits.monthly_usd
        else:
            title = translate("AiProblem", "The request could pass your limit for the day")
            spent = translate("AiProblem", "{spent} of {limit} is spent today.")
            amount = paid.usd_today if paid is not None else None
            limit = limits.daily_usd
        words = (
            spent.format(spent=dollars(amount), limit=dollars(limit)) if amount is not None else ""
        )
        return Problem(
            title,
            f"{words} {translate('AiProblem', 'The request was not sent.')}".strip(),
            ("standard", "monthly_limit" if error.monthly else "daily_limit"),
        )
    if isinstance(error, GeminiSpendingLimitError):
        return Problem(
            translate("AiProblem", "Your Google project has no money for this"),
            translate(
                "AiProblem",
                "Its credit or its spend cap is used up. You can change that in Google AI Studio. "
                "The request cost nothing.",
            ),
            ("standard", "continue"),
            repeats=True,
        )
    if isinstance(error, GeminiOfflineError):
        return Problem(
            translate("AiProblem", "No connection to Google"),
            translate("AiProblem", "The request was not sent."),
            ("continue", "cancel"),
            repeats=True,
        )
    if isinstance(error, CloudAuthError) and error.free is not None:
        return Problem(
            translate("AiProblem", "Google rejected the free key")
            if error.free
            else translate("AiProblem", "Google rejected the paid key"),
            translate("AiProblem", "Check it in Settings."),
            ("paid_key", "standard"),
        )
    if isinstance(error, UnansweredRequestError) and error.free:
        return Problem(
            translate("AiProblem", "Gemini did not answer the free key"),
            translate("AiProblem", "Another try is free."),
            ("continue", end, *later),
            repeats=True,
        )
    again = translate("AiProblem", "Another try: {price}.").format(price=price) if price else ""
    if isinstance(error, UnansweredRequestError):
        charged = translate("AiProblem", "Google may have charged for this request.")
        return Problem(
            translate("AiProblem", "Gemini did not answer"),
            f"{charged} {again}".strip(),
            # Nobody should pay twice by a quick click.
            (end, "continue", *later),
            repeats=True,
        )
    if cost is not None and cost.is_paid:
        # Google charges for a useless answer too, so nobody should pay twice by a quick click.
        charged = translate("AiProblem", "This translation has already cost {cost}.").format(
            cost=cost.amount
        )
        return Problem(
            translate("AiProblem", "The translation has stopped"),
            " ".join(filter(None, (reason_for(error), charged, again))),
            (end, "continue", *later),
            repeats=True,
        )
    return Problem(
        translate("AiProblem", "The translation has stopped"),
        reason_for(error),
        ("continue", end, *later),
        repeats=True,
    )
