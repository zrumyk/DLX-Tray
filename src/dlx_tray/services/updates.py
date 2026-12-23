"""Find, download and start a newer DLX Tray from GitHub Releases (ADR-077)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path
from threading import Event
from typing import Any

import httpx

from dlx_tray import __version__
from dlx_tray.config import is_loopback_host

log = logging.getLogger(__name__)

REPOSITORY = "zrumyk/DLX-Tray"
CHECK_INTERVAL = 24 * 60 * 60.0
MAX_NOTES = 5

_GITHUB = "https://github.com"
_GITHUB_API = "https://api.github.com"
_VERSION = re.compile(r"(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
_NOTE_HEADINGS = {"english": "en", "українська": "uk"}
_MAX_NOTE_CHARS = 300
_MAX_ANSWER_BYTES = 1024 * 1024
_MAX_INSTALLER_BYTES = 1024 * 1024 * 1024
_MAX_REDIRECTS = 5
_REPORT_INTERVAL = 0.1
# An antivirus can check the unpacked program for a while.
_SETUP_TIMEOUT = 60.0
_CANCEL_POLL = 0.05
_FOLDER_PREFIX = "dlx-tray-update-"
_SETUP_LANGUAGES = {"en": "english", "uk": "ukrainian"}


class Problem(Enum):
    """Why an update could not be found or installed."""

    OFFLINE = "offline"
    RATE_LIMITED = "rate_limited"
    # GitHub answered, but not as expected.
    UNEXPECTED = "unexpected"
    NOT_INSTALLABLE = "not_installable"
    MISMATCH = "mismatch"
    DISK = "disk"
    BLOCKED = "blocked"


class UpdateError(Exception):
    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.value)
        self.problem = problem


class UpdateCancelledError(Exception):
    """The user stopped the update, or the app is closing."""


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    # Both are missing when the release has no usable installer.
    size: int = 0
    sha256: str = ""
    # Short points by interface language.
    notes: dict[str, list[str]] = field(default_factory=dict)

    @property
    def installable(self) -> bool:
        return self.size > 0 and bool(self.sha256)

    @property
    def installer(self) -> str:
        return f"DLX-Tray-Setup-{self.version}.exe"

    @property
    def page(self) -> str:
        return f"{_GITHUB}/{REPOSITORY}/releases/tag/v{self.version}"


@dataclass(frozen=True, slots=True)
class _State:
    # The last answer of any kind, and the last one that named a release.
    answered_at: float | None = None
    succeeded_at: float | None = None
    release: Release | None = None
    # A folder to remove at the next start.
    folder: str = ""


def parse_version(text: str) -> tuple[int, ...] | None:
    match = _VERSION.fullmatch(text)
    return tuple(int(part) for part in match.groups()) if match else None


def is_installed() -> bool:
    """Whether Setup installed this copy, so that it can also update it."""
    return (
        sys.platform == "win32"
        and bool(getattr(sys, "frozen", False))
        and any(Path(sys.executable).parent.glob("unins*.exe"))
    )


def parse_notes(body: str) -> dict[str, list[str]]:
    """Read the list under each language heading as plain text."""
    notes: dict[str, list[str]] = {}
    points: list[str] | None = None
    open_point = False
    for line in body.splitlines():
        text = line.strip()
        if text.startswith("#"):
            language = _NOTE_HEADINGS.get(text.lstrip("#").strip().lower())
            points = notes.setdefault(language, []) if language else None
            open_point = False
        elif points is None:
            continue
        elif text[:2] in ("- ", "* "):
            points.append(text[2:])
            open_point = True
        elif text and open_point:
            points[-1] += " " + text
        else:
            open_point = False
    return {
        language: [_plain(point) for point in points[:MAX_NOTES]]
        for language, points in notes.items()
        if points
    }


def _plain(text: str) -> str:
    text = " ".join(re.sub(r"\*\*|`", "", text).split())
    text = "".join(character for character in text if character.isprintable())
    return text if len(text) <= _MAX_NOTE_CHARS else text[: _MAX_NOTE_CHARS - 1].rstrip() + "…"


def parse_release(data: object) -> Release | None:
    """Read an answer of the GitHub API. Drafts, pre-releases and other tags are not offered."""
    if not isinstance(data, dict):
        raise UpdateError(Problem.UNEXPECTED)
    tag = data.get("tag_name")
    if not isinstance(tag, str):
        raise UpdateError(Problem.UNEXPECTED)
    version = tag.removeprefix("v")
    if (
        not tag.startswith("v")
        or parse_version(version) is None
        or data.get("draft") is not False
        or data.get("prerelease") is not False
    ):
        return None
    body = data.get("body")
    release = Release(version, notes=parse_notes(body) if isinstance(body, str) else {})
    assets = data.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, dict) or asset.get("name") != release.installer:
            continue
        size, digest = asset.get("size"), asset.get("digest")
        match = _DIGEST.fullmatch(digest) if isinstance(digest, str) else None
        if (
            match
            and type(size) is int
            and 0 < size <= _MAX_INSTALLER_BYTES
            and asset.get("state") == "uploaded"
        ):
            return replace(release, size=size, sha256=match[1])
    return release


class Updates:
    """Keep what is known about releases in the profile and fetch the rest.

    Every method that uses the network or the disk runs in one background thread at a time.
    """

    def __init__(
        self,
        path: Path,
        *,
        address: str | None = None,
        current: str = __version__,
        clock: Callable[[], float] = time.time,
    ) -> None:
        # Another address is only for tests, so a request can never go to a third party.
        if address is not None and not is_loopback_host(httpx.URL(address).host):
            raise ValueError("Another update address must be on this computer")
        self._path = path
        self._test_address = address.rstrip("/") if address is not None else None
        self._current = parse_version(current)
        self._clock = clock
        self._state = self._load()

    # State

    @property
    def available(self) -> Release | None:
        """The known release, if it is newer than this app."""
        release = self._state.release
        if release is None or self._current is None:
            return None
        version = parse_version(release.version)
        return release if version is not None and version > self._current else None

    @property
    def succeeded_at(self) -> float | None:
        return self._state.succeeded_at

    @property
    def is_due(self) -> bool:
        answered = self._state.answered_at
        # A clock that was set back must not stop the checks.
        return answered is None or not 0 <= self._clock() - answered < CHECK_INTERVAL

    @property
    def has_leftovers(self) -> bool:
        return bool(self._state.folder)

    def _load(self) -> _State:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            release = data["release"]
            return _State(
                answered_at=_number(data["answered_at"]),
                succeeded_at=_number(data["succeeded_at"]),
                release=_stored_release(release) if release is not None else None,
                folder=str(data["folder"]),
            )
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("Could not read the update state (%s)", type(exc).__name__)
        return _State()

    def _store(self, state: _State) -> None:
        self._state = state
        temporary = self._path.with_name(self._path.name + ".tmp")
        try:
            temporary.write_text(json.dumps(asdict(state), ensure_ascii=False), encoding="utf-8")
            temporary.replace(self._path)
        except OSError as exc:
            log.warning("Could not save the update state (%s)", type(exc).__name__)

    # Work

    def check(self, cancel: Event) -> Release | None:
        """Ask GitHub for the latest release and return it if it is newer than this app."""
        try:
            release = _run(self._fetch_latest(), cancel)
        except UpdateError as error:
            log.info("Update check failed (%s)", error.problem.value)
            if error.problem is not Problem.OFFLINE:
                self._store(replace(self._state, answered_at=self._clock()))
            raise
        now = self._clock()
        self._store(replace(self._state, answered_at=now, succeeded_at=now, release=release))
        return self.available

    def download(self, release: Release, report: Callable[[int], None], cancel: Event) -> Path:
        """Fetch the installer into a new private folder and compare it with the digest."""
        if not release.installable:
            raise UpdateError(Problem.NOT_INSTALLABLE)
        self.remove_leftovers()
        try:
            folder = Path(tempfile.mkdtemp(prefix=_FOLDER_PREFIX))
        except OSError:
            raise UpdateError(Problem.DISK) from None
        self._store(replace(self._state, folder=str(folder)))
        path = folder / release.installer
        try:
            _run(self._fetch_installer(release, path, report), cancel)
        except BaseException as error:
            if isinstance(error, UpdateError):
                log.warning("Update download failed (%s)", error.problem.value)
            self.remove_leftovers()
            raise
        return path

    def start_setup(self, path: Path, release: Release, language: str, cancel: Event) -> None:
        """Check the file once more, start it and wait until it works.

        Setup is a loader that unpacks and runs a second program, which can be blocked on its own.
        That program creates the `ready` file. It installs only with the `go` file, which it gets
        here, so a Setup that this app has given up on changes nothing.
        """
        try:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            # An antivirus can take the file away or close it.
            log.warning("Could not read the downloaded installer")
            self.remove_leftovers()
            raise UpdateError(Problem.BLOCKED) from None
        if digest != release.sha256:
            log.warning("The downloaded installer has changed")
            self.remove_leftovers()
            raise UpdateError(Problem.MISMATCH)
        folder = Path(sys.executable).parent
        ready = path.with_name("ready")
        command = [
            str(path),
            "/SILENT",
            "/NORESTART",
            "/NOCLOSEAPPLICATIONS",
            f"/UPDATE={ready}",
            f"/LANG={_SETUP_LANGUAGES.get(language, 'english')}",
            f"/DIR={folder}",
        ]
        try:
            process = _start_detached(command, _clean_environment(folder))
        except OSError as exc:
            code = getattr(exc, "winerror", None) or exc.errno
            log.warning("Could not start the installer (system error %s)", code)
            self.remove_leftovers()
            raise UpdateError(Problem.BLOCKED) from None
        deadline = time.monotonic() + _SETUP_TIMEOUT
        while not ready.exists():
            stopped = cancel.wait(_CANCEL_POLL)
            if not stopped and process.poll() is None and time.monotonic() < deadline:
                continue
            process.kill()
            process.wait()
            self.remove_leftovers()
            if stopped:
                raise UpdateCancelledError
            log.warning("The installer did not start its work")
            raise UpdateError(Problem.BLOCKED)
        try:
            path.with_name("go").touch()
        except OSError:
            raise UpdateError(Problem.DISK) from None

    def remove_leftovers(self) -> None:
        """Remove the folder of an earlier download. Setup can still use it for a moment."""
        if not self._state.folder:
            return
        folder = Path(self._state.folder)
        # Never trust a changed state file with anything but our own temporary folder.
        if folder.name.startswith(_FOLDER_PREFIX) and folder.parent == Path(tempfile.gettempdir()):
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                return
        self._store(replace(self._state, folder=""))

    # Requests

    def _allowed(self, url: httpx.URL) -> bool:
        if self._test_address is not None:
            return is_loopback_host(url.host)
        return (
            url.scheme == "https"
            and url.port is None
            and not url.userinfo
            and (url.host == "github.com" or url.host.endswith(".githubusercontent.com"))
        )

    async def _fetch_latest(self) -> Release | None:
        base = self._test_address or _GITHUB_API
        async with (
            _client() as client,
            client.stream(
                "GET",
                f"{base}/repos/{REPOSITORY}/releases/latest",
                headers={"Accept": "application/vnd.github+json"},
            ) as response,
        ):
            _check_status(response)
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content += chunk
                if len(content) > _MAX_ANSWER_BYTES:
                    raise UpdateError(Problem.UNEXPECTED)
        try:
            data = json.loads(content)
        except ValueError:
            raise UpdateError(Problem.UNEXPECTED) from None
        return parse_release(data)

    async def _fetch_installer(
        self, release: Release, path: Path, report: Callable[[int], None]
    ) -> None:
        base = self._test_address or _GITHUB
        url = httpx.URL(
            f"{base}/{REPOSITORY}/releases/download/v{release.version}/{release.installer}"
        )
        async with _client() as client:
            for _ in range(_MAX_REDIRECTS + 1):
                if not self._allowed(url):
                    break
                async with client.stream(
                    "GET", url, headers={"Accept-Encoding": "identity"}
                ) as response:
                    if response.is_redirect:
                        try:
                            url = url.join(response.headers["Location"])
                        except (httpx.InvalidURL, KeyError):
                            break
                        continue
                    _check_status(response)
                    await _save(response, release, path, report)
                    return
        raise UpdateError(Problem.UNEXPECTED)


def _number(value: object) -> float | None:
    if value is None or (isinstance(value, int | float) and not isinstance(value, bool)):
        return value
    raise ValueError("invalid time")


def _stored_release(data: dict[str, Any]) -> Release:
    release = Release(
        version=data["version"],
        size=data["size"],
        sha256=data["sha256"],
        notes={
            str(language): [str(point) for point in points]
            for language, points in data["notes"].items()
        },
    )
    if parse_version(release.version) is None or type(release.size) is not int:
        raise ValueError("invalid release")
    return release


def _client() -> httpx.AsyncClient:
    # The request says nothing about this computer, not even the version of the app.
    return httpx.AsyncClient(
        headers={"User-Agent": "DLX-Tray"},
        timeout=httpx.Timeout(20.0, connect=10.0),
        follow_redirects=False,
    )


def _check_status(response: httpx.Response) -> None:
    status, headers = response.status_code, response.headers
    if status == 200:
        return
    exhausted = "Retry-After" in headers or headers.get("X-RateLimit-Remaining") == "0"
    if status == 429 or (status == 403 and exhausted):
        raise UpdateError(Problem.RATE_LIMITED)
    raise UpdateError(Problem.UNEXPECTED)


async def _save(
    response: httpx.Response, release: Release, path: Path, report: Callable[[int], None]
) -> None:
    digest = hashlib.sha256()
    received = 0
    reported = 0.0
    try:
        stream = path.open("xb")
    except OSError:
        raise UpdateError(Problem.DISK) from None
    with stream:
        async for chunk in response.aiter_raw():
            received += len(chunk)
            if received > release.size:
                raise UpdateError(Problem.MISMATCH)
            digest.update(chunk)
            try:
                stream.write(chunk)
            except OSError:
                raise UpdateError(Problem.DISK) from None
            if time.monotonic() - reported >= _REPORT_INTERVAL:
                reported = time.monotonic()
                report(received)
        try:
            stream.flush()
        except OSError:
            raise UpdateError(Problem.DISK) from None
    if received != release.size or digest.hexdigest() != release.sha256:
        raise UpdateError(Problem.MISMATCH)
    report(received)


def _run[T](work: Coroutine[Any, Any, T], cancel: Event) -> T:
    """Run a request that ends soon after `cancel` is set."""

    async def run() -> T:
        task = asyncio.create_task(work)
        try:
            while not task.done():
                if cancel.is_set():
                    raise UpdateCancelledError
                await asyncio.wait((task,), timeout=_CANCEL_POLL)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    # `asyncio.run` would also wait for a name lookup, which cannot be cancelled.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(run())
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        raise UpdateError(Problem.OFFLINE) from None
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def _clean_environment(folder: Path) -> dict[str, str]:
    """Setup starts the new version, which must not use paths of this process."""
    environment = {
        name: value for name, value in os.environ.items() if not name.upper().startswith("_PYI_")
    }
    inside = os.path.normcase(folder)
    kept = [
        entry
        for entry in environment.get("PATH", "").split(os.pathsep)
        if not os.path.normcase(entry).startswith(inside)
    ]
    environment["PATH"] = os.pathsep.join(kept)
    return environment


def _start_detached(command: list[str], environment: dict[str, str]) -> subprocess.Popen[bytes]:
    if sys.platform != "win32":
        raise OSError("Setup runs only on Windows")
    from ctypes import windll

    # A child process inherits the DLL folder of a PyInstaller app and would keep its files open.
    bundle = getattr(sys, "_MEIPASS", None)
    windll.kernel32.SetDllDirectoryW(None)
    try:
        return subprocess.Popen(
            command,
            # A process keeps its working folder, and the download has to be removed later.
            cwd=tempfile.gettempdir(),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        if bundle:
            windll.kernel32.SetDllDirectoryW(str(bundle))
