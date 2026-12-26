"""Describe registers, providers and philological notes in words."""

from PySide6.QtCore import QCoreApplication

from dlx_tray.core.models import NoteKind, StylisticRegister

# What the history calls the translations of AI.
AI_NAME = "cloud_ai"
PROVIDER_NAMES = {AI_NAME: "Gemini", "dlx": "DLX", "deepl": "DeepL API"}


def register_label(register: StylisticRegister) -> str:
    return {
        StylisticRegister.NEUTRAL: QCoreApplication.translate("Philology", "Neutral"),
        StylisticRegister.LITERARY: QCoreApplication.translate("Philology", "Literary"),
        StylisticRegister.ACADEMIC: QCoreApplication.translate("Philology", "Academic"),
        StylisticRegister.JOURNALISTIC: QCoreApplication.translate("Philology", "Journalistic"),
        StylisticRegister.OFFICIAL: QCoreApplication.translate("Philology", "Official"),
        StylisticRegister.LITERAL: QCoreApplication.translate("Philology", "Literal"),
    }[register]


def other_style(register: StylisticRegister) -> str:
    """Tell that a translation has another style than the chosen one."""
    translate = QCoreApplication.translate
    return {
        StylisticRegister.NEUTRAL: translate("Philology", "Translated in the neutral style."),
        StylisticRegister.LITERARY: translate("Philology", "Translated in the literary style."),
        StylisticRegister.ACADEMIC: translate("Philology", "Translated in the academic style."),
        StylisticRegister.JOURNALISTIC: translate(
            "Philology", "Translated in the journalistic style."
        ),
        StylisticRegister.OFFICIAL: translate("Philology", "Translated in the official style."),
        StylisticRegister.LITERAL: translate("Philology", "Translated literally."),
    }[register]


def note_label(kind: NoteKind) -> str:
    return {
        NoteKind.ALTERNATIVE: QCoreApplication.translate("Philology", "Alternative"),
        NoteKind.IDIOM: QCoreApplication.translate("Philology", "Idiom"),
        NoteKind.GRAMMAR: QCoreApplication.translate("Philology", "Grammar"),
    }[kind]
