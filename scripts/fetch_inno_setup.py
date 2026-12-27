"""Download the pinned Inno Setup compiler and verify its SHA-256."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

if __package__:
    from scripts.fetch_deeplx import download
else:
    from fetch_deeplx import download

URL = "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe"
SHA256 = "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: fetch_inno_setup.py FILE", file=sys.stderr)
        return 2
    try:
        download(URL, Path(sys.argv[1]), SHA256)
    except (OSError, ValueError, httpx.HTTPError) as exc:
        print(f"Could not download Inno Setup: {exc}", file=sys.stderr)
        return 1
    print("OK: Inno Setup 6.7.4 (sha256 verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
