"""Find the language of a picture with the models of the text recognition (ADR-086).

A model that reads another language still gives letters, so its confidence alone says little. The
model of the right language is surer than the others about the same lines.
"""

from __future__ import annotations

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
# How much surer another model has to be than the first reading and than most of the others.
# Several models read a clear English text equally well, and only one a text of its language.
_LEAD = 2.5
_LEAD_OVER_CHOICE = 4.0
_RELATIVES = 3
# When no model can read the lines alone, only a first reading as sure as this counts.
_LEAST_ALONE = 93.0
# So few letters can look like the ones of another script.
_FEW_LETTERS = 12


@dataclass(frozen=True, slots=True)
class Verdict:
    # The model that reads the picture better.
    better: Language | None = None
    unsure: bool = False


@dataclass(frozen=True, slots=True)
class _Score:
    language: Language
    confidence: float


def judge(
    picture: ocr.Picture,
    first: ocr.Reading,
    scale: float,
    language: Language,
    cancel: Event,
    models: Path | None,
    deadline: float,
) -> Verdict:
    """Compare the first reading with the ones of other models, if it is not sure."""
    samples = sorted(
        zip(first.lines, first.words, strict=True),
        key=lambda item: -sum(map(str.isalpha, item[0].text)),
    )[:_SAMPLE_LINES]
    samples = [item for item in samples if any(map(str.isalpha, item[0].text))]
    if not samples:
        # Numbers need no language, and a picture without lines has nothing to compare.
        return Verdict(unsure=not first.lines)
    sure = _confidence([word for _, words in samples for word in words])
    if sure >= _SURE:
        return Verdict()
    whole = ocr.image_of(picture.pixels(scale))
    crops = [_crop(whole, line) for line, _ in samples]
    ask = partial(_ask, crops, cancel, models, deadline)
    letters = [letter for line, _ in samples for letter in line.text if letter.isalpha()]
    chosen = () if language is Language.AUTO else (language,)
    if sure < _UNREADABLE:
        far = ask((*_FAR, *chosen))
        if far and far[0].language in _FAR and far[0].confidence >= _LEAST_FAR:
            return _compare(far, language, sure)
        scores = ask((*_LATIN, *_CYRILLIC, *(item for item in chosen if item in _FAR)))
    else:
        is_cyrillic = sum(map(_is_cyrillic, letters)) > 0.8 * len(letters)
        likely = _CYRILLIC if is_cyrillic else _LATIN
        if is_cyrillic and len(letters) < _FEW_LETTERS:
            likely += _LATIN
        scores = ask(tuple(dict.fromkeys((*likely, *chosen))))
    return _compare(scores, language, sure)


def _compare(scores: list[_Score], language: Language, sure: float) -> Verdict:
    best = scores[0] if scores else _Score(language, 0.0)
    own = NATIVE if language is Language.AUTO else (language,)
    of_own = max((item.confidence for item in scores if item.language in own), default=0.0)
    if best.confidence < _LEAST_FAR:
        return Verdict(unsure=sure < _LEAST_ALONE)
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
        with ocr.engine(names, models, cancel, deadline) as api:
            for crop in crops:
                pixels = ocr.Pixels(crop.tobytes(), *crop.size, crop.width)
                mode = tesserocr.PSM.SINGLE_LINE
                reading = ocr.read_pixels(api, pixels, mode, cancel, deadline)
                words += [word for line in reading.words for word in line]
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


def _confidence(words: list[ocr.Word]) -> float:
    letters = sum(len(word.text) for word in words)
    return sum(word.confidence * len(word.text) for word in words) / max(1, letters)


def _crop(whole: Image.Image, line: ocr.Line) -> Image.Image:
    return whole.crop(
        (
            max(0, line.left - 8),
            max(0, line.top - 6),
            min(whole.width, line.right + 8, line.left + _SAMPLE_WIDTH),
            min(whole.height, line.bottom + 6),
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
