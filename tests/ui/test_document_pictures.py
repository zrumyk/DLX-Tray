"""Read the pictures of a document, translate their text and draw it into new bytes (ADR-088)."""

from collections.abc import Callable, Iterator
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
from docx import Document
from docx.shared import Cm
from PIL import Image, ImageChops, ImageDraw, ImageFont
from PySide6.QtCore import QUrl
from pytestqt.qtbot import QtBot
from tests.fakes.fake_dlx import FakeDLX, FakeDLXFactory
from tests.fakes.pdf_files import make_pdf
from tests.ui.qml_view import choose_file, click, file_result, item, open_page

from dlx_tray.core.models import Language
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.fileio.pdf_pictures import _Update
from dlx_tray.fileio.pictures import DocumentPicture
from dlx_tray.providers.deeplx import DeeplxTranslator
from dlx_tray.services import ocr
from dlx_tray.services.ocr import Fragment, Recognition
from dlx_tray.ui import document_pictures
from dlx_tray.ui.document_pictures import PictureReading, TranslatedPictures, read_pictures
from dlx_tray.ui.shell import Shell

WORDS = "Turn left here"
INK = (20, 40, 60)


def draw(text: str = WORDS, mode: str = "RGB", ground: object = "white") -> Image.Image:
    image = Image.new(mode, (420, 90), ground)  # type: ignore[arg-type]
    ink = INK if mode == "RGB" else (*INK, 255) if mode == "RGBA" else 0
    ImageDraw.Draw(image).text((20, 25), text, fill=ink, font=ImageFont.truetype("segoeui.ttf", 28))
    return image


def data_of(image: Image.Image, kind: str = "PNG", **options: object) -> bytes:
    stream = BytesIO()
    image.save(stream, kind, **options)
    return stream.getvalue()


def opened(data: bytes) -> Image.Image:
    image = Image.open(BytesIO(data))
    image.load()
    return image


def fragment(text: str, left: float = 20, *, doubtful: bool = False) -> Fragment:
    width = ImageFont.truetype("segoeui.ttf", 28).getlength(text)
    return Fragment(text, left, 33, left + width, 60, width / 3, 95, doubtful=doubtful)


class Engine:
    """Answers without the engine: the same lines for every picture, or the next answer."""

    def __init__(self) -> None:
        self.lines = (fragment(WORDS),)
        self.answers: list[Recognition | Exception] = []
        self.languages: list[Language] = []
        self.held = Event()
        self.held.set()

    def __call__(
        self, picture: ocr.Picture, language: Language, *, cancel: Event, **_options: object
    ) -> Recognition:
        self.languages.append(language)
        self.held.wait(5)
        answer = self.answers.pop(0) if self.answers else Recognition("", fragments=self.lines)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    engine = Engine()
    monkeypatch.setattr(ocr, "recognize", engine)
    yield engine
    engine.held.set()


def read(
    *pictures: DocumentPicture,
    source: Language = Language.AUTO,
    target: Language = Language.UK,
    beside: str = "",
) -> PictureReading:
    return read_pictures(
        pictures, source, target, Event(), lambda _number, _total: None, beside=(beside,)
    )


def place(data: bytes, name: str = "a.png", **values: object) -> DocumentPicture:
    return DocumentPicture([name], lambda: data, 1, **values)  # type: ignore[arg-type]


def translated(picture: DocumentPicture, answer: str = "Ліворуч") -> bytes:
    (data,) = TranslatedPictures(read(picture), [answer]).files().values()
    return data


