"""Read the pictures of a PDF and append new ones to its bytes (ADR-088)."""

import re
from collections.abc import Callable, Sequence
from io import BytesIO
from pathlib import Path
from time import perf_counter

import pdfplumber
import pypdfium2 as pdfium
import pytest
from docx import Document
from PIL import Image, ImageChops, ImageDraw
from tests.conftest import FIXTURES_DIR
from tests.fakes.pdf_files import BLUE, RED, make_image, make_pdf, make_stream, marked

from dlx_tray.fileio.pdf_io import NoTextLayerError, PdfParagraph
from dlx_tray.fileio.pdf_pictures import PdfPackage, PlacedPicture, pictures_between
from dlx_tray.fileio.translation import SourceFile

SHOWN = b"q 300 0 0 80 50 200 cm /I Do Q"
WORDS = b" BT /T 12 Tf 50 150 Td (A line of the page) Tj ET"


def render(data: bytes, page: int = 0) -> Image.Image:
    with pdfium.PdfDocument(data) as document:
        return document[page].render(scale=1).to_pil().convert("RGB")


def text_of(data: bytes) -> str:
    with pdfium.PdfDocument(data) as document:
        return document[0].get_textpage().get_text_bounded()


def png(image: Image.Image) -> bytes:
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def opened(data: bytes) -> Image.Image:
    image = Image.open(BytesIO(data))
    image.load()
    return image


def replaced(data: bytes, new: Image.Image, folder: Path) -> bytes:
    package = PdfPackage(data)
    (picture,) = package.find().pictures
    package.write(folder / "new.pdf", {picture.names[0]: png(new)})
    return (folder / "new.pdf").read_bytes()


@pytest.mark.parametrize("streams", [False, True])
@pytest.mark.parametrize(
    ("content", "places"),
    [
        (SHOWN, [(55, 25)]),
        (SHOWN + b" q 150 0 0 40 50 50 cm /I Do Q", [(55, 25), (55, 215)]),
        # In a form, which PDFium itself could not write again.
        (b"/F Do", [(55, 125)]),
        (SHOWN + b" /F Do", [(55, 25), (55, 125)]),
    ],
)
def test_the_new_picture_is_appended_and_every_old_byte_stays(
    tmp_path: Path, content: bytes, places: Sequence[tuple[int, int]], streams: bool
) -> None:
    old = make_pdf(content + WORDS, streams=streams)
    new = replaced(old, marked(mark=BLUE), tmp_path)
    assert new.startswith(old) and text_of(new) == text_of(old) != ""
    before, after = render(old), render(new)
    assert all(before.getpixel(place) == RED for place in places)
    assert all(after.getpixel(place) == BLUE for place in places)
    # A second change goes on from the first one.
    again = replaced(new, marked(mark=RED), tmp_path)
    assert ImageChops.difference(render(again), before).getbbox() is None


@pytest.mark.parametrize(
    ("matrix", "page"),
    [
        (b"300 0 0 80 50 100", b""),
        (b"300 0 0 -80 50 200", b""),
        (b"-300 0 0 80 350 100", b""),
        (b"-300 0 0 -80 350 200", b""),
        (b"0 240 -80 0 200 20", b""),
        (b"0 -240 80 0 200 270", b""),
        (b"0 240 80 0 200 20", b""),
        (b"0 -240 -80 0 200 270", b""),
        (b"0 240 -80 0 200 20", b"/Rotate 90"),
        (b"300 0 0 80 50 100", b"/Rotate 180"),
        (b"0 -240 80 0 200 270", b"/Rotate 270"),
    ],
)
def test_a_turned_picture_is_read_upright(tmp_path: Path, matrix: bytes, page: bytes) -> None:
    old = make_pdf(b"q %s cm /I Do Q" % matrix, page=page)
    package = PdfPackage(old)
    (picture,) = package.find().pictures
    seen = opened(picture.read())
    # What a reader sees on the page.
    shown = render(old)
    box = ImageChops.difference(shown, Image.new("RGB", shown.size, "white")).getbbox()
    assert box is not None
    mark = seen.convert("RGB").point([255 * (value < 128) for value in range(256)] * 3)
    corner = mark.getchannel("G").getbbox()
    assert corner is not None
    wide = (box[2] - box[0]) > (box[3] - box[1])
    assert (corner[2] - corner[0] > corner[3] - corner[1]) == wide
    new = replaced(old, seen, tmp_path)
    assert ImageChops.difference(render(new), shown).getbbox() is None


