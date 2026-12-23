"""Verify that Ukrainian catalogs match the source and apply at startup."""

import os
import shutil
import subprocess
import sysconfig
from contextlib import ExitStack
from pathlib import Path
from string import Formatter
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
from PySide6.QtCore import QCoreApplication, QObject
from PySide6.QtWidgets import QApplication
from tests.ui.qml_view import item

from dlx_tray import app, config
from dlx_tray.config import Settings
from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import JobResult
from dlx_tray.ui import localization
from dlx_tray.ui.settings_controller import Credentials, SettingsController
from dlx_tray.ui.shell import Shell

SOURCE = Path(__file__).resolve().parents[2] / "src" / "dlx_tray"
CATALOG = SOURCE / "i18n" / "uk.ts"


def _messages(path: Path) -> dict[tuple[str, str], ElementTree.Element]:
    return {
        (context.findtext("name", ""), message.findtext("source", "")): message
        for context in ElementTree.parse(path).getroot().findall("context")
        for message in context.findall("message")
    }


def test_ukrainian_catalog_covers_extracted_strings(tmp_path: Path) -> None:
    extracted = tmp_path / "uk.ts"
    script = "pyside6-lupdate.exe" if os.name == "nt" else "pyside6-lupdate"
    subprocess.run(
        [
            Path(sysconfig.get_path("scripts")) / script,
            "-extensions",
            "py,qml",
            SOURCE,
            "-ts",
            extracted,
        ],
        check=True,
        capture_output=True,
        timeout=15,
    )
    messages = _messages(CATALOG)
    assert messages.keys() == _messages(extracted).keys()

    formatter = Formatter()
    for (context, source), message in messages.items():
        translation = message.find("translation")
        assert translation is not None and translation.text and not translation.attrib, (
            context,
            source,
        )
        assert sorted(field for _, field, _, _ in formatter.parse(translation.text) if field) == (
            sorted(field for _, field, _, _ in formatter.parse(source) if field)
        ), (context, source)


def _check_language_lists(shell: Shell, ukrainian: bool) -> None:
    source = {choice["code"]: choice["name"] for choice in shell.source_languages}
    target = {choice["code"]: choice["name"] for choice in shell.target_languages}
    assert next(iter(source)) == Language.AUTO
    assert source[Language.AUTO] == ("Визначити автоматично" if ukrainian else "Auto-detect")
    portuguese = "Португальська (бразильська)" if ukrainian else "Portuguese (Brazilian)"
    assert target[Language.PT_BR] == portuguese
    assert item(shell, "target_languages").property("displayText") == portuguese
    for names in (source, target):
        codes = list(names)
        czech, indonesian, korean = (
            codes.index(language) for language in (Language.CS, Language.ID, Language.KO)
        )
        assert names[Language.CS] == ("Чеська" if ukrainian else "Czech")
        if ukrainian:
            assert indonesian < korean < czech
        else:
            assert czech < indonesian < korean

    shell.translation._show_finished(JobResult("Translated", Language.EN))
    assert item(shell, "detected_language").property("sentence") == (
        "Визначено мову: Англійська" if ukrainian else "Detected: English"
    )


def test_saved_interface_language_applies_on_next_start(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "profile"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "app_data_dir", lambda: profile)
    monkeypatch.delenv("DLX_UI_LANGUAGE", raising=False)
    monkeypatch.setattr(app, "QApplication", lambda _: qapp)
    compiled = tmp_path / "uk.qm"
    shutil.copyfile(CATALOG, compiled.with_suffix(".ts"))
    monkeypatch.setattr(localization, "_CATALOG", compiled)
    Settings(ui_language="en", target_lang=Language.PT_BR).save()

    def check_window(
        _app: QApplication,
        settings: Settings,
        _stack: ExitStack,
        _server: object,
        *,
        start_in_tray: bool,
    ) -> int:
        assert not start_in_tray
        shell = Shell(
            target=settings.target_lang,
            ui_language=settings.ui_language,
            glossary_path=tmp_path / "glossaries.sqlite3",
        )
        shell.show()
        ukrainian = settings.ui_language == "uk"
        button = item(shell, "translate")
        button_text = "Перекласти" if ukrainian else "Translate"
        assert button.property("text") == button_text
        _check_language_lists(shell, ukrainian=ukrainian)
        if ukrainian:
            assert QCoreApplication.translate("Startup", "DLX ready") == "DLX готовий"
            assert item(shell, "nav_settings").property("text") == "Налаштування"
            assert shell.tools.registers[0]["name"] == "Нейтральний"
            assert QCoreApplication.translate("QPlatformTheme", "Cancel") == "Скасувати"

        def save(updated: Settings, _api_key: str | None) -> str | None:
            updated.save(changes_from=settings)
            return None

        def make(parent: QObject) -> SettingsController:
            return SettingsController(
                settings, Credentials(), save=save, check_key=Mock(), parent=parent
            )

        shell.set_settings_source(make)
        shell.settings.edit("ui_language", "en" if ukrainian else "uk")
        shell.settings.save()
        # The open window keeps its language until the next start.
        assert button.property("text") == button_text
        shell.release()
        return 0

    monkeypatch.setattr(app, "_run_window", check_window)
    for expected in ("uk", "en"):
        assert app.run([]) == 0
        assert Settings.load().ui_language == expected
        assert QCoreApplication.translate("Startup", "DLX ready") == "DLX ready"
    assert not compiled.exists()
