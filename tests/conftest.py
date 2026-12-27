"""Shared pytest fixtures."""

from __future__ import annotations

import gc
import os
import socket
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from keyring.backends import Windows
from PySide6.QtCore import QCoreApplication, QEvent

from dlx_tray import config
from tests.fakes.dlx_process import no_real_dlx
from tests.fakes.fake_dlx import FakeDLXFactory, running_fake_dlx
from tests.fakes.fake_github import FakeGitHub, running_fake_github

pytest_plugins = ["tests.parts"]

# Headless Qt by default (CI, the pre-push hook); set QT_QPA_PLATFORM=windows to watch tests.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Read before the redirect below so tests can prove that they stay out of it.
REAL_APP_DATA_DIR = config.app_data_dir()
FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXTURE_FILES = sorted(FIXTURES_DIR.glob("*.txt"))


@pytest.fixture(scope="session", autouse=True)
def isolated_app_data(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep settings, logs and databases, including those of child processes, off the profile."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("APPDATA", str(tmp_path_factory.mktemp("appdata")))
        yield


@pytest.fixture(autouse=True)
def no_internet(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A test that forgets its fake must not ask Google, DLX or GitHub for real."""
    asked: list[str] = []
    real = socket.getaddrinfo

    def getaddrinfo(host: Any, *args: Any, **options: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name in (None, "", "localhost", "127.0.0.1", "::1"):
            return real(host, *args, **options)
        asked.append(name)
        raise socket.gaierror(socket.EAI_NONAME, "No internet in tests")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield
    assert not asked, f"A test wanted to reach {asked}"


class _EmptyVault:
    """Windows Credential Manager without a key. A test may read it and never change it."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_ENTERPRISE = 3

    def CredRead(self, **_target: object) -> None:
        raise Windows.pywintypes.error(1168, "CredRead", "Not found")  # pyright: ignore[reportPrivateImportUsage]


@pytest.fixture(autouse=True)
def no_real_keys() -> Iterator[None]:
    """The keys of the developer are in the vault that the app would use."""
    # A test can undo its own patches, but not this one.
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(Windows, "win32cred", _EmptyVault(), raising=False)
        yield


@pytest.fixture(autouse=True)
def only_fake_dlx(request: pytest.FixtureRequest) -> Iterator[None]:
    """Only a test marked ``live`` may start the bundled ``deeplx.exe``."""
    with nullcontext() if request.node.get_closest_marker("live") else no_real_dlx():
        yield


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    try:
        yield
    finally:
        if (
            isinstance(item, pytest.Function)
            and "qapp" in item.fixturenames
            and QCoreApplication.instance() is not None
        ):
            # pytest-qt closes widgets and posts deleteLater() during teardown. Drain those
            # events before collecting Python cycles that might hold widget wrappers.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            gc.collect()


def read_fixture(name: str) -> str:
    """A fixture's exact text. Bytes are decoded without newline translation."""
    return (FIXTURES_DIR / name).read_bytes().decode("utf-8")


@pytest.fixture
def fixture_text() -> Callable[[str], str]:
    """``fixture_text("uk_article.txt")`` returns the file's exact contents."""
    return read_fixture


@pytest.fixture
def fake_dlx() -> FakeDLXFactory:
    """Open a scripted DLX server on a fresh loopback port."""
    return running_fake_dlx


@pytest.fixture
def fake_github() -> Iterator[FakeGitHub]:
    """Serve one newer release on a fresh loopback port."""
    with running_fake_github() as server:
        yield server
