"""Repository-level guards: source hygiene and the dev scripts' own logic."""

from __future__ import annotations

import importlib.util
import re
import unicodedata
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIRS = ("src", "cloud", "tests", "scripts")


def _source_files() -> list[Path]:
    files: list[Path] = []
    for folder in SOURCE_DIRS:
        files += [p for p in (ROOT / folder).rglob("*.py") if "fixtures" not in p.parts]
    return files


@pytest.mark.parametrize("path", _source_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_invisible_characters_in_source(path: Path) -> None:
    """Invisible characters (ZWJ, NBSP, variation selectors, combining marks...) must be written
    as escapes, so they can be seen in review. Test data belongs in tests/fixtures/."""
    text = path.read_text(encoding="utf-8")
    bad = sorted(
        {
            f"U+{ord(c):04X}"
            for c in text
            if unicodedata.category(c) in ("Cf", "Mn", "Zs", "Cc") and c not in " \n\t"
        }
    )
    assert not bad, f"use \\uXXXX escapes instead of literal {', '.join(bad)}"


def _load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("license_name", "allowed"),
    [
        ("MIT", True),
        ("MIT License", True),
        ("MIT-0", True),
        ("MIT-CMU", True),
        ("BSD-3-Clause", True),
        ("Apache-2.0 OR BSD-3-Clause", True),
        ("Apache Software License", True),
        ("PSF-2.0", True),
        ("Mozilla Public License 2.0 (MPL 2.0)", True),
        ("GPL-3.0-only", False),
        ("LGPL-3.0-only", False),
        ("AGPL-3.0", False),
        ("GNU General Public License v2 (GPLv2)", False),
        ("MIT OR GPL-2.0", False),
        ("LIMITED commercial license", False),
        ("UNKNOWN", False),
        ("", False),
    ],
)
def test_license_classification(license_name: str, allowed: bool) -> None:
    assert _load_script("check_licenses").is_allowed(license_name) is allowed


def test_gcloudignore_and_cloud_supply_chain_guards() -> None:
    gcloudignore = (ROOT / ".gcloudignore").read_text(encoding="utf-8").splitlines()
    rules = [line.strip() for line in gcloudignore if line.strip() and not line.startswith("#")]
    assert rules[0] == "*"
    for forbidden in ("!.dev", "!.env", "!.agents", "!.claude", "!AGENTS.md", "!CLAUDE.md"):
        assert not any(rule.startswith(forbidden) for rule in rules)
    for required in ("!pyproject.toml", "!uv.lock", "!cloud/Dockerfile", "!cloud/dlx_cloud/*.py"):
        assert required in rules

    dockerfile = (ROOT / "cloud" / "Dockerfile").read_text(encoding="utf-8")
    from_refs = re.findall(r"^FROM\s+(\S+)", dockerfile, flags=re.MULTILINE)
    copy_refs = [
        ref
        for ref in re.findall(r"^COPY --from=(\S+)", dockerfile, flags=re.MULTILINE)
        if ref != "builder"
    ]
    assert len(from_refs) == 2 and len(copy_refs) == 1
    for ref in (*from_refs, *copy_refs):
        assert "@sha256:" in ref
    final_stage = dockerfile.rsplit("FROM ", maxsplit=1)[-1]
    assert not re.search(r"/bin/uv\b", final_stage)
    assert "USER 65532:65532" in final_stage

    firestore_rules = (ROOT / "cloud" / "firestore.rules").read_text(encoding="utf-8")
    assert "allow read, write: if false;" in firestore_rules

    ci_yml = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in ci_yml
    release_yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert re.search(r"uses:\s+astral-sh/setup-uv@[0-9a-f]{40}\b", release_yml)
