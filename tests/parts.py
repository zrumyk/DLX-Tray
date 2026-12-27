"""Run one part of the tests, so that CI can run all parts at the same time."""

from __future__ import annotations

from pathlib import Path
from zlib import crc32

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("parts")
    group.addoption("--part", metavar="I/N", help="run only part I of N, counted from 1")
    group.addoption("--record", metavar="FILE", help="write the names of the finished tests")


def part_of(name: str, parts: int) -> int:
    """The part of a test, counted from 1. The cases of one test stay together."""
    return crc32(name.partition("[")[0].encode()) % parts + 1


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    option: str | None = config.getoption("--part")
    if option is None:
        return
    index, _, parts = option.partition("/")
    if not (index.isdecimal() and parts.isdecimal() and 1 <= int(index) <= int(parts)):
        raise pytest.UsageError("--part needs I/N, for example 2/4")
    chosen = [item for item in items if part_of(item.nodeid, int(parts)) == int(index)]
    kept = set(chosen)
    config.hook.pytest_deselected(items=[item for item in items if item not in kept])
    items[:] = chosen


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when == "teardown":
        _finished.append(report.nodeid)


_finished: list[str] = []


def pytest_sessionfinish(session: pytest.Session) -> None:
    path: str | None = session.config.getoption("--record")
    if path is None:
        return
    # A run that only collects names what has to run.
    names = (
        [item.nodeid for item in session.items] if session.config.option.collectonly else _finished
    )
    Path(path).write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
