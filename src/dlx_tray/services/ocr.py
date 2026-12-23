"""Recognise printed text in an image with the bundled Tesseract engine (ADR-078).

The image and the text stay in memory. Neither may reach the log.
"""

from __future__ import annotations

import contextlib
import logging
import math
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from statistics import mean, median
from threading import Event, Lock
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol

from dlx_tray.core.models import Language

if TYPE_CHECKING:
    import tesserocr

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30.0
# Tesseract needs letters of about 20 pixels, and text on a screen is often half as high.
_MAX_ENLARGEMENT = 2.0
_MAX_ENLARGED_PIXELS = 12_000_000
# A selection of one or two lines is often split wrongly, and more attempts take little time.
_FEW_LINES_HEIGHT = 200
_POOR_CONFIDENCE = 60
# Patterns without any text get about 30.
_LEAST_CONFIDENCE = 35
_DOUBTFUL_CONFIDENCE = 80
_DOUBTFUL_SHARE = 0.25
# A part of a picture that is replaced without a review.
_LEAST_PLACE_CONFIDENCE = 50
# The second reading finds letters in every texture, so it has to be surer.
_SPARSE_CONFIDENCE = 70
_BACKGROUND_REDUCTION = 6
_INK = [max(0, 255 - round(value * 1.6)) for value in range(256)]
# Wider than any space between words, measured in heights of the words.
_WIDE_GAP = 1.4

_FOLDER_LOCK = Lock()
_CODE_PAGE = "mbcs" if sys.platform == "win32" else "utf-8"
_REPO_ROOT = Path(__file__).resolve().parents[3]

# English comes along because names, addresses and commands appear in every language.
# The Korean model takes English words for Korean ones when both are loaded.
MODELS = {
    Language.AUTO: "ukr+deu+eng",
    Language.AR: "ara+eng",
    Language.BG: "bul+eng",
    Language.CS: "ces+eng",
    Language.DA: "dan+eng",
    Language.DE: "deu+eng",
    Language.EL: "ell+eng",
    Language.EN: "eng",
    Language.ES: "spa+eng",
    Language.ET: "est+eng",
    Language.FI: "fin+eng",
    Language.FR: "fra+eng",
    Language.HU: "hun+eng",
    Language.ID: "ind+eng",
    Language.IT: "ita+eng",
    Language.JA: "jpn+eng",
    Language.KO: "kor",
    Language.LT: "lit+eng",
    Language.LV: "lav+eng",
    Language.NB: "nor+eng",
    Language.NL: "nld+eng",
    Language.PL: "pol+eng",
    Language.PT: "por+eng",
    Language.RO: "ron+eng",
    Language.RU: "rus+eng",
    Language.SK: "slk+eng",
    Language.SL: "slv+eng",
    Language.SV: "swe+eng",
    Language.TR: "tur+eng",
    Language.UK: "ukr+eng",
    Language.ZH: "chi_sim+chi_tra+eng",
}


class OcrError(Exception):
    """The text in an image could not be read."""


class OcrUnavailableError(OcrError):
    """The engine or a language model is missing."""


class OcrTimeoutError(OcrError):
    """The image needs too much time."""


class OcrCancelledError(OcrError):
    """Nobody waits for the text any more."""


@dataclass(frozen=True, slots=True)
class Pixels:
    """One byte for each pixel, from black to white."""

    data: bytes
    width: int
    height: int
    stride: int


class Picture(Protocol):
    @property
    def width(self) -> int: ...

    @property
    def height(self) -> int: ...

    def pixels(self, scale: float) -> Pixels: ...


@dataclass(frozen=True, slots=True)
class Recognition:
    text: str
    # The text probably differs from the image, so the user should compare them.
    doubtful: bool = False


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    left: int
    top: int
    right: int
    bottom: int
    # The width of the first word in reading order.
    first_word: int
    block: int
    right_to_left: bool = False


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    confidence: float
    left: int
    top: int
    right: int
    bottom: int


@dataclass(frozen=True, slots=True)
class _Reading:
    lines: tuple[Line, ...]
    # The words of each line.
    words: tuple[tuple[Word, ...], ...]
    confidences: tuple[float, ...]
    # Counts the letters that were read with some confidence.
    score: float

    @property
    def confidence(self) -> float:
        return mean(self.confidences) if self.confidences else 0.0


def resolve_models() -> Path:
    """Where the language models live in packaged and source runs."""
    if getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", None)
        return Path(bundle or Path(sys.executable).parent) / "tessdata"
    return _REPO_ROOT / "vendor" / "tessdata"


