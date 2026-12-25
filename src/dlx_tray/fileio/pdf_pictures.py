"""Read the pictures of a PDF and append new ones, so that every other byte stays (ADR-088).

PDFium decodes the pictures. The new ones are written as an update at the end of the file, with the
numbers of the old objects, which is how the format itself changes a document.
"""

from __future__ import annotations

import logging
import re
import zlib
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import TYPE_CHECKING, Any

import pdfplumber
import pypdfium2 as pdfium
import pypdfium2.raw as raw
from PIL import Image

from .pictures import DocumentPicture

if TYPE_CHECKING:
    from .pdf_io import PdfParagraph

# PDFium must not work in two threads at once.
_PDFIUM = Lock()
_DEEPEST_FORM = 15
_LEAST_SIDE = 16
_POINTS_PER_CM = 72 / 2.54
_PAPER_SHARE = 0.5
_LEAST_POINTS = 18
_LOGO_PAGES = 2
_LOSSY = ("DCTDecode", "JPXDecode")
# Less than this counts as the soft edge of a turned picture.
_LEAST_EMPTY = 0.01
_START = re.compile(rb"startxref\s+(\d+)")
_JPEG_QUALITY = 85
# The side of the small drawing that shows whether a picture has holes.
_LOOK_SIDE = 400
# The entries beside the data that change the look of a picture.
_LOOKS = ("ColorSpace", "BitsPerComponent", "Decode", "ImageMask", "Filter", "DecodeParms")
_KEPT = ("OC", "Interpolate", "Intent", "StructParent", "Metadata")

log = logging.getLogger(__name__)

type Vector = tuple[float, float]


@dataclass(frozen=True, slots=True)
class PlacedPicture:
    """A picture on a page, measured from the upper edge of the page in points."""

    name: str
    page: int
    top: float
    bottom: float
    left: float
    right: float
    # The part of the page that it covers.
    share: float


@dataclass(slots=True)
class PdfPictures:
    pictures: list[DocumentPicture] = field(default_factory=list)
    places: list[PlacedPicture] = field(default_factory=list)
    left: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True, slots=True)
class _Turn:
    """How a picture has to be turned to be read, and how to turn it back."""

    there: Image.Transpose | None = None
    back: Image.Transpose | None = None


_SAME = _Turn()
_T = Image.Transpose
# Where the right and the upper side of the picture point to on the page.
_TURNS: dict[tuple[tuple[int, int], tuple[int, int]], _Turn] = {
    ((1, 0), (0, 1)): _SAME,
    ((1, 0), (0, -1)): _Turn(_T.FLIP_TOP_BOTTOM, _T.FLIP_TOP_BOTTOM),
    ((-1, 0), (0, 1)): _Turn(_T.FLIP_LEFT_RIGHT, _T.FLIP_LEFT_RIGHT),
    ((-1, 0), (0, -1)): _Turn(_T.ROTATE_180, _T.ROTATE_180),
    ((0, 1), (-1, 0)): _Turn(_T.ROTATE_90, _T.ROTATE_270),
    ((0, -1), (1, 0)): _Turn(_T.ROTATE_270, _T.ROTATE_90),
    ((0, 1), (1, 0)): _Turn(_T.TRANSVERSE, _T.TRANSVERSE),
    ((0, -1), (-1, 0)): _Turn(_T.TRANSPOSE, _T.TRANSPOSE),
}


@dataclass(frozen=True, slots=True)
class _Found:
    page: int
    index: int
    turn: _Turn
    lossy: bool
    # The objects of the file that hold this very picture.
    numbers: tuple[int, ...] = ()


@dataclass(slots=True)
class _Shown:
    """One place where a page shows a picture."""

    found: _Found
    digest: bytes
    place: PlacedPicture
    tall: float


