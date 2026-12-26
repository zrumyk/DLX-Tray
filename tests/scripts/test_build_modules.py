"""The packaged app only has the Qt Quick modules that the build script keeps."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_build_keeps_every_module_that_the_interface_imports() -> None:
    script = (ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")
    listed = re.search(r"\$used = @\((.*?)\n    \)", script, re.DOTALL)
    assert listed is not None
    kept = set(re.findall(r"'([^']+)'", listed[1]))
    imported = {
        name.replace(".", "/")
        for path in (ROOT / "src" / "dlx_tray" / "ui" / "qml").rglob("*.qml")
        for name in re.findall(
            r"^\s*import\s+(Qt[\w.]*)", path.read_text(encoding="utf-8"), re.MULTILINE
        )
    }
    assert "QtQuick" in imported
    assert imported <= kept
