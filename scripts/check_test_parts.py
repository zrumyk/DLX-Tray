"""Check that the parts of a CI run contain every test exactly once."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path


def problems(expected: list[str], parts: list[list[str]]) -> list[str]:
    ran = Counter(name for part in parts for name in part)
    wanted = Counter(expected)
    return [
        *(f"did not run: {name}" for name in (wanted - ran)),
        *(f"ran too often or is unknown: {name}" for name in (ran - wanted)),
    ]


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: check_test_parts.py EXPECTED PART...", file=sys.stderr)
        return 2
    expected, *parts = (
        Path(name).read_text(encoding="utf-8").splitlines() for name in sys.argv[1:]
    )
    found = problems(expected, parts)
    for line in found:
        print(line, file=sys.stderr)
    if found or not expected:
        print(f"The parts do not match the {len(expected)} tests", file=sys.stderr)
        return 1
    print(f"OK: {len(expected)} tests in {len(parts)} parts, each one once")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
