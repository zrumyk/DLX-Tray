"""Small PDF files that are written by hand, so that every part of them is known."""

import zlib
from collections.abc import Sequence

from PIL import Image, ImageDraw

RED, BLUE = (200, 0, 0), (0, 0, 200)
FORM = b"q 300 0 0 80 50 100 cm /I Do Q"


def marked(size: tuple[int, int] = (120, 40), mark: tuple[int, int, int] = RED) -> Image.Image:
    """A picture with a mark in its upper left corner, which shows how it is turned."""
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).rectangle((0, 0, size[0] // 4, size[1] // 2), fill=mark)
    return image


def make_stream(head: bytes, data: bytes) -> bytes:
    return b"<<%s/Length %d>>\nstream\n%s\nendstream" % (head, len(data), data)


def make_image(image: Image.Image, more: bytes = b"") -> bytes:
    head = b"/Type/XObject/Subtype/Image/Width %d/Height %d/BitsPerComponent 8" % image.size
    colours = b"/ColorSpace/DeviceRGB" if image.mode == "RGB" else b"/ColorSpace/DeviceGray"
    return make_stream(
        head + colours + b"/Filter/FlateDecode" + more, zlib.compress(image.tobytes())
    )


def make_pdf(
    content: bytes,
    *,
    page: bytes = b"",
    image: bytes = b"",
    streams: bool = False,
    form: bytes = FORM,
    more: Sequence[bytes] = (),
    box: bytes = b"/MediaBox[0 0 400 300]",
    pages: bytes = b"",
) -> bytes:
    """A page with the picture /I, a form /F that shows it too, and a font /T."""
    resources = b"/Resources<</XObject<</I 5 0 R/F 6 0 R/J 9 0 R>>/Font<</T 7 0 R>>>>"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1%s>>" % pages,
        b"<</Type/Page/Parent 2 0 R/Contents 4 0 R%s%s%s>>" % (box, page, resources),
        make_stream(b"", content),
        image or make_image(marked()),
        make_stream(b"/Type/XObject/Subtype/Form/BBox[0 0 400 300]" + resources, form),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        make_image(Image.linear_gradient("L").resize((120, 40))),
        *more,
    ]
    data, places = b"%PDF-1.7\n", []
    for number, item in enumerate(objects, 1):
        places.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, item)
    start, size = len(data), len(objects) + 1
    if streams:
        places.append(start)
        rows = b"".join(b"\1" + place.to_bytes(4) + b"\0" for place in places)
        head = b"/Type/XRef/W[1 4 1]/Index[1 %d]/Size %d/Root 1 0 R" % (size, size + 1)
        data += b"%d 0 obj\n%s\nendobj\n" % (size, make_stream(head, rows))
    else:
        rows = b"".join(b"%010d 00000 n \n" % place for place in places)
        data += b"xref\n0 %d\n0000000000 65535 f \n%s" % (size, rows)
        data += b"trailer\n<</Size %d/Root 1 0 R>>\n" % size
    return data + b"startxref\n%d\n%%%%EOF" % start