def test_a_mask_keeps_the_page_behind_the_picture(tmp_path: Path) -> None:
    ground = b"0 0.5 0 rg 0 0 400 300 re f "
    old = make_pdf(ground + SHOWN, image=make_image(marked(), b"/SMask 8 0 R"))
    (picture,) = PdfPackage(old).find().pictures
    seen = opened(picture.read())
    lowest, highest = seen.getchannel("A").getextrema()
    assert seen.mode == "RGBA" and lowest < 10 and highest > 245  # type: ignore[operator]
    empty = Image.new("RGBA", seen.size, (0, 0, 0, 0))
    ImageDraw.Draw(empty).rectangle((0, 0, 20, 20), fill=(*BLUE, 255))
    after = render(replaced(old, empty, tmp_path))
    assert after.getpixel((55, 25)) == BLUE and after.getpixel((300, 60)) == (0, 128, 0)


@pytest.mark.parametrize("kind", ["1", "L", "RGB"])
def test_a_scan_keeps_its_colours_and_stays_small(tmp_path: Path, kind: str) -> None:
    page = Image.new("L", (1700, 2200), 255)
    pen = ImageDraw.Draw(page)
    for row in range(40):
        pen.text((150, 100 + 50 * row), "A line of the scanned page " * 3, fill=0, font_size=30)
    path = tmp_path / "scan.pdf"
    page.convert(kind).save(path, "PDF", resolution=200, **({} if kind == "1" else {"quality": 85}))
    old = path.read_bytes()
    package = PdfPackage(old)
    (picture,) = package.find().pictures
    seen = opened(picture.read())
    assert seen.size == page.size and seen.mode == kind and picture.lossy == (kind != "1")
    assert picture.height_cm == pytest.approx(27.9, abs=0.1)
    package.write(tmp_path / "new.pdf", {picture.names[0]: picture.read()})
    new = (tmp_path / "new.pdf").read_bytes()
    # The old picture stays in the file too.
    assert len(new) < 2.6 * len(old)
    difference = ImageChops.difference(render(new), render(old)).convert("L")
    assert difference.point([255 * (value > 40) for value in range(256)]).getbbox() is None


def test_the_same_picture_on_two_pages_is_repeated(tmp_path: Path) -> None:
    path, image = tmp_path / "two.pdf", marked((400, 200))
    image.save(path, "PDF", save_all=True, append_images=[image, marked((400, 200), BLUE)])
    pictures = PdfPackage(path.read_bytes()).find().pictures
    assert [(item.uses, item.repeated) for item in pictures] == [(2, True), (1, False)]


def test_small_marks_are_no_pictures() -> None:
    small = make_pdf(SHOWN, image=make_image(marked((12, 12))))
    found = PdfPackage(small).find()
    assert not found.pictures and not found.left


def test_an_empty_change_gives_the_same_file(tmp_path: Path) -> None:
    old = make_pdf(SHOWN)
    package = PdfPackage(old)
    package.find()
    package.write(tmp_path / "same.pdf", {})
    assert (tmp_path / "same.pdf").read_bytes() == old


def placed(name: str, page: int, top: float, **values: float) -> PlacedPicture:
    size = {"bottom": top + 50, "left": 50.0, "right": 250.0, "share": 0.1} | values
    return PlacedPicture(name, page, top, **size)


def test_pictures_stand_in_the_order_of_the_pages() -> None:
    texts = [
        PdfParagraph(str(n), page, top) for n, page, top in [(0, 0, 50), (1, 0, 400), (2, 1, 90)]
    ]
    logos = [placed("logo", page, 10) for page in range(3)]
    places = [
        placed("last", 2, 700),
        placed("second", 0, 300),
        *logos,
        placed("mark", 0, 60, bottom=70, right=60),
        # The paper of a scan with a hidden text, and a scan without one.
        placed("paper", 1, 0, share=0.98),
        placed("scan", 2, 0, share=0.98),
    ]
    order = pictures_between(texts, places)
    assert {number: [name for name, _width in items] for number, items in order.items()} == {
        0: ["logo"],
        1: ["second"],
        3: ["scan", "last"],
    }
    assert order[1][0][1] == pytest.approx(7.06, abs=0.01)


