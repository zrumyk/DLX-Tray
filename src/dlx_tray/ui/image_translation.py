"""Translate the checked text of an image and show it in the places of the image (ADR-082)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import (
    QByteArray,
    QIODevice,
    QObject,
    QSaveFile,
    QStandardPaths,
    Qt,
    QThread,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QImage,
    QImageWriter,
    QPainter,
    QTextDocument,
)

from dlx_tray.core import chunker
from dlx_tray.core.models import Language, MissingTerm, TermGlossary, TranslationOptions
from dlx_tray.core.pipeline import JobResult
from dlx_tray.services import ocr
from dlx_tray.services.history import Translation
from dlx_tray.services.picture_text import PARAGRAPH, Paragraph
from dlx_tray.ui.ai_cost import JobCost
from dlx_tray.ui.app_clipboard import app_clipboard
from dlx_tray.ui.images_page import ImagesPage, PictureProvider
from dlx_tray.ui.notes_controller import describe_notes
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.term_changes import Shown
from dlx_tray.ui.term_hint import TermHint
from dlx_tray.ui.translation_controller import MadeWith, TranslationController, document_text
from dlx_tray.ui.workers import TranslationWorker

if TYPE_CHECKING:
    from dlx_tray.services.placement import Place

log = logging.getLogger(__name__)

type Stage = Literal["", "translating", "done"]
_PICTURE = "page-translated"
_LARGE = "page-translated-large"
_JPG_QUALITY = 92


@dataclass(frozen=True, slots=True)
class _Request:
    source: Language
    target: Language
    paragraphs: tuple[Paragraph, ...]
    # As they were when the user pressed the button.
    places: tuple[Place, ...]
    preview: QImage
    image: QImage
    glossaries: tuple[TermGlossary, ...]
    # The choices for AI, or nothing for the standard translation.
    options: TranslationOptions | None

    @property
    def text(self) -> str:
        return PARAGRAPH.join(paragraph.text for paragraph in self.paragraphs)


class _Drawing(QThread):
    """Draw the translation into a copy of the image without blocking the interface."""

    def __init__(
        self,
        request: _Request,
        texts: dict[int, str],
        joined: set[int],
        colours: tuple[QColor, QColor],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._request = request
        self._texts = texts
        self._joined = joined
        self._colours = colours
        self.result: QImage | None = None
        # The same translations for the whole image, if the preview is smaller.
        self.draw_large: Callable[[], QImage] | None = None

    def run(self) -> None:
        from dlx_tray.ui.overlay_text import Label, draw_enlarged, draw_translations, to_rgb

        try:
            preview = self._request.preview
            places = [self._request.places[index] for index in self._texts]
            erased = [self._request.places[index] for index in sorted(self._joined)]
            label = Label(*self._colours)
            picture, drawn = draw_translations(
                preview, to_rgb(preview), places, [*self._texts.values()], label, 1.0, erased
            )
            painter = QPainter(picture)
            for item in drawn:
                painter.drawImage(item.rect, item.image)
            painter.end()
            image = self._request.image
            if image.size() != preview.size():
                factor = image.width() / preview.width()
                self.draw_large = partial(draw_enlarged, image, factor, drawn, label, erased)
            self.result = picture
        except Exception as exc:
            # The message could contain the text.
            log.warning("Could not draw the translation of an image (%s)", type(exc).__name__)


class _Saving(QThread):
    """Write the picture with the translation in its full size."""

    def __init__(self, make: Callable[[], QImage], path: Path, parent: QObject) -> None:
        super().__init__(parent)
        self._make = make
        self._path = path
        self.saved = False

    def run(self) -> None:
        try:
            # A failed write leaves an older file as it is.
            file = QSaveFile(str(self._path))
            if not file.open(QIODevice.OpenModeFlag.WriteOnly):
                return
            kind = "png" if self._path.suffix.lower() == ".png" else "jpg"
            writer = QImageWriter(file, QByteArray(kind.encode()))
            if kind == "jpg":
                writer.setQuality(_JPG_QUALITY)
            self.saved = writer.write(self._make()) and file.commit()
        except Exception as exc:
            # The message could contain the path or the text.
            log.warning("Could not save an image (%s)", type(exc).__name__)


class ImageTranslation(QObject):
    changed = Signal()
    stage_changed = Signal()
    # Whether the picture was saved.
    saved = Signal(bool)

    def __init__(
        self,
        page: ImagesPage,
        translation: TranslationController,
        provider: PictureProvider,
        names: dict[Language, str],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._page = page
        self._translation = translation
        self._provider = provider
        self._names = names
        self.document = QTextDocument(self)
        self.hint = TermHint(self)
        self._stage: Stage = ""
        self._request: _Request | None = None
        self._worker: TranslationWorker | None = None
        # Its cost is named even if the user has left it.
        self._asked: TranslationWorker | None = None
        self._cost: JobCost | None = None
        self._drawing: _Drawing | None = None
        # Also the ones whose picture nobody waits for.
        self._running: set[_Drawing] = set()
        self._saving: _Saving | None = None
        self._hinted: tuple[TermGlossary, ...] = ()
        self._answer: JobResult | None = None
        self._note = ""
        self._original = False
        self._revision = 0
        self._colours = QColor("white"), QColor("black")
        # Another image or another reading ends the translation of this one.
        page.text_replaced.connect(self.leave)
        page.changed.connect(self.changed)
        translation.languages_changed.connect(self.changed)
        translation.operations.stopped.connect(self._stopped)

    # Values and actions for QML

    @qt_property(str, notify=changed)
    def stage(self) -> str:
        """`translating`, `done`, or nothing without a translation."""
        return self._stage

    @qt_property(str, notify=changed)
    def target_name(self) -> str:
        """The language of the translation, or of the next one."""
        target = self._translation.languages[1]
        if self._stage and self._request is not None:
            target = self._request.target
        return self._names[target]

    @qt_property(bool, notify=changed)
    def has_picture(self) -> bool:
        return _PICTURE in self._provider.images

    @qt_property(str, notify=changed)
    def outdated(self) -> str:
        """What the user changed after the translation: `language`, `text` or nothing."""
        request = self._request
        if self._stage != "done" or request is None:
            return ""
        if (request.source, request.target) != (
            self._page.language,
            self._translation.languages[1],
        ):
            return "language"
        return "text" if request.paragraphs != tuple(self._page.paragraphs) else ""

    @property
    def detected_source(self) -> Language | None:
        """What the service found, if the user did not choose a language."""
        request = self._request
        if self._answer is None or request is None or self.outdated:
            return self._page.found_language
        if request.source is not Language.AUTO:
            return None
        detected = self._answer.detected_source or self._page.found_language
        return detected if detected is not None and detected.can_be_target else None

    @qt_property(bool, notify=changed)
    def is_saving(self) -> bool:
        return self._saving is not None

    @qt_property(bool, notify=changed)
    def original(self) -> bool:
        return self._original

    @qt_property(str, notify=changed)
    def picture(self) -> str:
        """The image with the translation, unless the original is shown."""
        if self._original or not self.has_picture:
            return ""
        return f"image://pictures/{_PICTURE}/{self._revision}"

    @qt_property(str, notify=changed)
    def large_picture(self) -> str:
        """All pixels of the image with the translation, if the page shows it smaller."""
        if self._original or _LARGE not in self._provider.large:
            return ""
        return f"image://pictures/{_LARGE}/{self._revision}"

    @qt_property(str, notify=changed)
    def note(self) -> str:
        """Why some of the translation is not in the image."""
        return self._note

    @qt_property(QObject)
    def term_hint(self) -> QObject:
        return self.hint

    # A translation by AI

    @qt_property("QVariantMap", notify=changed)
    def cost(self) -> dict[str, object]:
        """The sign under a translation by AI, or nothing."""
        cost = self._cost
        if self._stage != "done" or cost is None:
            return {}
        return {"text": cost.text, "brief": cost.brief, "paid": cost.is_paid}

    @qt_property("QVariantList", notify=changed)
    def notes(self) -> list[dict[str, object]]:
        return describe_notes(self._answer.annotations) if self._answer is not None else []

    @property
    def made_with(self) -> tuple[TranslationOptions, tuple[Language, Language]] | None:
        """The choices for AI behind the shown translation, and its languages."""
        request = self._request
        if self._stage != "done" or request is None or request.options is None:
            return None
        return request.options, (request.source, request.target)

    @property
    def lengths(self) -> tuple[int, ...]:
        """The paragraphs of the text, for the price."""
        texts = (paragraph.text for paragraph in self._page.paragraphs)
        return tuple(chunker.utf16_len(text) for text in texts if text.strip())

    @qt_property(str, notify=changed)
    def detected_name(self) -> str:
        detected = self.detected_source
        return self._names[detected] if detected is not None else ""

    @property
    def _known_source(self) -> Language | None:
        page = self._page
        return page.language if page.language is not Language.AUTO else self.detected_source

    @qt_property(bool, notify=changed)
    def can_swap(self) -> bool:
        busy = self._stage == "translating" or self._page.stage in ("loading", "reading")
        return (
            not busy and self._translation.can_choose_languages and self._known_source in ocr.MODELS
        )

    @Slot()
    def swap(self) -> None:
        """Change the pair for the next reading. Nothing is read or sent by itself."""
        source = self._known_source
        if not self.can_swap or source is None:
            return
        target = self._translation.languages[1]
        self._translation.choose_target(source.value)
        self._page.choose_language(target.partition("-")[0])

    @Slot(QColor, QColor)
    def set_label_colours(self, background: QColor, ink: QColor) -> None:
        self._colours = background, ink

    @Slot()
    def show_original(self) -> None:
        if self.has_picture:
            self._original = not self._original
            self.changed.emit()

    @Slot()
    def copy(self) -> None:
        if self._stage == "done":
            app_clipboard().setText(document_text(self.document))

    @Slot()
    def back(self) -> None:
        """Cancel, or return to the image without the translation. The corrections stay."""
        self.leave()

    # Interface for the shell

    @property
    def result(
        self,
    ) -> (
        tuple[
            Translation,
            JobResult,
            tuple[TermGlossary, ...],
            JobCost | None,
            TranslationOptions | None,
        ]
        | None
    ):
        """What the Text page can take over, with the glossaries of the translation."""
        if self._stage != "done" or self._request is None or self._answer is None:
            return None
        providers = dict.fromkeys(filter(None, self._answer.chunk_providers))
        shown = Translation(
            source_lang=self._request.source,
            target_lang=self._request.target,
            source_text=self._request.text,
            target_text=document_text(self.document),
            provider=", ".join(providers),
        )
        request = self._request
        return shown, self._answer, request.glossaries, self._cost, request.options

    def start(self, options: TranslationOptions, *, ai: bool = False, status: str = "") -> None:
        paragraphs = tuple(self._page.paragraphs)
        if self._stage == "translating" or not paragraphs:
            return
        if not self._translation.can_start_with(ai=ai):
            # Another page began something while the image was read. Nothing is sent later by
            # itself, because the user can have left by then.
            self._page.show_notice(
                self.tr("The text was not translated"),
                self.tr("Another task is running. Press Translate when it has ended."),
            )
            return
        self._page.clear_notice()
        # The last translation goes away only when the next one surely starts.
        self._forget()
        request = _Request(
            self._page.language,
            self._translation.languages[1],
            paragraphs,
            self._page.places,
            self._page.preview,
            self._page.image,
            options.term_glossaries,
            options if ai else None,
        )
        worker = self._translation.translate_apart(
            request.text,
            request.source,
            request.target,
            options,
            self._finished,
            ai=ai,
            status=status,
        )
        if worker is None:
            # The service of this page has gone while another one was open.
            self._page.show_notice(
                self.tr("The text was not translated"),
                self.tr("The translation service is not ready. Press Translate when it is."),
            )
            self._set_stage("")
            return
        self._request = request
        self._worker = self._asked = worker
        self._cost = worker.cost
        self._set_stage("translating")

    @Slot()
    def leave(self) -> None:
        """Forget the translation. A request that was sent ends in the background."""
        operations = self._translation.operations
        if self._worker is not None and self._worker is operations.worker:
            operations.cancel()
        self._forget()
        if self._stage:
            self._set_stage("")

    def _forget(self) -> None:
        self._worker = self._request = self._drawing = self._answer = self._cost = None
        self._provider.images.pop(_PICTURE, None)
        self._provider.large.pop(_LARGE, None)
        self._note = ""
        self._original = False
        self.document.clear()
        self.hint.show(())

    @property
    def shown(self) -> Shown | None:
        """The translation, for the comparison with the glossaries of now."""
        request, answer = self._request, self._answer
        if self._stage != "done" or request is None or answer is None or self.outdated:
            return None
        if request.options is not None:
            # The terms of AI are among its choices.
            return None
        return Shown(
            answer,
            request.source,
            request.target,
            answer.detected_source,
            MadeWith.by(answer, request.glossaries),
            self._hinted,
            lambda: ([paragraph.text for paragraph in request.paragraphs], answer.text),
        )

    def show_missing_terms(
        self, terms: tuple[MissingTerm, ...], glossaries: tuple[TermGlossary, ...]
    ) -> None:
        self._hinted = glossaries
        self.hint.show(terms)
        self.changed.emit()

    @property
    def suggested_path(self) -> Path:
        """Beside the opened file, or in the folder of the pictures."""
        path = self._page.path
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        name = self.tr("{name}-translated{extension}")
        if path is None:
            return Path(folder) / name.format(name=self.tr("Image"), extension=".png")
        is_photo = path.suffix.lower() in (".jpg", ".jpeg")
        return path.with_name(
            name.format(name=path.stem, extension=path.suffix if is_photo else ".png")
        )

    def save(self, path: Path) -> None:
        picture = self._provider.images.get(_PICTURE)
        if self._saving is not None:
            return
        if picture is None:
            self.saved.emit(False)
            return
        self._saving = _Saving(self._provider.large.get(_LARGE, lambda: picture), path, self)
        # A slot of this object runs in the thread of the interface.
        self._saving.finished.connect(self._saved, Qt.ConnectionType.QueuedConnection)
        self._saving.start()
        self.changed.emit()

    @Slot()
    def _saved(self) -> None:
        saving, self._saving = self._saving, None
        assert saving is not None
        saving.wait()
        saving.deleteLater()
        self.changed.emit()
        self.saved.emit(saving.saved)

    def wait(self) -> None:
        """Join every thread before the app ends."""
        self.leave()
        for drawing in tuple(self._running):
            drawing.wait()
        if self._saving is not None:
            self._saving.wait()

    # Workflow

    def _set_stage(self, stage: Stage) -> None:
        self._stage = stage
        self.changed.emit()
        self.stage_changed.emit()

    @Slot(object)
    def _stopped(self, worker: object) -> None:
        asked, self._asked = self._asked, None
        if asked is not None and worker is asked and asked.cost is not None and asked.cost.amount:
            self._translation.message_changed.emit(self._translation.cancelled_text(asked.cost))
        # A translation that failed or was cancelled leaves the text to the user.
        if worker is self._worker and self._stage == "translating" and self._drawing is None:
            self.leave()
        # The languages can be swapped again.
        self.changed.emit()

    @Slot(object)
    def _finished(self, result: JobResult) -> None:
        if not result.cancelled and result.error is None:
            # It is paid for its result, and only a lost one needs a word about money.
            self._asked = None
        request = self._request
        # The next translation starts only after the end of the last one, so this answer belongs to
        # the present one unless the user has left it. The worker itself can be gone already.
        if self._worker is None or request is None:
            return
        if result.cancelled or result.error is not None:
            self.leave()
            return
        self._answer = result
        self.document.setPlainText(result.text)
        self.hint.show(result.missing_terms)
        self._hinted = request.glossaries
        answers = result.text.split(PARAGRAPH)
        texts: dict[int, str] = {}
        if len(answers) == len(request.paragraphs):
            for paragraph, answer in zip(request.paragraphs, answers, strict=True):
                if paragraph.place is not None and answer.strip():
                    known = texts.get(paragraph.place)
                    text = " ".join(answer.split())
                    texts[paragraph.place] = text if known is None else f"{known} {text}"
        if not texts:
            # A paragraph in the wrong place would be worse than none.
            self._note = self.tr(
                "Could not find the places of the text in the image, so the translation stands "
                "only beside it."
            )
            self._worker = None
            self._set_stage("done")
            return
        if any(paragraph.place is None for paragraph in request.paragraphs):
            self._note = self.tr(
                "Some of the text has no place in the image. The whole translation is here."
            )
        # Their text stands in the paragraph that the user has joined them to.
        joined = {place for item in request.paragraphs for place in item.joined} - texts.keys()
        drawing = _Drawing(request, texts, joined, self._colours, self)
        self._drawing = drawing
        self._running.add(drawing)
        drawing.finished.connect(lambda: self._drawn(drawing))
        drawing.start()

    def _drawn(self, drawing: _Drawing) -> None:
        drawing.wait()
        self._running.discard(drawing)
        drawing.deleteLater()
        if drawing is not self._drawing:
            return
        self._worker = self._drawing = None
        if drawing.result is not None:
            self._provider.images[_PICTURE] = drawing.result
            if drawing.draw_large is not None:
                self._provider.large[_LARGE] = drawing.draw_large
            self._revision += 1
        else:
            self._note = self.tr(
                "Could not draw the translation in the image, so it stands only beside it."
            )
        self._set_stage("done")
