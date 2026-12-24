"""Ask a real window of Windows for the parts of its title row, which only Windows knows."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs the frame of Windows")


def test_windows_knows_the_parts_of_the_bar(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, Path(__file__).with_name("window_frame_program.py"), tmp_path],
        env={**os.environ, "QT_QPA_PLATFORM": "windows"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    client, caption, top, minimize, maximize, close = 1, 2, 12, 8, 9, 20
    assert result == {
        "nav_text": client,
        "nav_glossaries": client,
        "nav_settings": client,
        # Windows offers the Snap layouts only over a place that it knows as the maximize button.
        "window_maximize": maximize,
        "window_minimize": minimize,
        "window_close": close,
        "source_text": client,
        "free": caption,
        "top edge": top,
        "size": [1100, 700],
        "title above the content": 0,
        "free with a question": caption,
        "open with a question": True,
        "open after closing": False,
    }
