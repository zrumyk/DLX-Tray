"""Read the pictures of a PDF and append new ones, so that every other byte stays (ADR-088).

PDFium decodes the pictures. The new ones are written as an update at the end of the file, with the
numbers of the old objects, which is how the format itself changes a document.
"""

from __future__ import annotations

import re
import zlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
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
_START = re.compile(rb"startxref\s+(\d+)\s+%%EOF\s*$")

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
    digest: bytes
    # From the picture to the reader, and only the part that the page adds to it.
    turn: _Turn
    page_turn: _Turn
    lossy: bool


class PdfPackage:
    """The bytes of a PDF with the pictures on its pages."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._found: dict[str, _Found] = {}

    def find(self) -> PdfPictures:
        """List every different picture in the order of the pages."""
        result = PdfPictures()
        known: dict[bytes, DocumentPicture] = {}
        with _PDFIUM, pdfium.PdfDocument(self._data) as document:
            # New objects would have to be encrypted too.
            closed = raw.FPDF_GetSecurityHandlerRevision(document.raw) != -1
            for number, page in enumerate(document):
                width, height = page.get_size()
                for index, item in enumerate(_images(page)):
                    if min(item.get_px_size()) < _LEAST_SIDE:
                        continue
                    data = bytes(item.get_data(decode_simple=False))
                    digest = sha256(data).digest()
                    name = f"{number}:{index}"
                    picture = known.get(digest)
                    if picture is None:
                        picture = DocumentPicture([name], partial(self.read, name))
                        known[digest] = picture
                        if closed or not data:
                            result.left["others"] += 1
                        else:
                            result.pictures.append(picture)
                            picture.lossy = any(name in _LOSSY for name in item.get_filters())
                            self._found[name] = _describe(item, page, number, index, digest)
                    picture.uses += 1
                    left, bottom, right, top = _bounds(item)
                    tall = (right - left) if page.get_rotation() % 180 else (top - bottom)
                    picture.height_cm = max(tall / _POINTS_PER_CM, picture.height_cm or 0.0)
                    if any(
                        place.name == picture.names[0] and place.page != number
                        for place in result.places
                    ):
                        # The same picture on two pages belongs to the paper.
                        picture.repeated = True
                    result.places.append(
                        PlacedPicture(
                            picture.names[0],
                            number,
                            height - top,
                            height - bottom,
                            left,
                            right,
                            (right - left) * (top - bottom) / max(width * height, 1.0),
                        )
                    )
                page.close()
        return result

    def read(self, name: str) -> bytes:
        """The picture as a reader sees it, in a format without a loss."""
        found = self._found[name]
        with _PDFIUM, pdfium.PdfDocument(self._data) as document:
            page = document[found.page]
            item = _images(page)[found.index]
            seen = item.get_bitmap(render=True, scale_to_original=False).to_pil()
            if _has_holes(seen):
                # Only the drawn picture has its mask, and it is turned already.
                image = item.get_bitmap(render=True, scale_to_original=True).to_pil()
                turn = found.page_turn
            else:
                image = item.get_bitmap(render=False).to_pil()
                turn = found.turn
                if item.get_metadata().bits_per_pixel == 1:
                    image = image.convert("1", dither=Image.Dither.NONE)
                elif image.mode not in ("L", "RGB"):
                    image = image.convert("RGB")
            image.load()
        if turn.there is not None:
            image = image.transpose(turn.there)
        stream = BytesIO()
        image.save(stream, "PNG", compress_level=1)
        return stream.getvalue()

    def write(self, destination: Path, pictures: Mapping[str, bytes]) -> None:
        """Save a copy with new pictures for these names."""
        wanted = {self._found[name].digest: name for name in pictures}
        update = _Update(self._data)
        for number, generation, stream in update.images():
            name = wanted.get(sha256(stream.rawdata or b"").digest())
            if name is not None:
                image = Image.open(BytesIO(pictures[name]))
                back = self._found[name].turn.back
                data = pictures[name] if back is None and image.format == "JPEG" else None
                if back is not None:
                    image = image.transpose(back)
                update.replace(number, generation, image, data, lossy=self._found[name].lossy)
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(dir=destination.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(self._data)
                file.write(update.end())
            temporary.replace(destination)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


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


def _bounds(item: Any) -> tuple[float, float, float, float]:
    a, b, c, d, e, f = _matrix(item).get()
    across, up = (e, e + a, e + c, e + a + c), (f, f + b, f + d, f + b + d)
    return min(across), min(up), max(across), max(up)


def _direction(vector: Vector, quarters: int) -> tuple[int, int]:
    x, y = vector
    for _ in range(quarters):
        x, y = y, -x
    if abs(x) >= abs(y):
        return (1 if x > 0 else -1), 0
    return 0, (1 if y > 0 else -1)


def _describe(item: Any, page: pdfium.PdfPage, number: int, index: int, digest: bytes) -> _Found:
    a, b, c, d, _e, _f = _matrix(item).get()
    quarters = page.get_rotation() // 90

    def turn(right: Vector, up: Vector) -> _Turn:
        return _TURNS.get((_direction(right, quarters), _direction(up, quarters)), _SAME)

    lossy = any(name in _LOSSY for name in item.get_filters())
    return _Found(number, index, digest, turn((a, b), (c, d)), turn((1, 0), (0, 1)), lossy)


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
        found = _START.search(data[-2048:])
        if found is None:
            raise ValueError("The PDF has no end that could be continued.")
        self._previous = int(found[1])
        trailer = self._document.xrefs[0].get_trailer()
        self._trailer = trailer
        self._next = max(
            (number for table in self._document.xrefs for number in table.get_objids()), default=0
        )
        self._next = max(self._next + 1, int(trailer.get("Size", 0)))
        # A line feed, because not every file ends with one.
        self._new = bytearray(b"\n")
        self._places: dict[int, tuple[int, int]] = {}

    def images(self) -> list[tuple[int, int, Any]]:
        """Every picture object, without loading the other objects."""
        result = []
        seen: set[int] = set()
        for table in self._document.xrefs:
            for number in table.get_objids():
                if number in seen:
                    continue
                seen.add(number)
                try:
                    container, place, generation = table.get_pos(number)
                except KeyError:
                    continue
                # A picture never stands in a stream of objects.
                if container is not None or b"/Image" not in self._head(place):
                    continue
                item = self._document.getobj(number)
                if hasattr(item, "rawdata") and str(item.get("Subtype")) == "/'Image'":
                    result.append((number, generation, item))
        return result

    def _head(self, place: int) -> bytes:
        head = self._data[place : place + 4096]
        return head.partition(b"stream")[0]

    def replace(
        self, number: int, generation: int, image: Image.Image, jpeg: bytes | None, *, lossy: bool
    ) -> None:
        mask = b""
        if "A" in image.getbands():
            alpha, image = image.getchannel("A"), image.convert("RGB")
            mask = b"/SMask %d 0 R" % self._next
            self._add(self._next, 0, *_encoded(alpha, None, lossy=False), b"")
            self._next += 1
        self._add(number, generation, *_encoded(image, jpeg, lossy=lossy and not mask), mask)

    def _add(self, number: int, generation: int, head: bytes, data: bytes, more: bytes) -> None:
        self._places[number] = len(self._data) + len(self._new), generation
        self._new += b"%d %d obj\n<</Type/XObject/Subtype/Image" % (number, generation)
        self._new += head + more + b"/Length %d>>\nstream\n" % len(data)
        self._new += data + b"\nendstream\nendobj\n"

    def end(self) -> bytes:
        """The new objects with the table that finds them."""
        if not self._places:
            return b""
        kept = b"".join(
            b"/%s %s" % (name.encode(), _reference(self._trailer[name]))
            for name in ("Root", "Info")
            if name in self._trailer
        )
        identity = self._trailer.get("ID")
        if isinstance(identity, list) and all(isinstance(item, bytes) for item in identity):
            kept += b"/ID[" + b"".join(b"<%s>" % item.hex().encode() for item in identity) + b"]"
        kept += b"/Prev %d" % self._previous
        start = len(self._data) + len(self._new)
        if self._data[self._previous : self._previous + 20].lstrip().startswith(b"xref"):
            table = b"xref\n" + b"".join(
                b"%d 1\n%010d %05d n \n" % (number, *place)
                for number, place in sorted(self._places.items())
            )
            table += b"trailer\n<</Size %d%s>>\n" % (self._next, kept)
        else:
            # A file whose tables are streams must go on with one, which lists itself too.
            self._places[self._next] = start, 0
            rows = sorted(self._places.items())
            index = b" ".join(b"%d 1" % number for number, _place in rows)
            data = zlib.compress(
                b"".join(
                    b"\1" + place.to_bytes(8) + generation.to_bytes(2)
                    for _number, (place, generation) in rows
                )
            )
            table = b"%d 0 obj\n<</Type/XRef/W[1 8 2]/Index[%s]/Size %d%s" % (
                self._next,
                index,
                self._next + 1,
                kept,
            )
            table += b"/Filter/FlateDecode/Length %d>>\nstream\n" % len(data)
            table += data + b"\nendstream\nendobj\n"
        return bytes(self._new) + table + b"startxref\n%d\n%%%%EOF\n" % start


def _reference(value: Any) -> bytes:
    return b"%d %d R" % (value.objid, getattr(value, "genno", 0))


def _encoded(image: Image.Image, jpeg: bytes | None, *, lossy: bool) -> tuple[bytes, bytes]:
    """The entries of a picture object and its data."""
    if image.mode not in ("1", "L", "RGB"):
        image = image.convert("RGB")
    size = b"/Width %d/Height %d" % image.size
    colours = b"/ColorSpace/DeviceRGB" if image.mode == "RGB" else b"/ColorSpace/DeviceGray"
    if lossy or jpeg is not None:
        if jpeg is None:
            stream = BytesIO()
            image.convert("L" if image.mode == "1" else image.mode).save(stream, "JPEG", quality=85)
            jpeg = stream.getvalue()
        return size + colours + b"/BitsPerComponent 8/Filter/DCTDecode", jpeg
    bits = 1 if image.mode == "1" else 8
    # A row of one bit for each pixel ends with a whole byte, as the format wants it.
    data = zlib.compress(image.tobytes(), 6)
    return size + colours + b"/BitsPerComponent %d/Filter/FlateDecode" % bits, data
