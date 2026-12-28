"""Keep one popup without the app around it, and close it in the right order."""

from collections.abc import Callable, Iterator, Sequence
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject
from PySide6.QtQml import QQmlEngine
from pytestqt.qtbot import QtBot

from dlx_tray.core.models import Formality, Language, TranslationResult
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.ui.saved_controller import SavedTranslations
from dlx_tray.ui.selection_controller import FinishedSelection
from dlx_tray.ui.selection_popup import PopupService, SelectionPopup

LANGUAGES = [{"code": "UK", "name": "Ukrainian"}, {"code": "EN-US", "name": "English"}]


class _Translator:
    name = "dlx"

    def __init__(self) -> None:
        self.gate = Event()
        self.gate.set()

    def translate(
        self,
        texts: Sequence[str],
        source: Language,
        target: Language,
        formality: Formality = Formality.DEFAULT,
    ) -> list[TranslationResult]:
        assert self.gate.wait(5)
        return [TranslationResult(f"[{target}] {text}", Language.PL, self.name) for text in texts]


@pytest.fixture
def translator() -> Iterator[_Translator]:
    translator = _Translator()
    yield translator
    translator.gate.set()


@pytest.fixture
def popup(qtbot: QtBot, translator: _Translator) -> Iterator[SelectionPopup]:
    parent = QObject()
    engine = QQmlEngine(parent)
    popup = SelectionPopup(
        engine,
        QObject(parent),
        LANGUAGES,
        SavedTranslations(parent),
        lambda: Language.UK,
        lambda: True,
        parent,
    )
    popup.set_service(
        PopupService(
            make_job=lambda: TranslationJob(
                translator=translator, retry_policy=RetryPolicy(max_attempts=1), request_delay=0
            ),
            open_history=lambda: None,
            status=lambda: "",
            cooldown_deadline=lambda: 0.0,
            can_open_in_ai=lambda: True,
            dlx_comes_back=lambda: False,
            own_language=lambda: None,
            second_language=lambda: None,
        )
    )
    yield popup
    translator.gate.set()
    popup.stop_workers()
    popup.release()


def _record(order: list[str], name: str) -> Callable[[], None]:
    return lambda: order.append(name)


def test_nothing_opens_before_the_app_is_ready(qtbot: QtBot) -> None:
    parent = QObject()
    popup = SelectionPopup(
        QQmlEngine(parent),
        parent,
        LANGUAGES,
        SavedTranslations(parent),
        lambda: Language.UK,
        lambda: True,
        parent,
    )
    popup.translate("Text")
    assert popup.view is None
    # Without a popup all of this does nothing.
    popup.service_changed()
    popup.update_continuation()
    popup.set_shown(False)
    popup.stop_workers()
    popup.release()


def test_a_close_waits_for_the_popup_and_the_first_one_goes_on(
    popup: SelectionPopup, translator: _Translator, qtbot: QtBot
) -> None:
    order: list[str] = []
    assert not popup.close_before(_record(order, "too early"))
    translator.gate.clear()
    popup.translate("Text")
    assert popup.close_before(_record(order, "close"))
    assert popup.close_before(_record(order, "end of Windows"))
    # The request still runs.
    assert popup.view is not None and not order
    translator.gate.set()
    qtbot.waitUntil(lambda: popup.view is None)
    assert order == ["close"]
    # The next popup starts without it.
    popup.translate("Text")
    assert popup.view is not None
    popup.view.controller.close()
    qtbot.waitUntil(lambda: popup.view is None)
    assert order == ["close"]


def test_an_exit_replaces_an_ordinary_close(popup: SelectionPopup, qtbot: QtBot) -> None:
    order: list[str] = []
    popup.translate("Text")
    popup.close_before(_record(order, "close"))
    popup.close_before(_record(order, "exit"), replace=True)
    qtbot.waitUntil(lambda: bool(order))
    assert order == ["exit"]


def test_the_text_goes_to_ai_after_the_popup_is_gone(popup: SelectionPopup, qtbot: QtBot) -> None:
    seen: list[tuple[str, bool]] = []
    popup.ai_requested.connect(lambda text: seen.append((text, popup.view is None)))
    popup.translate("Text")
    assert popup.view is not None
    controller = popup.view.controller
    qtbot.waitUntil(lambda: controller.tone == "done")
    assert controller.document.toPlainText() == "[UK] Text"
    controller.open_in_ai()
    qtbot.waitUntil(lambda: bool(seen))
    assert seen == [("Text", True)]


def test_only_the_popup_with_the_taken_translation_closes(
    popup: SelectionPopup, qtbot: QtBot
) -> None:
    asked: list[FinishedSelection] = []
    popup.text_requested.connect(asked.append)
    popup.translate("Text")
    assert popup.view is not None
    controller = popup.view.controller
    # Nothing can be handed over before the end.
    controller.open_in_text()
    assert not asked
    qtbot.waitUntil(lambda: controller.tone == "done")
    controller.open_in_text()
    assert [selection.translation.target_text for selection in asked] == ["[UK] Text"]
    # The user went on while the Text page asked something.
    controller.choose_language("EN-US")
    popup.taken(asked[0])
    qtbot.waitUntil(lambda: controller.tone == "done")
    controller.open_in_text()
    popup.taken(asked[1])
    qtbot.waitUntil(lambda: popup.view is None)
    popup.taken(asked[1])


def test_the_chosen_languages_are_passed_on(popup: SelectionPopup) -> None:
    own, chosen = Mock(), Mock()
    popup.own_chosen.connect(own)
    popup.second_chosen.connect(chosen)
    popup.translate("Text")
    assert popup.view is not None
    popup.view.controller.second_chosen.emit(Language.DE)
    chosen.assert_called_once_with(Language.DE)
    own.assert_not_called()
    popup.view.controller.choose_language("EN-US")
    own.assert_called_once_with(Language.EN_US)
