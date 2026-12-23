from pathlib import Path

from pytestqt.qtbot import QtBot

from dlx_tray import APP_NAME
from dlx_tray.ui.shell import Shell


def test_main_window_opens(qtbot: QtBot, tmp_path: Path) -> None:
    shell = Shell(glossary_path=tmp_path / "glossaries.sqlite3")
    shell.show()
    assert shell.window.isVisible()
    assert shell.window.title().startswith(APP_NAME)
    shell.release()
