"""Keep the bundled DLX running: start it off the GUI thread, notice its end and start it again."""

from __future__ import annotations

import logging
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

type ServerState = Literal["off", "starting", "ready", "restarting", "unavailable"]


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


class DlxServer(QObject):
    """The only owner of the process. While a start runs, only its thread touches the process."""

    changed = Signal()

    def __init__(
        self, process: DLXProcess, is_needed: Callable[[], bool], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self.process = process
        self.state: ServerState = "off"
        self._is_needed = is_needed
        self._start: _Start | None = None
        self._closed = False
        self._restarts = 0
        self._ready_since = 0.0
        self._watch = QTimer(self)
        self._watch.setInterval(CHECK_INTERVAL_MS)
        self._watch.timeout.connect(self._check)
        self._pause = QTimer(self)
        self._pause.setSingleShot(True)
        self._pause.timeout.connect(self._start_again)

    @Slot()
    def start(self) -> None:
        """Start a server that does not run. The automatic starts are counted from zero again."""
        if self._closed or self.state not in ("off", "unavailable"):
            return
        self._restarts = 0
        self._begin("starting")

    def close(self) -> None:
        """Start nothing any more. A start that runs goes on until ``wait``."""
        self._closed = True
        self._watch.stop()
        self._pause.stop()

    def wait(self) -> None:
        """Wait for a running start, so that the process can be stopped."""
        self.close()
        if self._start is not None:
            self._start.wait()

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
            self._set_state("restarting")
        else:
            self._set_state("unavailable")

    @Slot()
    def _start_again(self) -> None:
        if self._is_needed():
            self._begin("restarting")
        else:
            self._set_state("off")
