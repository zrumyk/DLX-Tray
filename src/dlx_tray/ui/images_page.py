"""Recognise the text of one image for the Images page."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSize, Qt, QThread, Signal, Slot
from PySide6.QtGui import QImage, QImageReader, QPainter, QTextDocument
from PySide6.QtQuick import QQuickImageProvider

from dlx_tray.core.models import Language
from dlx_tray.services import ocr
from dlx_tray.services.picture_text import Paragraph, TiedText, combine
from dlx_tray.ui.qt_property import qt_property
from dlx_tray.ui.translation_controller import document_text

if TYPE_CHECKING:
    from dlx_tray.services.placement import Place

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp"})
_FORMATS = frozenset({b"png", b"jpg", b"jpeg", b"bmp"})
MAX_PIXELS = 50_000_000
_ALLOCATION_MB = 512
# The page shows a larger picture much smaller, until the user enlarges it.
_PREVIEW_SIDE = 2000
# What every graphics card can show.
_TEXTURE_SIDE = 8192


class ImageTooLargeError(Exception):
    """The image has more pixels than the app accepts."""


class ImageUnreadableError(Exception):
    """The file is damaged or has another format."""


def read_image(path: Path) -> QImage:
    """Read a file without changing it. The rotation mark of a photo is applied in memory."""
    # The default of Qt is too small for the largest image with 16 bits for each colour.
    QImageReader.setAllocationLimit(_ALLOCATION_MB)
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    if reader.format().data() not in _FORMATS:
        raise ImageUnreadableError
    size = reader.size()
    if size.width() * size.height() > MAX_PIXELS:
        raise ImageTooLargeError
    image = reader.read()
    if image.isNull():
        raise ImageUnreadableError
    return image


def on_white(image: QImage) -> QImage:
    """Replace a transparent background, where dark text would become black on black."""
    if not image.hasAlphaChannel():
        return image
    opaque = QImage(image.size(), QImage.Format.Format_RGB32)
    opaque.fill(Qt.GlobalColor.white)
    painter = QPainter(opaque)
    painter.drawImage(opaque.rect(), image)
    painter.end()
    return opaque


class ScaledPicture:
    """Give the engine grey pixels in the size that it asks for."""

    def __init__(self, image: QImage) -> None:
        image = on_white(image)
        self._image = image.convertToFormat(QImage.Format.Format_Grayscale8)

    @property
    def width(self) -> int:
        return self._image.width()

    @property
    def height(self) -> int:
        return self._image.height()

    def pixels(self, scale: float) -> ocr.Pixels:
        size = QSize(max(1, round(self.width * scale)), max(1, round(self.height * scale)))
        image = self._image.scaled(
            size,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ).convertToFormat(QImage.Format.Format_Grayscale8)
        return ocr.Pixels(
            bytes(image.constBits()), image.width(), image.height(), image.bytesPerLine()
        )


@dataclass(frozen=True, slots=True)
class ReadPicture:
    """The text of a picture, divided by its places. They count in the pixels of the preview."""

    paragraphs: tuple[Paragraph, ...] = ()
    places: tuple[Place, ...] = ()
    doubtful: bool = False
    # What the engine says about the language, see `Recognition`.
    language: Language = Language.AUTO
    unsure: bool = False
    suggestion: Language | None = None


def _divided(recognition: ocr.Recognition, picture: QImage, preview: QImage) -> ReadPicture:
    """Find where the recognised text stands, for a picture that is shown smaller."""
    # Loaded with the first image, because the start of the app does not need them.
    from dlx_tray.services.placement import describe, group_paragraphs
    from dlx_tray.ui.overlay_text import FontMetrics, to_rgb

    metrics = FontMetrics()
    groups = group_paragraphs(recognition.fragments, metrics)
    paragraphs = combine(recognition, groups)
    if not paragraphs and recognition.text:
        paragraphs = [Paragraph(recognition.text)]
    scale = preview.width() / picture.width()
    pixels = to_rgb(preview) if groups else None
    places = tuple(
        describe(pixels, [_scaled(line, scale) for line in group], metrics)
        for group in groups
        if pixels is not None
    )
    return ReadPicture(tuple(paragraphs), places, recognition.doubtful)


def _scaled(line: ocr.Fragment, scale: float) -> ocr.Fragment:
    if scale == 1:
        return line
    return replace(
        line,
        left=line.left * scale,
        top=line.top * scale,
        right=line.right * scale,
        bottom=line.bottom * scale,
        first_word=line.first_word * scale,
    )


class _Recognition(QThread):
    """Load an image, and read its text if somebody wants it.

    The engine cannot be interrupted, so the page can leave it.
    """

    # The whole image and a smaller one for the page.
    image_read = Signal(QImage, QImage)

    def __init__(
        self,
        load: Callable[[], QImage],
        language: Language,
        known: ocr.Recognition | None,
        parent: QObject,
        *,
        reads: bool,
        trusted: bool = False,
    ) -> None:
        super().__init__(parent)
        self._known = known
        self.reads = reads
        self._trusted = trusted
        self._load = load
        self.language = language
        self.cancel = Event()
        self.result: ReadPicture | None = None
        self.error: type[Exception] | None = None

    def run(self) -> None:
        try:
            image = self._load()
            if self.cancel.is_set():
                raise ocr.OcrCancelledError
            if image.width() * image.height() > MAX_PIXELS:
                raise ImageTooLargeError
            # The places, their colours and the drawing need the same background as the engine.
            image = on_white(image)
            preview = image
            if max(image.width(), image.height()) > _PREVIEW_SIDE:
                preview = image.scaled(
                    _PREVIEW_SIDE,
                    _PREVIEW_SIDE,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            self.image_read.emit(image, preview)
            if not self.reads:
                return
            recognition = self._known or ocr.recognize(
                ScaledPicture(image), self.language, cancel=self.cancel, trusted=self._trusted
            )
            if self.cancel.is_set():
                raise ocr.OcrCancelledError
            try:
                self.result = _divided(recognition, image, preview)
            except Exception as exc:
                log.warning("Could not find the places of a text (%s)", type(exc).__name__)
                text = recognition.text
                self.result = ReadPicture((Paragraph(text),) if text else (), (), True)
            self.result = replace(
                self.result,
                language=recognition.language,
                unsure=recognition.unsure,
                suggestion=recognition.suggestion,
            )
        except ocr.OcrCancelledError:
            self.error = ocr.OcrCancelledError
        except Exception as exc:
            # The message can contain the path of the file.
            log.warning("Could not recognise an image (%s)", type(exc).__name__)
            self.error = type(exc)


class PictureProvider(QQuickImageProvider):
    """Show images from memory in QML."""

    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.images: dict[str, QImage] = {}
        # Large pictures that are made only when they are shown, in a thread of QML.
        self.large: dict[str, Callable[[], QImage]] = {}

    def requestImage(self, id: str, size: QSize, requestedSize: QSize) -> QImage:  # noqa: N803
        name = id.partition("/")[0]
        make = self.large.get(name)
        if make is None:
            return self.images.get(name, QImage())
        try:
            image = make()
        except Exception as exc:
            # The message could contain the text.
            log.warning("Could not draw a large image (%s)", type(exc).__name__)
            return QImage()
        if max(image.width(), image.height()) <= _TEXTURE_SIDE:
            return image
        return image.scaled(
            _TEXTURE_SIDE,
            _TEXTURE_SIDE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )


class ImagesPage(QObject):
    """One image, its recognised text and the corrections of the user."""

    changed = Signal()
    # Another image, or another text of this one.
    text_replaced = Signal()
    # The user asked for the text itself, not only for a translation.
    text_wanted = Signal()
    stage_changed = Signal()
    notice_changed = Signal()
    # The language of the text seems to be another one, and `doubt` has the question.
    doubt_raised = Signal()
    # The page needs an answer before it can drop the corrections of the user.
    discard_requested = Signal(object)

    def __init__(
        self,
        names: list[dict[str, str]],
        provider: PictureProvider,
        parent: QObject,
        *,
        language: Language = Language.AUTO,
    ) -> None:
        super().__init__(parent)
        automatic = {
            "code": Language.AUTO.value,
            "name": self.tr("Automatic"),
        }
        self._languages = [automatic, *(item for item in names if item["code"] != Language.AUTO)]
        self._provider = provider
        self.language = language
        self.document = QTextDocument(self)
        self.document.contentsChanged.connect(self._text_edited)
        # Which part of the text stands where in the picture.
        self._tied = TiedText()
        self._places: tuple[Place, ...] = ()
        self._recognised = ""
        # The chosen language when the present text was read.
        self._read_language = language
        # The models that have read it, if the automatic mode found another language.
        self._found_language: Language | None = None
        # A reading that waits for the word of the user, because its language seems to be wrong.
        self._unsure: ReadPicture | None = None
        # Loads the image that the page shows or still reads.
        self._load: Callable[[], QImage] | None = None
        self._image = QImage()
        self._path: Path | None = None
        # What to do with the text once it is read.
        self._after: Callable[[], None] | None = None
        # The language was chosen for the present image and not for an earlier one.
        self._chosen_here = False
        # The same while the user is asked about the language.
        self._after_doubt: Callable[[], None] | None = None
        self._has_picture = False
        self._picture_size = QSize()
        self._revision = 0
        self._stage = "empty"
        # Whether a text stays until the running reading ends.
        self._reads_again = False
        self._doubtful = False
        self._notice: dict[str, str] = {}
        self._shortcut = ""
        self._job: _Recognition | None = None
        # Also the ones whose result nobody waits for.
        self._running: set[_Recognition] = set()

    # Values and actions for QML

    @qt_property(str, notify=changed)
    def stage(self) -> str:
        """`empty`, `loading`, `ready`, `reading`, `text` or `nothing`, which `notice` explains."""
        return self._stage

    @qt_property(str, notify=changed)
    def picture(self) -> str:
        return f"image://pictures/page/{self._revision}" if self._has_picture else ""

    @qt_property(str, notify=changed)
    def large_picture(self) -> str:
        """All pixels of an image that the page usually shows smaller."""
        return f"image://pictures/page-large/{self._revision}" if self.is_reduced else ""

    @property
    def is_reduced(self) -> bool:
        return "page-large" in self._provider.large

    @qt_property(QSize, notify=changed)
    def picture_size(self) -> QSize:
        """The size of the whole image, also when the page shows it smaller."""
        return self._picture_size

    @qt_property(bool, notify=changed)
    def needs_reading(self) -> bool:
        """Whether there is no text yet, or one in another language than the chosen one."""
        return self._stage in ("ready", "nothing") or (
            self._stage == "text" and self._read_language is not self.language
        )

    @qt_property("QVariantMap", notify=changed)
    def notice(self) -> dict[str, str]:
        """A title and a text about the last action, or nothing."""
        return self._notice

    @qt_property(bool, notify=changed)
    def doubtful(self) -> bool:
        return self._doubtful and self._stage == "text"

    @qt_property(bool, notify=changed)
    def has_text(self) -> bool:
        return self._stage == "text" and bool(self.text.strip())

    @qt_property("QVariantList")
    def languages(self) -> list[dict[str, str]]:
        return self._languages

    @qt_property(str, notify=changed)
    def language_code(self) -> str:
        return self.language.value

    @qt_property(bool, notify=changed)
    def is_automatic(self) -> bool:
        return self.language is Language.AUTO

    @property
    def found_language(self) -> Language | None:
        """What the recognition has found out, as long as the language was not chosen."""
        fits = self.is_automatic and self._stage == "text" and not self.needs_reading
        return self._found_language if fits else None

    @qt_property("QVariantMap", notify=changed)
    def doubt(self) -> dict[str, object]:
        """The question about the language of a text that was read but not used, or nothing."""
        if self._unsure is None:
            return {}
        better = self._unsure.suggestion
        names = {item["code"]: item["name"] for item in self._languages}
        return {
            "code": better.value if better is not None else "",
            "name": names[better.value] if better is not None else "",
            "can_keep": bool(self._unsure.paragraphs),
            "is_empty": better is None and not self._unsure.paragraphs,
        }

    @Slot(str)
    def read_as(self, code: str) -> None:
        """Read the image again in another language, and go on with what the user wanted."""
        after = self._after_doubt
        self.choose_language(code)
        if self._stage in ("ready", "text", "nothing") and self._has_picture:
            self.read(after or self.text_wanted.emit)

    @Slot()
    def keep_reading(self) -> None:
        """The user has looked at the image and trusts the reading."""
        read, after = self._unsure, self._after_doubt
        if read is None or not read.paragraphs:
            return

        def use() -> None:
            self._take(read, self.language)
            if after is not None:
                after()

        self.when_discardable(use)

    def _take(self, read: ReadPicture, language: Language) -> None:
        self._read_language = language
        self._found_language = read.language if read.language is not language else None
        self._show("text", read)

    @qt_property(str, notify=changed)
    def shortcut(self) -> str:
        return self._shortcut

    @Slot(str)
    def choose_language(self, code: str) -> None:
        """The next reading uses it. Only one that is running begins again at once."""
        self.language = Language(code)
        self._chosen_here = self._has_picture
        self._forget_doubt()
        self.clear_notice()
        if self._stage == "reading":
            self._start_reading()
        self.changed.emit()

    @Slot()
    def read_text(self) -> None:
        self.read(self.text_wanted.emit)

    @Slot()
    def stop_reading(self) -> None:
        self._leave_job()
        if not self._keep_old_text():
            self._show("ready" if self._has_picture else "empty")

    @Slot()
    def close(self) -> None:
        """Drop the image, after a question if the text was corrected."""
        self.when_discardable(self._clear)

    # Interface for the shell

    @property
    def text(self) -> str:
        return document_text(self.document)

    @property
    def is_edited(self) -> bool:
        return self._stage == "text" and self.text != self._recognised

    @property
    def paragraphs(self) -> list[Paragraph]:
        """The present text with its places."""
        return self._tied.paragraphs()

    @property
    def places(self) -> tuple[Place, ...]:
        return self._places

    @property
    def preview(self) -> QImage:
        return self._provider.images.get("page", QImage())

    @property
    def image(self) -> QImage:
        """The whole image."""
        return self._image

    @property
    def path(self) -> Path | None:
        """The file of the image, unless it comes from the screen or the clipboard."""
        return self._path

    @Slot()
    def _text_edited(self) -> None:
        self._tied.edit(self.text)
        self.changed.emit()

    @property
    def is_reading(self) -> bool:
        return self._job is not None

    def set_shortcut(self, shortcut: str) -> None:
        self._shortcut = shortcut
        self.changed.emit()

    def when_discardable(self, action: Callable[[], None]) -> None:
        if self.is_edited:
            self.discard_requested.emit(action)
        else:
            action()

    def open_image(self, image: QImage) -> None:
        self.when_discardable(lambda: self._open(lambda: image))

    def open_text(self, image: QImage, known: ocr.Recognition | None) -> None:
        """Show an image with its text, which may have been read already."""
        self.when_discardable(lambda: self._open(lambda: image, known=known, reads=True))

    def open_file(self, path: Path) -> None:
        self.when_discardable(lambda: self._open(lambda: read_image(path), path=path))

    def read(self, after: Callable[[], None]) -> None:
        """Do something with the text, after reading it if that is necessary."""
        if self.needs_reading:

            def start() -> None:
                self._after = after
                self._start_reading()

            self.when_discardable(start)
        elif self._stage == "text":
            after()

    def keep_text(self) -> None:
        """Take the present text as finished, because it is on its way to the translation."""
        self._recognised = self.text
        self.changed.emit()

    def show_notice(self, title: str, text: str) -> None:
        self._notice = {"title": title, "text": text}
        self.changed.emit()
        self.notice_changed.emit()

    def clear_notice(self) -> None:
        # Without a text the notice is all that explains the page.
        if self._notice and self._stage in ("text", "ready"):
            self._notice = {}
            self.changed.emit()

    def show_clipboard_empty(self) -> None:
        self.show_notice(
            self.tr("The clipboard has no image"),
            self.tr("Copy an image or a PNG, JPG or BMP file and press Ctrl+V again."),
        )

    def show_too_many(self) -> None:
        self.show_notice(
            self.tr("Open one image"),
            self.tr("DLX Tray reads one image at a time. Drop only one file."),
        )

    def show_capture_failed(self) -> None:
        self.show_notice(
            self.tr("Could not capture the screen"),
            self.tr("Try again. If that does not help, press Win+Shift+S and paste here: Ctrl+V."),
        )

    def wait(self) -> None:
        """Join every reading thread before the app ends."""
        self._leave_job()
        for job in tuple(self._running):
            job.wait()

    # Reading

    def _clear(self) -> None:
        self._leave_job()
        self._load = self._path = None
        self._drop_picture()
        self._show("empty")

    def _drop_picture(self) -> None:
        self._has_picture = False
        self._image = QImage()
        self._provider.images.pop("page", None)
        self._provider.large.pop("page-large", None)

    def _keep_old_text(self) -> bool:
        """Return to the text of the last reading, because the new one brought nothing."""
        if not self._reads_again:
            return False
        self._set_stage("text")
        return True

    def _forget_doubt(self) -> None:
        self._unsure = self._after_doubt = None

    def _set_stage(self, stage: str) -> None:
        self._forget_doubt()
        self._reads_again = False
        self._stage = stage
        self._notice = {}
        self.changed.emit()
        self.stage_changed.emit()

    def _show(self, stage: str, read: ReadPicture | None = None) -> None:
        read = read or ReadPicture()
        tied = TiedText(read.paragraphs)
        self._places = read.places
        text = tied.text
        self._doubtful = read.doubtful
        self.document.setPlainText(text)
        # Qt turns some characters into others.
        self._tied = tied
        tied.edit(self.text)
        self._recognised = self.text
        # Undo must not bring back the text of another image.
        self.document.clearUndoRedoStacks()
        self._set_stage(stage)
        self.text_replaced.emit()

    def _leave_job(self) -> None:
        self._after = None
        if self._job is not None:
            self._job.cancel.set()
            self._job = None

    def _open(
        self,
        load: Callable[[], QImage],
        *,
        known: ocr.Recognition | None = None,
        path: Path | None = None,
        reads: bool = False,
    ) -> None:
        self._leave_job()
        # The page must not show an earlier image while it loads this one.
        self._drop_picture()
        self._load, self._path = load, path
        if reads:
            self._after = self.text_wanted.emit
        self._start(known, reads=reads, is_new=True)

    def _start_reading(self) -> None:
        after = self._after
        self._leave_job()
        self._after = after
        self._start(None, reads=True)

    def _start(self, known: ocr.Recognition | None, *, reads: bool, is_new: bool = False) -> None:
        assert self._load is not None
        if is_new:
            self._chosen_here = False
        trusted = self._chosen_here and not self.is_automatic
        job = _Recognition(self._load, self.language, known, self, reads=reads, trusted=trusted)
        self._job = job
        self._running.add(job)
        job.image_read.connect(lambda image, preview: self._image_read(job, image, preview))
        job.finished.connect(lambda: self._job_finished(job))
        has_text = self._stage in ("text", "reading") and not self.document.isEmpty()
        if has_text and not is_new:
            # The old text and its translation stay until there is a new text.
            self._set_stage("reading")
            self._reads_again = True
        else:
            self._show("reading" if reads else "loading")
        job.start()

    def _image_read(self, job: _Recognition, image: QImage, preview: QImage) -> None:
        if job is self._job:
            # Another language needs no second look at the file.
            self._load = lambda: image
            self._image = image
            self._has_picture = True
            self._provider.images["page"] = preview
            if preview.size() != image.size():
                self._provider.large["page-large"] = lambda: image
            self._picture_size = image.size()
            self._revision += 1
            self.changed.emit()

    def _job_finished(self, job: _Recognition) -> None:
        job.wait()
        self._running.discard(job)
        job.deleteLater()
        if job is not self._job:
            return
        self._job = None
        after, self._after = self._after, None
        if job.error is not None:
            self._show_error(job.error)
        elif job.result is None:
            self._show("ready")
        elif job.result.suggestion is not None or (job.result.unsure and job.result.paragraphs):
            if not self._keep_old_text():
                self._show("ready")
            self._ask_about_language(job.result, after)
        elif job.result.paragraphs:
            self._take(job.result, job.language)
            if after is not None:
                after()
        else:
            if not self._keep_old_text():
                self._show("nothing")
            self._ask_about_language(job.result, after)

    def _ask_about_language(self, read: ReadPicture, after: Callable[[], None] | None) -> None:
        self._unsure, self._after_doubt = read, after
        self.changed.emit()
        self.doubt_raised.emit()

    def _show_error(self, error: type[Exception] | None) -> None:
        if error in (ImageUnreadableError, ImageTooLargeError):
            # An older image beside the message would look like the failed one.
            self._clear()
        else:
            if not self._has_picture:
                self._load = self._path = None
            if not self._keep_old_text():
                self._show("nothing" if self._has_picture else "empty")
        if error is ImageTooLargeError:
            title = self.tr("The image is too large")
            text = self.tr(
                "The limit is 50 megapixels. Crop the image or capture the part that you need."
            )
        elif error is ocr.OcrTimeoutError:
            title = self.tr("Reading takes too long")
            text = self.tr("Select a smaller area and try again.")
        elif error is ocr.OcrUnavailableError:
            title = self.tr("Could not start the text recognition")
            text = self.tr(
                "Files of the app are missing. Install DLX Tray again over this installation. "
                "Your settings and history will stay."
            )
        elif error is ImageUnreadableError:
            title = self.tr("Could not open the image")
            text = self.tr(
                "PNG, JPG and BMP are supported. Check whether the file opens in another app."
            )
        else:
            title = self.tr("Could not read the image")
            text = self.tr("Try again, or select a smaller area.")
        self.show_notice(title, text)
