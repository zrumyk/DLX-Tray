"""Keep the bundled DLX running: start it off the GUI thread and start it again when it fails.

It fails when its process ends or when it gives no sign of life any more.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from time import monotonic
from typing import Literal

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from dlx_tray.core.models import ProviderUnavailableError
from dlx_tray.services.deeplx_process import DLXProcess

log = logging.getLogger(__name__)

# The pause before each automatic start after a failure, in seconds. Then only the button helps.
RESTART_PAUSES: tuple[float, ...] = (2.0, 10.0, 30.0)
# A server that ran this long without a failure gets all its automatic starts back.
STABLE_SECONDS = 600.0
CHECK_INTERVAL_MS = 1000
# How long the server may take for a sign of life, and after which time the user hears of it.
ANSWER_SECONDS = 5.0
DOUBT_MS = 1000

type Failure = Literal["hung", "restarting"]
type ServerState = Literal[
    "off", "starting", "ready", "checking", "hung", "restarting", "unavailable"
]


class _Start(QThread):
    def __init__(self, process: DLXProcess) -> None:
        super().__init__()
        self._process = process
        self.ready = False

    def run(self) -> None:
        try:
            self._process.start()
        except (ProviderUnavailableError, OSError) as exc:
            log.warning("DLX startup failed: %s", exc)
        else:
            self.ready = True


class _Question(QThread):
    """Ask the server for a sign of life and end a process that gives none."""

    silent = Signal()

    def __init__(self, process: DLXProcess) -> None:
        super().__init__()
        self._process = process
        self.answered = False
        self.failure: Failure = "hung"

    def run(self) -> None:
        self.answered = self._process.is_answering(ANSWER_SECONDS)
        if self.answered:
            return
        if self._process.is_running():
            log.warning("DLX does not answer any more")
        else:
            log.warning("DLX ended by itself")
            self.failure = "restarting"
        self.silent.emit()
        try:
            # This can take seconds.
            self._process.stop()
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Could not end DLX: %s", type(exc).__name__)


class DlxServer(QObject):
    """The only owner of the process.

    While a start or a question runs, only its thread touches the process.
    """

    changed = Signal()
    # A request to this address got no answer. Any thread may emit it.
    no_answer = Signal(str)

    def __init__(
        self, process: DLXProcess, is_needed: Callable[[], bool], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self.process = process
        self.state: ServerState = "off"
        self._is_needed = is_needed
        self._start: _Start | None = None
        self._question: _Question | None = None
        # How the present failure is called until DLX is ready again.
        self._failure: Failure = "restarting"
        self._closed = False
        self._restarts = 0
        self._ready_since = 0.0
        self._watch = QTimer(self)
        self._watch.setInterval(CHECK_INTERVAL_MS)
        self._watch.timeout.connect(self._check)
        self._pause = QTimer(self)
        self._pause.setSingleShot(True)
        self._pause.timeout.connect(self._start_again)
        self._doubt = QTimer(self)
        self._doubt.setSingleShot(True)
        self._doubt.timeout.connect(self._show_doubt)
        self.no_answer.connect(self._ask)

    @Slot()
    def start(self) -> None:
        """Start a server that does not run. The automatic starts are counted from zero again."""
        if self._closed or self.state not in ("off", "unavailable"):
            return
        self._restarts = 0
        self._failure = "restarting"
        self._begin("starting")

    def close(self) -> None:
        """Start nothing any more. A start or a question that runs goes on until ``wait``."""
        self._closed = True
        self._watch.stop()
        self._pause.stop()
        self._doubt.stop()

    def wait(self) -> None:
        """Wait for a running start or question, so that the process can be stopped."""
        self.close()
        for thread in (self._start, self._question):
            if thread is not None:
                thread.wait()

    def _set_state(self, state: ServerState) -> None:
        if state != self.state:
            self.state = state
            self.changed.emit()

    def _begin(self, state: ServerState) -> None:
        self._start = start = _Start(self.process)
        start.finished.connect(self._started)
        self._set_state(state)
        start.start()

    @Slot()
    def _started(self) -> None:
        start = self._start
        assert start is not None
        if self._closed:
            return
        start.wait()
        self._start = None
        start.deleteLater()
        if start.ready:
            self._ready_since = monotonic()
            self._watch.start()
            self._set_state("ready")
        else:
            self._plan_restart()

    @Slot()
    def _check(self) -> None:
        if self.process.is_running():
            return
        self._watch.stop()
        log.warning("DLX ended by itself")
        # Frees its Job Object. Nothing runs any more, so this does not wait.
        self.process.stop()
        self._lost("restarting")

    @Slot(str)
    def _ask(self, base_url: str) -> None:
        """Find out whether the server hangs or only DeepL is slow."""
        if (
            self._closed
            or self._question is not None
            or self.state != "ready"
            # The answer was missing at an earlier server.
            or base_url != self.process.base_url
        ):
            return
        if not self.process.is_running():
            self._check()
            return
        self._watch.stop()
        self._question = question = _Question(self.process)
        question.silent.connect(self._show_hang)
        question.finished.connect(self._asked)
        self._doubt.start(DOUBT_MS)
        question.start()

    @Slot()
    def _show_doubt(self) -> None:
        if self.state == "ready":
            self._set_state("checking")

    @Slot()
    def _show_hang(self) -> None:
        self._doubt.stop()
        if not self._closed and self._question is not None:
            self._set_state(self._question.failure)

    @Slot()
    def _asked(self) -> None:
        question = self._question
        assert question is not None
        if self._closed:
            return
        self._doubt.stop()
        question.wait()
        self._question = None
        question.deleteLater()
        if question.answered:
            log.info("DLX answers, so only the translation is slow")
            self._watch.start()
            self._set_state("ready")
        else:
            self._lost(question.failure)

    def _lost(self, failure: Failure) -> None:
        self._failure = failure
        if monotonic() - self._ready_since >= STABLE_SECONDS:
            self._restarts = 0
        self._plan_restart()

    def _plan_restart(self) -> None:
        if not self._is_needed():
            self._set_state("off")
        elif self._restarts < len(RESTART_PAUSES):
            pause = RESTART_PAUSES[self._restarts]
            self._restarts += 1
            log.info("DLX starts again in %g s (%d)", pause, self._restarts)
            self._pause.start(round(pause * 1000))
            self._set_state(self._failure)
        else:
            self._set_state("unavailable")

    @Slot()
    def _start_again(self) -> None:
        if self._is_needed():
            self._begin(self._failure)
        else:
            self._set_state("off")
