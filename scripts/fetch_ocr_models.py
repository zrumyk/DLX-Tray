"""Download the pinned Tesseract language models into vendor/tessdata and verify them."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

if __package__:
    from scripts.fetch_deeplx import ROOT, download, sha256_of
else:
    from fetch_deeplx import ROOT, download, sha256_of

LOCK_FILE = ROOT / "scripts" / "ocr_models.lock.json"
# More of them reach the limit of raw.githubusercontent.com sooner.
CONNECTIONS = 2


def fetch(name: str, sha256: str, base_url: str, target: Path, *, force: bool) -> bool:
    """Return whether the model had to be downloaded."""
    model = target / f"{name}.traineddata"
    if not force and model.is_file() and sha256_of(model) == sha256:
        return False
    with tempfile.TemporaryDirectory(dir=target, prefix="download-") as tmp:
        part = Path(tmp) / model.name
        download(f"{base_url}/{model.name}", part, sha256)
        part.replace(model)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare the OCR models in vendor/tessdata.")
    parser.add_argument("models", nargs="*", help="only these models, for example: eng ukr")
    parser.add_argument("--force", action="store_true", help="download again even if present")
    args = parser.parse_args()

    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    hashes: dict[str, str] = lock["models"]
    unknown = set(args.models) - hashes.keys()
    if unknown:
        parser.error(f"unknown models: {', '.join(sorted(unknown))}")
    names = args.models or list(hashes)
    target = ROOT / lock["target"]
    try:
        target.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(CONNECTIONS) as pool:
            fetched = list(
                pool.map(
                    lambda name: fetch(
                        name, hashes[name], lock["base_url"], target, force=args.force
                    ),
                    names,
                )
            )
    except (OSError, ValueError, httpx.HTTPError) as exc:
        print(f"Could not prepare the OCR models: {exc}", file=sys.stderr)
        return 1
    print(f"OK: {len(names)} OCR models in {target} ({sum(fetched)} downloaded, sha256 verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
