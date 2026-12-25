"""Find the pictures of an Office document and say which ones cannot be translated (ADR-088).

This module knows places and bytes. The interface reads and draws the pictures.
"""

from __future__ import annotations

import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING
from zipfile import BadZipFile

import lxml.etree as etree

from .office import OfficePackage, relation_id, tag

if TYPE_CHECKING:
    from collections.abc import Mapping

_EMU_PER_CM = 360_000
# Shapes on these parts repeat on every page or slide.
_REPEATED = ("header", "footer", "slideMaster", "slideLayout", "notesMaster", "handoutMaster")
# The parts that a reader sees, from the main one on.
_FOLLOWED = frozenset(
    (
        *_REPEATED[:4],
        "slide",
        "notesSlide",
        "worksheet",
        "chartsheet",
        "drawing",
        "chart",
        "footnotes",
        "endnotes",
        "vmlDrawing",
        "diagramDrawing",
    )
)
_NAMED = frozenset(("slide", "worksheet", "chartsheet", "header", "footer"))
_VECTOR_ENDINGS = (".emf", ".wmf", ".svg", ".emz", ".wmz", ".svgz")
_MOST_PICTURE_BYTES = 64 * 1024 * 1024


@dataclass(slots=True)
class DocumentPicture:
    """One picture, however often the document shows it."""

    # The parts with the same bytes.
    names: list[str]
    # Every read unpacks it again, because an open file must not hold all of its pictures.
    read: Callable[[], bytes]
    uses: int = 0
    # Whether it stands in a header, a footer or a master.
    repeated: bool = False
    # The largest height at which it is shown, or nothing if the document does not say it.
    height_cm: float | None = None
    # Whether its format loses details, so that the new one may too.
    lossy: bool = False


@dataclass(slots=True)
class DocumentPictures:
    pictures: list[DocumentPicture] = field(default_factory=list)
    # Pictures that nobody can translate, by the reason.
    left: Counter[str] = field(default_factory=Counter)

    @property
    def total(self) -> int:
        return len(self.pictures) + sum(self.left.values())


@dataclass(slots=True)
class _Use:
    name: str
    repeated: bool
    height_cm: float | None
    has_svg: bool


def find_pictures(package: OfficePackage) -> DocumentPictures:
    """List every different picture in the order of the document."""
    found = DocumentPictures()
    by_name: dict[str, list[_Use]] = {}
    for use in _uses(package, found.left):
        by_name.setdefault(use.name, []).append(use)
    known: dict[bytes, DocumentPicture] = {}
    for name, uses in by_name.items():
        if name.lower().endswith(_VECTOR_ENDINGS):
            found.left["vectors"] += 1
            continue
        if package.size(name) > _MOST_PICTURE_BYTES:
            found.left["others"] += 1
            continue
        try:
            data = package.read(name)
        except (BadZipFile, zlib.error, OSError):
            found.left["others"] += 1
            continue
        kind = picture_kind(data)
        # Word shows the drawing beside the pixels, so new pixels would change nothing.
        if kind == "vector" or any(use.has_svg for use in uses):
            found.left["vectors"] += 1
            continue
        if kind == "animation":
            found.left["animations"] += 1
            continue
        if not kind:
            found.left["others"] += 1
            continue
        digest = sha256(data).digest()
        picture = known.get(digest)
        if picture is None:
            picture = known[digest] = DocumentPicture([], partial(package.read, name))
            found.pictures.append(picture)
        picture.names.append(name)
        picture.uses += len(uses)
        # A picture that also stands in the text is no mere part of the page.
        in_text = [use for use in uses if not use.repeated]
        picture.repeated = not in_text and (picture.repeated or len(picture.names) == 1)
        heights = [use.height_cm for use in uses if use.height_cm is not None]
        if heights:
            picture.height_cm = max(*heights, picture.height_cm or 0.0)
    return found


