"""Say in words what AI costs, before a translation and after it."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import ceil
from typing import Literal

from PySide6.QtCore import QCoreApplication

from dlx_tray.core.models import PriceRange, RequestReport

_CENTS_PER_DOLLAR = 100
# From here on a tenth of a cent says nothing.
_WHOLE_CENTS = 10


def _form(count: int) -> Literal["one", "few", "many"]:
    """The Ukrainian form of a noun after a number."""
    if count % 100 in range(11, 15):
        return "many"
    return "one" if count % 10 == 1 else "few" if count % 10 in (2, 3, 4) else "many"


def _number(value: float, digits: int) -> str:
    """In the language of the interface, which can differ from the one of Windows."""
    point = QCoreApplication.translate("AiCost", ".", "between whole numbers and tenths")
    return f"{value:.{digits}f}".replace(".", point)


def dollars(usd: float) -> str:
    return f"${_number(usd, 2)}"


def cents(usd: float, *, limit: bool = False) -> str:
    """Name the cost of a finished translation, or with ``limit`` the most that it can have cost."""
    translate = QCoreApplication.translate
    tenths = round(usd * _CENTS_PER_DOLLAR * 10)
    if usd * _CENTS_PER_DOLLAR >= _CENTS_PER_DOLLAR - 0.5:
        text = dollars(usd)
        return translate("AiCost", "up to {cost}").format(cost=text) if limit else text
    if tenths == 0:
        return translate("AiCost", "less than 0.1 cents")
    if tenths % 10 and tenths < 10 * _WHOLE_CENTS:
        number = _number(tenths / 10, 1)
        text = (
            translate("AiCost", "up to {count} cents", "with a fraction")
            if limit
            else translate("AiCost", "{count} cents", "with a fraction")
        )
        return text.format(count=number)
    whole = round(tenths / 10)
    form = _form(whole)
    if limit:
        text = {
            "one": translate("AiCost", "up to {count} cent")
            if whole == 1
            else translate("AiCost", "up to {count} cents", "twenty-one and so on"),
        }.get(form) or translate("AiCost", "up to {count} cents", "two and more")
    else:
        text = {
            "one": translate("AiCost", "{count} cent")
            if whole == 1
            else translate("AiCost", "{count} cents", "twenty-one and so on"),
            "few": translate("AiCost", "{count} cents", "two to four"),
            "many": translate("AiCost", "{count} cents", "five and more"),
        }[form]
    return text.format(count=whole)


def expectation(price: PriceRange) -> str:
    """Name what a translation usually costs, and what it rarely reaches."""
    # A number stays on the line of its word.
    return re.sub(r" (?=[$\d])", "\u00a0", _expectation(price))


def _expectation(price: PriceRange) -> str:
    translate = QCoreApplication.translate
    # A little more than the true number is honest, and a hundredth over it is only noise.
    usual = max(1, ceil(price.usual * _CENTS_PER_DOLLAR - 0.05))
    most = max(usual, ceil(price.guarded * _CENTS_PER_DOLLAR - 0.05))
    if usual >= _CENTS_PER_DOLLAR:
        return translate("AiCost", "about {usual}, rarely {most}").format(
            usual=dollars(price.usual), most=dollars(price.guarded)
        )
    singular = _form(usual) == "one"
    if most == usual:
        text = (
            translate("AiCost", "about {count} cent")
            if usual == 1
            else translate("AiCost", "about {count} cents", "twenty-one and so on")
            if singular
            else translate("AiCost", "about {count} cents", "two and more")
        )
        return text.format(count=usual)
    text = (
        translate("AiCost", "about {count} cent, rarely {most}")
        if usual == 1
        else translate("AiCost", "about {count} cents, rarely {most}", "twenty-one and so on")
        if singular
        else translate("AiCost", "about {count} cents, rarely {most}", "two and more")
    )
    return text.format(
        count=usual, most=dollars(price.guarded) if most >= _CENTS_PER_DOLLAR else most
    )


@dataclass(slots=True)
class JobCost:
    """The requests of one translation and what they cost."""

    reports: dict[int, RequestReport] = field(default_factory=dict)

    def add(self, report: RequestReport) -> None:
        self.reports[report.id] = report

    @property
    def working(self) -> Literal["free", "paid"] | None:
        """The key that is asked now. A paid request goes before a free one."""
        plans = {report.plan for report in self.reports.values() if report.state == "sent"}
        return "paid" if "paid" in plans else "free" if plans else None

    @property
    def open(self) -> list[RequestReport]:
        """The requests that wait for an answer."""
        return [report for report in self.reports.values() if report.state == "sent"]

    @property
    def settled(self) -> str:
        """What the answers so far have cost, without the estimates of the open requests."""
        done = JobCost({key: item for key, item in self.reports.items() if item.state != "sent"})
        if not done.is_paid:
            return ""
        translate = QCoreApplication.translate
        return translate("AiCost", "{cost} so far").format(cost=done.amount)

    @property
    def usd(self) -> float:
        return sum(report.usd for report in self.reports.values())

    @property
    def is_exact(self) -> bool:
        """Whether no estimate is part of the sum. A free request is always exactly free."""
        return all(report.exact or report.plan == "free" for report in self.reports.values())

    @classmethod
    def total(cls, costs: Iterable[JobCost]) -> JobCost:
        """Add up jobs. The numbers of their requests can be the same after a deleted record."""
        return cls(dict(enumerate(report for cost in costs for report in cost.reports.values())))

    @property
    def is_used(self) -> bool:
        """Whether a request reached Google and was not refused."""
        return any(report.state != "refused" for report in self.reports.values())

    @property
    def is_paid(self) -> bool:
        return any(
            report.plan == "paid" and report.state != "refused" for report in self.reports.values()
        )

    @property
    def amount(self) -> str:
        """The money alone, or nothing for a free translation."""
        if not self.is_paid:
            return ""
        return cents(self.usd, limit=not self.is_exact)

    @property
    def brief(self) -> str:
        """The same for a narrow sheet, where a long word would lose its end."""
        if not self.is_paid and self.is_used:
            return QCoreApplication.translate("AiCost", "free", "narrow")
        return self.amount or self.text

    @property
    def text(self) -> str:
        translate = QCoreApplication.translate
        # A silent free key has not helped, so the paid one has done it alone.
        free = {report.state for report in self.reports.values() if report.plan == "free"}
        if self.is_paid:
            text = (
                translate("AiCost", "partly paid, {cost}")
                if "answered" in free
                else translate("AiCost", "paid, {cost}")
            )
            return text.format(cost=self.amount)
        if self.is_used:
            return translate("AiCost", "free")
        # Refused requests brought no text, so nobody can say where it came from.
        return "" if self.reports else translate("AiCost", "free, from the cache")
