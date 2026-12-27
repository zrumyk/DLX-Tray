"""The parts of CI contain every test once."""

import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.parts import part_of

from scripts import check_test_parts

ROOT = Path(__file__).resolve().parents[2]


def test_a_missing_and_a_repeated_test_are_named() -> None:
    assert not check_test_parts.problems(["a", "b"], [["b"], ["a"]])
    assert check_test_parts.problems(["a", "b", "c"], [["a", "b"], ["b"]]) == [
        "did not run: c",
        "ran too often or is unknown: b",
    ]


def test_the_cases_of_a_test_stay_together() -> None:
    names = [f"tests/test_x.py::test_{index}" for index in range(400)]
    parts = [part_of(name, 4) for name in names]
    assert set(parts) == {1, 2, 3, 4} and min(map(parts.count, range(1, 5))) > 60
    assert parts == [part_of(f"{name}[case-1]", 4) for name in names]


def test_the_parts_of_pytest_match_its_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest_run = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    chosen = ["tests/core/test_glossary_terms.py", "tests/core/test_retry.py"]

    def run(*options: str) -> None:
        subprocess.run(
            [*pytest_run, *chosen, *options],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )

    files = [tmp_path / name for name in ("expected", "part1", "part2")]
    run("--collect-only", "--record", str(files[0]))
    for index in (1, 2):
        run("--part", f"{index}/2", "--record", str(files[index]))
    monkeypatch.setattr(sys, "argv", ["check_test_parts.py", *map(str, files)])
    assert check_test_parts.main() == 0
    monkeypatch.setattr(sys, "argv", ["check_test_parts.py", *map(str, files[:2])])
    assert check_test_parts.main() == 1


def test_only_ci_uses_the_cache_of_the_models() -> None:
    workflows = ROOT / ".github" / "workflows"
    ci = (workflows / "ci.yml").read_text(encoding="utf-8")
    keys = re.findall(r"path: vendor/tessdata\n +key: (.+)", ci)
    assert len(keys) == ci.count("actions/cache/") == 3 and len(set(keys)) == 1
    assert "scripts/ocr_models.lock.json" in keys[0]
    # All models are there before they are saved.
    assert ci.index("scripts/fetch_ocr_models.py\n") < ci.index("actions/cache/save@")
    # An archive that somebody else could have written must not reach the installer.
    assert "actions/cache" not in (workflows / "release.yml").read_text(encoding="utf-8")


def test_ci_combines_every_part() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    matrix = re.search(r"part: \[([\d, ]+)\]", ci)
    assert matrix is not None
    parts = matrix[1].split(", ")
    assert f"--part ${{{{ matrix.part }}}}/{len(parts)} " in ci
    for name in ("coverage", "tests"):
        assert re.findall(rf" {name}\.part(\d)", ci) == parts
