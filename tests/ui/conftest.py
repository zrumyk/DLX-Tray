from collections.abc import Callable, Iterator
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from pytestqt.qtbot import QtBot
from tests.fakes.dlx_process import ScriptedProcess

from dlx_tray import app, config, secrets
from dlx_tray.config import Settings
from dlx_tray.core.models import Language
from dlx_tray.ui import motion, shortcuts
from dlx_tray.ui.selection_hotkey import SelectionHotkey
from dlx_tray.ui.shell import Shell

type RunShell = Callable[[Settings, Callable[[Shell], None]], None]


@pytest.fixture(autouse=True)
def still(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests look at the end of every change, whatever this Windows is set to."""
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)


@pytest.fixture
def shell(qtbot: QtBot, qtlog: pytest.LogCaptureFixture, tmp_path: Path) -> Iterator[Shell]:
    shell = Shell(
        source=Language.AUTO, target=Language.UK, glossary_path=tmp_path / "glossaries.sqlite3"
    )
    shell.show()
    qtbot.waitUntil(shell.window.isExposed)
    yield shell
    shell.tray.stop()
    shell.stop_translation()
    shell.release()
    # A binding error or an unknown name only prints a warning.
    assert not [record.message for record in qtlog.records if ".qml" in record.message]


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Mock:
    vault = Mock()
    vault.get_password.return_value = None
    monkeypatch.setattr(secrets, "_credential_manager", lambda: nullcontext(vault))
    return vault


@pytest.fixture
def hotkey(monkeypatch: pytest.MonkeyPatch) -> SelectionHotkey:
    hotkey = SelectionHotkey()
    monkeypatch.setattr(shortcuts, "SelectionHotkey", lambda _window: hotkey)
    return hotkey


@pytest.fixture
def dlx_process(monkeypatch: pytest.MonkeyPatch) -> Iterator[ScriptedProcess]:
    """The bundled DLX of the app, with servers that live in the test."""
    process = ScriptedProcess()
    monkeypatch.setattr(app, "DLXProcess", lambda: process)
    yield process
    assert not process.is_running(), "A server is left after the exit"


@pytest.fixture
def run_shell(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, vault: Mock
) -> RunShell:
    """Run the whole app and check its window from its event loop."""
    monkeypatch.setattr(config, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    for name in ("DLX_SOURCE_LANG", "DLX_TARGET_LANG", "DLX_WINDOW_GEOMETRY", "DLX_THEME"):
        monkeypatch.delenv(name, raising=False)

    def run(settings: Settings, check: Callable[[Shell], None]) -> None:
        shells: list[Shell] = []
        checked: list[bool] = []

        class StartupShell(Shell):
            def show(self) -> None:
                shells.append(self)
                super().show()

        monkeypatch.setattr(app, "Shell", StartupShell)

        def check_and_close() -> None:
            shell = shells[0]
            try:
                check(shell)
            except BaseException:
                # An open question would keep the app running.
                qapp.exit(2)
                raise
            checked.append(True)
            shell.files.unsaved = False
            shell.exit_application()

        QTimer.singleShot(0, check_and_close)
        # An app that never quits must fail instead of blocking the test run.
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(lambda: qapp.exit(2))
        timeout.start(30_000)
        with ExitStack() as stack:
            result = app._run_window(qapp, settings, stack)
        timeout.stop()
        assert checked and result == 0

    return run
