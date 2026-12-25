"""Find the pictures of Office documents and put new bytes in their places (ADR-088)."""

from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from time import perf_counter
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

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
    assert [(item.read(), item.uses, item.repeated) for item in pictures] == [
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
    reason = {"animation": "animations", "vector": "vectors", "": "others"}.get(kind)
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


def test_a_damaged_part_keeps_the_text_and_the_other_pictures(tmp_path: Path) -> None:
    path = word(tmp_path, picture(), header=picture(colour="blue"))
    broken = replaced(path, {"word/footnotes.xml": b"<", "word/header1.xml": b"<"})
    (item,) = found(broken).pictures
    assert item.read() == picture()


CHOICE = """<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">
<mc:Choice Requires="{name}">{choice}</mc:Choice><mc:Fallback>{shape}</mc:Fallback>
</mc:AlternateContent>"""


@pytest.mark.parametrize(
    ("name", "both", "uses"), [("a14", False, 0), ("a14", True, 1), ("v", False, 1)]
)
def test_the_copy_for_old_programs_is_not_shown(
    tmp_path: Path, name: str, both: bool, uses: int
) -> None:
    """An equation of PowerPoint has a picture that only old versions show."""
    slide = "ppt/slides/slide2.xml"
    source = FIXTURES_DIR / "harbor_plan.pptx"
    text = OfficePackage(source.read_bytes()).read(slide).decode()
    start, end = text.index("<p:pic>"), text.index("</p:pic>") + len("</p:pic>")
    shape = text[start:end]
    around = CHOICE.format(name=name, choice=shape if both else "", shape=shape)
    path = tmp_path / "deck.pptx"
    path.write_bytes(source.read_bytes())
    result = found(replaced(path, {slide: (text[:start] + around + text[end:]).encode()}))
    assert [item.uses for item in result.pictures] == ([uses] if uses else [])


def test_a_group_changes_the_size_of_its_picture(tmp_path: Path) -> None:
    slide = "ppt/slides/slide2.xml"
    source = FIXTURES_DIR / "harbor_plan.pptx"
    text = OfficePackage(source.read_bytes()).read(slide).decode()
    (alone,) = found(source).pictures
    group = (
        '<p:grpSp><p:grpSpPr><a:xfrm><a:ext cx="100" cy="500"/><a:chExt cx="10" cy="50"/>'
        "</a:xfrm></p:grpSpPr>"
    )
    start, end = text.index("<p:pic>"), text.index("</p:pic>") + len("</p:pic>")
    changed = text[:start] + group + text[start:end] + "</p:grpSp>" + text[end:]
    path = tmp_path / "deck.pptx"
    path.write_bytes(source.read_bytes())
    (item,) = found(replaced(path, {slide: changed.encode()})).pictures
    assert alone.height_cm is not None
    assert item.height_cm == pytest.approx(10 * alone.height_cm)


def test_pictures_in_cells_and_behind_a_sheet_are_counted(tmp_path: Path) -> None:
    source = FIXTURES_DIR / "garden.xlsx"
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = OfficePackage(source.read_bytes())
    end = "</Relationships>"
    book, sheet = "xl/_rels/workbook.xml.rels", "xl/worksheets/_rels/sheet1.xml.rels"
    cells = f'<Relationship Id="x1" Type="{kind}/richValueRel" Target="richData/rel.xml"/>'
    ground = f'<Relationship Id="x2" Type="{kind}/image" Target="../media/ground.png"/>'
    path = tmp_path / "book.xlsx"
    path.write_bytes(source.read_bytes())
    changed = replaced(
        path,
        {
            book: package.read(book).decode().replace(end, cells + end).encode(),
            sheet: package.read(sheet).decode().replace(end, ground + end).encode(),
        },
    )
    with ZipFile(changed, "a") as archive:
        image = f'<Relationship Id="r1" Type="{kind}/image" Target="../media/cell.png"/>'
        archive.writestr("xl/richData/rel.xml", "<rel/>")
        archive.writestr("xl/richData/_rels/rel.xml.rels", f"<Relationships>{image}{end}")
        for name in ("cell", "ground"):
            archive.writestr(f"xl/media/{name}.png", picture())
    result = found(changed)
    assert len(result.pictures) == 1 and dict(result.left) == {"others": 2}


def test_a_picture_with_a_wrong_checksum_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = OfficePackage(word(tmp_path, picture()).read_bytes())
    read = package.read

    def fail(name: str) -> bytes:
        if "/media/" in name:
            raise BadZipFile
        return read(name)

    monkeypatch.setattr(package, "read", fail)
    assert dict(find_pictures(package).left) == {"others": 1}


def test_performance_with_hundreds_of_pictures(tmp_path: Path) -> None:
    pictures = [picture(colour=f"#{number:06x}") for number in range(400)]
    package = OfficePackage(word(tmp_path, *pictures).read_bytes())
    started = perf_counter()
    assert len(find_pictures(package).pictures) == 400
    assert perf_counter() - started < 2
