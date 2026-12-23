"""The OCR service: joining lines, choosing attempts, errors, and the real engine if present."""

import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from PIL import Image, ImageDraw, ImageFont

from dlx_tray.core.models import Language
from dlx_tray.services import ocr
from dlx_tray.services.ocr import (
    Line,
    OcrCancelledError,
    OcrTimeoutError,
    OcrUnavailableError,
    Pixels,
    enlargement,
    join_lines,
    read_fragments,
    recognize,
)

SENTENCE = "The small harbour office opens in the morning."


class Drawing:
    """An image drawn by Pillow, so these tests need no Qt."""

    def __init__(self, image: Image.Image) -> None:
        self.image = image.convert("L")
        self.width, self.height = image.size

    def pixels(self, scale: float) -> Pixels:
        size = max(1, round(self.width * scale)), max(1, round(self.height * scale))
        image = self.image.resize(size, Image.Resampling.BICUBIC)
        return Pixels(image.tobytes(), *size, size[0])


def draw(text: str, size: int = 16, width: int = 700) -> Drawing:
    font = ImageFont.truetype("segoeui.ttf", size)
    image = Image.new("L", (width, size * 2 * (text.count("\n") + 2)), 255)
    ImageDraw.Draw(image).text((size, size), text, fill=0, font=font)
    return Drawing(image)


def needs(*models: str) -> pytest.MarkDecorator:
    folder = ocr.resolve_models()
    missing = [name for name in models if not (folder / f"{name}.traineddata").is_file()]
    return pytest.mark.skipif(
        bool(missing), reason="run scripts/fetch_ocr_models.py to test the real engine"
    )


def line(text: str, top: int, right: int, *, word: int = 50, block: int = 1, left: int = 0) -> Line:
    return Line(text, left, top, right, top + 20, word, block)


def test_every_source_language_has_a_model() -> None:
    assert set(ocr.MODELS) == {language for language in Language if language.can_be_source}


def test_small_images_are_enlarged_within_a_limit() -> None:
    assert enlargement(300, 100) == 2
    assert 1.5 < enlargement(2560, 1440) < 2
    assert enlargement(8000, 6000) == 1
    assert enlargement(0, 0) == 2


def test_lines_of_a_paragraph_are_joined() -> None:
    lines = line("One long line", 0, 300), line("and the rest", 30, 200)

    assert join_lines(lines) == "One long line and the rest"


def test_a_line_that_ended_early_keeps_its_break() -> None:
    lines = line("Menu", 0, 60), line("A much longer entry", 30, 300)

    assert join_lines(lines) == "Menu\nA much longer entry"


def test_a_wide_gap_or_another_block_starts_a_paragraph() -> None:
    lines = (
        line("first", 0, 300),
        line("second", 30, 300),
        line("third", 90, 300),
        line("column", 0, 700, block=2, left=400),
    )

    assert join_lines(lines) == "first second\n\nthird\n\ncolumn"


def test_right_to_left_lines_end_on_the_left() -> None:
    full = Line("a", 0, 0, 300, 20, 50, 1, right_to_left=True)
    short = Line("b", 200, 30, 300, 50, 50, 1, right_to_left=True)

    assert join_lines((full, short)) == "a b"
    assert join_lines((short, full)) == "b\na"


def test_scripts_without_spaces_are_joined_without_one() -> None:
    lines = line("小さな", 0, 300), line("港", 30, 100)

    assert join_lines(lines) == "小さな港"


def test_a_missing_model_is_reported(tmp_path: Path) -> None:
    with pytest.raises(OcrUnavailableError):
        recognize(draw("x"), Language.EN, cancel=Event(), models=tmp_path)


def test_a_damaged_model_is_reported(tmp_path: Path) -> None:
    (tmp_path / "eng.traineddata").write_bytes(b"no model")

    with pytest.raises(OcrUnavailableError):
        recognize(draw("x"), Language.EN, cancel=Event(), models=tmp_path)


@needs("eng")
def test_text_is_read_and_stays_out_of_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    result = recognize(draw(SENTENCE), Language.EN, cancel=Event())

    assert result.text == SENTENCE
    assert not result.doubtful
    assert "harbour" not in caplog.text
    assert "700 x 64 pixels" in caplog.text