@pytest.mark.usefixtures("qapp", "engine")
@pytest.mark.parametrize(
    ("kind", "mode", "ground"),
    [
        ("PNG", "RGB", "white"),
        ("PNG", "L", 255),
        ("PNG", "1", 1),
        ("PNG", "P", 255),
        ("JPEG", "RGB", "white"),
        ("JPEG", "L", 255),
        ("JPEG", "CMYK", (0, 0, 0, 0)),
        ("GIF", "P", 255),
        ("BMP", "RGB", "white"),
        ("TIFF", "1", 1),
    ],
)
def test_the_new_picture_has_the_format_and_size_of_the_old_one(
    kind: str, mode: str, ground: object
) -> None:
    image = draw().convert(mode) if mode in ("P", "CMYK") else draw(mode=mode, ground=ground)
    old = data_of(image, kind, dpi=(144, 144))
    new = translated(place(old))
    result, before = opened(new), opened(old)
    assert (result.format, result.size) == (kind, before.size)
    if mode in ("1", "L"):
        assert result.mode == mode
    if kind != "GIF":
        assert result.info["dpi"][0] == pytest.approx(144, abs=1)
    # Only the line with the text differs.
    changed = ImageChops.difference(before.convert("L"), result.convert("L"))
    box = changed.point([255 * (value > 40) for value in range(256)]).getbbox()
    assert box is not None and box[1] >= 20 and box[3] <= 75 and box[0] >= 15


@pytest.mark.usefixtures("qapp")
def test_the_specks_of_a_photo_format_do_not_cost_the_ground(engine: Engine) -> None:
    """A small word on a button of a JPEG has no pixel beside it with exactly the same colour."""
    ground = (11, 107, 88)
    image = Image.new("RGB", (200, 60), ground)
    font = ImageFont.truetype("segoeui.ttf", 20)
    ImageDraw.Draw(image).text((70, 15), "Save", fill="white", font=font)
    engine.lines = (Fragment("Save", 70, 20, 112, 37, 42, 95),)
    result = opened(translated(place(data_of(image, "JPEG", quality=60)), "Зберегти")).convert(
        "RGB"
    )
    # No white label, and the longer word has room.
    white = [
        (x, y)
        for x in range(200)
        for y in range(60)
        if min(result.getpixel((x, y))) > 150  # type: ignore[arg-type]
    ]
    assert white and max(x for x, _y in white) - min(x for x, _y in white) > 60
    corner = result.getpixel((71, 17))
    assert isinstance(corner, tuple)
    assert all(abs(int(a) - b) < 30 for a, b in zip(corner, ground, strict=True))


@pytest.mark.usefixtures("qapp")
@pytest.mark.parametrize("quality", [75, 50, 30])
@pytest.mark.parametrize("ground", [(13, 106, 88), (170, 30, 30), (30, 60, 170), (20, 20, 20)])
def test_bold_letters_are_never_drawn_in_the_colour_of_their_ground(
    engine: Engine, ground: tuple[int, int, int], quality: int
) -> None:
    """The many white pixels of bold capitals look like a ground, and the noisy one like ink."""
    image = Image.new("RGB", (200, 60), ground)
    font = ImageFont.truetype("segoeuib.ttf", 20)
    ImageDraw.Draw(image).text((70, 15), "SAVE", fill="white", font=font)
    engine.lines = (Fragment("SAVE", 70, 21, 124, 36, 54, 95),)
    data = translated(place(data_of(image, "JPEG", quality=quality)), "Зберегти")
    result = opened(data).convert("L").crop((62, 14, 190, 46))
    darkest, lightest = result.getextrema()
    assert isinstance(darkest, int) and isinstance(lightest, int)
    assert lightest - darkest > 90


@pytest.mark.usefixtures("qapp", "engine")
def test_an_empty_ground_stays_empty() -> None:
    result = opened(translated(place(data_of(draw(mode="RGBA", ground=(0, 0, 0, 0))))))
    alpha = result.getchannel("A")
    assert result.mode == "RGBA" and alpha.getextrema() == (0, 255)
    # The letters are there, and no box is around them.
    assert alpha.getpixel((21, 31)) == 0
    assert sum(alpha.histogram()[128:]) < 0.2 * alpha.width * alpha.height


