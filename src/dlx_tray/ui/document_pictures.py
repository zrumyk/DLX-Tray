"""Read the pictures of a document and draw their translations into new bytes (ADR-088).

The pictures stay on this computer, and only their text is translated. Everything here runs in the
thread of a worker. Neither a text nor a name may reach the log.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from io import BytesIO
from threading import Event, Lock
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageFilter
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter

from dlx_tray.core.models import Language
from dlx_tray.fileio.pictures import DocumentPicture, picture_kind
from dlx_tray.services import ocr
from dlx_tray.ui.images_page import MAX_PIXELS, ScaledPicture, on_white

if TYPE_CHECKING:
    from dlx_tray.services.placement import Place

log = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 15.0
_JPEG_QUALITY = 92
# The tag of a photo that was taken with a turned camera.
_TURN = 0x0112
_LEAST_LETTERS = 2
_ENOUGH_LETTERS = 100
_LOGO_WORDS = 3
_LOGO_USES = 3
# These stand in a text or on a button.
_USUAL_SIGNS = frozenset(("&", "-", "–", "—", "/", "+", "|", "→", "←", "»", "«", "?", "!", "…"))  # noqa: RUF001
_LOGO_HEIGHT_CM = 3.0
# How much of the area of its text an emblem takes at least.
_EMBLEM_SHARE = 0.35
_NEAR = 40
# How far around a place its ground is looked at, how much its colours may differ there, and how
# much of it has to agree.
_RING = 4
_SPECKS = 20
_CALM_SHARE = 0.92
# Letters that differ less from their ground could not be read.
_LEAST_CONTRAST = 80
# White letters on an empty ground were made for a dark page.
_LIGHT = 180
DARK_PAGE = "#202020"
# Letters of Ukrainian that no other language of the app has, and those that it does not have.
_UKRAINIAN = re.compile("[іїєґ]", re.IGNORECASE)
_NOT_UKRAINIAN = re.compile("[ыэъёўјљњћђџѓќѕ]", re.IGNORECASE)

_CYRILLIC = re.compile("[\u0400-\u04ff]")
_LOOKALIKE = re.compile("[АВЕІКМНОРСТУХЅЈаеіоркстхусѕј]+")

_COLOURS = {"RGB": "colour", "RGBA": "colour", "P": "colour", "L": "grey", "LA": "grey"}

type Report = Callable[[int, int], None]


@dataclass(frozen=True, slots=True)
class PictureText:
    """The paragraphs of one picture that have to be translated."""

    picture: DocumentPicture
    places: tuple[Place, ...]
    # Its letters can be seen only on a dark page.
    dark: bool = False


@dataclass(frozen=True, slots=True)
class PictureReading:
    texts: tuple[PictureText, ...]
    # What stays as it is, by the reason.
    left: Counter[str]

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple(place.text for text in self.texts for place in text.places)


class TranslatedPictures:
    """The answers for the pictures of a document. They are drawn once, for the first file."""

    def __init__(
        self, reading: PictureReading, translations: Sequence[str], *, complete: bool = True
    ) -> None:
        """An answer that changes nothing can also be a part that the user has skipped."""
        remaining = iter(translations)
        self._left = Counter(reading.left)
        self._texts: list[tuple[PictureText, dict[int, str]]] = []
        for text in reading.texts:
            answers = {
                index: " ".join(answer.split())
                for index, (place, answer) in enumerate(
                    zip(text.places, [next(remaining) for _ in text.places], strict=True)
                )
                if answer.strip() and " ".join(answer.split()) != place.text
            }
            if answers:
                self._texts.append((text, answers))
            else:
                self._left["same" if complete else "skipped"] += 1
        self.segments = reading.segments
        self._lock = Lock()
        self._files: dict[str, bytes] | None = None

    @property
    def translated(self) -> int:
        return len(self._texts)

    @property
    def left(self) -> tuple[tuple[str, int], ...]:
        return tuple((kind, count) for kind, count in self._left.items() if count)

    def files(self, cancel: Event | None = None) -> dict[str, bytes]:
        """Draw the pictures. A copy for the next start and the user can ask at the same time."""
        with self._lock:
            if self._files is None:
                files: dict[str, bytes] = {}
                for item in tuple(self._texts):
                    if cancel is not None and cancel.is_set():
                        return {}
                    text, answers = item
                    try:
                        data = draw(text, answers)
                    except Exception as exc:
                        # One picture must not keep the whole document from being saved.
                        log.warning("Could not draw a picture (%s)", type(exc).__name__)
                        self._texts.remove(item)
                        self._left["others"] += 1
                    else:
                        files.update(dict.fromkeys(text.picture.names, data))
                self._files = files
            return self._files


def read_pictures(
    pictures: Sequence[DocumentPicture],
    source: Language,
    target: Language,
    cancel: Event,
    report: Report,
    *,
    beside: Sequence[str] = (),
) -> PictureReading:
    """Read one picture after the other, and leave what cannot be translated well.

    The text beside the pictures shows which letters to expect.
    """
    latin = source is Language.AUTO and _is_latin("".join(beside))
    texts: list[PictureText] = []
    left: Counter[str] = Counter()
    report(0, len(pictures))
    for number, picture in enumerate(pictures, 1):
        if cancel.is_set():
            raise ocr.OcrCancelledError
        try:
            text, reason = _read(picture, source, target, cancel, latin=latin)
        except ocr.OcrCancelledError:
            raise
        except ocr.OcrTimeoutError:
            text, reason = None, "slow"
        except ocr.OcrUnavailableError:
            text, reason = None, "engine"
        except Exception as exc:
            log.warning("Could not read a picture of a document (%s)", type(exc).__name__)
            text, reason = None, "others"
        if text is not None:
            texts.append(text)
        else:
            left[reason] += 1
        report(number, len(pictures))
    return PictureReading(tuple(texts), left)


def _read(
    picture: DocumentPicture,
    source: Language,
    target: Language,
    cancel: Event,
    *,
    latin: bool,
) -> tuple[PictureText | None, str]:
    original, image = _decode(picture.read())
    noisy = _is_noisy(picture, original)
    dark = False
    pixels, found, places = _find(on_white(image), source, cancel, latin=latin, noisy=noisy)
    if not places and _is_for_dark_pages(image):
        dark = True
        pixels, found, places = _find(_on_dark(image), source, cancel, latin=latin, noisy=noisy)
    if not places:
        return None, "wordless"
    if found.unsure:
        return None, "unsure"
    if _is_logo(picture, pixels, places):
        return None, "logos"
    sure = [place for place in places if not place.doubtful]
    if not sure:
        return None, "unsure"
    if target is Language.UK and source is not Language.UK:
        sure = [place for place in sure if not _is_ukrainian(place.text)]
    return (PictureText(picture, tuple(sure), dark) if sure else None), "same"


def _find(
    flat: QImage, source: Language, cancel: Event, *, latin: bool, noisy: bool
) -> tuple[Image.Image, ocr.Recognition, list[Place]]:
    """Read a picture and find the paragraphs that have words."""
    from dlx_tray.services.placement import find_places
    from dlx_tray.ui.overlay_text import FontMetrics, to_rgb

    def recognize(language: Language) -> ocr.Recognition:
        return ocr.recognize(
            ScaledPicture(flat),
            language,
            cancel=cancel,
            timeout=_TIMEOUT_SECONDS,
            reviewed=False,
            trusted=language is not Language.AUTO,
        )

    found = recognize(source)
    lines = [line.text for line in found.fragments]
    if (latin and any(map(_CYRILLIC.search, lines))) or (
        source is Language.AUTO and _has_lookalikes(lines)
    ):
        # The automatic mode took a Latin word for a Cyrillic one. This model knows no such letters.
        again = recognize(Language.DE)
        if again.fragments and not again.unsure:
            found = again
    if cancel.is_set():
        raise ocr.OcrCancelledError
    pixels = to_rgb(flat)
    places = [
        place
        for place in find_places(pixels, found.fragments, FontMetrics())
        if sum(map(str.isalpha, place.text)) >= _LEAST_LETTERS
    ]
    if noisy:
        calm = _calmed(pixels)
        places = [_on_plain_ground(calm, place) for place in places]
    return pixels, found, places


def _is_noisy(picture: DocumentPicture, original: Image.Image) -> bool:
    """Whether the picture was saved with a loss, which leaves specks around its letters."""
    return picture.lossy or original.format == "JPEG"


def _calmed(pixels: Image.Image) -> Image.Image:
    return pixels.filter(ImageFilter.MedianFilter(3))


def _calm_around(pixels: Image.Image, places: Sequence[Place]) -> None:
    """Take the specks away beside the places that they have hidden, where they would leave no room.

    Elsewhere the thin lines of a button or a table would go with them.
    """
    from dlx_tray.services.placement import describe
    from dlx_tray.ui.overlay_text import FontMetrics

    metrics, calm = FontMetrics(), None
    for place in places:
        if not place.plain or describe(pixels, place.lines, metrics).plain:
            continue
        if calm is None:
            calm = _calmed(pixels)
        box = place.box
        area = (
            max(0, box.left - box.width),
            max(0, box.top - _RING),
            min(pixels.width, box.right + box.width),
            min(pixels.height, box.bottom + _RING),
        )
        pixels.paste(calm.crop(area), area)


def _on_plain_ground(calm: Image.Image, place: Place) -> Place:
    """Look for one colour around a place, where the specks beside its letters hide it."""
    if place.plain:
        return place
    box, seen = place.box, Counter[tuple[int, ...]]()
    for area in (
        (box.left - _RING, box.top - _RING, box.right + _RING, box.top),
        (box.left - _RING, box.bottom, box.right + _RING, box.bottom + _RING),
        (box.left - _RING, box.top, box.left, box.bottom),
        (box.right, box.top, box.right + _RING, box.bottom),
    ):
        inside = (
            max(0, area[0]),
            max(0, area[1]),
            min(calm.width, area[2]),
            min(calm.height, area[3]),
        )
        if inside[0] >= inside[2] or inside[1] >= inside[3]:
            continue
        strip = calm.crop(inside)
        for count, colour in strip.getcolors(strip.width * strip.height) or ():
            assert isinstance(colour, tuple)
            seen[tuple(map(int, colour))] += count
    if not seen:
        return place
    ground = seen.most_common(1)[0][0]
    near = sum(count for colour, count in seen.items() if _distance(colour, ground) <= _SPECKS)
    if near < _CALM_SHARE * seen.total():
        return place
    # White letters without a speck can look like the ground, and the ground then like the ink.
    if _distance(place.background, ground) <= _SPECKS:
        ink = place.ink
    elif _distance(place.ink, ground) <= _NEAR:
        ink = place.background
    else:
        return place
    if _distance(ink, ground) < _LEAST_CONTRAST:
        return place
    return replace(place, plain=True, background=(ground[0], ground[1], ground[2]), ink=ink)


def _distance(one: Sequence[int], other: Sequence[int]) -> int:
    return max(abs(a - b) for a, b in zip(one, other, strict=True))


def _is_latin(text: str) -> bool:
    """Whether a text is long enough to say that its document has no Cyrillic letters."""
    letters = sum(map(str.isalpha, text))
    return letters >= _ENOUGH_LETTERS and not _CYRILLIC.search(text)


def _has_lookalikes(lines: Sequence[str]) -> bool:
    """Whether the only Cyrillic words of a picture have letters that look like Latin ones."""
    words = [re.findall(r"[^\W\d_]+", line) for line in lines]
    cyrillic = [word for line in words for word in line if _CYRILLIC.search(word)]
    beside_latin = any(
        any(word in cyrillic for word in line)
        and any(word not in cyrillic and len(word) > 2 for word in line)
        for line in words
    )
    return beside_latin and all(map(_LOOKALIKE.fullmatch, cyrillic))


def _is_ukrainian(text: str) -> bool:
    return bool(_UKRAINIAN.search(text)) and not _NOT_UKRAINIAN.search(text)


def _is_logo(picture: DocumentPicture, pixels: Image.Image, places: Sequence[Place]) -> bool:
    """A few words that stand for a name: on every page, many times, or beside an emblem."""
    if sum(len(place.text.split()) for place in places) > _LOGO_WORDS:
        return False
    if picture.repeated or picture.uses >= _LOGO_USES:
        return True
    if picture.height_cm is None or picture.height_cm > _LOGO_HEIGHT_CM:
        return False
    # The engine can take the emblem itself for a sign.
    text = " ".join(place.text for place in places).split()
    has_sign = any(
        not any(map(str.isalnum, word)) and word not in _USUAL_SIGNS for word in (text[0], text[-1])
    )
    return has_sign or _has_emblem(pixels, places)


def _has_emblem(pixels: Image.Image, places: Sequence[Place]) -> bool:
    """Whether something stands beside the text that is neither its background nor the border."""
    small = pixels.copy()
    small.thumbnail((400, 400))
    scale = small.width / pixels.width
    ground = {place.background for place in places}
    corner = small.getpixel((0, 0))
    assert isinstance(corner, tuple)
    ground.add((int(corner[0]), int(corner[1]), int(corner[2])))
    boxes = [place.box for place in places]
    for box in boxes:
        # The text itself is no emblem.
        small.paste(
            places[0].background,
            (
                max(0, int(box.left * scale) - 2),
                max(0, int(box.top * scale) - 2),
                int(box.right * scale) + 3,
                int(box.bottom * scale) + 3,
            ),
        )
    others = sum(
        count
        for count, colour in small.getcolors(small.width * small.height) or ()
        if isinstance(colour, tuple)
        and all(
            max(abs(int(a) - b) for a, b in zip(colour, known, strict=True)) > _NEAR
            for known in ground
        )
    )
    return others > _EMBLEM_SHARE * sum(box.width * box.height * scale**2 for box in boxes)


def _decode(data: bytes) -> tuple[Image.Image, QImage]:
    """The picture as the file has it, and its pixels for the interface."""
    if not picture_kind(data):
        raise ValueError("Unknown picture format.")
    original = Image.open(BytesIO(data))
    if original.width * original.height > MAX_PIXELS:
        raise ValueError("The picture is too large.")
    original.load()
    pixels = original
    if original.mode.startswith("I"):
        # A plain conversion would cut off everything above the darkest tones.
        pixels = original.convert("I").point(lambda value: value / 256).convert("L")
    colours = pixels.convert("RGBA")
    kind = QImage.Format.Format_RGBA8888
    image = QImage(colours.tobytes(), colours.width, colours.height, colours.width * 4, kind).copy()
    lowest = colours.getchannel("A").getextrema()[0]
    opaque = isinstance(lowest, int | float) and lowest == 255
    return original, image.convertToFormat(QImage.Format.Format_RGB32) if opaque else image


def _is_for_dark_pages(image: QImage) -> bool:
    """Whether a transparent picture is so light that a white ground hides its letters."""
    if not image.hasAlphaChannel():
        return False
    small = image.scaled(200, 200, Qt.AspectRatioMode.KeepAspectRatio)
    colours = [small.pixelColor(x, y) for y in range(small.height()) for x in range(small.width())]
    seen = [colour.lightness() for colour in colours if colour.alpha() > 127]
    return bool(seen) and sum(seen) > _LIGHT * len(seen)


def _on_dark(image: QImage) -> QImage:
    opaque = QImage(image.size(), QImage.Format.Format_RGB32)
    opaque.fill(QColor(DARK_PAGE))
    painter = QPainter(opaque)
    painter.drawImage(opaque.rect(), image)
    painter.end()
    return opaque


def draw(text: PictureText, answers: dict[int, str]) -> bytes:
    """Return the picture with these translations, in its own format and size."""
    from dlx_tray.ui.overlay_text import Label, draw_translations, erase_text, to_rgb

    original, image = _decode(text.picture.read())
    flat = _on_dark(image) if text.dark else on_white(image)
    places = [text.places[index] for index in answers]
    label = Label(QColor("white"), QColor("#1a1a1a"))
    pixels = to_rgb(flat)
    if _is_noisy(text.picture, original):
        _calm_around(pixels, places)
    result, drawn = draw_translations(flat, pixels, places, [*answers.values()], label, 1.0)
    if image.hasAlphaChannel():
        # Only the places of the text change, and a transparent ground stays transparent.
        result = image.convertToFormat(QImage.Format.Format_ARGB32)
        erase_text(result, image, drawn, label, QColor(DARK_PAGE if text.dark else "white"))
    painter = QPainter(result)
    for item in drawn:
        painter.drawImage(item.rect, item.image)
    painter.end()
    return _encode(result, original, lossy=text.picture.lossy)


def _encode(result: QImage, original: Image.Image, *, lossy: bool) -> bytes:
    has_alpha = result.hasAlphaChannel()
    pixels = result.convertToFormat(QImage.Format.Format_RGBA8888)
    picture = Image.frombytes(
        "RGBA",
        (pixels.width(), pixels.height()),
        bytes(pixels.constBits()),
        "raw",
        "RGBA",
        pixels.bytesPerLine(),
    )
    if not has_alpha:
        picture = picture.convert("RGB")
        if original.mode == "1":
            grey = picture.convert("L")
            picture = grey.convert("1", dither=Image.Dither.NONE)
        elif original.mode == "L" and _is_grey(picture):
            picture = picture.convert("L")
    options: dict[str, Any] = {}
    # The size on paper, the colours and the turn of a photo belong to the picture.
    for name in ("dpi", "exif", "icc_profile"):
        if original.info.get(name):
            options[name] = original.info[name]
    if _COLOURS.get(original.mode) != _COLOURS.get(picture.mode):
        # A profile describes only the colours that it was made for.
        options.pop("icc_profile", None)
    kind = original.format or ""
    if lossy and picture.mode in ("RGB", "L"):
        # A photo without a loss would be many times as large.
        kind = "JPEG"
    if kind == "JPEG":
        options |= {"quality": _JPEG_QUALITY, "optimize": True}
    elif kind == "TIFF":
        options["compression"] = "group4" if picture.mode == "1" else "tiff_lzw"
        options.pop("exif", None)
        if min(options.get("dpi", (0, 0))) <= 1:
            # A file without a resolution has this one.
            options.pop("dpi", None)
    elif kind in ("GIF", "BMP"):
        options.pop("exif", None)
        options.pop("icc_profile", None)
    try:
        return _write(picture, kind, options)
    except Exception:
        # The notes of a camera can be too long to be written again.
        for name in ("dpi", "exif", "icc_profile"):
            options.pop(name, None)
        turn = original.getexif().get(_TURN)
        if turn is not None and kind == "JPEG":
            options["exif"] = Image.Exif()
            options["exif"][_TURN] = turn
        return _write(picture, kind, options)


def _write(picture: Image.Image, kind: str, options: dict[str, Any]) -> bytes:
    stream = BytesIO()
    picture.save(stream, kind, **options)
    return stream.getvalue()


def _is_grey(picture: Image.Image) -> bool:
    from PIL import ImageChops

    red, green, blue = picture.split()
    return not any(ImageChops.difference(red, other).getbbox() for other in (green, blue))
