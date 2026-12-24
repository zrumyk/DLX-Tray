"""Translate the checked text of an image and show it in the places of the image (ADR-082)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QTextDocument

from dlx_tray.core.models import Language, TermGlossary, TranslationOptions
from dlx_tray.core.pipeline import JobResult
from dlx_tray.services.history import Translation
from dlx_tray.services.picture_text import PARAGRAPH, Paragraph
from dlx_tray.ui.images_page import ImagesPage, PictureProvider
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.term_hint import TermHint
from dlx_tray.ui.translation_controller import TranslationController, document_text
from dlx_tray.ui.workers import TranslationWorker

if TYPE_CHECKING:
    from dlx_tray.services.placement import Place

log = logging.getLogger(__name__)

type Stage = Literal["", "translating", "done"]
_PICTURE = "page-translated"


@dataclass(frozen=True, slots=True)
class _Request:
    source: Language
    target: Language
    paragraphs: tuple[Paragraph, ...]
    # As they were when the user pressed the button.
    places: tuple[Place, ...]
    preview: QImage
    glossaries: tuple[TermGlossary, ...]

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

    def run(self) -> None:
        from dlx_tray.ui.overlay_text import Label, draw_translations, to_rgb

        try:
            preview = self._request.preview
            places = [self._request.places[index] for index in self._texts]
            picture, drawn = draw_translations(
                preview,
                to_rgb(preview),
                places,
                [*self._texts.values()],
                Label(*self._colours),
                1.0,
                [self._request.places[index] for index in sorted(self._joined)],
            )
            painter = QPainter(picture)
            for item in drawn:
                painter.drawImage(item.rect, item.image)
            painter.end()
            self.result = picture
        except Exception as exc:
            # The message could contain the text.
            log.warning("Could not draw the translation of an image (%s)", type(exc).__name__)


class ImageTranslation(QObject):
    changed = Signal()
    stage_changed = Signal()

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
        self._drawing: _Drawing | None = None
        # Also the ones whose picture nobody waits for.
        self._running: set[_Drawing] = set()
        self._answer: JobResult | None = None
        self._note = ""
        self._original = False
        self._revision = 0
        self._colours = QColor("white"), QColor("black")
        # Another image or another reading ends the translation of this one.
        page.stage_changed.connect(self.leave)
        translation.languages_changed.connect(self.changed)
        translation.operations.stopped.connect(self._stopped)

    # Values and actions for QML

    @qt_property(str, notify=changed)
    def stage(self) -> str:
        """`translating`, `done`, or nothing while the user checks the text."""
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
    def note(self) -> str:
        """Why some of the translation is not in the image."""
        return self._note

    @qt_property(QObject)
    def term_hint(self) -> QObject:
        return self.hint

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
            QGuiApplication.clipboard().setText(document_text(self.document))

    @Slot()
    def back(self) -> None:
        """Cancel, or return to the recognised text with all corrections."""
        self.leave()

    # Interface for the shell

    @property
    def result(self) -> tuple[Translation, JobResult, tuple[TermGlossary, ...]] | None:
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
        return shown, self._answer, self._request.glossaries

    def start(self, options: TranslationOptions) -> None:
        paragraphs = tuple(self._page.paragraphs)
        if self._stage or not paragraphs:
            return
        request = _Request(
            self._page.language,
            self._translation.languages[1],
            paragraphs,
            self._page.places,
            self._page.preview,
            options.term_glossaries,
        )
        worker = self._translation.translate_apart(
            request.text, request.source, request.target, options, self._finished
        )
        if worker is None:
            return
        self._request = request
        self._worker = worker
        self._set_stage("translating")

    @Slot()
    def leave(self) -> None:
        """Forget the translation. A request that was sent ends in the background."""
        operations = self._translation.operations
        if self._worker is not None and self._worker is operations.worker:
            operations.cancel()
        self._worker = self._request = self._drawing = self._answer = None
        self._provider.images.pop(_PICTURE, None)
        self._note = ""
        self._original = False
        self.document.clear()
        self.hint.show(())
        if self._stage:
            self._set_stage("")

    def wait(self) -> None:
        """Join every thread before the app ends."""
        self.leave()
        for drawing in tuple(self._running):
            drawing.wait()

    # Workflow

    def _set_stage(self, stage: Stage) -> None:
        self._stage = stage
        self.changed.emit()
        self.stage_changed.emit()

    @Slot(object)
    def _stopped(self, worker: object) -> None:
        # A translation that failed or was cancelled leaves the text to the user.
        if worker is self._worker and self._stage == "translating" and self._drawing is None:
            self.leave()

    @Slot(object)
    def _finished(self, result: JobResult) -> None:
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
            self._revision += 1
        else:
            self._note = self.tr(
                "Could not draw the translation in the image, so it stands only beside it."
            )
        self._set_stage("done")
