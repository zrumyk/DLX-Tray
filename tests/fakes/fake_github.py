"""Scriptable loopback replacement for the releases of GitHub."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import cast

LATEST = "/repos/zrumyk/DLX-Tray/releases/latest"
NOTES = """<!-- 9.8.7 -->
## English

- First **new** thing
  on two lines.
- Second thing.

## Українська

- Перша новина.

## What's Changed
- Not for the app
"""


class FakeGitHub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, version: str = "9.8.7", installer: bytes = b"MZ" + b"setup" * 1000) -> None:
        self.installer = installer
        self.release: dict[str, object] = {
            "tag_name": f"v{version}",
            "draft": False,
            "prerelease": False,
            "body": NOTES,
        }
        self.asset: dict[str, object] = {
            "name": f"DLX-Tray-Setup-{version}.exe",
            "state": "uploaded",
            "size": len(installer),
            "digest": "sha256:" + hashlib.sha256(installer).hexdigest(),
        }
        # Answers instead of the usual ones.
        self.status = 200
        self.headers: dict[str, str] = {}
        self.redirect = ""
        # The download stops in the middle until this is set.
        self.gate = Event()
        self.gate.set()
        self.drop = False
        self.requests: list[tuple[str, dict[str, str]]] = []
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def paths(self) -> list[str]:
        return [path for path, _headers in self.requests]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        server = cast(FakeGitHub, self.server)
        server.requests.append((self.path, dict(self.headers.items())))
        if server.status != 200:
            self._answer(server.status, b"{}", server.headers)
        elif self.path == LATEST:
            assets = [server.asset] if server.asset else []
            self._answer(200, json.dumps(server.release | {"assets": assets}).encode(), {})
        elif server.redirect and not self.path.startswith("/file"):
            self._answer(302, b"", {"Location": server.redirect})
        elif self.path.startswith(("/zrumyk/DLX-Tray/releases/download/", "/file")):
            self._send_installer(server)
        else:
            self._answer(404, b"{}", {})

    def _answer(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_installer(self, server: FakeGitHub) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(server.installer)))
        self.end_headers()
        half = len(server.installer) // 2
        try:
            self.wfile.write(server.installer[:half])
            self.wfile.flush()
            server.gate.wait(20)
            if server.drop:
                self.close_connection = True
                return
            self.wfile.write(server.installer[half:])
        except OSError:
            # The client cancelled.
            self.close_connection = True


@contextmanager
def running_fake_github() -> Iterator[FakeGitHub]:
    server = FakeGitHub()
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server
    finally:
        server.gate.set()
        server.shutdown()
        thread.join()
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("installer", type=Path)
    options = parser.parse_args()
    manual = FakeGitHub(options.version, options.installer.read_bytes())
    print(manual.url, flush=True)
    manual.serve_forever()
