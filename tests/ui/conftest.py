from collections.abc import Iterator

import pytest
from pytestqt.qtbot import QtBot

from dlx_tray.core.models import Language
from dlx_tray.ui.shell import Shell


@pytest.fixture
def shell(qtbot: QtBot, qtlog: pytest.LogCaptureFixture) -> Iterator[Shell]:
    shell = Shell(source=Language.AUTO, target=Language.UK)
    shell.show()
    qtbot.waitUntil(shell.window.isExposed)
    yield shell
    shell.hide_tray()
    shell.stop_translation()
    shell.release()
    # A binding error or an unknown name only prints a warning.
    assert not [record.message for record in qtlog.records if ".qml" in record.message]