def picture_kind(data: bytes) -> str:
    """Name the format by its first bytes, or say why nobody can translate it."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        # Every program that knows no animation shows only its first picture.
        return "animation" if b"acTL" in data[:256] else "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "animation" if _is_animated(data) else "gif"
    if data.startswith(b"BM"):
        return "bmp"
    if data.startswith((b"II*\0", b"MM\0*")):
        return "tif"
    head = data[:512].lstrip().lower()
    is_metafile = data.startswith((b"\xd7\xcd\xc6\x9a", b"\x01\0\x09\0")) or data[40:44] == b" EMF"
    return "vector" if is_metafile or head.startswith((b"<svg", b"<?xml", b"<!doc")) else ""


def _is_animated(data: bytes) -> bool:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(BytesIO(data)) as image:
            return getattr(image, "n_frames", 1) > 1
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return False


def _uses(package: OfficePackage, left: Counter[str]) -> Iterator[_Use]:
    """Follow the parts of the document and give every place of a picture."""
    main = package.main_part()
    waiting, seen = [(main, "", False)], {main}
    while waiting:
        name, own_kind, repeated = waiting.pop(0)
        try:
            related = package.related(name)
        except etree.XMLSyntaxError:
            continue
        # A sheet can have a million cells, and its pictures stand in a drawing of their own.
        named: set[str] = set()
        if related and own_kind != "worksheet":
            try:
                root = package.xml(name)
            except etree.XMLSyntaxError:
                # The other parts can still have good pictures.
                continue
            for element in _shown(root):
                yield from _uses_of(element, related, package, repeated=repeated)
            if name == main:
                named = {str(value) for element in root.iter() for value in element.attrib.values()}
        for identity, (kind, target) in related.items():
            if kind in _NAMED and identity not in named:
                # A slide or a sheet that the document does not list is not shown.
                continue
            if target not in package or target in seen:
                continue
            if kind == "richValueRel" or (kind == "image" and own_kind == "worksheet"):
                # A picture in a cell or behind a sheet has no shape that could be read.
                seen.add(target)
                images = (
                    package.related(target).values() if kind == "richValueRel" else ((kind, ""),)
                )
                left["others"] += sum(image == "image" for image, _name in images)
            elif kind in _FOLLOWED:
                seen.add(target)
                # The old drawings of a sheet hold its header and the frames of its comments.
                is_header = kind == "vmlDrawing" and own_kind == "worksheet"
                waiting.append((target, kind, repeated or is_header or kind in _REPEATED))


def _shown(root: etree._Element) -> Iterator[etree._Element]:
    """Skip the copy of a shape for programs that do not know the new one."""
    for element in root.iter():
        if tag(element) in ("blip", "imagedata", "fill") and not _is_fallback(element):
            yield element


def _is_fallback(element: etree._Element) -> bool:
    for parent in element.iterancestors():
        if tag(parent) != "Fallback":
            continue
        around = parent.getparent()
        choice = around.find("{*}Choice") if around is not None else None
        # Office shows the fallback of an embedded object, whose first form is the oldest one.
        if choice is None or choice.get("Requires") != "v":
            return True
    return False


def _uses_of(
    element: etree._Element,
    related: Mapping[str, tuple[str, str]],
    package: OfficePackage,
    *,
    repeated: bool,
) -> Iterator[_Use]:
    identity = next(
        (
            str(value)
            for name, value in element.attrib.items()
            if str(name).endswith(("}embed", "}relid"))
        ),
        "",
    ) or relation_id(element)
    kind, name = related.get(identity, ("", ""))
    if kind == "image" and name in package:
        has_svg = any(tag(item) == "svgBlip" for item in element.iter())
        yield _Use(name, repeated, _height_cm(element), has_svg)


def _height_cm(element: etree._Element) -> float | None:
    """The height of the shape around a picture, before it is turned."""
    for parent in element.iterancestors():
        if tag(parent) in ("inline", "anchor"):
            size = parent.find("{*}extent")
        elif tag(parent) in ("pic", "sp"):
            size = parent.find("{*}spPr/{*}xfrm/{*}ext")
        else:
            continue
        height = size.get("cy", "") if size is not None else ""
        if height.isdecimal():
            return int(height) * _group_scale(parent) / _EMU_PER_CM
    return None


def _group_scale(shape: etree._Element) -> float:
    """A group has its own units, and groups can stand in groups."""
    scale = 1.0
    if tag(shape) in ("inline", "anchor"):
        # Word writes the size on the page here.
        return scale
    for group in shape.iterancestors():
        if tag(group) not in ("grpSp", "wgp"):
            continue
        shown = group.find("{*}grpSpPr/{*}xfrm/{*}ext")
        inner = group.find("{*}grpSpPr/{*}xfrm/{*}chExt")
        if shown is None or inner is None:
            continue
        height, units = shown.get("cy", ""), inner.get("cy", "")
        if height.isdecimal() and units.isdecimal() and int(units):
            scale *= int(height) / int(units)
    return scale