class PdfPackage:
    """The bytes of a PDF with the pictures on its pages."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._found: dict[str, _Found] = {}

    def find(self) -> PdfPictures:
        """List every different picture in the order of the pages."""
        with _PDFIUM, pdfium.PdfDocument(self._data) as document:
            # New objects would have to be encrypted too.
            is_closed = raw.FPDF_GetSecurityHandlerRevision(document.raw) != -1
            shown = [item for number, page in enumerate(document) for item in _look(page, number)]
        groups = self._group(shown) if shown and not is_closed else [()] * len(shown)
        result = PdfPictures()
        known: dict[object, DocumentPicture] = {}
        for item, numbers in zip(shown, groups, strict=True):
            # Without its objects a picture can be seen but not replaced.
            key = numbers or (item.digest, item.found.turn)
            picture = known.get(key)
            if picture is None:
                name = item.place.name
                self._found[name] = replace(item.found, numbers=numbers)
                picture = DocumentPicture([name], partial(self.read, name))
                picture.lossy = item.found.lossy
                known[key] = picture
                if numbers:
                    result.pictures.append(picture)
                else:
                    result.left["others"] += 1
            place = replace(item.place, name=picture.names[0])
            picture.uses += 1
            picture.height_cm = max(item.tall / _POINTS_PER_CM, picture.height_cm or 0.0)
            # The same picture on two pages belongs to the paper.
            picture.repeated = picture.repeated or any(
                other.name == place.name and other.page != place.page for other in result.places
            )
            result.places.append(place)
        return result

    def _group(self, shown: Sequence[_Shown]) -> list[tuple[int, ...]]:
        """Give each place the objects that hold its picture, or none if that is not sure."""
        try:
            objects = _Update(self._data).objects()
        except Exception as exc:
            log.warning("Could not look for the pictures of a PDF (%s)", type(exc).__name__)
            return [()] * len(shown)
        same: dict[bytes, dict[str, list[int]]] = {}
        for number, (digest, look) in objects.items():
            same.setdefault(digest, {}).setdefault(look, []).append(number)
        groups: list[tuple[int, ...]] = []
        unsure: dict[int, list[int]] = {}
        for position, item in enumerate(shown):
            looks = same.get(item.digest, {})
            groups.append(tuple(next(iter(looks.values()))) if len(looks) == 1 else ())
            if len(looks) > 1:
                # The same pixels with another mask or other colours are another picture.
                unsure.setdefault(item.place.page, []).append(position)
        for page, positions in unsure.items():
            wanted = {shown[position].digest for position in positions}
            numbers = [n for n in self._order(page) if n in objects and objects[n][0] in wanted]
            digests = [shown[position].digest for position in positions]
            if [objects[number][0] for number in numbers] != digests:
                continue
            for position, number in zip(positions, numbers, strict=True):
                digest, look = objects[number]
                groups[position] = tuple(same[digest][look])
        return groups

    def _order(self, page: int) -> list[int]:
        """The numbers of the pictures in the order in which a page shows them."""
        with pdfplumber.open(BytesIO(self._data), pages=[page + 1]) as document:
            return [
                getattr(image["stream"], "objid", None) or 0
                for item in document.pages
                for image in item.images
            ]

    def read(self, name: str) -> bytes:
        """The picture as a reader sees it, in a format without a loss."""
        stream = BytesIO()
        self._image(name).save(stream, "PNG", compress_level=1)
        return stream.getvalue()

    def read_small(self, name: str) -> bytes:
        """The same picture for another document, where a photo may lose a little."""
        image = self._image(name)
        if not self._found[name].lossy or image.mode not in ("L", "RGB"):
            return self.read(name)
        stream = BytesIO()
        image.save(stream, "JPEG", quality=_JPEG_QUALITY)
        return stream.getvalue()

    def _image(self, name: str) -> Image.Image:
        found = self._found[name]
        with _PDFIUM, pdfium.PdfDocument(self._data) as document:
            item = _images(document[found.page])[found.index]
            width, height = item.get_px_size()
            # Without the turn of the page the drawing fits into the place of the old one.
            scale = min(1.0, _LOOK_SIDE / max(width, height))
            item.set_matrix(pdfium.PdfMatrix(width * scale, 0, 0, height * scale, 0, 0))
            seen = item.get_bitmap(render=True, scale_to_original=False).to_pil()
            if _has_holes(seen):
                # Only the drawing has the mask.
                item.set_matrix(pdfium.PdfMatrix(width, 0, 0, height, 0, 0))
                image = item.get_bitmap(render=True, scale_to_original=False).to_pil().copy()
            else:
                image = item.get_bitmap(render=False).to_pil().copy()
                if item.get_metadata().bits_per_pixel == 1:
                    image = image.convert("1", dither=Image.Dither.NONE)
                elif image.mode not in ("L", "RGB"):
                    image = image.convert("RGB")
            del seen, item
        return image if found.turn.there is None else image.transpose(found.turn.there)

    def write(self, destination: Path, pictures: Mapping[str, bytes]) -> None:
        """Save a copy with new pictures for these names."""
        end = b""
        if pictures:
            update = _Update(self._data)
            for name, data in pictures.items():
                found = self._found[name]
                image = Image.open(BytesIO(data))
                jpeg = data if found.turn.back is None and image.format == "JPEG" else None
                if found.turn.back is not None:
                    image = image.transpose(found.turn.back)
                update.replace(found.numbers, image, jpeg, lossy=found.lossy)
            end = update.end()
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(dir=destination.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(self._data)
                file.write(end)
            temporary.replace(destination)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def _look(page: pdfium.PdfPage, number: int) -> list[_Shown]:
    """Every picture of a page, with its place as pdfplumber measures it."""
    quarters = page.get_rotation() // 90 % 4
    left, bottom, right, top = page.get_mediabox() or (0, 0, *page.get_size())
    width, height = right - left, top - bottom
    result = []
    for index, item in enumerate(_images(page)):
        if min(item.get_px_size()) < _LEAST_SIDE:
            continue
        matrix = _matrix(item)
        a, b, c, d, e, f = matrix.get()
        corners = [
            _turned(x - left, y - bottom, width, height, quarters)
            for x, y in ((e, f), (e + a, f + b), (e + c, f + d), (e + a + c, f + b + d))
        ]
        across, up = [x for x, _y in corners], [y for _x, y in corners]
        shown = width if quarters % 2 else height
        area = (max(across) - min(across)) * (max(up) - min(up))
        place = PlacedPicture(
            f"{number}:{index}",
            number,
            shown - max(up),
            shown - min(up),
            min(across),
            max(across),
            area / max(width * height, 1.0),
        )
        directions = _direction((a, b), quarters), _direction((c, d), quarters)
        found = _Found(
            number,
            index,
            _TURNS.get(directions, _SAME),
            any(name in _LOSSY for name in item.get_filters()),
        )
        digest = _digest(bytes(item.get_data(decode_simple=False)), *item.get_px_size())
        result.append(_Shown(found, digest, place, max(up) - min(up)))
    page.close()
    return result


def _turned(x: float, y: float, width: float, height: float, quarters: int) -> Vector:
    """A point of the page after the page itself was turned clockwise."""
    for _ in range(quarters):
        x, y = y, width - x
        width, height = height, width
    return x, y


def _digest(data: bytes, width: int, height: int) -> bytes:
    # Two readers do not agree on the line end after the data of a repaired file.
    return sha256(b"%d %d " % (width, height) + data.rstrip(b"\r\n")).digest()


def pictures_between(
    paragraphs: Sequence[PdfParagraph], places: Sequence[PlacedPicture]
) -> dict[int, list[tuple[str, float]]]:
    """Order pictures between the paragraphs: the name and the width before each number."""
    with_text = {paragraph.page for paragraph in paragraphs}
    pages: dict[str, set[int]] = {}
    for place in places:
        pages.setdefault(place.name, set()).add(place.page)
    result: dict[int, list[tuple[str, float]]] = {}
    shown: set[str] = set()
    for place in sorted(places, key=lambda item: (item.page, item.top, item.left)):
        width, height = place.right - place.left, place.bottom - place.top
        # The paper of a scan with a hidden text, a mark, or the logo of every page.
        is_paper = place.share > _PAPER_SHARE and place.page in with_text
        is_mark = max(width, height) < _LEAST_POINTS
        is_repeated = len(pages[place.name]) >= _LOGO_PAGES and place.name in shown
        if is_paper or is_mark or is_repeated:
            continue
        shown.add(place.name)
        before = next(
            (
                number
                for number, item in enumerate(paragraphs)
                if (item.page, item.top) > (place.page, place.top)
            ),
            len(paragraphs),
        )
        result.setdefault(before, []).append((place.name, width / _POINTS_PER_CM))
    return result


def _images(page: pdfium.PdfPage) -> list[Any]:
    return list(page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=_DEEPEST_FORM))


def _matrix(item: Any) -> pdfium.PdfMatrix:
    """The way from the picture to the page, also out of forms in forms."""
    matrix = item.get_matrix()
    while (item := item.container) is not None:
        matrix = matrix.multiply(item.get_matrix())
    return matrix


def _direction(vector: Vector, quarters: int) -> tuple[int, int]:
    x, y = vector
    for _ in range(quarters):
        x, y = y, -x
    if abs(x) >= abs(y):
        return (1 if x > 0 else -1), 0
    return 0, (1 if y > 0 else -1)


def _has_holes(image: Image.Image) -> bool:
    if "A" not in image.getbands():
        return False
    counts = image.getchannel("A").histogram()
    return sum(counts[:250]) > _LEAST_EMPTY * image.width * image.height


class _Update:
    """New versions of some objects, as the format appends them to a file."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._document: Any = pdfplumber.open(BytesIO(data)).doc
        tables = self._document.xrefs
        self._trailer = tables[0].get_trailer()
        # The place of every object, from the newest table to the oldest one.
        self._old: dict[int, tuple[int | None, int, int]] = {}
        for table in tables:
            for number in table.get_objids():
                if number not in self._old:
                    with suppress(KeyError):
                        self._old[number] = table.get_pos(number)
        if "Root" not in self._trailer:
            raise ValueError("The PDF has no root.")
        found = _START.findall(data)
        # A repaired file has no table that a new one could go on from, so it gets a whole one.
        is_repaired = any(type(table).__name__ == "PDFXRefFallback" for table in tables)
        self._previous = int(found[-1]) if found and not is_repaired else None
        size = self._trailer.get("Size", 0)
        self._next = max(max(self._old, default=0) + 1, size if isinstance(size, int) else 0)
        # A line feed, because not every file ends with one.
        self._new = bytearray(b"\n")
        self._places: dict[int, tuple[int, int]] = {}

    def objects(self) -> dict[int, tuple[bytes, str]]:
        """Every picture by its number: what its data is, and what else decides about its look."""
        result = {}
        for number, (container, place, _generation) in self._old.items():
            # A picture never stands in a stream of objects, and the others need no reading.
            if container is not None or b"/Image" not in self._head(place):
                continue
            item = self._object(number)
            if item is None or _plain(item.get("Subtype")) != b"/Image":
                continue
            width, height = item.get("Width"), item.get("Height")
            if isinstance(width, int) and isinstance(height, int):
                digest = _digest(item.rawdata or b"", width, height)
                result[number] = digest, self._look(item)
        return result

    def _object(self, number: int) -> Any:
        try:
            item = self._document.getobj(number)
        except Exception as exc:
            log.warning("Could not look for the pictures of a PDF (%s)", type(exc).__name__)
            return None
        return item if hasattr(item, "rawdata") else None

    def _look(self, item: Any) -> str:
        parts = [str(item.get(name)) for name in _LOOKS]
        for name in ("SMask", "Mask"):
            mask = item.get(name)
            if hasattr(mask, "objid"):
                mask = self._object(mask.objid)
                mask = sha256(mask.rawdata or b"").hexdigest() if mask is not None else None
            parts.append(str(mask))
        return " ".join(parts)

    def _head(self, place: int) -> bytes:
        return self._data[place : place + 4096].partition(b"stream")[0]

    def replace(
        self, numbers: Sequence[int], image: Image.Image, jpeg: bytes | None, *, lossy: bool
    ) -> None:
        if not numbers:
            raise ValueError("This picture cannot be replaced.")
        mask = b""
        if "A" in image.getbands():
            alpha, image = image.getchannel("A"), image.convert("RGB")
            mask = b"/SMask %d 0 R" % self._next
            self._add(self._next, 0, *_encoded(alpha, None, lossy=False), b"")
            self._next += 1
        encoded = _encoded(image, jpeg, lossy=lossy and not mask)
        for number in numbers:
            item = self._object(number)
            # What does not belong to the pixels stays, for example a hidden layer.
            kept = b"".join(
                b"/%s %s" % (name.encode(), written)
                for name in _KEPT
                if item is not None and (written := _plain(item.get(name))) is not None
            )
            self._add(number, self._old[number][2], *encoded, mask + kept)

    def _add(self, number: int, generation: int, head: bytes, data: bytes, more: bytes) -> None:
        self._places[number] = len(self._data) + len(self._new), generation
        self._new += b"%d %d obj\n<</Type/XObject/Subtype/Image" % (number, generation)
        self._new += head + more + b"/Length %d>>\nstream\n" % len(data)
        self._new += data + b"\nendstream\nendobj\n"

    def end(self) -> bytes:
        """The new objects with the table that finds them."""
        kept = b"".join(
            b"/%s %s" % (name.encode(), written)
            for name in ("Root", "Info", "ID")
            if (written := _plain(self._trailer.get(name))) is not None
        )
        start = len(self._data) + len(self._new)
        previous = self._previous
        if previous is not None:
            kept += b"/Prev %d" % previous
            rows = {number: (1, *place) for number, place in self._places.items()}
            is_table = self._data[previous : previous + 20].lstrip().startswith(b"xref")
        else:
            rows = {
                number: (1, place, generation) if container is None else (2, container, place)
                for number, (container, place, generation) in self._old.items()
            }
            rows |= {number: (1, *place) for number, place in self._places.items()}
            is_table = False
        if is_table:
            table = b"xref\n" + b"".join(
                b"%d 1\n%010d %05d n \n" % (number, place, generation)
                for number, (_kind, place, generation) in sorted(rows.items())
            )
            table += b"trailer\n<</Size %d%s>>\n" % (self._next, kept)
        else:
            # A file whose tables are streams must go on with one, which lists itself too.
            rows[self._next] = 1, start, 0
            index = b" ".join(b"%d 1" % number for number in sorted(rows))
            data = zlib.compress(
                b"".join(
                    kind.to_bytes(1) + place.to_bytes(8) + last.to_bytes(4)
                    for _number, (kind, place, last) in sorted(rows.items())
                )
            )
            table = b"%d 0 obj\n<</Type/XRef/W[1 8 4]/Index[%s]/Size %d%s" % (
                self._next,
                index,
                self._next + 1,
                kept,
            )
            table += b"/Filter/FlateDecode/Length %d>>\nstream\n" % len(data)
            table += data + b"\nendstream\nendobj\n"
        return bytes(self._new) + table + b"startxref\n%d\n%%%%EOF\n" % start


