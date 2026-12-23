from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from pytestqt.qtbot import QtBot

from dlx_tray import secrets
from dlx_tray.core.models import Language
from dlx_tray.ui.shell import Shell


@pytest.fixture
def shell(qtbot: QtBot, qtlog: pytest.LogCaptureFixture, tmp_path: Path) -> Iterator[Shell]:
    shell = Shell(
        source=Language.AUTO, target=Language.UK, glossary_path=tmp_path / "glossaries.sqlite3"
    )
    shell.show()
    qtbot.waitUntil(shell.window.isExposed)
    yield shell
    shell.hide_tray()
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