def test_a_scan_can_be_opened_and_saved_as_pdf(tmp_path: Path) -> None:
    source = SourceFile.read(FIXTURES_DIR / "scanned_field_notes.pdf")
    assert not source.segments and source.picture_count == 1
    assert source.suffixes(with_pictures=True) == source.output_suffixes == (".pdf",)
    path = tmp_path / "empty.pdf"
    path.write_bytes(make_pdf(b""))
    with pytest.raises(NoTextLayerError):
        SourceFile.read(path)


def test_the_word_file_of_a_pdf_has_its_pictures(tmp_path: Path) -> None:
    path = tmp_path / "page.pdf"
    path.write_bytes(make_pdf(SHOWN + WORDS))
    source = SourceFile.read(path)
    assert source.output_suffixes == (".docx", ".txt")
    assert source.suffixes(with_pictures=True) == (".docx", ".pdf", ".txt")
    name = source.pictures[0].names[0]
    new = png(marked(mark=BLUE))
    source.save(tmp_path / "with.docx", ("Рядок",), pictures={name: new})
    document = Document(str(tmp_path / "with.docx"))
    assert [paragraph.text for paragraph in document.paragraphs] == ["", "Рядок"]
    (shape,) = document.inline_shapes
    assert shape.width.cm == pytest.approx(10.6, abs=0.1)
    # A picture without a translation stands there too, and none without the tick.
    source.save(tmp_path / "old.docx", ("Рядок",), pictures={})
    source.save(tmp_path / "none.docx", ("Рядок",))
    shapes = [len(Document(str(tmp_path / f"{n}.docx")).inline_shapes) for n in ("old", "none")]
    assert shapes == [1, 0]
    with pytest.raises(ValueError, match="Invalid"):
        source.save(tmp_path / "none.pdf", ("Рядок",))
    source.save(tmp_path / "new.pdf", ("Рядок",), pictures={name: new})
    assert render((tmp_path / "new.pdf").read_bytes()).getpixel((55, 25)) == BLUE


def unchanged(data: bytes, folder: Path) -> tuple[Image.Image, Image.Image]:
    """The page before and after every picture was replaced by itself."""
    package = PdfPackage(data)
    pictures = package.find().pictures
    assert pictures
    package.write(folder / "same.pdf", {item.names[0]: item.read() for item in pictures})
    new = (folder / "same.pdf").read_bytes()
    assert len(new) > len(data)
    return render(data), render(new)


def is_same(before: Image.Image, after: Image.Image, near: int = 60) -> bool:
    difference = ImageChops.difference(before, after).convert("L")
    return difference.point([255 * (value > near) for value in range(256)]).getbbox() is None


MASKED = make_image(marked(), b"/SMask 8 0 R")


@pytest.mark.parametrize("image", [b"", MASKED])
@pytest.mark.parametrize(
    "matrix",
    [
        b"260 150 -40 69 60 60",
        b"300 10 -3 80 50 100",
        b"300 0 30 80 40 100",
        b"0 240 -80 0 200 20",
        b"-300 0 0 80 350 100",
    ],
)
def test_a_turned_or_skewed_picture_keeps_its_look(
    tmp_path: Path, matrix: bytes, image: bytes
) -> None:
    shown = b"0 0.5 0 rg 0 0 400 300 re f q %s cm /I Do Q" % matrix
    assert is_same(*unchanged(make_pdf(shown, image=image), tmp_path))
    in_form = make_pdf(b"0 0.5 0 rg 0 0 400 300 re f /F Do", image=image, form=shown)
    assert is_same(*unchanged(in_form, tmp_path))


def test_the_same_pixels_with_another_mask_are_another_picture(tmp_path: Path) -> None:
    """The layers of some scans are black, and only their masks have the words."""
    black = Image.new("RGB", (120, 40))
    masks = [Image.new("L", (120, 40)) for _ in range(2)]
    for number, mask in enumerate(masks):
        ImageDraw.Draw(mask).rectangle((60 * number, 0, 60 * number + 40, 39), fill=255)
    old = make_pdf(
        SHOWN + b" q 300 0 0 80 50 50 cm /J Do Q",
        image=make_image(black, b"/SMask 10 0 R"),
        more=[make_image(black, b"/SMask 11 0 R"), make_image(masks[0]), make_image(masks[1])],
    )
    found = PdfPackage(old).find()
    assert [item.uses for item in found.pictures] == [1, 1] and not found.left
    before, after = unchanged(old, tmp_path)
    assert is_same(before, after)
    assert after.getpixel((60, 40)) == (0, 0, 0) != after.getpixel((60, 200))