@pytest.mark.usefixtures("qapp", "engine")
def test_a_filled_place_of_a_transparent_picture_keeps_its_colour() -> None:
    image = Image.new("RGBA", (420, 90), (0, 0, 0, 0))
    image.paste(draw(mode="RGBA", ground=(200, 220, 240, 255)).crop((5, 5, 415, 85)), (5, 5))
    result = opened(translated(place(data_of(image))))
    assert result.getpixel((19, 34)) == (200, 220, 240, 255) and result.getpixel((1, 1))[3] == 0  # type: ignore[index]


@pytest.mark.usefixtures("qapp", "engine")
def test_a_half_transparent_ground_keeps_its_colour() -> None:
    ground = (0, 90, 160, 110)
    result = opened(translated(place(data_of(draw(mode="RGBA", ground=ground)))))
    assert {result.getpixel(point) for point in ((19, 34), (200, 70), (5, 5))} == {ground}
    # The letters of the old text are gone.
    assert result.getpixel((250, 45)) == ground


@pytest.mark.usefixtures("qapp")
def test_white_letters_on_an_empty_ground_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    image = Image.new("RGBA", (420, 90), (0, 0, 0, 0))
    font = ImageFont.truetype("segoeui.ttf", 28)
    ImageDraw.Draw(image).text((20, 25), WORDS, fill="white", font=font)

    def look(shown: ocr.Picture, _language: Language, **_options: object) -> Recognition:
        pixels = shown.pixels(1)
        # Nothing can be seen on a white page.
        dark = min(pixels.data) < 60 < 200 < max(pixels.data)
        return Recognition("", fragments=(fragment(WORDS),) if dark else ())

    monkeypatch.setattr(ocr, "recognize", look)
    result = opened(translated(place(data_of(image))))
    assert result.getpixel((2, 2))[3] == 0  # type: ignore[index]
    # The new letters are white too.
    colours = [colour for _count, colour in result.getcolors(result.width * result.height) or ()]
    solid = [colour for colour in colours if isinstance(colour, tuple) and colour[3] > 250]
    assert solid and all(min(colour[:3]) > 230 for colour in solid)


