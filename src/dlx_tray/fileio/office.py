"""Change single parts of an Office package and copy every other part as it is (ADR-080)."""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

import lxml.etree as etree

from .docx_io import validate_docx_package


class OfficePackage:
    """The parts of a package. The bytes are a snapshot of the file."""

    def __init__(self, data: bytes) -> None:
        # The limits for the size of an archive are the same for every Office format.
        validate_docx_package(data)
        self._data = data
        with ZipFile(BytesIO(data)) as archive:
            self._names = frozenset(archive.namelist())

    def __contains__(self, name: str) -> bool:
        return name in self._names

    def read(self, name: str) -> bytes:
        with ZipFile(BytesIO(self._data)) as archive:
            return archive.read(name)

    def size(self, name: str) -> int:
        with ZipFile(BytesIO(self._data)) as archive:
            return archive.getinfo(name).file_size

    def xml(self, name: str) -> etree._Element:
        data = self.read(name)
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        return etree.fromstring(data, parser)

    def related(self, name: str) -> dict[str, tuple[str, str]]:
        """Return the last word of the type and the name of each related part, by its ID."""
        folder, file = posixpath.split(name)
        relations = f"{folder}/_rels/{file}.rels" if folder else f"_rels/{file}.rels"
        if relations not in self:
            return {}
        return {
            item.get("Id", ""): (
                item.get("Type", "").rpartition("/")[2],
                posixpath.normpath(posixpath.join("/", folder, item.get("Target", "")))[1:],
            )
            for item in self.xml(relations).iterfind("{*}Relationship")
            if item.get("TargetMode") != "External"
        }

    def main_part(self) -> str:
        for kind, target in self.related("").values():
            if kind == "officeDocument" and target in self:
                return target
        raise ValueError("The Office package has no document.")

    def write(self, destination: Path, changed: Mapping[str, etree._Element | bytes]) -> None:
        """Atomically save a copy with these parts replaced."""
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                temporary = Path(stream.name)
                with (
                    ZipFile(BytesIO(self._data)) as source,
                    ZipFile(stream, "w", ZIP_DEFLATED) as copy,
                ):
                    for info in source.infolist():
                        part = changed.get(info.filename)
                        if part is None:
                            part = source.read(info)
                        elif not isinstance(part, bytes):
                            part = etree.tostring(
                                part, xml_declaration=True, encoding="UTF-8", standalone=True
                            )
                        copy.writestr(info, part)
            temporary.replace(destination)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def tag(element: etree._Element) -> str:
    """Return the name without its namespace, or nothing for a comment."""
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def relation_id(element: etree._Element) -> str:
    """Return the `r:id` of an element, in the usual and in the strict format."""
    return next(
        (str(value) for name, value in element.attrib.items() if str(name).endswith("}id")), ""
    )


def has_letters(text: str) -> bool:
    return any(map(str.isalpha, text))
