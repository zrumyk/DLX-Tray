"""Name the supported languages in the interface language."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QCollator, QCoreApplication, QLocale

from dlx_tray.core.models import Language

if TYPE_CHECKING:
    from dlx_tray.config import UiLanguage


def language_names(ui_language: UiLanguage) -> list[tuple[Language, str]]:
    """Return every language with its name, automatic detection first and the rest sorted."""
    translate = QCoreApplication.translate
    names = {
        Language.AR: translate("Languages", "Arabic"),
        Language.BG: translate("Languages", "Bulgarian"),
        Language.CS: translate("Languages", "Czech"),
        Language.DA: translate("Languages", "Danish"),
        Language.DE: translate("Languages", "German"),
        Language.EL: translate("Languages", "Greek"),
        Language.EN: translate("Languages", "English"),
        Language.EN_GB: translate("Languages", "English (British)"),
        Language.EN_US: translate("Languages", "English (American)"),
        Language.ES: translate("Languages", "Spanish"),
        Language.ET: translate("Languages", "Estonian"),
        Language.FI: translate("Languages", "Finnish"),
        Language.FR: translate("Languages", "French"),
        Language.HU: translate("Languages", "Hungarian"),
        Language.ID: translate("Languages", "Indonesian"),
        Language.IT: translate("Languages", "Italian"),
        Language.JA: translate("Languages", "Japanese"),
        Language.KO: translate("Languages", "Korean"),
        Language.LT: translate("Languages", "Lithuanian"),
        Language.LV: translate("Languages", "Latvian"),
        Language.NB: translate("Languages", "Norwegian Bokmål"),
        Language.NL: translate("Languages", "Dutch"),
        Language.PL: translate("Languages", "Polish"),
        Language.PT: translate("Languages", "Portuguese"),
        Language.PT_BR: translate("Languages", "Portuguese (Brazilian)"),
        Language.PT_PT: translate("Languages", "Portuguese (European)"),
        Language.RO: translate("Languages", "Romanian"),
        Language.RU: translate("Languages", "Russian"),
        Language.SK: translate("Languages", "Slovak"),
        Language.SL: translate("Languages", "Slovenian"),
        Language.SV: translate("Languages", "Swedish"),
        Language.TR: translate("Languages", "Turkish"),
        Language.UK: translate("Languages", "Ukrainian"),
        Language.ZH: translate("Languages", "Chinese"),
        Language.ZH_HANS: translate("Languages", "Chinese (Simplified)"),
        Language.ZH_HANT: translate("Languages", "Chinese (Traditional)"),
    }
    collator = QCollator(QLocale(ui_language))
    return [
        (Language.AUTO, translate("Languages", "Auto-detect")),
        *sorted(names.items(), key=lambda item: collator.sortKey(item[1])),
    ]
