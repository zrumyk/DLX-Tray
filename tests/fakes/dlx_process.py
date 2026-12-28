"""A bundled DLX without a process, and the guard against the real one."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import Event

import pytest

from dlx_tray.core.models import ProviderUnavailableError
from dlx_tray.services.deeplx_process import DLXProcess, resolve_binary
from tests.fakes.fake_dlx import FakeDLX, running_fake_dlx

# Read before a test can change it.
REAL_BINARY = resolve_binary()


class ScriptedProcess(DLXProcess):
    """A process whose servers live in the test. Each start has a port and a token of its own."""

    def __init__(self) -> None:
        super().__init__(["scripted"])
        self.failures = 0
        self.gate = Event()
        self.gate.set()
        self.starts = 0
        self.stops = 0
        self.sent: list[tuple[int, list[str]]] = []
        self.steps: Callable[[list[str], str], str] = lambda _texts, step: step
        self._context: AbstractContextManager[FakeDLX] | None = None
        self._server: FakeDLX | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return self._server.url

    @property
    def token(self) -> str:
        assert self._server is not None
        return self._server.token

    def is_running(self) -> bool:
        return self._context is not None

    def start(self) -> None:
        self.starts += 1
        number = self.starts
        assert self._context is None, "Two servers at once"
        assert self.gate.wait(10)
        if self.failures:
            self.failures -= 1
            raise ProviderUnavailableError("scripted failure")

        def record(texts: list[str], step: str) -> str:
            self.sent.append((number, texts))
            return self.steps(texts, step)

        self._context = running_fake_dlx([], token=f"token-{number}")
        self._server = self._context.__enter__()
        self._server.on_request = record

    @property
    def server(self) -> FakeDLX:
        assert self._server is not None
        return self._server

    def crash(self) -> None:
        context, self._context = self._context, None
        assert context is not None
        context.__exit__(None, None, None)

    def stop(self) -> None:
        self.stops += 1
        if self._context is not None:
            self.crash()


@contextmanager
def no_real_dlx() -> Iterator[None]:
    """Fail if the bundled ``deeplx.exe`` would start, also where ``vendor/`` has none.

    It would send texts to DeepL, and ``no_internet`` cannot see another process. Neither can this
    guard: ``dlx_holder.py`` without a command belongs only to tests marked ``live``.
    """
    asked: list[Path] = []
    real = DLXProcess.start

    def start(process: DLXProcess) -> None:
        program = Path(process._command[0])
        if program == REAL_BINARY:
            asked.append(program)
            raise ProviderUnavailableError("No real DLX in tests")
        real(process)

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(DLXProcess, "start", start)
        yield
    assert not asked, "A test wanted to start the real DLX. Use the fixture dlx_process."