@pytest.mark.usefixtures("qapp")
def test_dark_letters_beside_pale_shapes_are_read_on_white(monkeypatch: pytest.MonkeyPatch) -> None:
    image = draw(mode="RGBA", ground=(0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((230, 5, 410, 85), fill=(235, 240, 250, 255))
    seen = []

    def look(shown: ocr.Picture, _language: Language, **_options: object) -> Recognition:
        seen.append(shown.pixels(1).data[0])
        return Recognition("", fragments=(fragment(WORDS),))

    monkeypatch.setattr(ocr, "recognize", look)
    assert read(place(data_of(image))).segments == (WORDS,) and seen == [255]


@pytest.mark.usefixtures("qapp", "engine")
def test_a_border_close_to_the_letters_is_no_ground() -> None:
    fill, border = (250, 240, 200, 255), (200, 0, 0, 255)
    image = Image.new("RGBA", (420, 90), (0, 0, 0, 0))
    box = (14, 29, 230, 64)
    ImageDraw.Draw(image).rectangle(box, fill=fill, outline=border, width=2)
    font = ImageFont.truetype("segoeui.ttf", 28)
    ImageDraw.Draw(image).text((20, 25), WORDS, fill=(*INK, 255), font=font)
    result = opened(translated(place(data_of(image)), "Йди"))
    assert result.getpixel((120, 46)) == fill


@pytest.mark.usefixtures("qapp", "engine")
def test_a_picture_that_cannot_be_drawn_keeps_the_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good, bad = place(data_of(draw()), "good.png"), place(data_of(draw(), "JPEG"), "bad.jpg")
    write = document_pictures._write

    def fail(image: Image.Image, kind: str, options: dict[str, object]) -> bytes:
        if kind == "JPEG":
            raise SystemError
        return write(image, kind, options)

    monkeypatch.setattr(document_pictures, "_write", fail)
    result = TranslatedPictures(read(bad, good), ["Ліворуч", "Ліворуч"])
    assert list(result.files()) == ["good.png"]
    assert result.translated == 1 and result.left == (("others", 1),)


@pytest.mark.usefixtures("qapp", "engine")
def test_notes_that_are_too_long_are_left_out() -> None:
    old = data_of(draw(), "JPEG", exif=b"Exif\0\0" + bytes(60_000))
    # A camera can write them in two parts, which Pillow joins.
    marker = old.index(b"\xff\xe1")
    size = int.from_bytes(old[marker + 2 : marker + 4]) + 2
    twice = old[: marker + size] + old[marker : marker + size] + old[marker + size :]
    result = opened(translated(place(twice)))
    assert result.format == "JPEG" and not result.getexif()


@pytest.mark.usefixtures("qapp", "engine")
def test_a_photo_keeps_its_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    old = place(data_of(draw(), "JPEG", exif=exif))
    assert opened(translated(old)).getexif()[0x0112] == 6
    write, tries = document_pictures._write, []

    def fail_once(image: Image.Image, kind: str, options: dict[str, object]) -> bytes:
        tries.append(1)
        if len(tries) == 1:
            raise ValueError
        return write(image, kind, options)

    monkeypatch.setattr(document_pictures, "_write", fail_once)
    assert opened(translated(old)).getexif()[0x0112] == 6


@pytest.mark.usefixtures("qapp", "engine")
def test_cancelling_stops_the_drawing(monkeypatch: pytest.MonkeyPatch) -> None:
    result, cancel, drawn = (
        TranslatedPictures(read(*[place(data_of(draw()))] * 3), ["Ліворуч"] * 3),
        Event(),
        [],
    )
    monkeypatch.setattr(
        document_pictures, "draw", lambda *_values: drawn.append(cancel.set()) or b""
    )
    assert not result.files(cancel) and len(drawn) == 1


@pytest.mark.usefixtures("qapp")
def test_what_cannot_be_translated_is_left_and_counted(engine: Engine) -> None:
    data = data_of(draw())
    engine.answers = [
        Recognition(""),
        Recognition("", fragments=(fragment("2026"), fragment("a", 300))),
        Recognition("", fragments=(fragment(WORDS),), unsure=True),
        Recognition("", fragments=(fragment(WORDS, doubtful=True),)),
        ocr.OcrTimeoutError(),
        RuntimeError(),
        ocr.OcrUnavailableError(),
        Recognition("", fragments=(fragment("Поверніть ліворуч біля мосту"),)),
        Recognition("", fragments=(fragment(WORDS),)),
    ]
    reading = read(*[place(data)] * 9, place(b"\xff\xd8\xff damaged"))
    assert reading.segments == (WORDS,)
    assert reading.left == {
        "wordless": 2,
        "unsure": 2,
        "slow": 1,
        "others": 2,
        "engine": 1,
        "same": 1,
    }


@pytest.mark.usefixtures("qapp", "engine")
def test_an_answer_that_changes_nothing_keeps_the_picture() -> None:
    result = TranslatedPictures(read(place(data_of(draw()))), [WORDS])
    assert not result.translated and result.left == (("same", 1),) and not result.files()


def _with_emblem() -> bytes:
    image = draw()
    ImageDraw.Draw(image).ellipse((300, 5, 380, 85), fill="#c0392b")
    return data_of(image)


@pytest.mark.usefixtures("qapp", "engine")
@pytest.mark.parametrize(
    ("picture", "logo"),
    [
        (place(data_of(draw()), repeated=True), True),
        (DocumentPicture(["a.png"], lambda: data_of(draw()), 3), True),
        (place(_with_emblem(), height_cm=2.0), True),
        # A large picture is no logo, and a small one without an emblem is a label.
        (place(_with_emblem(), height_cm=6.0), False),
        (place(data_of(draw()), height_cm=2.0), False),
    ],
)
def test_logos_are_left(picture: DocumentPicture, logo: bool) -> None:
    assert dict(read(picture).left) == ({"logos": 1} if logo else {})


@pytest.mark.usefixtures("qapp")
def test_an_emblem_that_was_read_as_a_sign_belongs_to_a_logo(engine: Engine) -> None:
    engine.lines = (fragment("© Nordhafen"),)
    assert dict(read(place(data_of(draw()), height_cm=1.0)).left) == {"logos": 1}
    engine.lines = (fragment("Save & exit"),)
    assert read(place(data_of(draw()), height_cm=1.0)).segments == ("Save & exit",)


@pytest.mark.usefixtures("qapp")
def test_a_long_text_in_a_header_is_no_logo(engine: Engine) -> None:
    engine.lines = (fragment("Please return this form"),)
    assert read(place(data_of(draw()), repeated=True)).segments == ("Please return this form",)


@pytest.mark.usefixtures("qapp")
def test_cyrillic_letters_beside_a_latin_text_are_read_again(engine: Engine) -> None:
    data, mixed = data_of(draw()), Recognition("", fragments=(fragment("Мо swimming"),))  # noqa: RUF001
    text = "The harbour office opens at nine in the morning. " * 3
    engine.answers = [mixed, Recognition("", fragments=(fragment("No swimming"),))]
    assert read(place(data), beside=text).segments == ("No swimming",)
    assert engine.languages == [Language.AUTO, Language.DE]
    # A Latin line with a word of letters that look the same needs no text beside it.
    engine.answers = [mixed, Recognition("", fragments=(fragment("No swimming"),))]
    assert read(place(data)).segments == ("No swimming",)
    # Two real languages in one line are not touched.
    engine.answers = [Recognition("", fragments=(fragment("Вхід Entrance"),))]
    assert read(place(data), beside="Short", target=Language.DE).segments == ("Вхід Entrance",)
    # The small word belongs to the other lines, which another model would lose.
    lines = "Встановіть програми", "Excel і Word"  # noqa: RUF001
    engine.answers = [Recognition("", fragments=tuple(map(fragment, lines)))]
    assert " ".join(read(place(data), target=Language.DE).segments) == " ".join(lines)


def test_cancelling_ends_the_reading(engine: Engine) -> None:
    cancel = Event()
    cancel.set()
    with pytest.raises(ocr.OcrCancelledError):
        read_pictures([place(b"")], Language.EN, Language.UK, cancel, lambda _number, _total: None)
    assert not engine.languages


@pytest.fixture
def server(fake_dlx: FakeDLXFactory) -> Iterator[FakeDLX]:
    with fake_dlx([]) as server:
        yield server


@pytest.fixture
def connected(shell: Shell, server: FakeDLX) -> Iterator[Shell]:
    with DeeplxTranslator(server.url, server.token) as translator:
        shell.set_dlx_connection("DLX", TranslationJob(translator=translator, request_delay=0))
        open_page(shell, "files")
        yield shell


type MakeWord = Callable[..., Path]


@pytest.fixture
def make_word(tmp_path: Path) -> MakeWord:
    def make(name: str = "file.docx", text: str = "Report") -> Path:
        document = Document()
        if text:
            document.add_paragraph(text)
        document.add_picture(BytesIO(data_of(draw())), height=Cm(4))
        document.save(str(tmp_path / name))
        return tmp_path / name

    return make


def _idle(shell: Shell, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not shell.is_busy and not shell.files.queue.running, timeout=10_000)


def _picture(path: Path) -> bytes:
    (part,) = Document(str(path)).part.package.image_parts  # type: ignore[union-attr]
    return part.blob


def test_a_word_file_with_its_picture_is_translated_in_one_request(
    connected: Shell,
    qtbot: QtBot,
    engine: Engine,
    server: FakeDLX,
    make_word: MakeWord,
    tmp_path: Path,
) -> None:
    shell, asked = connected, []
    server.on_request = lambda texts, step: asked.append(texts) or step
    path, first, second = make_word(), tmp_path / "first.docx", tmp_path / "second.docx"
    choose_file_and_wait(shell, qtbot, path)
    tick = item(shell, "file_pictures")
    assert tick.isVisible() and not tick.property("checked")
    assert "images: 1" in shell.files.details

    # Off by default: nothing is read, and the picture stays as it was.
    click(shell, "file_translate")
    _idle(shell, qtbot)
    assert not engine.languages and asked == [["Report"]]
    assert not item(shell, "file_pictures_done").isVisible()
    choose_file(shell, "save_dialog", first)
    _idle(shell, qtbot)
    assert _picture(first) == _picture(path)

    click(shell, "file_pictures")
    engine.held.clear()
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: bool(shell.files.reading))
    assert item(shell, "result_line").property("text") == "Reading the text in images: 0 of 1"
    assert not tick.isEnabled()
    engine.held.set()
    _idle(shell, qtbot)
    assert asked[1:] == [["Report", WORDS]]
    assert file_result(shell) == f"[UK] Report\n\n[UK] {WORDS}"
    assert item(shell, "file_pictures_done").property("text") == "Images translated: 1 of 1."
    choose_file(shell, "save_dialog", second)
    _idle(shell, qtbot)
    assert Document(str(second)).paragraphs[0].text == "[UK] Report"
    assert _picture(second) != _picture(path)
    assert opened(_picture(second)).size == opened(_picture(path)).size


def choose_file_and_wait(shell: Shell, qtbot: QtBot, path: Path) -> None:
    shell.open_files([QUrl.fromLocalFile(str(path))])
    _idle(shell, qtbot)


def test_a_file_with_only_pictures_needs_the_tick(
    connected: Shell, qtbot: QtBot, engine: Engine, make_word: MakeWord
) -> None:
    shell = connected
    choose_file_and_wait(shell, qtbot, make_word(text=""))
    assert item(shell, "file_only_pictures").property("warns")
    assert not item(shell, "file_translate").isEnabled()
    shell.translate()
    assert not shell.is_busy
    click(shell, "file_pictures")
    # A picture without a text gives a finished file with a count.
    engine.answers = [Recognition("")]
    click(shell, "file_translate")
    _idle(shell, qtbot)
    assert item(shell, "file_pictures_done").property("text") == "Images translated: 0 of 1."
    click(shell, "file_pictures_details")
    assert [part["name"] for part in shell.files.pictures_left] == ["images without words"]


def test_the_reading_can_be_cancelled(
    connected: Shell, qtbot: QtBot, engine: Engine, server: FakeDLX, make_word: MakeWord
) -> None:
    shell, asked = connected, []
    server.on_request = lambda texts, step: asked.append(texts) or step
    choose_file_and_wait(shell, qtbot, make_word())
    click(shell, "file_pictures")
    engine.held.clear()
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: bool(engine.languages))
    click(shell, "cancel")
    engine.held.set()
    _idle(shell, qtbot)
    assert not asked and shell.files.progress == "new" and not shell.files.reading