def _wrong_start(data: bytes) -> bytes:
    head, _, _ = data.rpartition(b"startxref")
    return head + b"startxref\n7\n%%EOF"


DAMAGES: dict[str, Callable[[bytes], bytes]] = {
    "start": _wrong_start,
    "before": lambda data: b"\n\njunk\n" + data,
    "no end": lambda data: data.replace(b"%%EOF", b""),
    "page after": lambda data: data + b"\0\0\0<html></html>",
    "sign after": lambda data: data + b"\n\x1a",
    "one line": lambda data: re.sub(rb"startxref\s+(\d+)\s+", rb"startxref \1 ", data),
    "information": lambda data: data.replace(b"/Root 1 0 R", b"/Root 1 0 R/Info<</Title(A)>>"),
}


@pytest.mark.parametrize(
    ("name", "streams"),
    [
        *((name, False) for name in DAMAGES),
        # The library that reads the text cannot repair the others.
        *((name, True) for name in ("no end", "page after", "information")),
    ],
)
def test_a_damaged_file_gets_its_pictures_too(tmp_path: Path, name: str, streams: bool) -> None:
    old = DAMAGES[name](make_pdf(SHOWN + WORDS, streams=streams))
    package = PdfPackage(old)
    found = package.find()
    assert not found.left
    package.write(tmp_path / "new.pdf", {found.pictures[0].names[0]: png(marked(mark=BLUE))})
    new = (tmp_path / "new.pdf").read_bytes()
    assert new.startswith(old) and render(new).getpixel((55, 25)) == BLUE
    assert text_of(new) == text_of(old)
    # Another reader finds the new picture too.
    with pdfplumber.open(BytesIO(new)) as document:
        assert document.pages[0].extract_text() == "A line of the page"
        (image,) = document.pages[0].images
        assert image["stream"].get_data()[:3] == bytes(BLUE)


def test_a_picture_that_cannot_be_found_again_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_update: object) -> dict[int, tuple[bytes, str]]:
        raise ValueError

    monkeypatch.setattr("dlx_tray.fileio.pdf_pictures._Update.objects", fail)
    package = PdfPackage(make_pdf(SHOWN))
    found = package.find()
    assert not found.pictures and found.left == {"others": 1}
    # It can still be shown somewhere else, but not be replaced.
    name = found.places[0].name
    assert opened(package.read_small(name)).size == (120, 40)
    with pytest.raises(ValueError, match="cannot be replaced"):
        package.write(tmp_path / "new.pdf", {name: png(marked())})


@pytest.mark.parametrize(
    ("page", "matrices"),
    [
        (b"", (b"150 0 0 40 50 200", b"150 0 0 40 50 60")),
        # The reader sees them in this order after the turn.
        (b"/Rotate 90", (b"0 150 -40 0 100 50", b"0 150 -40 0 300 50")),
        (b"/Rotate 180", (b"-150 0 0 -40 350 60", b"-150 0 0 -40 350 200")),
        (b"/CropBox[0 50 400 290]", (b"150 0 0 40 50 200", b"150 0 0 40 50 60")),
    ],
)
def test_the_order_follows_what_a_reader_sees(
    tmp_path: Path, page: bytes, matrices: tuple[bytes, bytes]
) -> None:
    content = b" ".join(
        b"q %s cm /%s Do Q" % (matrix, name)
        for matrix, name in zip(matrices, (b"I", b"J"), strict=True)
    )
    found = PdfPackage(make_pdf(content, page=page, more=[make_image(marked(mark=BLUE))])).find()
    first, second = found.places
    assert first.top < first.bottom <= second.top < second.bottom
    assert first.right - first.left == pytest.approx(150)
    assert first.bottom - first.top == pytest.approx(40)
    # The place agrees with the one of the text.
    data = make_pdf(content, page=page, more=[make_image(marked(mark=BLUE))])
    with pdfplumber.open(BytesIO(data)) as document:
        seen = sorted(image["top"] for image in document.pages[0].images)
    assert seen == pytest.approx([first.top, second.top])


