"""Say what a running translation with AI waits for."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from dlx_tray.core.models import FreeLimitPause
from dlx_tray.core.retry import whole_seconds
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import TranslationController
from dlx_tray.ui.workers import TranslationWorker


class AiWork(QObject):
    """One line for all requests of a job: a paid one first, then a free one, then a pause."""

    changed = Signal()

    def __init__(
        self,
        translation: TranslationController,
        expected: Callable[[], str],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._translation = translation
        # What the text costs with the paid key, as beside the button.
        self._expected = expected
        # When the app began to ask each request that is still open.
        self._asked: dict[int, float] = {}
        self._begun = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.changed)
        translation.cost_changed.connect(self._request_changed)
        translation.status_changed.connect(self.changed)
        translation.operations.busy_changed.connect(self._work_changed)
        translation.operations.progress_changed.connect(self.changed)

    @Slot(bool)
    def _work_changed(self, busy: bool) -> None:
        self._asked.clear()
        self._begun = monotonic()
        if busy and self.running:
            self._timer.start()
        else:
            self._timer.stop()
        self.changed.emit()

    @Slot()
    def _request_changed(self) -> None:
        cost = self._translation.job_cost
        open_requests = cost.open if cost is not None else []
        now = monotonic()
        self._asked = {report.id: self._asked.get(report.id, now) for report in open_requests}
        self.changed.emit()

    @qt_property(bool, notify=changed)
    def running(self) -> bool:
        """Whether AI translates now. Reading a file or saving is no such work."""
        translation = self._translation
        operations = translation.operations
        return (
            operations.is_busy
            and isinstance(operations.worker, TranslationWorker)
            and translation.job_cost is not None
        )

    @qt_property(str, notify=changed)
    def page(self) -> str:
        """The page that the translation belongs to. The user can open another one meanwhile."""
        return self._translation.running_page if self.running else ""

    @qt_property(bool, notify=changed)
    def paid(self) -> bool:
        """Whether the paid key is asked, or has answered a part."""
        cost = self._translation.job_cost
        return self.running and cost is not None and cost.is_paid

    @property
    def _pause(self) -> float | None:
        """The seconds until a request goes on by itself, if none is open."""
        wait = self._translation.retry_wait
        if wait is None or self._asked:
            return None
        return wait[0] - monotonic()

    @qt_property(bool, notify=changed)
    def pausing(self) -> bool:
        return self.running and self._pause is not None

    @property
    def _silent(self) -> float | None:
        """The seconds until the paid key helps, once half of the time for the free one is over."""
        cost = self._translation.job_cost
        if cost is None or cost.working != "free":
            return None
        report = next((item for item in cost.open if item.gives_way_after is not None), None)
        if report is None or report.gives_way_after is None or report.id not in self._asked:
            return None
        passed = monotonic() - self._asked[report.id]
        return report.gives_way_after - passed if passed > report.gives_way_after / 2 else None

    @qt_property(str, notify=changed)
    def title(self) -> str:
        """What happens. It changes seldom, so a screen reader can say it."""
        translation = self._translation
        operations = translation.operations
        cost = translation.job_cost
        if not self.running or cost is None:
            return ""
        if not operations.can_cancel:
            return operations.text
        if translation.asks:
            return self.tr("Waiting for your answer")
        if self._pause is not None:
            return self.tr("A short pause")
        if not cost.reports:
            # Reading the file or its images comes before the first request.
            return operations.text
        if cost.working == "paid":
            return self.tr("The paid key is working")
        if self._silent is not None:
            return self.tr("No answer yet")
        return self.tr("AI reads and translates")

    @qt_property(str, notify=changed)
    def note(self) -> str:
        """The key, the money and the time."""
        translation = self._translation
        operations = translation.operations
        cost = translation.job_cost
        if not self.running or cost is None or not operations.can_cancel or translation.asks:
            return ""
        parts: list[str] = []
        pause = self._pause
        # Before the first request the title counts the images.
        if operations.value and cost.reports:
            parts.append(
                self.tr("{done} of {total}").format(done=operations.value, total=operations.maximum)
            )
        if pause is not None:
            wait = translation.retry_wait
            reason = (
                self.tr("limit of the free key")
                if wait is not None and issubclass(wait[1], FreeLimitPause)
                else self.tr("Google is busy")
            )
            parts.append(reason)
            parts.append(self.tr("{seconds} s left").format(seconds=max(1, whole_seconds(pause))))
        elif self._silent is not None:
            seconds = max(1, whole_seconds(self._silent))
            parts.append(self.tr("the paid key in {seconds} s").format(seconds=seconds))
        else:
            if cost.working == "paid":
                parts.append(cost.settled or self._expected())
            elif cost.working == "free":
                parts.append(self.tr("free key"))
            passed = int(monotonic() - min(self._asked.values(), default=self._begun))
            parts.append(self.tr("{seconds} s").format(seconds=passed))
        text = " · ".join(filter(None, parts))
        return text[:1].upper() + text[1:]
