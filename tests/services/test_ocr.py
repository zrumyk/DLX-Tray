"""The OCR service: joining lines, choosing attempts, errors, and the real engine if present."""

import logging
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock
from time import monotonic
from typing import Any
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw, ImageFont

from dlx_tray.core.models import Language
from dlx_tray.services import ocr, picture_parts
from dlx_tray.services.ocr import (
    Fragment,
    Line,
    OcrCancelledError,
    OcrTimeoutError,
    OcrUnavailableError,
    Pixels,
    enlargement,
    join_lines,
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


def read_fragments(*args: Any, **options: Any) -> list[ocr.Fragment]:
    """The places for a translation over the screen."""
    return list(recognize(*args, **options, reviewed=False).fragments)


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


def row_text(row: int) -> str:
    words = SENTENCE.rstrip(".").split()
    # In rows with the same words the engine itself would see columns.
    return " ".join(words[row % 8 :] + words[: row % 8]) + f" in the year {1900 + row}."


def screen(columns: int = 1, rows: int = 32) -> Drawing:
    """A full screen of text, large enough to be divided."""
    font = ImageFont.truetype("segoeui.ttf", 18)
    image = Image.new("L", (1920, 1080), 255)
    pen = ImageDraw.Draw(image)
    for column in range(columns):
        for row in range(rows):
            # The lines of the second column stand between those of the first one.
            place = 30 + 960 * column, 20 + 32 * row + 16 * column
            pen.text(place, row_text(row), fill=0, font=font)
    return Drawing(image)


@needs("eng")
@pytest.mark.parametrize("columns", [1, 2])
def test_a_large_picture_is_divided_and_read_completely(
    monkeypatch: pytest.MonkeyPatch, columns: int
) -> None:
    read = ocr._read_parts
    parts: list[int] = []

    def count(*args: Any) -> Any:
        parts.append(len(args[2]))
        return read(*args)

    monkeypatch.setattr(ocr, "_read_parts", count)
    found = read_fragments(screen(columns), Language.EN, cancel=Event())
    assert parts and parts[0] > 2
    expected = {row_text(row) for row in range(32)}
    assert {item.text for item in found} == expected and len(found) == 32 * columns
    for item in found:
        row = int(item.text[-5:-1]) - 1900
        column = item.left > 900
        assert item.left == pytest.approx(30 + 960 * column, abs=4)
        assert item.top == pytest.approx(20 + 32 * row + 16 * column + 6, abs=5)


@needs("eng")
def test_a_small_picture_is_not_divided(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "_parts", Mock(side_effect=AssertionError))
    assert read_fragments(draw(SENTENCE), Language.EN, cancel=Event())


@needs("eng")
def test_a_poor_reading_of_the_parts_tries_the_whole_picture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The confidence of single parts does not matter, for some have hardly any text."""
    poor = ocr.Reading((), (), (), 0)
    monkeypatch.setattr(ocr, "_read_parts", lambda *_args: (poor, poor))
    found = read_fragments(screen(), Language.EN, cancel=Event())
    assert len(found) > 25


@needs("eng")
def test_one_limit_counts_all_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    started = ocr._started_engine
    lock = Lock()
    running = most = 0

    @contextmanager
    def counted(*args: Any) -> Iterator[Any]:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        try:
            with started(*args) as api:
                yield api
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(ocr, "_started_engine", counted)
    # Nobody waits for the first readings any more.
    cancels = [Event() for _ in range(4)]
    picture = screen()
    with ThreadPoolExecutor(4) as pool:
        jobs = [
            pool.submit(read_fragments, picture, Language.EN, cancel=cancel) for cancel in cancels
        ]
        for cancel in cancels[:-1]:
            cancel.set()
        for job in jobs[:-1]:
            with pytest.raises(OcrCancelledError):
                job.result(20)
        assert len(jobs[-1].result(20)) == 32
    assert 2 <= most <= ocr.ENGINES and running == 0


@needs("eng")
def test_a_failed_engine_gives_its_place_back(tmp_path: Path) -> None:
    (tmp_path / "eng.traineddata").write_bytes(b"no model")
    for _ in range(ocr.ENGINES + 1):
        with pytest.raises(OcrUnavailableError):
            read_fragments(screen(rows=4), Language.EN, cancel=Event(), models=tmp_path)
    assert read_fragments(draw(SENTENCE), Language.EN, cancel=Event())


def test_waiting_for_an_engine_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "_FREE_ENGINES", BoundedSemaphore(1))
    ocr._FREE_ENGINES.acquire()
    cancelled = Event()
    cancelled.set()
    with pytest.raises(OcrCancelledError):
        recognize(draw("x"), Language.EN, cancel=cancelled)
    with pytest.raises(OcrTimeoutError):
        recognize(draw("x"), Language.EN, cancel=Event(), timeout=0.05)


@pytest.mark.parametrize(
    ("processors", "engines"), [(None, 2), (1, 2), (4, 2), (8, 5), (12, 8), (32, 8)]
)
def test_engines_follow_the_processor(processors: int | None, engines: int) -> None:
    assert ocr._engine_count(processors) == engines


@pytest.mark.parametrize(
    ("whole", "expected"),
    [
        (Fragment("In fog the ferry leaves", 10, 100, 200, 114, 10, 95), "In fog the ferry leaves"),
        # A texture beside the text, another line and an uncertain reading.
        (Fragment("In fog the ferry leaves", 10, 100, 200, 114, 10, 75), "In fog the f"),
        (Fragment("fog the ferry leaves", 60, 100, 250, 114, 10, 95), "In fog the f"),
        (Fragment("In fog the ferry leaves", 10, 90, 200, 130, 10, 95), "In fog the f"),
        # An icon after the text is no text.
        (Fragment("In fog the f @ *", 10, 100, 200, 114, 10, 95), "In fog the f"),
    ],
)
def test_a_line_cut_by_the_layout_comes_from_the_second_reading(
    monkeypatch: pytest.MonkeyPatch, whole: Fragment, expected: str
) -> None:
    cut = Fragment("In fog the f", 10, 100, 100, 114, 10, 95)
    reading = ocr.Reading((), (), (95.0,), 100)
    monkeypatch.setattr(ocr, "_parts", lambda _clean: [Mock(), Mock()])
    monkeypatch.setattr(ocr, "_read_parts", lambda *_args: (reading, reading))
    monkeypatch.setattr(ocr, "_fragments", Mock(side_effect=[[cut], [whole]]))
    found = read_fragments(Drawing(Image.new("L", (1920, 1080), 255)), Language.EN, cancel=Event())
    assert [item.text for item in found] == [expected]


@needs("eng")
def test_a_part_does_not_wait_for_an_engine_that_it_no_longer_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    free = BoundedSemaphore(3)
    monkeypatch.setattr(ocr, "_FREE_ENGINES", free)
    monkeypatch.setattr(ocr, "ENGINES", 3)
    # Another reading keeps two of the engines.
    free.acquire()
    free.acquire()
    started = Mock(wraps=ocr._started_engine)
    monkeypatch.setattr(ocr, "_started_engine", started)
    assert len(read_fragments(screen(), Language.EN, cancel=Event())) == 32
    assert started.call_count == 1
    free.release()
    free.release()


@needs("eng")
@pytest.mark.parametrize(("ink", "back"), [(184, 255), (90, 30), (79, 32)])
def test_pale_text_is_not_cut(ink: int, back: int) -> None:
    font = ImageFont.truetype("segoeui.ttf", 15)
    image = Image.new("L", (1920, 1080), back)
    pen = ImageDraw.Draw(image)
    tops = [16 + 30 * row for row in range(35)]
    for row, top in enumerate(tops):
        pen.text((30, top), " ".join([row_text(row)] * 4), fill=ink, font=font)
    picture = Drawing(image)
    clean = ocr._without_background(picture.pixels(2))
    parts = ocr._parts(clean)
    assert len(parts) > 2
    for part in parts:
        for edge in {part.top, part.bottom} - {0, 2160}:
            assert not any(2 * top + 6 < edge < 2 * top + 40 for top in tops), edge
        assert (part.left, part.right) == (0, 3840)


@needs("eng")
def test_a_slow_second_reading_does_not_hold_the_review_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As in a photo, where every texture looks like letters."""
    ended = Event()
    read = ocr.read_pixels

    def slow(api: Any, pixels: Pixels, mode: Any, cancel: Event, deadline: float) -> Any:
        if int(mode) == 11 and pixels.height > ocr._FEW_LINES_HEIGHT:
            ended.wait(5)
        return read(api, pixels, mode, cancel, deadline)

    monkeypatch.setattr(ocr, "read_pixels", slow)
    picture = draw("\n".join(row_text(row) for row in range(8)))
    started = monotonic()
    result = recognize(picture, Language.EN, cancel=Event())
    assert monotonic() - started < 4
    ended.set()
    assert row_text(7) in result.text and len(result.fragments) == 8


def test_a_slightly_smaller_screen_gets_as_many_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """One part less would leave a part that is twice as large, and all wait for it."""
    counts: list[int] = []
    monkeypatch.setattr(picture_parts, "divide", lambda _ink, count: counts.append(count) or [])
    for width, height in ((3840, 2160), (3832, 2036), (2600, 1800)):
        ocr._parts(Pixels(bytes(width * height), width, height, width))
    assert counts == [5, 4, 3]
