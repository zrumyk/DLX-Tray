"""Show a file in the file manager of Windows."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def select_in_explorer(path: Path) -> None:
    # A program with the same name in another folder must not start.
    explorer = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "explorer.exe"
    # Explorer reads its own syntax, where the quotes belong only to the path.
    subprocess.Popen(f'"{explorer}" /select,"{path}"')
