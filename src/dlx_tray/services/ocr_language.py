"""Find the language of a picture with the models of the text recognition (ADR-086).

A model that reads another language still gives letters, so its confidence alone says little. The
model of the right language is surer than the others about the same lines.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from dlx_tray.core.models import Language
from dlx_tray.services import ocr

if TYPE_CHECKING:
    from PIL import Image

# The automatic mode reads these three at once.
NATIVE = (Language.EN, Language.DE, Language.UK)
_CYRILLIC = (Language.UK, Language.RU, Language.BG)
# Their letters look like nothing to every other model.
_FAR = (Language.EL, Language.AR, Language.JA, Language.KO, Language.ZH)
_LATIN = tuple(
    language for language in ocr.MODELS if language not in (Language.AUTO, *_CYRILLIC, *_FAR)
)
_SAMPLE_LINES = 2
_SAMPLE_WIDTH = 900
# The first reading of the right language is about as sure as this, and of another one hardly ever.
_SURE = 95.0
# Below this the first reading says nothing about the script.
_UNREADABLE = 80.0
_LEAST = 82.0
_LEAST_FAR = 70.0
_LEAST_FIRST = 86.0
_EVEN = 0.5
# How much surer another model has to be than the first reading and than most of the others.
# Several models read a clear English text equally well, and only one a text of its language.
_LEAD = 2.5
_LEAD_OVER_CHOICE = 4.0
_RELATIVES = 3
# When no model can read the lines alone, only a first reading as sure as this counts.
_LEAST_ALONE = 93.0
# So few letters can look like the ones of another script.
_FEW_LETTERS = 12
_SPREAD = 12.0
# A slash or a colon between two words, as in "Yes/No", is no address.
_ADDRESS = re.compile(
    r"\\|://|^www\.|\w@\w|^\W*[A-Za-z]:[/\\]|/.*\.\w|\.\w+/|\w\.[A-Za-z][A-Za-z0-9]{1,4}\W*$"
)
# Letters that the first models do not know at all. Names and paths are read better than this.
_NONSENSE = 60.0
_LONG_SHARE = 0.15
# Rows of icons reach nearly 75 with one of these models.
_LEAST_BESIDE = 80.0


@dataclass(frozen=True, slots=True)
class Verdict:
    # The model that reads the picture better.
    better: Language | None = None
    unsure: bool = False


@dataclass(frozen=True, slots=True)
class _Score:
    language: Language
    confidence: float


@dataclass(frozen=True, slots=True)
class _Sample:
    """A line, in the pixels that the engine got."""

    text: str
    confidence: float
    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def letters(self) -> int:
        return sum(map(str.isalpha, self.text))


def judge(
    picture: ocr.Picture,
    first: ocr.Reading,
    fragments: Sequence[ocr.Fragment],
    scale: float,
    language: Language,
    cancel: Event,
    models: Path | None,
    deadline: float,
) -> Verdict:
    """Compare the first reading with the ones of other models, if it is not sure."""
    found = _lines(first, fragments, scale)
    if not found:
        # Numbers need no language, and a picture without lines has nothing to compare.
        return Verdict(unsure=not first.lines)
    typical = _typical(found)
    samples = _samples(found, typical) if typical < _SURE else _unread(found)
    if not samples:
        return Verdict()
    size = sum(len(item.text) for item in samples)
    sure = sum(item.confidence * len(item.text) for item in samples) / size
    if sure >= _SURE:
        return Verdict()
    whole = ocr.image_of(picture.pixels(scale))
    crops = [_crop(whole, sample) for sample in samples]
    ask = partial(_ask, crops, cancel, models, deadline)
    letters = [letter for sample in samples for letter in sample.text if letter.isalpha()]
    chosen = () if language is Language.AUTO else (language,)
    is_cyrillic = sum(map(_is_cyrillic, letters)) > 0.5 * len(letters)
    # The models of the far scripts know English beside their own letters, but no Cyrillic and no
    # umlauts, so clear lines with them would become rubbish.
    plain = "".join(item.text for item in found if item.confidence >= _LEAST_FIRST).isascii()
    if typical >= _SURE:
        # Most of it is clear, and only letters of another kind would be lost without a word.
        far = ask(_FAR) if language is Language.AUTO else []
        if not far or far[0].confidence < _LEAST_BESIDE:
            return Verdict()
        keeps = plain and ocr.MODELS[far[0].language].endswith("+eng")
        return Verdict(far[0].language) if keeps else Verdict(unsure=True)
    if sure < _UNREADABLE:
        far = ask((*_FAR, *chosen))
        if far and far[0].language in _FAR and far[0].confidence >= _LEAST_FAR:
            if language is Language.AUTO and not plain:
                return Verdict(unsure=True)
            return _compare(far, language, sure, is_cyrillic)
        scores = ask((*_LATIN, *_CYRILLIC, *(item for item in chosen if item in _FAR)))
    else:
        likely = _CYRILLIC if is_cyrillic else _LATIN
        if is_cyrillic and len(letters) < _FEW_LETTERS:
            likely += _LATIN
        scores = ask(tuple(dict.fromkeys((*likely, *chosen))))
    return _compare(scores, language, sure, is_cyrillic)


def _lines(first: ocr.Reading, fragments: Sequence[ocr.Fragment], scale: float) -> list[_Sample]:
    """All lines with words, also of text that only the search for buttons has found."""
    found = [
        _Sample(line.text, _confidence(words), line.left, line.top, line.right, line.bottom)
        for line, words in zip(first.lines, first.words, strict=True)
    ]
    for item in fragments:
        x, y = (item.left + item.right) / 2 * scale, (item.top + item.bottom) / 2 * scale
        if not any(line.left <= x <= line.right and line.top <= y <= line.bottom for line in found):
            box = (value * scale for value in (item.left, item.top, item.right, item.bottom))
            found.append(_Sample(item.text, item.confidence, *box))
    found = [sample for sample in found if sample.letters]
    return [sample for sample in found if not _is_address(sample.text)] or found


def _is_address(text: str) -> bool:
    """A path or a link belongs to no language, and it is often the longest line of a window."""
    letters = sum(map(str.isalpha, text))
    inside = sum(
        sum(map(str.isalpha, word)) for word in text.split() if _ADDRESS.search(word) is not None
    )
    return 2 * inside > letters


def _typical(found: Sequence[_Sample]) -> float:
    """The confidence that half of the text reaches. Icons and names cannot pull it down.

    The width counts and not the letters, because a wrong model finds few of them.
    """
    ordered = sorted(found, key=lambda sample: -sample.confidence)
    half, seen = sum(sample.width for sample in ordered) / 2, 0.0
    for sample in ordered:
        seen += sample.width
        if seen >= half:
            return sample.confidence
    return 0.0


def _unread(found: Sequence[_Sample]) -> list[_Sample]:
    """Long lines in an otherwise clear picture that make no sense."""
    width = sum(sample.width for sample in found)
    lines = [item for item in found if item.confidence < _NONSENSE]
    lines.sort(key=lambda sample: -sample.width)
    return [item for item in lines[:_SAMPLE_LINES] if item.width >= _LONG_SHARE * width]


def _samples(found: Sequence[_Sample], typical: float) -> list[_Sample]:
    """The longest of the lines that are neither clear already nor much worse than usual."""
    usual = [item for item in found if typical - _SPREAD <= item.confidence < _SURE]
    usual.sort(key=lambda sample: -sample.letters)
    return usual[:_SAMPLE_LINES]


def _compare(scores: list[_Score], language: Language, sure: float, was_cyrillic: bool) -> Verdict:
    best = scores[0] if scores else _Score(language, 0.0)
    own = NATIVE if language is Language.AUTO else (language,)
    of_own = max((item.confidence for item in scores if item.language in own), default=0.0)
    if best.confidence < _LEAST_FAR:
        return Verdict(unsure=sure < _LEAST_ALONE)
    if was_cyrillic and best.language in _LATIN:
        # Short words look alike in both scripts, and the three models together can choose the
        # wrong one. Real Latin letters are read by many models, and nearly without a doubt.
        latin = [item for item in scores if item.language in (Language.EN, Language.DE)]
        cyrillic = [item.confidence for item in scores if item.language in _CYRILLIC]
        if best.confidence < _SURE:
            return Verdict(unsure=max(sure, of_own) < _LEAST_FIRST)
        if (
            (language is Language.AUTO or language in _CYRILLIC)
            and latin
            and latin[0].confidence - max(sure, *cyrillic) >= _LEAD
            and best.confidence - latin[0].confidence < _LEAD
        ):
            # A short word can be both, and then English is the better guess.
            english = next((item for item in latin if item.language is Language.EN), latin[0])
            is_even = latin[0].confidence - english.confidence < _EVEN
            found = english if is_even else latin[0]
            return Verdict(found.language, unsure=language is not Language.AUTO)
    is_far = best.language in _FAR
    if best.language not in own and best.confidence >= (_LEAST_FAR if is_far else _LEAST):
        lead = best.confidence - max(of_own, sure if language is Language.AUTO else 0.0)
        others = [item.confidence for item in scores if item is not best][: _RELATIVES + 1]
        stands_out = is_far or not others or best.confidence - others[-1] >= _LEAD
        if stands_out and lead >= (_LEAD if language is Language.AUTO else _LEAD_OVER_CHOICE):
            return Verdict(best.language, unsure=language is not Language.AUTO)
    return Verdict(unsure=max(sure, of_own) < _LEAST_FIRST)


def _ask(
    crops: list[Image.Image],
    cancel: Event,
    models: Path | None,
    deadline: float,
    languages: tuple[Language, ...],
) -> list[_Score]:
    """Let the model of each language read the same lines, the surest one first."""
    import tesserocr

    def read(language: Language) -> _Score:
        # Without the English model that usually comes along, or all would read English equally.
        names = ocr.MODELS[language].removesuffix("+eng")
        words: list[ocr.Word] = []
        try:
            with ocr.engine(names, models, cancel, deadline) as api:
                for crop in crops:
                    pixels = ocr.Pixels(crop.tobytes(), *crop.size, crop.width)
                    mode = tesserocr.PSM.SINGLE_LINE
                    reading = ocr.read_pixels(api, pixels, mode, cancel, deadline)
                    words += [word for line in reading.words for word in line]
        except ocr.OcrUnavailableError:
            # A damaged model of a language that is perhaps never needed.
            return _Score(language, 0.0)
        letters = [letter for word in words for letter in word.text if letter.isalpha()]
        # The Chinese model also knows Latin letters, but then the text is not Chinese.
        fits = sum(_script(letter) == _script_of(language) for letter in letters)
        return _Score(language, _confidence(words) if 2 * fits > len(letters) else 0.0)

    folder = models or ocr.resolve_models()
    present = [
        language
        for language in languages
        if all(
            (folder / f"{name}.traineddata").is_file()
            for name in ocr.MODELS[language].removesuffix("+eng").split("+")
        )
    ]
    with ThreadPoolExecutor(ocr.ENGINES) as pool:
        scores = list(pool.map(read, present))
    return sorted(scores, key=lambda item: -item.confidence)


def _confidence(words: Sequence[ocr.Word]) -> float:
    letters = sum(len(word.text) for word in words)
    return sum(word.confidence * len(word.text) for word in words) / max(1, letters)


def _crop(whole: Image.Image, line: _Sample) -> Image.Image:
    return whole.crop(
        (
            max(0, round(line.left) - 8),
            max(0, round(line.top) - 6),
            min(whole.width, round(line.right) + 8, round(line.left) + _SAMPLE_WIDTH),
            min(whole.height, round(line.bottom) + 6),
        )
    )


def _is_cyrillic(letter: str) -> bool:
    return "\u0400" <= letter <= "\u04ff"


def _script(letter: str) -> str:
    if letter < "\u0250" or "\u1e00" <= letter <= "\u1eff":
        return "latin"
    if _is_cyrillic(letter):
        return "cyrillic"
    if "\u0370" <= letter <= "\u03ff" or "\u1f00" <= letter <= "\u1fff":
        return "greek"
    if "\u0600" <= letter <= "\u06ff" or "\ufb50" <= letter <= "\ufefc":
        return "arabic"
    return "other"


def _script_of(language: Language) -> str:
    if language in _CYRILLIC:
        return "cyrillic"
    if language in _FAR:
        return {Language.EL: "greek", Language.AR: "arabic"}.get(language, "other")
    return "latin"