def enlargement(width: int, height: int) -> float:
    """How much to enlarge an image of this size before the first attempt."""
    fitting = math.sqrt(_MAX_ENLARGED_PIXELS / max(1, width * height))
    return max(1.0, min(_MAX_ENLARGEMENT, fitting))


@contextmanager
def _engine(language: Language, models: Path | None) -> Iterator[tesserocr.PyTessBaseAPI]:
    """Start the engine with the models of a language."""
    folder = models or resolve_models()
    names = MODELS[language]
    if not all((folder / f"{name}.traineddata").is_file() for name in names.split("+")):
        raise OcrUnavailableError("A language model is missing")
    try:
        # The library is large, so it is loaded with the first image.
        import tesserocr
    except ImportError:
        raise OcrUnavailableError("The recognition library is missing") from None

    try:
        with _engine_path(folder) as path:
            api = tesserocr.PyTessBaseAPI(
                path=path, lang=names, oem=tesserocr.OEM.LSTM_ONLY, psm=tesserocr.PSM.AUTO
            )
    except RuntimeError:
        raise OcrUnavailableError("The recognition library could not start") from None
    with api:
        yield api


def recognize(
    picture: Picture,
    language: Language,
    *,
    cancel: Event,
    models: Path | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> Recognition:
    """Return the text of the picture, or an empty text if there is none."""
    started = monotonic()
    with _engine(language, models) as api:
        best = _best_reading(api, picture, cancel, started + timeout)
    log.info(
        "Recognised an image of %d x %d pixels in %.1f s (%d lines, confidence %.0f)",
        picture.width,
        picture.height,
        monotonic() - started,
        len(best.lines),
        best.confidence,
    )
    if best.confidence < _LEAST_CONFIDENCE:
        return Recognition("")
    weak = sum(value < _POOR_CONFIDENCE for value in best.confidences)
    return Recognition(
        join_lines(best.lines),
        best.confidence < _DOUBTFUL_CONFIDENCE or weak / len(best.confidences) >= _DOUBTFUL_SHARE,
    )


@contextmanager
def _engine_path(folder: Path) -> Iterator[Any]:
    """Name the folder in the code page of Windows, the only one that the engine can open.

    The folder of a user can have letters that this code page lacks. The engine reads the models at
    once, so a relative path from inside the folder is enough then.
    """
    folder = folder.resolve()
    try:
        path = str(folder).encode(_CODE_PAGE, "strict")
    except UnicodeEncodeError:
        # The folder belongs to the whole process, and a left recognition can still be starting.
        with _FOLDER_LOCK, contextlib.chdir(folder):
            yield "."
    else:
        yield path


def _best_reading(
    api: tesserocr.PyTessBaseAPI, picture: Picture, cancel: Event, deadline: float
) -> _Reading:
    import tesserocr

    scale = enlargement(picture.width, picture.height)
    best = _read(api, picture.pixels(scale), tesserocr.PSM.AUTO, cancel, deadline)
    if picture.height * scale > _FEW_LINES_HEIGHT and best.confidence >= _POOR_CONFIDENCE:
        return best
    # The engine also misses large letters, above all in Arabic.
    attempts = (
        (scale, tesserocr.PSM.SINGLE_BLOCK),
        (scale / 2, tesserocr.PSM.SINGLE_BLOCK),
        (scale / 3, tesserocr.PSM.SINGLE_BLOCK),
        (scale, tesserocr.PSM.SPARSE_TEXT),
    )
    for size, mode in attempts:
        reading = _read(api, picture.pixels(size), mode, cancel, deadline)
        if reading.score > best.score:
            best = reading
    return best


def _read(
    api: tesserocr.PyTessBaseAPI,
    pixels: Pixels,
    mode: tesserocr.PSM,
    cancel: Event,
    deadline: float,
) -> _Reading:
    if cancel.is_set():
        raise OcrCancelledError
    left = int((deadline - monotonic()) * 1000)
    if left <= 0:
        raise OcrTimeoutError
    api.SetPageSegMode(mode)
    # Without a stated resolution the engine measures the letters itself, which reads far better.
    # The stub asks for a string, but the function takes bytes.
    data: Any = pixels.data
    api.SetImageBytes(data, pixels.width, pixels.height, 1, pixels.stride)
    finished = api.Recognize(left)
    if cancel.is_set():
        raise OcrCancelledError
    if not finished and monotonic() >= deadline:
        raise OcrTimeoutError
    lines: list[Line] = []
    all_words: list[tuple[Word, ...]] = []
    confidences: list[float] = []
    score = 0.0
    for line, words in _lines(api):
        lines.append(line)
        all_words.append(tuple(words))
        for word in words:
            confidences.append(word.confidence)
            score += sum(map(str.isalnum, word.text)) * (word.confidence - _LEAST_CONFIDENCE)
    return _Reading(tuple(lines), tuple(all_words), tuple(confidences), score)


def _lines(
    api: tesserocr.PyTessBaseAPI,
) -> Iterator[tuple[Line, list[Word]]]:
    from tesserocr import RIL, iterate_level

    iterator = api.GetIterator()
    if iterator is None or iterator.Empty(RIL.WORD):
        return
    found: list[tuple[Line, list[Word]]] = []
    block = 0
    for item in iterate_level(iterator, RIL.WORD):
        if item.Empty(RIL.WORD):
            continue
        if item.IsAtBeginningOf(RIL.BLOCK):
            block += 1
        if not found or item.IsAtBeginningOf(RIL.TEXTLINE):
            left, top, right, bottom = item.BoundingBox(RIL.TEXTLINE)
            word_left, _, word_right, _ = item.BoundingBox(RIL.WORD)
            line = Line(
                item.GetUTF8Text(RIL.TEXTLINE).strip(),
                left,
                top,
                right,
                bottom,
                word_right - word_left,
                block,
                not item.ParagraphIsLtr(),
            )
            found.append((line, []))
        found[-1][1].append(
            Word(
                item.GetUTF8Text(RIL.WORD).strip(),
                item.Confidence(RIL.WORD),
                *item.BoundingBox(RIL.WORD),
            )
        )
    # Only the whole text has the right spaces for Korean and the right order for Arabic.
    texts = [text.strip() for text in api.GetUTF8Text().splitlines() if text.strip()]
    if len(texts) == len(found):
        found = [
            (replace(line, text=text), words)
            for text, (line, words) in zip(texts, found, strict=True)
        ]
    yield from ((line, words) for line, words in found if line.text)


@dataclass(frozen=True, slots=True)
class Fragment:
    """A line of text, or a part of it that stands apart, in the pixels of the picture."""

    text: str
    left: float
    top: float
    right: float
    bottom: float
    first_word: float
    confidence: float
    # A part of it probably differs from the picture.
    doubtful: bool = False
    right_to_left: bool = False

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top


def read_fragments(
    picture: Picture,
    language: Language,
    *,
    cancel: Event,
    models: Path | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> list[Fragment]:
    """Find the lines of a picture with their places, also on buttons and coloured areas."""
    started = monotonic()
    deadline = started + timeout
    scale = enlargement(picture.width, picture.height)
    pixels = picture.pixels(scale)

    def read(sparse: bool) -> tuple[_Reading, float]:
        with _engine(language, models) as api:
            import tesserocr

            if sparse:
                mode = tesserocr.PSM.SPARSE_TEXT
                return _read(api, _without_background(pixels), mode, cancel, deadline), scale
            reading = _read(api, pixels, tesserocr.PSM.AUTO, cancel, deadline)
            if reading.confidence >= _POOR_CONFIDENCE:
                return reading, scale
            best, used = reading, scale
            for size in (scale, scale / 2, scale / 3):
                again = picture.pixels(size)
                mode = tesserocr.PSM.SINGLE_BLOCK
                reading = _read(api, again, mode, cancel, deadline)
                if reading.score > best.score:
                    best, used = reading, size
            return best, used

    # The engine works outside the interpreter lock, so the second reading costs little time.
    with ThreadPoolExecutor(2) as pool:
        (main, main_scale), (sparse, _) = pool.map(read, (False, True))
    # Nobody checks this text before it is sent, so a poor reading counts as none.
    found = _fragments(main, main_scale) if main.confidence >= _POOR_CONFIDENCE else []
    if sparse.confidence >= _SPARSE_CONFIDENCE:
        for fragment in _fragments(sparse, scale):
            if fragment.confidence < _SPARSE_CONFIDENCE or _letters(fragment.text) < 2:
                continue
            rivals = [index for index, other in enumerate(found) if _overlap(fragment, other)]
            if not rivals:
                found.append(fragment)
            elif len(rivals) == 1:
                other = found[rivals[0]]
                # The place from the first reading can include the border of a button.
                if other.text == fragment.text and other.height > 1.2 * fragment.height:
                    found[rivals[0]] = fragment
    log.info(
        "Read the places in an image of %d x %d pixels in %.1f s (%d lines, confidence %.0f)",
        picture.width,
        picture.height,
        monotonic() - started,
        len(found),
        mean(item.confidence for item in found) if found else 0,
    )
    return found


def _without_background(pixels: Pixels) -> Pixels:
    """Keep only the difference to the surroundings, so a coloured button looks like paper."""
    # Loaded with the first picture, because the start of the app does not need it.
    from PIL import Image, ImageChops, ImageFilter

    size = pixels.width, pixels.height
    image = Image.frombuffer("L", size, pixels.data, "raw", "L", pixels.stride, 1)
    small = image.reduce(_BACKGROUND_REDUCTION).filter(ImageFilter.MedianFilter(7))
    background = small.resize(size, Image.Resampling.BILINEAR)
    difference = ImageChops.difference(image, background)
    return Pixels(difference.point(_INK).tobytes(), *size, pixels.width)


def _letters(text: str) -> int:
    return sum(map(str.isalnum, text))


def _overlap(one: Fragment, other: Fragment) -> bool:
    width = min(one.right, other.right) - max(one.left, other.left)
    height = min(one.bottom, other.bottom) - max(one.top, other.top)
    smaller = min(one.width * one.height, other.width * other.height)
    return width > 0 and height > 0 and width * height > 0.2 * smaller


def _fragments(reading: _Reading, scale: float) -> list[Fragment]:
    """Divide the lines where a wide gap separates two buttons or columns."""
    result: list[Fragment] = []
    for line, words in zip(reading.lines, reading.words, strict=True):
        parts: list[list[Word]] = []
        for word in words:
            if parts and _is_near(parts[-1][-1], word):
                parts[-1].append(word)
            else:
                parts.append([word])
        for part in parts:
            text = line.text if len(parts) == 1 else _join_words(part)
            letters = sum(len(word.text) for word in part)
            confidence = sum(word.confidence * len(word.text) for word in part) / max(1, letters)
            if confidence < _LEAST_PLACE_CONFIDENCE or not _letters(text):
                continue
            result.append(
                Fragment(
                    text,
                    min(word.left for word in part) / scale,
                    min(word.top for word in part) / scale,
                    max(word.right for word in part) / scale,
                    max(word.bottom for word in part) / scale,
                    (part[0].right - part[0].left) / scale,
                    confidence,
                    confidence < _DOUBTFUL_CONFIDENCE
                    or any(
                        word.confidence < _POOR_CONFIDENCE and _letters(word.text) > 2
                        for word in part
                    ),
                    line.right_to_left,
                )
            )
    return result


def _is_near(last: Word, word: Word) -> bool:
    gap = max(word.left - last.right, last.left - word.right)
    return gap <= _WIDE_GAP * max(last.bottom - last.top, word.bottom - word.top)


def _join_words(words: list[Word]) -> str:
    text = words[0].text
    for word in words[1:]:
        text += space_between(text, word.text) + word.text
    return text


def join_lines(lines: tuple[Line, ...]) -> str:
    """Join the lines of a paragraph, and keep the breaks that the author made."""
    parts: list[str] = []
    for index, line in enumerate(lines):
        if index:
            parts.append(_separator(lines, index))
        parts.append(line.text)
    return "".join(parts)


def _separator(lines: tuple[Line, ...], index: int) -> str:
    before, line = lines[index - 1], lines[index]
    if before.block != line.block:
        return "\n\n"
    block = [other for other in lines if other.block == line.block]
    height = median(other.bottom - other.top for other in block)
    gaps = [lower.top - upper.bottom for upper, lower in pairwise(block) if lower.top > upper.top]
    gap = line.top - before.bottom
    if gaps and gap > median(gaps) + height * 0.6:
        return "\n\n"
    # The next word would have fitted, so the line ended on purpose.
    if line.right_to_left:
        free = before.left - min(other.left for other in block)
    else:
        free = max(other.right for other in block) - before.right
    if free > line.first_word + height * 0.2:
        return "\n"
    return space_between(before.text, line.text)


def space_between(before: str, after: str) -> str:
    return "" if _is_unspaced(before[-1:]) and _is_unspaced(after[:1]) else " "


def _is_unspaced(char: str) -> bool:
    """Whether the script of the character puts no spaces between words."""
    return "\u3000" <= char <= "\u9fff" or "\uff00" <= char <= "\uffef"