def test_the_queue_reads_the_pictures_of_each_file(
    connected: Shell, qtbot: QtBot, engine: Engine, make_word: MakeWord, tmp_path: Path
) -> None:
    shell, queue = connected, connected.files.queue
    paths = [make_word("one.docx"), make_word("two.docx", "")]
    shell.open_files([QUrl.fromLocalFile(str(path)) for path in paths])
    _idle(shell, qtbot)
    # The second file has nothing but its picture.
    assert [entry.state for entry in queue.entries] == ["waiting", "wordless"]
    click(shell, "list_pictures")
    assert [entry.state for entry in queue.entries] == ["waiting", "waiting"]
    engine.held.clear()
    click(shell, "list_translate")
    qtbot.waitUntil(lambda: queue.entries[0].state == "images")
    engine.held.set()
    _idle(shell, qtbot)
    assert [entry.state for entry in queue.entries] == ["done", "done"]
    folder = tmp_path / "Out"
    folder.mkdir()
    shell.save_all_files(QUrl.fromLocalFile(str(folder)))
    _idle(shell, qtbot)
    for path in paths:
        new = _picture(folder / f"{path.stem}-translated.docx")
        assert new != _picture(path) and opened(new).size == (420, 90)


def test_the_pictures_are_drawn_once(
    connected: Shell,
    qtbot: QtBot,
    engine: Engine,
    make_word: MakeWord,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn, real = [], document_pictures.draw
    monkeypatch.setattr(document_pictures, "draw", lambda *values: drawn.append(1) or real(*values))
    choose_file_and_wait(connected, qtbot, make_word())
    click(connected, "file_pictures")
    click(connected, "file_translate")
    _idle(connected, qtbot)
    # The copy for the next start has the same pictures as the saved file.
    qtbot.waitUntil(lambda: bool(connected.recovery._store.list()))
    copy = _picture(connected.recovery._store.list()[0].content)
    choose_file(connected, "save_dialog", tmp_path / "out.docx")
    _idle(connected, qtbot)
    assert drawn == [1] and _picture(tmp_path / "out.docx") == copy


def test_a_new_tick_offers_the_saved_files_again(
    connected: Shell, qtbot: QtBot, engine: Engine, make_word: MakeWord, tmp_path: Path
) -> None:
    shell, queue = connected, connected.files.queue
    paths = [make_word("one.docx"), make_word("two.docx", "")]
    shell.open_files([QUrl.fromLocalFile(str(path)) for path in paths])
    _idle(shell, qtbot)
    click(shell, "list_translate")
    _idle(shell, qtbot)
    folder = tmp_path / "Out"
    folder.mkdir()
    shell.save_all_files(QUrl.fromLocalFile(str(folder)))
    _idle(shell, qtbot)
    first = queue.entries[0]
    assert first.state == "saved" and not queue.describe(first)["outdated"]
    click(shell, "list_pictures")
    assert queue.describe(first)["outdated"]
    shell.translate_again(first.key)
    _idle(shell, qtbot)
    assert [entry.state for entry in queue.entries] == ["done", "done"]
    assert "images: 1 of 1" in str(queue.describe(first)["details"])
    # Without the tick a file with nothing but images cannot wait.
    click(shell, "list_pictures")
    queue.entries[1].state = "cancelled"
    queue.wait_again(queue.entries[1].key)
    assert queue.entries[1].state == "wordless"


def test_the_reasons_of_a_listed_file_can_be_read(
    connected: Shell, qtbot: QtBot, engine: Engine, make_word: MakeWord
) -> None:
    shell = connected
    engine.answers = [Recognition("")]
    paths = [make_word("one.docx"), make_word("two.docx")]
    shell.open_files([QUrl.fromLocalFile(str(path)) for path in paths])
    _idle(shell, qtbot)
    click(shell, "list_pictures")
    click(shell, "list_translate")
    _idle(shell, qtbot)
    assert [shell.files.queue.describe(entry)["kept"] for entry in shell.files.queue.entries] == [
        True,
        False,
    ]
    shell.show_listed_left(shell.files.queue.entries[0].key)
    assert [part["name"] for part in shell.left_parts] == ["images without words"]
    click(shell, "left_close")
    assert not shell.left_shown


def test_a_scan_is_saved_as_pdf_with_translated_pages(
    connected: Shell, qtbot: QtBot, engine: Engine, tmp_path: Path
) -> None:
    shell, path = connected, tmp_path / "scan.pdf"
    pages = [draw(), draw("Another page")]
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:])
    choose_file_and_wait(shell, qtbot, path)
    assert shell.files.only_pictures and shell.files.formats[0]["code"] == ".pdf"
    assert not item(shell, "file_translate").isEnabled()
    click(shell, "file_pictures")
    click(shell, "file_translate")
    _idle(shell, qtbot)
    assert item(shell, "file_pictures_done").property("text") == "Images translated: 2 of 2."
    assert not item(shell, "file_pdf").isVisible()
    choose_file(shell, "save_dialog", tmp_path / "new.pdf")
    _idle(shell, qtbot)
    new = (tmp_path / "new.pdf").read_bytes()
    assert new.startswith(path.read_bytes()) and len(new) > len(path.read_bytes())