def _plain(value: Any) -> bytes | None:
    """Write a small value as the format has it, or nothing for what is not small."""
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, int | float):
        return str(value).encode()
    if isinstance(value, bytes):
        return b"<%s>" % value.hex().encode()
    if hasattr(value, "objid") and not hasattr(value, "rawdata"):
        return b"%d %d R" % (value.objid, getattr(value, "genno", 0) or 0)
    if isinstance(value, list):
        parts = [_plain(item) for item in value]
        return None if None in parts else b"[" + b" ".join(filter(None, parts)) + b"]"
    if isinstance(value, dict):
        entries = [(name.encode(), _plain(item)) for name, item in value.items()]
        if any(written is None for _name, written in entries):
            return None
        inner = b"".join(b"/%s %s" % (name, written or b"") for name, written in entries)
        return b"<<" + inner + b">>"
    name = getattr(value, "name", None)
    if isinstance(name, bytes):
        name = name.decode("latin-1")
    if isinstance(name, str):
        # Every other sign has to be written as a number.
        plain = name.encode("latin-1", "replace")
        return b"/" + re.sub(rb"[^A-Za-z0-9_.+-]", lambda sign: b"#%02x" % sign[0][0], plain)
    return None


def _encoded(image: Image.Image, jpeg: bytes | None, *, lossy: bool) -> tuple[bytes, bytes]:
    """The entries of a picture object and its data."""
    if image.mode not in ("1", "L", "RGB"):
        image = image.convert("RGB")
    size = b"/Width %d/Height %d" % image.size
    colours = b"/ColorSpace/DeviceRGB" if image.mode == "RGB" else b"/ColorSpace/DeviceGray"
    if lossy or jpeg is not None:
        if jpeg is None:
            stream = BytesIO()
            if image.mode == "1":
                image = image.convert("L")
            image.save(stream, "JPEG", quality=_JPEG_QUALITY)
            jpeg = stream.getvalue()
        return size + colours + b"/BitsPerComponent 8/Filter/DCTDecode", jpeg
    bits = 1 if image.mode == "1" else 8
    # A row of one bit for each pixel ends with a whole byte, as the format wants it.
    data = zlib.compress(image.tobytes(), 6)
    return size + colours + b"/BitsPerComponent %d/Filter/FlateDecode" % bits, data
