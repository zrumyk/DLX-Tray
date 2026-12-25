"""Recognise printed text in an image with the bundled Tesseract engine (ADR-078).

The image and the text stay in memory. Neither may reach the log.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from queue import Empty, SimpleQueue
from statistics import mean, median
from threading import BoundedSemaphore, Event, Lock
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol

from dlx_tray.core.models import Language

if TYPE_CHECKING:
    import tesserocr
    from PIL import Image

    from dlx_tray.services.picture_parts import Part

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
# Seconds for the second reading after the first one, in a review.
_PATIENCE = 0.4
_LONGEST_LEFT = 10.0
# A larger picture is divided, in enlarged pixels. Starting more engines costs a smaller one more.
_LARGEST_WHOLE = 4_000_000
_PART_PIXELS = 2_000_000
# Keeps the blocks of different parts apart.
_MOST_BLOCKS = 10_000


def _engine_count(processors: int | None) -> int:
    """How many engines may exist at once. They leave a third of the processor free."""
    return max(2, min(8, (processors or 2) * 2 // 3))


ENGINES = _engine_count(os.cpu_count())
# Also counts the engines of a reading that nobody waits for any more.
_FREE_ENGINES = BoundedSemaphore(ENGINES)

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


class OcrNotNeededError(OcrError):
    """Other engines have done the work while this one waited for its turn."""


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
class TextLine:
    """A line of the recognised text in the pixels of the picture."""

    text: str
    left: float
    top: float
    right: float
    bottom: float
    # What stands between the line before and this one.
    separator: str = ""


@dataclass(frozen=True, slots=True)
class Recognition:
    text: str
    # The text probably differs from the image, so the user should compare them.
    doubtful: bool = False
    lines: tuple[TextLine, ...] = ()
    # The lines with a sure place, also those that only the second reading found.
    fragments: tuple[Fragment, ...] = ()
    # The models that read it. The automatic mode names another language only if it has found one.
    language: Language = Language.AUTO
    # The text is probably in another language, so nobody should send it without a look.
    unsure: bool = False
    # The language that reads the picture better than the chosen one.
    suggestion: Language | None = None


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
class Reading:
    """What one engine has read, in the pixels that it got."""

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
def engine(
    names: str,
    models: Path | None,
    cancel: Event,
    deadline: float,
    needed: Callable[[], bool] = lambda: True,
) -> Iterator[tesserocr.PyTessBaseAPI]:
    """Start an engine with these models as soon as there is room for it."""
    while not _FREE_ENGINES.acquire(timeout=0.02):
        if not needed():
            raise OcrNotNeededError
        if cancel.is_set():
            raise OcrCancelledError
        if monotonic() >= deadline:
            raise OcrTimeoutError
    try:
        if cancel.is_set():
            raise OcrCancelledError
        if not needed():
            raise OcrNotNeededError
        with _started_engine(names, models) as api:
            yield api
    finally:
        _FREE_ENGINES.release()


@contextmanager
def _started_engine(names: str, models: Path | None) -> Iterator[tesserocr.PyTessBaseAPI]:
    folder = models or resolve_models()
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
    reviewed: bool = True,
    trusted: bool = False,
) -> Recognition:
    """Read a picture, and look for its language if the first reading seems to be another one.

    A review gives the text more attempts. A trusted language was chosen for this very picture, so
    only another one that fits clearly better can put it in doubt.
    """
    from dlx_tray.services.ocr_language import judge

    started = monotonic()
    deadline = started + timeout
    used, unsure, suggestion = language, False, None

    def read(language: Language) -> tuple[Reading, float, list[Fragment]]:
        return _read_twice(picture, language, cancel, models, deadline, reviewed=reviewed)

    best, scale, fragments = read(language)
    try:
        verdict = judge(picture, best, fragments, scale, language, cancel, models, deadline)
        if verdict.better is not None and language is Language.AUTO:
            best, scale, fragments = read(verdict.better)
            used = verdict.better
        else:
            unsure, suggestion = verdict.unsure, verdict.better
    except OcrTimeoutError:
        # The first text is there, only nobody knows whether it is the right one.
        unsure = True
    log.info(
        "Recognised an image of %d x %d pixels in %.1f s (%d lines, confidence %.0f, %s)",
        picture.width,
        picture.height,
        monotonic() - started,
        len(best.lines),
        best.confidence,
        used.value,
    )
    found = _with_text(best, scale, fragments)
    if trusted and suggestion is None and (found.text or fragments):
        unsure = False
    return replace(found, language=used, unsure=unsure, suggestion=suggestion)


def _with_text(best: Reading, scale: float, fragments: Sequence[Fragment]) -> Recognition:
    """The text for a review, or an empty one, and the places of the lines."""
    if best.confidence < _LEAST_CONFIDENCE:
        return Recognition("", fragments=tuple(fragments))
    weak = sum(value < _POOR_CONFIDENCE for value in best.confidences)
    lines = tuple(
        TextLine(
            line.text,
            line.left / scale,
            line.top / scale,
            line.right / scale,
            line.bottom / scale,
            _separator(best.lines, index) if index else "",
        )
        for index, line in enumerate(best.lines)
    )
    return Recognition(
        "".join(line.separator + line.text for line in lines),
        best.confidence < _DOUBTFUL_CONFIDENCE or weak / len(best.confidences) >= _DOUBTFUL_SHARE,
        lines,
        tuple(fragments),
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


def _reviewed_reading(
    api: tesserocr.PyTessBaseAPI,
    picture: Picture,
    pixels: Pixels,
    scale: float,
    cancel: Event,
    deadline: float,
) -> tuple[Reading, float]:
    """Read a picture that is not divided, with more attempts for few or uncertain lines."""
    import tesserocr

    best, used = read_pixels(api, pixels, tesserocr.PSM.AUTO, cancel, deadline), scale
    if pixels.height > _FEW_LINES_HEIGHT and best.confidence >= _POOR_CONFIDENCE:
        return best, used
    # The engine also misses large letters, above all in Arabic.
    best, used = _more_attempts(api, picture, best, scale, cancel, deadline)
    reading = read_pixels(api, pixels, tesserocr.PSM.SPARSE_TEXT, cancel, deadline)
    return (reading, scale) if reading.score > best.score else (best, used)


def read_pixels(
    api: tesserocr.PyTessBaseAPI,
    pixels: Pixels,
    mode: tesserocr.PSM,
    cancel: Event,
    deadline: float,
) -> Reading:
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
    return Reading(tuple(lines), tuple(all_words), tuple(confidences), score)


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


def _read_twice(
    picture: Picture,
    language: Language,
    cancel: Event,
    models: Path | None,
    deadline: float,
    *,
    reviewed: bool,
) -> tuple[Reading, float, list[Fragment]]:
    """Return the first reading with its scale, and the places that both readings have found."""
    scale = enlargement(picture.width, picture.height)
    pixels = picture.pixels(scale)
    clean = _without_background(pixels)
    parts = _parts(clean) if pixels.width * pixels.height > _LARGEST_WHOLE else []
    if len(parts) > 1:
        main, sparse = _read_parts(pixels, clean, parts, language, models, cancel, deadline)
        main_scale = scale
        if main.confidence < _POOR_CONFIDENCE:
            with engine(MODELS[language], models, cancel, deadline) as api:
                main, main_scale = _more_attempts(api, picture, main, scale, cancel, deadline)
    else:
        # Left alone it would keep the app from ending until then.
        sparse_deadline = min(deadline, monotonic() + _LONGEST_LEFT) if reviewed else deadline

        late = Event()

        def read(is_sparse: bool) -> tuple[Reading, float]:
            import tesserocr

            def needed() -> bool:
                return not (is_sparse and late.is_set())

            with engine(MODELS[language], models, cancel, deadline, needed) as api:
                if is_sparse:
                    mode = tesserocr.PSM.SPARSE_TEXT
                    return read_pixels(api, clean, mode, cancel, sparse_deadline), scale
                if reviewed:
                    return _reviewed_reading(api, picture, pixels, scale, cancel, deadline)
                reading = read_pixels(api, pixels, tesserocr.PSM.AUTO, cancel, deadline)
                if reading.confidence >= _POOR_CONFIDENCE:
                    return reading, scale
                return _more_attempts(api, picture, reading, scale, cancel, deadline)

        # The engine works outside the interpreter lock, so the second reading costs little time.
        pool = ThreadPoolExecutor(2)
        begun = monotonic()
        try:
            first, second = pool.submit(read, False), pool.submit(read, True)
            main, main_scale = first.result()
            # A photo gives the second reading much to do and little to find. The user waits for
            # the text, so it gets a little more time than the first one.
            patience = max(_PATIENCE, 0.5 * (monotonic() - begun)) if reviewed else None
            try:
                sparse, _ = second.result(patience)
            except (TimeoutError, OcrTimeoutError):
                if not reviewed:
                    raise
                late.set()
                sparse = Reading((), (), (), 0.0)
        finally:
            # It ends by itself, and one limit counts its engine as long as it runs.
            pool.shutdown(wait=False, cancel_futures=True)
    return main, main_scale, _join_readings(main, main_scale, sparse, scale)


def _join_readings(
    main: Reading, main_scale: float, sparse: Reading, scale: float
) -> list[Fragment]:
    # Nobody checks these places, so a poor reading counts as none.
    found = _fragments(main, main_scale) if main.confidence >= _POOR_CONFIDENCE else []
    if sparse.confidence < _SPARSE_CONFIDENCE:
        return found
    for fragment in _fragments(sparse, scale):
        if fragment.confidence < _SPARSE_CONFIDENCE or _letters(fragment.text) < 2:
            continue
        rivals = [index for index, other in enumerate(found) if _overlap(fragment, other)]
        if not rivals:
            found.append(fragment)
        elif len(rivals) == 1:
            other = found[rivals[0]]
            # The place from the first reading can include the border of a button.
            has_border = other.text == fragment.text and other.height > 1.2 * fragment.height
            if has_border or _is_cut_off(other, fragment):
                found[rivals[0]] = fragment
    return found


def _more_attempts(
    api: tesserocr.PyTessBaseAPI,
    picture: Picture,
    best: Reading,
    scale: float,
    cancel: Event,
    deadline: float,
) -> tuple[Reading, float]:
    """Read the whole picture as one block in several sizes, and return the best reading."""
    import tesserocr

    used = scale
    for size in (scale, scale / 2, scale / 3):
        mode = tesserocr.PSM.SINGLE_BLOCK
        reading = read_pixels(api, picture.pixels(size), mode, cancel, deadline)
        if reading.score > best.score:
            best, used = reading, size
    return best, used


def _parts(clean: Pixels) -> list[Part]:
    from dlx_tray.services.picture_parts import divide

    # Rounded up. A picture with one part less waits for a part that is twice as large.
    count = math.ceil(clean.width * clean.height / _PART_PIXELS)
    return divide(image_of(clean), count)


def _read_parts(
    pixels: Pixels,
    clean: Pixels,
    parts: Sequence[Part],
    language: Language,
    models: Path | None,
    cancel: Event,
    deadline: float,
) -> tuple[Reading, Reading]:
    """Read every part twice, with as many engines as may exist."""
    import tesserocr

    images = image_of(pixels), image_of(clean)
    modes = tesserocr.PSM.AUTO, tesserocr.PSM.SPARSE_TEXT
    readings: dict[tuple[int, int], Reading] = {}
    waiting: SimpleQueue[tuple[int, int]] = SimpleQueue()
    # The largest parts go first, so that no engine is left with one at the end.
    for index in sorted(range(len(parts)), key=lambda index: -parts[index].area):
        for kind in (1, 0):
            waiting.put((kind, index))
    stopped = Event()

    def needed() -> bool:
        return not (stopped.is_set() or waiting.empty())

    def read(_number: int) -> None:
        try:
            with engine(MODELS[language], models, cancel, deadline, needed) as api:
                while not stopped.is_set():
                    try:
                        kind, index = waiting.get_nowait()
                    except Empty:
                        return
                    part = parts[index]
                    content = images[kind].crop(part)
                    piece = Pixels(content.tobytes(), *content.size, content.width)
                    reading = read_pixels(api, piece, modes[kind], cancel, deadline)
                    readings[kind, index] = _moved(reading, part, index)
        except OcrNotNeededError:
            return
        except BaseException:
            # The others need not finish what nobody will use.
            stopped.set()
            raise

    count = min(ENGINES, 2 * len(parts))
    with ThreadPoolExecutor(count) as pool:
        list(pool.map(read, range(count)))
    main, sparse = (
        _joined([readings[kind, index] for index in range(len(parts))]) for kind in (0, 1)
    )
    return main, sparse


def _moved(reading: Reading, part: Part, number: int) -> Reading:
    """Give a reading of a part the places of the whole picture."""

    def move[T: (Line, Word)](item: T) -> T:
        return replace(
            item,
            left=item.left + part.left,
            top=item.top + part.top,
            right=item.right + part.left,
            bottom=item.bottom + part.top,
        )

    return Reading(
        tuple(
            replace(move(line), block=line.block + number * _MOST_BLOCKS) for line in reading.lines
        ),
        tuple(tuple(map(move, words)) for words in reading.words),
        reading.confidences,
        reading.score,
    )


def _joined(readings: Sequence[Reading]) -> Reading:
    return Reading(
        tuple(line for reading in readings for line in reading.lines),
        tuple(words for reading in readings for words in reading.words),
        tuple(value for reading in readings for value in reading.confidences),
        sum(reading.score for reading in readings),
    )


def image_of(pixels: Pixels) -> Image.Image:
    # Loaded with the first picture, because the start of the app does not need it.
    from PIL import Image

    size = pixels.width, pixels.height
    return Image.frombuffer("L", size, pixels.data, "raw", "L", pixels.stride, 1)


def _without_background(pixels: Pixels) -> Pixels:
    """Keep only the difference to the surroundings, so a coloured button looks like paper."""
    # Loaded with the first picture, because the start of the app does not need it.
    from PIL import Image, ImageChops, ImageFilter

    size = pixels.width, pixels.height
    image = image_of(pixels)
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


def _is_cut_off(short: Fragment, whole: Fragment) -> bool:
    """Whether the first reading ended a line where another column begins above it."""
    if _letters(whole.text) < 1.3 * _letters(short.text):
        # The rest is an icon that looks like letters.
        return False
    return (
        whole.confidence >= _DOUBTFUL_CONFIDENCE
        and whole.width > 1.3 * short.width
        and whole.left <= short.left + short.height
        and whole.right >= short.right - short.height
        and whole.height < 1.5 * short.height
    )


def _fragments(reading: Reading, scale: float) -> list[Fragment]:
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
    return "".join(
        (_separator(lines, index) if index else "") + line.text for index, line in enumerate(lines)
    )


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
