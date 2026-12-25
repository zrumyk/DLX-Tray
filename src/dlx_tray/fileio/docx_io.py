"""Translate Word document text in place in the loaded package and save a copy."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from re import compile as re_compile
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape
from zipfile import BadZipFile, ZipFile

import lxml.etree as etree
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.oxml.text.hyperlink import CT_Hyperlink
from docx.oxml.text.paragraph import CT_P
from docx.oxml.text.run import CT_R

from dlx_tray import APP_NAME
from dlx_tray.contracts.hyperlinks import hyperlink_spans, strip_residual_hyperlinks
from dlx_tray.core.chunker import utf16_len
from dlx_tray.core.models import PhilologicalNote

from .docx_text import Anchors, TextWalker, comment_count, is_text_run, note_parts
from .txt import MAX_INPUT_FILE_BYTES

if TYPE_CHECKING:
    from docx.document import Document as WordDocument
    from docx.parts.hdrftr import FooterPart, HeaderPart

_INVALID_XML_CHARACTERS = re_compile(r"[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
MAX_DOCX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_DOCX_ARCHIVE_ENTRIES = 5_000


def sanitize_xml_text(text: str) -> str:
    return _INVALID_XML_CHARACTERS.sub("\ufffd", text)


def validate_docx_package(package: bytes) -> None:
    if len(package) > MAX_INPUT_FILE_BYTES:
        raise ValueError("Input file exceeds the maximum supported size.")
    try:
        with ZipFile(BytesIO(package)) as archive:
            infos = archive.infolist()
    except BadZipFile as exc:
        raise ValueError("Invalid DOCX archive.") from exc
    if len(infos) > MAX_DOCX_ARCHIVE_ENTRIES:
        raise ValueError("DOCX archive contains too many entries.")
    if sum(max(0, info.file_size) for info in infos) > MAX_DOCX_UNCOMPRESSED_BYTES:
        raise ValueError("DOCX uncompressed content exceeds the safety limit.")


class _NoteComments:
    def __init__(
        self, document: WordDocument, notes: Sequence[tuple[PhilologicalNote, ...]]
    ) -> None:
        self._document = document
        self._notes = iter(notes)
        self._next_id: int | None = None

    def attach(self, first: etree._Element, last: etree._Element) -> None:
        notes = next(self._notes, ())
        if not notes:
            return
        text = sanitize_xml_text("\n".join(note.text for note in notes))
        comments = self._document.comments
        if self._next_id is None:
            self._next_id = max((comment.comment_id for comment in comments), default=-1) + 1
        comment = comments.add_comment(text, author=APP_NAME)
        comment._comment_elm.id = self._next_id
        self._next_id += 1
        comment_id = str(comment.comment_id)
        start = OxmlElement("w:commentRangeStart")
        start.set(qn("w:id"), comment_id)
        end = OxmlElement("w:commentRangeEnd")
        end.set(qn("w:id"), comment_id)
        reference_run = OxmlElement("w:r")
        reference_run.get_or_add_rPr().get_or_add_rStyle().val = "CommentReference"
        reference = OxmlElement("w:commentReference")
        reference.set(qn("w:id"), comment_id)
        reference_run.append(reference)
        first.addprevious(start)
        last.addnext(end)
        end.addnext(reference_run)


def _translate_document(
    document: WordDocument,
    translate: Callable[[str], str],
    notes: Sequence[tuple[PhilologicalNote, ...]] = (),
    *,
    hyperlink_budget: int = 0,
    translate_linked: Callable[[str], str] | None = None,
) -> Counter[str]:
    """Return how much of each kind stays in the original language."""
    comments = _NoteComments(document, notes) if notes else None

    def translate_paragraph(paragraph: etree._Element) -> bool:
        assert isinstance(paragraph, CT_P)
        linked = translate_linked or translate
        return _translate_hyperlinked_paragraph(paragraph, linked, comments, hyperlink_budget)

    body = TextWalker(
        _translate_runs,
        translate,
        comments,
        first_try=translate_paragraph if hyperlink_budget else None,
    )
    body.story(document.element.body)
    left = body.left
    for part, root in note_parts(document):
        story = TextWalker(_translate_runs, translate, left=left)
        for note in root:
            # The lines above the notes are notes with a type.
            if note.get(qn("w:type"), "normal") == "normal":
                story.story(note)
        if story.changed:
            part._blob = etree.tostring(
                root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
    for root in _headers_and_footers(document):
        TextWalker(_translate_runs, translate, left=left).story(root)
    left["comments"] += comment_count(document) if not notes else 0
    return left


def _save_docx(document: WordDocument, destination: Path) -> None:
    zoom = document.settings.element.find(qn("w:zoom"))
    if zoom is not None and zoom.get(qn("w:percent")) is None:
        # The python-docx default template omits this required attribute.
        zoom.set(qn("w:percent"), "100")
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            document.save(stream)
        temporary.replace(destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def replace_pictures(document: WordDocument, pictures: Mapping[str, bytes]) -> None:
    """Give the parts with these names other bytes of the same format."""
    package = document.part.package
    if not pictures or package is None:
        return
    for part in package.iter_parts():
        data = pictures.get(str(part.partname).removeprefix("/"))
        if data is not None:
            part._blob = data


def _headers_and_footers(document: WordDocument) -> Iterator[etree._Element]:
    seen: set[HeaderPart | FooterPart] = set()
    for section in document.sections:
        for story in (
            section.header,
            section.first_page_header,
            section.even_page_header,
            section.footer,
            section.first_page_footer,
            section.even_page_footer,
        ):
            # Accessing an undefined story's part can create an empty header or footer.
            if story.is_linked_to_previous:
                continue
            part = story.part
            if part not in seen:
                seen.add(part)
                yield story._element


def _translate_hyperlinked_paragraph(
    paragraph: CT_P,
    translate: Callable[[str], str],
    comments: _NoteComments | None,
    budget: int,
) -> bool:
    # Fields, drawings and text range boundaries keep their original run-level traversal.
    children = list(paragraph)[1:] if paragraph.pPr is not None else list(paragraph)
    links: dict[str, CT_Hyperlink] = {}
    pieces: list[str] = []
    for child in children:
        if isinstance(child, CT_R) and is_text_run(child):
            pieces.append(escape(child.text))
        elif (
            isinstance(child, CT_Hyperlink) and all(map(is_text_run, child)) and child.text.strip()
        ):
            key = str(len(links) + 1)
            links[key] = child
            pieces.append(f'<hl id="{key}">{escape(child.text)}</hl>')
        else:
            return False
    if not links:
        return False
    source = "".join(pieces)
    if utf16_len(source) > budget:
        return False
    replacement = translate(source)
    anchors = (
        children
        if replacement == source
        else _replace_linked_paragraph(paragraph, links, replacement)
    )
    if comments is not None:
        comments.attach(anchors[0], anchors[-1])
    return True


def _replace_linked_paragraph(
    paragraph: CT_P, links: dict[str, CT_Hyperlink], translation: str
) -> list[etree._Element]:
    spans = hyperlink_spans(translation)
    if spans is None or {key for key, _ in spans if key is not None} != links.keys():
        spans = [(None, strip_residual_hyperlinks(translation))]
    plain_runs = [child for child in paragraph if isinstance(child, CT_R)]
    template = (
        _dominant_run(plain_runs, [run.text for run in plain_runs]).rPr if plain_runs else None
    )
    for child in list(paragraph):
        if child is not paragraph.pPr:
            paragraph.remove(child)
    anchors: list[etree._Element] = []
    for key, text in spans:
        if key is None:
            run = paragraph.add_r()
            if template is not None:
                run.append(deepcopy(template))
            run.text = sanitize_xml_text(text)
            anchors.append(run)
        else:
            link = links[key]
            runs = link.r_lst
            _replace_runs(link, runs, [run.text for run in runs], text)
            paragraph.append(link)
            anchors.append(link)
    return anchors


def _translate_runs(
    container: etree._Element,
    runs: list[CT_R],
    translate: Callable[[str], str],
    comments: Anchors | None,
) -> bool:
    texts = [run.text for run in runs]
    source = "".join(texts)
    if not source.strip():
        return False
    translation = translate(source)
    if translation != source:
        runs = [_replace_runs(container, runs, texts, translation)]
    if comments is not None:
        if isinstance(container, CT_Hyperlink):
            comments.attach(container, container)
        else:
            comments.attach(runs[0], runs[-1])
    return translation != source


def _replace_runs(
    container: etree._Element, runs: list[CT_R], texts: list[str], translation: str
) -> CT_R:
    dominant = _dominant_run(runs, texts)
    dominant.text = sanitize_xml_text(translation)
    for run in runs:
        if run is not dominant:
            container.remove(run)
    return dominant


def _dominant_run(runs: list[CT_R], texts: list[str]) -> CT_R:
    # Word may split one formatting style across several runs. Weight the combined style
    # by its text, with the first occurrence winning a tie.
    weights: Counter[bytes] = Counter()
    representatives: dict[bytes, CT_R] = {}
    for run, text in zip(runs, texts, strict=True):
        properties = run.rPr
        style = (
            etree.tostring(properties, method="c14n", exclusive=True)
            if properties is not None and (len(properties) or properties.attrib)
            else b""
        )
        weights[style] += sum(not char.isspace() for char in text)
        representatives.setdefault(style, run)
    return representatives[max(weights, key=weights.__getitem__)]
