"""Find the pictures of Office documents and put new bytes in their places (ADR-088)."""

from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import lxml.etree as etree
import pytest
from docx import Document
from docx.shared import Cm
from PIL import Image
from tests.conftest import FIXTURES_DIR

from dlx_tray.fileio.office import OfficePackage
from dlx_tray.fileio.pictures import DocumentPictures, find_pictures, picture_kind
from dlx_tray.fileio.translation import EmptyFileError, SourceFile

SVG = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"


def picture(kind: str = "PNG", colour: str = "red", frames: int = 1) -> bytes:
    stream = BytesIO()
    others = [Image.new("RGB", (40, 20), shade) for shade in ("blue", "green")[: frames - 1]]
    options = {"save_all": True, "append_images": others} if others else {}
    Image.new("RGB", (40, 20), colour).save(stream, kind, **options)
    return stream.getvalue()


def word(folder: Path, *bodies: bytes, header: bytes = b"", text: str = "Text") -> Path:
    document = Document()
    if text:
        document.add_paragraph(text)
    for data in bodies:
        document.add_picture(BytesIO(data), height=Cm(4))
    if header:
        run = document.sections[0].header.paragraphs[0].add_run()
        run.add_picture(BytesIO(header), height=Cm(1))
    path = folder / "file.docx"
    document.save(str(path))
    return path


def found(path: Path) -> DocumentPictures:
    return find_pictures(OfficePackage(path.read_bytes()))


def replaced(path: Path, parts: dict[str, bytes]) -> Path:
    """Write other bytes into parts of a package."""
    result = path.with_stem("changed")
    with ZipFile(path) as source, ZipFile(result, "w", ZIP_DEFLATED) as copy:
        for info in source.infolist():
            copy.writestr(info, parts.get(info.filename, source.read(info)))
    return result


def media(path: Path) -> dict[str, bytes]:
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist() if "/media/" in name}


def test_the_pictures_of_a_word_file_are_counted_once(tmp_path: Path) -> None:
    chart, logo = picture(), picture(colour="blue")
    pictures = found(word(tmp_path, chart, chart, header=logo)).pictures
    assert [(item.data, item.uses, item.repeated) for item in pictures] == [
        (chart, 2, False),
        (logo, 1, True),
    ]
    assert pictures[0].height_cm == pytest.approx(4, abs=0.01)
    assert pictures[1].height_cm == pytest.approx(1, abs=0.01)


def test_a_picture_of_the_header_that_also_stands_in_the_text(tmp_path: Path) -> None:
    logo = picture()
    (item,) = found(word(tmp_path, logo, header=logo)).pictures
    assert item.uses == 2 and not item.repeated and item.height_cm == pytest.approx(4, abs=0.01)


@pytest.mark.parametrize("name", ["harbor_plan.pptx", "garden.xlsx"])
def test_the_pictures_of_slides_and_sheets(name: str) -> None:
    result = found(FIXTURES_DIR / name)
    assert [item.uses for item in result.pictures] == [1] and result.total == 1


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (picture("JPEG"), "jpg"),
        (picture("GIF"), "gif"),
        (picture("GIF", frames=3), "animation"),
        (picture("PNG", frames=3), "animation"),
        (picture("BMP"), "bmp"),
        (picture("TIFF"), "tif"),
        (b'<?xml version="1.0"?><svg/>', "vector"),
        (b"\xd7\xcd\xc6\x9a" + bytes(40), "vector"),
        (b"\1\0\0\0" + bytes(36) + b" EMF", "vector"),
        (b"no picture", ""),
    ],
)
def test_the_kind_comes_from_the_bytes(tmp_path: Path, data: bytes, kind: str) -> None:
    assert picture_kind(data) == kind
    path = word(tmp_path, picture())
    result = found(replaced(path, dict.fromkeys(media(path), data)))
    reason = {"animation": "animations", "vector": "vectors", "": "unreadable"}.get(kind)
    assert dict(result.left) == ({reason: 1} if reason else {})
    assert len(result.pictures) == (not reason)


def test_word_would_show_the_svg_beside_the_pixels(tmp_path: Path) -> None:
    path = word(tmp_path, picture())
    with ZipFile(path) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    (blip,) = root.iter("{*}blip")
    etree.SubElement(etree.SubElement(blip, "extLst"), f"{{{SVG}}}svgBlip")
    result = found(replaced(path, {"word/document.xml": etree.tostring(root)}))
    assert not result.pictures and dict(result.left) == {"vectors": 1}


def _others(path: Path, changed: Sequence[str]) -> dict[str, bytes]:
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist() if name not in changed}


@pytest.mark.parametrize("name", ["harbor_plan.pptx", "garden.xlsx"])
def test_only_the_bytes_of_the_picture_change(tmp_path: Path, name: str) -> None:
    path, result = FIXTURES_DIR / name, tmp_path / name
    source = SourceFile.read(path)
    (item,) = source.pictures
    new = picture(colour="green")
    source.save(result, source.segments, pictures=dict.fromkeys(item.names, new))
    assert media(result) == dict.fromkeys(item.names, new)
    assert _others(result, item.names) == _others(path, item.names)


def test_word_keeps_the_places_with_new_pictures_and_new_text(tmp_path: Path) -> None:
    path, result = word(tmp_path, picture(), header=picture(colour="blue")), tmp_path / "new.docx"
    source = SourceFile.read(path)
    new = picture(colour="green")
    source.save(result, ("Текст",), pictures=dict.fromkeys(source.pictures[0].names, new))
    assert sorted(media(result).values()) == sorted([new, picture(colour="blue")])
    document = Document(str(result))
    assert document.paragraphs[0].text == "Текст"
    assert document.inline_shapes[0].height == Cm(4)
    # Without them the file is the same as before.
    source.save(result, ("Текст",))
    assert media(result) == media(path)


def test_a_file_with_nothing_but_pictures_can_be_opened(tmp_path: Path) -> None:
    source = SourceFile.read(word(tmp_path, picture(), text=""))
    assert not source.segments and source.picture_count == 1
    with pytest.raises(EmptyFileError):
        SourceFile.read(word(tmp_path, text=""))


def test_damaged_relations_keep_the_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_package: OfficePackage) -> DocumentPictures:
        raise etree.XMLSyntaxError("", 0, 0, 0)

    monkeypatch.setattr("dlx_tray.fileio.pictures.find_pictures", fail)
    source = SourceFile.read(word(tmp_path, picture()))
    assert source.segments == ("Text",) and not source.picture_count
