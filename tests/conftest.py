"""Shared pytest fixtures."""

from __future__ import annotations

import gc
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent

from dlx_tray import config
from tests.fakes.fake_dlx import FakeDLXFactory, running_fake_dlx
from tests.fakes.fake_github import FakeGitHub, running_fake_github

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


@pytest.fixture
def ai_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn AI on for tests of features that the released build shows as "Coming soon"."""
    monkeypatch.setattr(config, "AI_AVAILABLE", True)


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