@needs("eng", "deu", "ukr")
@pytest.mark.parametrize("text", ["Скасувати", "Größere Übungsräume", "Невелика портова контора"])
def test_automatic_reads_three_languages(text: str) -> None:
    assert recognize(draw(text), Language.AUTO, cancel=Event()).text == text


@needs("eng")
def test_an_empty_image_and_noise_have_no_text() -> None:
    blank = Drawing(Image.new("L", (400, 300), 255))
    noise = Drawing(Image.effect_noise((400, 300), 90))

    assert recognize(blank, Language.EN, cancel=Event()).text == ""
    assert recognize(noise, Language.EN, cancel=Event()).text == ""


@needs("eng")
def test_a_cancelled_or_slow_recognition_stops() -> None:
    cancelled = Event()
    cancelled.set()

    with pytest.raises(OcrCancelledError):
        recognize(draw(SENTENCE), Language.EN, cancel=cancelled)
    with pytest.raises(OcrTimeoutError):
        recognize(draw(SENTENCE), Language.EN, cancel=Event(), timeout=0)


@needs("eng")
def test_time_runs_out_during_the_recognition() -> None:
    dense = draw("\n".join([SENTENCE * 3] * 60), 12, 1100)

    with pytest.raises(OcrTimeoutError):
        recognize(dense, Language.EN, cancel=Event(), timeout=0.15)


@needs("eng")
@pytest.mark.parametrize("name", ["Користувач", "日本 \U0001f5bc"])
def test_models_open_in_a_folder_with_any_letters(tmp_path: Path, name: str) -> None:
    # Depending on the code page of Windows, one or both names cannot be written in it.
    folder = tmp_path / name
    folder.mkdir()
    shutil.copy(ocr.resolve_models() / "eng.traineddata", folder)
    before = Path.cwd()

    result = recognize(draw(SENTENCE), Language.EN, cancel=Event(), models=folder)

    assert result.text == SENTENCE
    assert Path.cwd() == before


@needs("eng")
def test_two_engines_start_in_a_folder_outside_the_code_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "_CODE_PAGE", "ascii")
    folder = tmp_path / "日本"
    folder.mkdir()
    shutil.copy(ocr.resolve_models() / "eng.traineddata", folder)
    before = Path.cwd()

    def read(_index: int) -> str:
        return recognize(draw(SENTENCE), Language.EN, cancel=Event(), models=folder).text

    with ThreadPoolExecutor(4) as pool:
        assert set(pool.map(read, range(8))) == {SENTENCE}
    assert Path.cwd() == before


def dialog() -> Drawing:
    """A question with a coloured and an outlined button."""
    font = ImageFont.truetype("segoeui.ttf", 15)
    image = Image.new("RGB", (440, 150), (243, 243, 243))
    draw = ImageDraw.Draw(image)
    draw.text((24, 24), "The plan and its drawings will be deleted.", (30, 30, 30), font)
    draw.rounded_rectangle((24, 90, 146, 122), 4, (0, 95, 184))
    draw.text((60, 95), "Remove", "white", font)
    draw.rounded_rectangle((158, 90, 280, 122), 4, "white", (200, 200, 200))
    draw.text((197, 95), "Cancel", (30, 30, 30), font)
    return Drawing(image)


@needs("eng")
def test_buttons_are_found_with_their_places(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    found = {item.text: item for item in read_fragments(dialog(), Language.EN, cancel=Event())}

    assert set(found) == {"The plan and its drawings will be deleted.", "Remove", "Cancel"}
    remove = found["Remove"]
    assert 57 < remove.left < 64 and 105 < remove.right < 118
    assert 94 < remove.top < 104 and 108 < remove.bottom < 116
    assert not remove.doubtful
    assert "Remove" not in caplog.text


@needs("eng")
def test_a_texture_gives_no_places() -> None:
    noise = Drawing(Image.effect_noise((400, 300), 90))

    assert read_fragments(noise, Language.EN, cancel=Event()) == []


@needs("eng")
def test_reading_places_stops_when_nobody_waits() -> None:
    cancelled = Event()
    cancelled.set()

    with pytest.raises(OcrCancelledError):
        read_fragments(dialog(), Language.EN, cancel=cancelled)
    with pytest.raises(OcrTimeoutError):
        read_fragments(dialog(), Language.EN, cancel=Event(), timeout=0)