def test_a_pdf_with_text_offers_both_formats(
    connected: Shell, qtbot: QtBot, engine: Engine, tmp_path: Path
) -> None:
    shell, path = connected, tmp_path / "page.pdf"
    ground = b"q 300 0 0 80 50 200 cm /I Do Q BT /T 12 Tf 50 150 Td (A line of the page) Tj ET"
    path.write_bytes(make_pdf(ground))
    choose_file_and_wait(shell, qtbot, path)
    note = item(shell, "file_pdf")
    assert "DOCX or TXT" in note.property("text")
    click(shell, "file_pictures")
    assert "with translated images" in note.property("text")
    click(shell, "file_translate")
    _idle(shell, qtbot)
    assert [entry["name"] for entry in shell.files.formats] == [
        "DOCX · Word document",
        "PDF · only the images",
        "TXT · only the text",
    ]
    assert shell.files.format == ".docx" and "in their order" in note.property("text")
    shell.files.choose_format(".pdf")
    assert note.property("warns") and "only the images" in note.property("text")
    choose_file(shell, "save_dialog", tmp_path / "new.pdf")
    _idle(shell, qtbot)
    assert (tmp_path / "new.pdf").read_bytes().startswith(path.read_bytes())
    choose_file(shell, "save_dialog", tmp_path / "new.docx")
    _idle(shell, qtbot)
    document = Document(str(tmp_path / "new.docx"))
    assert len(document.inline_shapes) == 1
    assert document.paragraphs[-1].text == "[UK] A line of the page"
    # Without the tick there is nothing that a PDF could show.
    click(shell, "file_pictures")
    click(shell, "file_translate")
    _idle(shell, qtbot)
    assert [entry["code"] for entry in shell.files.formats] == [".docx", ".txt"]
    assert shell.files.format == ".docx"


