"""What a translation with AI would cost on the open page, and what the keys have done today."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from time import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from dlx_tray.core.models import AnalysisTier, PriceRange, TranslationError, TranslationOptions
from dlx_tray.providers.gemini import GeminiTranslator, expected_price, search_price
from dlx_tray.providers.gemini_usage import GeminiLimits, PlanUsage, google_day
from dlx_tray.secrets import GeminiPlan
from dlx_tray.ui.ai_cost import dollars, expectation
from dlx_tray.ui.ai_tools import AiTools
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController

_OLD_SECONDS = 60


def _until_next_count(free: PlanUsage | None) -> int:
    """The milliseconds until a count of today begins again: here, at Google or after a hold."""
    now = time()
    tomorrow = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    ends = [(tomorrow + timedelta(days=1)).timestamp(), google_day(now)[1]]
    if free is not None and free.resets_at is not None:
        ends.append(free.resets_at)
    return max(1_000, round(1_000 * (min(ends) - now)) + 1_000)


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
        self.limits = GeminiLimits()
        self.usage: dict[GeminiPlan, PlanUsage] = {}
        # The prices of the present content, for the choices that were asked for.
        self._priced = Content()
        self._known: dict[tuple[TranslationOptions, bool], PriceRange] = {}
        self._read_at = 0.0
        # Tomorrow the counts start again, also in an app that nobody touches.
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.refresh)
        tools.changed.connect(self.changed)
        tools.mode_changed.connect(self.refresh)
        translation.operations.busy_changed.connect(self._work_changed)

    def set_source(self, translator: GeminiTranslator | None, limits: GeminiLimits) -> None:
        self._translator, self.limits = translator, limits
        self.refresh()

    @Slot(bool)
    def _work_changed(self, busy: bool) -> None:
        if not busy:
            self.refresh()

    @Slot()
    def refresh(self) -> None:
        """Read the use of the keys again. Only a page with AI shows it."""
        self.usage = self.summary() if self._translation.ai_mode else {}
        self._timer.stop()
        if self.usage:
            self._read_at = time()
            self._timer.start(_until_next_count(self.usage.get("free")))
        self.changed.emit()

    def summary(self) -> dict[GeminiPlan, PlanUsage]:
        """The use of the keys at this moment, whichever page is open."""
        try:
            return self._translator.summary() if self._translator is not None else {}
        except TranslationError:
            # The next request says the same as an error, and nothing is sent before.
            return {}

    @Slot()
    def refresh_old(self) -> None:
        """Read the use again when the user comes back. Timers rest in a sleeping computer."""
        if self.usage and time() - self._read_at > _OLD_SECONDS:
            self.refresh()

    # The keys

    @property
    def _plans(self) -> frozenset[GeminiPlan]:
        """The keys that can answer the next request."""
        plans = self._translator.plans if self._translator is not None else frozenset()
        free = self.usage.get("free")
        if free is not None and free.resets_at is not None:
            plans = plans - {"free"}
        return plans

    @qt_property(bool, notify=changed)
    def can_cost(self) -> bool:
        """Whether the paid key can be asked."""
        return self._tools.ai_mode and "paid" in self._plans

    @property
    def has_paid_key(self) -> bool:
        return self._translator is not None and "paid" in self._translator.plans

    # Before a translation

    def _price(self, options: TranslationOptions) -> PriceRange | None:
        """The price of what is on the page, or nothing without a text."""
        content = self._content()
        if not any(content.parts):
            return None
        if content != self._priced:
            self._priced, self._known = content, {}
        flex = self._translation.page == "files" and self.limits.flex_files
        key = options, flex
        if key not in self._known:
            # Two files never share a request.
            self._known[key] = sum(
                (expected_price(lengths, options, flex=flex) for lengths in content.parts),
                PriceRange(0.0, 0.0),
            )
        return self._known[key]

    @property
    def _is_scan(self) -> bool:
        """Whether nothing but images waits, so that nobody knows how long the text is."""
        content = self._content()
        return content.has_pictures and not any(content.parts)

    @qt_property(str, notify=changed)
    def price(self) -> str:
        """What stands beside the button that translates."""
        if not self._tools.ai_mode:
            return ""
        plans, price = self._plans, self._price(self._tools.options)
        if price is None and not self._is_scan:
            return ""
        if not plans:
            has_free = self._translator is not None and "free" in self._translator.plans
            return self.tr("No free requests are left today") if has_free else ""
        if "paid" not in plans:
            return self.tr("Free")
        if price is None:
            return self.tr("The price is known after the text is read.")
        text = (
            self.tr("Free. With the paid key: {price}")
            if "free" in plans
            else self.tr("Paid: {price}")
        ).format(price=expectation(price))
        if self._content().has_pictures:
            text += ". " + self.tr("The text of the images comes on top.")
        return text

    @property
    def paid_price(self) -> str:
        """The price alone, whichever key is asked."""
        price = self._price(self._tools.options)
        return expectation(price) if price is not None else ""

    def price_of(self, lengths: tuple[int, ...], options: TranslationOptions, *, flex: bool) -> str:
        """The price of a part of a running translation, whichever page is open."""
        return expectation(expected_price(lengths, options, flex=flex)) if lengths else ""

    @qt_property(str, notify=changed)
    def brief(self) -> str:
        """The same for a narrow page."""
        if not self._tools.ai_mode:
            return ""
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
        free = self.usage["free"]
        text = self.tr("Free key: {count} of {limit} requests today")
        return text.format(count=free.requests_today, limit=free.per_day)

    @property
    def _paid_today(self) -> str:
        return self.tr("Paid key: {spent} of {limit} today").format(
            spent=dollars(self.usage["paid"].usd_today), limit=dollars(self.limits.daily_usd)
        )

    @qt_property("QStringList", notify=changed)
    def today(self) -> list[str]:
        """What every key has done today."""
        if self._translator is None or not self.usage:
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
        if not self.usage or self._translator is None or not self._tools.ai_mode:
            return ""
        cost = self._translation.job_cost
        if "paid" in self._translator.plans and (
            "free" not in self._plans or (cost is not None and cost.is_paid)
        ):
            return self.tr("Today: {spent} of {limit}").format(
                spent=dollars(self.usage["paid"].usd_today), limit=dollars(self.limits.daily_usd)
            )
        free = self.usage["free"]
        text = self.tr("Today: {count} of {limit} requests")
        return text.format(count=free.requests_today, limit=free.per_day)
