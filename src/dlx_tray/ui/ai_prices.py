"""What a translation with AI would cost on the open page, and what the keys have done today."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, Signal, Slot

from dlx_tray.core.models import AnalysisTier, PriceRange, TranslationError, TranslationOptions
from dlx_tray.providers.gemini import GeminiTranslator, expected_price, search_price
from dlx_tray.providers.gemini_usage import GeminiLimits, PlanUsage
from dlx_tray.secrets import GeminiPlan
from dlx_tray.ui.ai_cost import dollars, expectation
from dlx_tray.ui.ai_tools import AiTools
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController


@dataclass(frozen=True, slots=True)
class Content:
    """What the open page would send: the length of every paragraph of every text or file."""

    parts: tuple[tuple[int, ...], ...] = ()
    # Images whose text nobody has read yet.
    has_pictures: bool = False


class AiPrices(QObject):
    changed = Signal()

    def __init__(
        self,
        translation: TranslationController,
        tools: AiTools,
        content: Callable[[], Content],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._translation = translation
        self._tools = tools
        self._content = content
        self._translator: GeminiTranslator | None = None
        self._limits = GeminiLimits()
        self._usage: dict[GeminiPlan, PlanUsage] = {}
        self._known: tuple[Content, TranslationOptions, PriceRange] | None = None
        tools.changed.connect(self.changed)
        tools.mode_changed.connect(self.refresh)
        translation.operations.busy_changed.connect(self._work_changed)

    def set_source(self, translator: GeminiTranslator | None, limits: GeminiLimits) -> None:
        self._translator, self._limits = translator, limits
        self.refresh()

    @Slot(bool)
    def _work_changed(self, busy: bool) -> None:
        if not busy:
            self.refresh()

    @Slot()
    def refresh(self) -> None:
        """Read the use of the keys again. Only a page with AI shows it."""
        self._usage = {}
        if self._translator is not None and self._translation.ai_mode:
            try:
                self._usage = self._translator.summary()
            except TranslationError:
                # The next request says the same as an error, and nothing is sent before.
                self._usage = {}
        self.changed.emit()

    # The keys

    @property
    def _plans(self) -> frozenset[GeminiPlan]:
        """The keys that can answer the next request."""
        plans = self._translator.plans if self._translator is not None else frozenset()
        free = self._usage.get("free")
        if free is not None and free.resets_at is not None:
            plans = plans - {"free"}
        return plans

    # Before a translation

    def _price(self, options: TranslationOptions) -> PriceRange | None:
        """The price of what is on the page, or nothing without a text."""
        content = self._content()
        if not any(content.parts):
            return None
        if self._known is None or self._known[:2] != (content, options):
            # Two files never share a request.
            price = sum(
                (expected_price(lengths, options) for lengths in content.parts),
                PriceRange(0.0, 0.0),
            )
            self._known = content, options, price
        return self._known[2]

    @qt_property(str, notify=changed)
    def price(self) -> str:
        """What stands beside the button that translates."""
        plans, price = self._plans, self._price(self._tools.options)
        if price is None or not self._tools.ai_mode:
            return ""
        if not plans:
            has_free = self._translator is not None and "free" in self._translator.plans
            return self.tr("No free requests are left today") if has_free else ""
        if "paid" not in plans:
            return self.tr("Free")
        text = (
            self.tr("Free. With the paid key: {price}")
            if "free" in plans
            else self.tr("Paid: {price}")
        ).format(price=expectation(price))
        if self._content().has_pictures:
            text += ". " + self.tr("The text of the images comes on top.")
        return text

    @qt_property(str, notify=changed)
    def brief(self) -> str:
        """The same for a narrow page."""
        price = self._price(self._tools.options)
        if price is None or not {"free", "paid"} <= self._plans:
            return self.price
        return self.tr("Free, or {price}").format(price=expectation(price))

    def _compare(
        self, usual: TranslationOptions, other: TranslationOptions
    ) -> tuple[PriceRange, PriceRange] | None:
        """The prices of two choices, if the paid key can be asked for a text on the page."""
        if "paid" not in self._plans:
            return None
        first, second = self._price(usual), self._price(other)
        return (first, second) if first is not None and second is not None else None

    @qt_property(str, notify=changed)
    def deep_note(self) -> str:
        """What the careful mode costs for this text."""
        options = replace(self._tools.options, editorial_check=False)
        found = self._compare(
            replace(options, analysis_tier=AnalysisTier.STANDARD),
            replace(options, analysis_tier=AnalysisTier.DEEP),
        )
        if found is None:
            return self.tr(
                "For difficult texts. AI thinks longer, which costs more. "
                "Off again after a restart."
            )
        text = self.tr(
            "For difficult texts. With the paid key {price}, instead of {usual}. "
            "Off again after a restart."
        )
        return text.format(price=expectation(found[1]), usual=expectation(found[0]))

    @qt_property(str, notify=changed)
    def check_note(self) -> str:
        """What the editorial check adds for this text."""
        note = self.tr("A second request looks for mistakes in the translation.")
        options = self._tools.options
        found = self._compare(
            replace(options, editorial_check=False), replace(options, editorial_check=True)
        )
        if found is None:
            return note
        without, with_check = found
        more = PriceRange(with_check.usual - without.usual, with_check.guarded - without.guarded)
        return f"{note} " + self.tr("With the paid key it adds {price}.").format(
            price=expectation(more)
        )

    @qt_property(str, notify=changed)
    def search_note(self) -> str:
        """What the search for terms costs."""
        length = sum(map(sum, self._content().parts))
        if not length or "paid" not in self._plans:
            return ""
        price = search_price(length, deep=self._tools.deep)
        return self.tr("With the paid key {price}").format(price=expectation(price))

    # The use of today

    @property
    def _free_today(self) -> str:
        free = self._usage["free"]
        text = self.tr("Free key: {count} of {limit} requests today")
        return text.format(count=free.requests_today, limit=free.per_day)

    @property
    def _paid_today(self) -> str:
        return self.tr("Paid key: {spent} of {limit} today").format(
            spent=dollars(self._usage["paid"].usd_today), limit=dollars(self._limits.daily_usd)
        )

    @qt_property("QStringList", notify=changed)
    def today(self) -> list[str]:
        """What every key has done today."""
        if self._translator is None or not self._usage:
            return []
        plans = self._translator.plans
        return [
            text
            for plan, text in (("free", self._free_today), ("paid", self._paid_today))
            if plan in plans
        ]

    @property
    def status(self) -> str:
        """The use of the key that has answered or comes next, for the status line."""
        if not self._usage or self._translator is None or not self._tools.ai_mode:
            return ""
        cost = self._translation.job_cost
        if "paid" in self._translator.plans and (
            "free" not in self._plans or (cost is not None and cost.is_paid)
        ):
            return self.tr("Today: {spent} of {limit}").format(
                spent=dollars(self._usage["paid"].usd_today), limit=dollars(self._limits.daily_usd)
            )
        free = self._usage["free"]
        text = self.tr("Today: {count} of {limit} requests")
        return text.format(count=free.requests_today, limit=free.per_day)