def test_a_locked_pdf_says_that_its_images_stay(
    connected: Shell, qtbot: QtBot, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell, path = connected, tmp_path / "locked.pdf"
    path.write_bytes(
        make_pdf(b"q 300 0 0 80 50 200 cm /I Do Q BT /T 12 Tf 50 150 Td (A line of the page) Tj ET")
    )
    monkeypatch.setattr(_Update, "objects", lambda _update: {})
    choose_file_and_wait(shell, qtbot, path)
    click(shell, "file_pictures")
    click(shell, "file_translate")
    _idle(shell, qtbot)
    assert not engine.languages
    assert item(shell, "file_pictures_done").property("text") == "Images translated: 0 of 1."
    assert [part["name"] for part in shell.files.pictures_left] == ["other images"]
    # A PDF without a change is not worth a file, and the DOCX still has the image.
    assert [entry["code"] for entry in shell.files.formats] == [".docx", ".txt"]
    choose_file(shell, "save_dialog", tmp_path / "new.docx")
    _idle(shell, qtbot)
    assert len(Document(str(tmp_path / "new.docx")).inline_shapes) == 1


@pytest.mark.parametrize("several", [False, True])
def test_an_exit_during_the_reading_ends_the_app(
    connected: Shell, qtbot: QtBot, engine: Engine, make_word: MakeWord, several: bool
) -> None:
    shell = connected
    names = ["one.docx", "two.docx"] if several else ["one.docx"]
    shell.open_files([QUrl.fromLocalFile(str(make_word(name))) for name in names])
    _idle(shell, qtbot)
    click(shell, "list_pictures" if several else "file_pictures")
    engine.held.clear()
    click(shell, "list_translate" if several else "file_translate")
    qtbot.waitUntil(lambda: bool(engine.languages))
    shell.exit_application()
    engine.held.set()
    # Nothing was translated yet, so there is nothing to ask about.
    qtbot.waitUntil(lambda: shell.is_closed)
    assert len(engine.languages) == 1 and not shell.question