def test_photos_stay_small_in_the_word_file_and_a_bad_one_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = Image.effect_noise((600, 400), 80).convert("RGB")
    stream = BytesIO()
    photo.save(stream, "JPEG", quality=85)
    head = b"/Type/XObject/Subtype/Image/Width 600/Height 400/BitsPerComponent 8"
    image = make_stream(head + b"/ColorSpace/DeviceRGB/Filter/DCTDecode", stream.getvalue())
    path = tmp_path / "photo.pdf"
    path.write_bytes(make_pdf(SHOWN + WORDS, image=image))
    source = SourceFile.read(path)
    source.save(tmp_path / "new.docx", ("Рядок",), pictures={})
    assert (tmp_path / "new.docx").stat().st_size < 2 * path.stat().st_size + 40_000

    def fail(_package: PdfPackage, _name: str) -> bytes:
        raise pdfium.PdfiumError("broken")

    monkeypatch.setattr(PdfPackage, "read_small", fail)
    source.save(tmp_path / "text.docx", ("Рядок",), pictures={})
    assert not Document(str(tmp_path / "text.docx")).inline_shapes


def test_a_hidden_layer_stays_hidden(tmp_path: Path) -> None:
    old = make_pdf(SHOWN, image=make_image(marked(), b"/OC 7 0 R/Interpolate true"))
    new = replaced(old, marked(mark=BLUE), tmp_path)[len(old) :]
    assert b"/OC 7 0 R" in new and b"/Interpolate true" in new


@pytest.mark.parametrize(
    "box",
    [b"/MediaBox[0 500 400 800]", b"/MediaBox[-50 0 350 300]", b"/MediaBox[0 0 400 842]", b""],
)
@pytest.mark.parametrize("turn", [b"", b"/Rotate 90", b"/Rotate 270"])
def test_the_place_is_the_one_of_the_text(tmp_path: Path, box: bytes, turn: bytes) -> None:
    # Without a box of its own the page has the one of all pages.
    pages = b"" if box else b"/MediaBox[0 0 595 842]"
    data = make_pdf(b"q 150 0 0 40 50 600 cm /I Do Q", page=turn, box=box, pages=pages)
    (place,) = PdfPackage(data).find().places
    with pdfplumber.open(BytesIO(data)) as document:
        (image,) = document.pages[0].images
    seen = [image[name] for name in ("top", "bottom", "x0", "x1")]
    assert [place.top, place.bottom, place.left, place.right] == pytest.approx(seen, abs=0.01)


def test_a_pale_picture_does_not_get_paler(tmp_path: Path) -> None:
    pale = b"/GS<</CA 0.5/ca 0.5>>"
    data = make_pdf(b"0 1 0 rg 0 0 400 300 re f /GS gs " + SHOWN)
    data = data.replace(b"/Resources<<", b"/Resources<</ExtGState<<%s>>" % pale)
    assert is_same(*unchanged(data, tmp_path), near=6)


def test_a_file_with_lost_objects_keeps_its_pictures() -> None:
    old = _wrong_start(make_pdf(SHOWN + WORDS)).replace(b"endobj\n4 0 obj", b"endobj 4 0 obj")
    found = PdfPackage(old).find()
    assert not found.pictures and found.left == {"others": 1}


def test_equal_pictures_of_joined_files_are_one(tmp_path: Path) -> None:
    space = b"[/ICCBased %d 0 R]"
    profile = make_stream(b"/N 3/Alternate/DeviceRGB", b"the same profile")
    old = make_pdf(
        SHOWN + b" q 300 0 0 80 50 50 cm /J Do Q",
        image=make_image(marked()).replace(b"/DeviceRGB", space % 10),
        more=[make_image(marked()).replace(b"/DeviceRGB", space % 11), profile, profile],
    )
    (picture,) = PdfPackage(old).find().pictures
    assert picture.uses == 2
    new = replaced(old, marked(mark=BLUE), tmp_path)
    assert [render(new).getpixel((60, row)) for row in (25, 175)] == [BLUE, BLUE]


def test_performance_with_layers_on_many_pages(tmp_path: Path) -> None:
    """The layers of a scan have the same bytes, and nobody may wait for them at the opening."""
    black = Image.new("RGB", (120, 40))
    data = make_pdf(
        SHOWN + b" q 300 0 0 80 50 50 cm /J Do Q",
        image=make_image(black, b"/SMask 8 0 R"),
        more=[make_image(black)],
    )
    with pdfium.PdfDocument.new() as many, pdfium.PdfDocument(data) as one:
        for _ in range(150):
            many.import_pages(one)
        many.save(tmp_path / "many.pdf")
    package = PdfPackage((tmp_path / "many.pdf").read_bytes())
    started = perf_counter()
    found = package.find()
    assert perf_counter() - started < 2
    assert len(found.places) == 300
    for picture in found.pictures[:2]:
        assert opened(picture.read()).size[0] == 120
