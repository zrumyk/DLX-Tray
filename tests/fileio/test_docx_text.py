"""Every place of a Word document that can hold a text."""

from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import lxml.etree as etree
import pytest
from docx import Document
from docx.document import Document as WordDocument
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import qn

from dlx_tray.core.models import NoteKind, PhilologicalNote
from dlx_tray.fileio.translation import SourceFile

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_SPACES = " ".join(
    f'xmlns:{prefix}="{space}"'
    for prefix, space in {
        "w": _W,
        "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
        "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
        "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
        "v": "urn:schemas-microsoft-com:vml",
        "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
        "cx": "http://schemas.microsoft.com/office/drawing/2014/chartex",
        "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
        "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    }.items()
)
_CHANGE = 'w:id="1" w:author="A" w:date="2026-01-01T00:00:00Z"'

type Save = Callable[..., SourceFile]


def _run(text: str, inside: str = "") -> str:
    return f'<w:r>{inside}<w:t xml:space="preserve">{text}</w:t></w:r>'


def _p(content: str) -> str:
    return f"<w:p>{content}</w:p>"


def _field(command: str, result: str) -> str:
    def mark(kind: str) -> str:
        return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'

    return (
        f"{mark('begin')}<w:r><w:instrText> {command} </w:instrText></w:r>"
        f"{mark('separate')}{result}{mark('end')}"
    )


def _box(text: str, old: str | None = None) -> str:
    def content(words: str) -> str:
        return f"<w:txbxContent>{_p(_run(words))}</w:txbxContent>"

    return (
        '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
        f"<wps:txbx>{content(text)}</wps:txbx></w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict><v:textbox>{content(old or text)}</v:textbox></w:pict>"
        "</mc:Fallback></mc:AlternateContent></w:r>"
    )


def _document(*blocks: str) -> WordDocument:
    document = Document()
    for number, block in enumerate(blocks):
        name, separator, rest = block.partition(">")
        opening = f"{name[:-1]} {_SPACES}/" if name.endswith("/") else f"{name} {_SPACES}"
        document.element.body.insert(number, parse_xml(opening + separator + rest))
    return document


@pytest.fixture
def read(tmp_path: Path) -> Save:
    def save(document: WordDocument | str, *more: str) -> SourceFile:
        if isinstance(document, str):
            document = _document(document, *more)
        path = tmp_path / "source.docx"
        document.save(str(path))
        return SourceFile.read(path)

    return save


def _marked(source: SourceFile) -> etree._Element:
    """The body of an export where every translation has a mark."""
    path = source.path.with_name("out.docx")
    source.save(path, tuple(f"§{text}" for text in source.segments))
    return _part(path, "word/document.xml")


def _part(path: Path, name: str) -> etree._Element:
    return etree.fromstring(ZipFile(path).read(name))


def _texts(root: etree._Element) -> list[str]:
    return [text.text or "" for text in root.iter(qn("w:t")) if (text.text or "").strip()]


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (_p(_run("A ") + _box("boxed") + _run(" b")), ["A ", "boxed", " b"]),
        (f"<w:sdt><w:sdtContent>{_p(_run('Controlled'))}</w:sdtContent></w:sdt>", ["Controlled"]),
        (
            _p(_run("A ") + f"<w:sdt><w:sdtContent>{_run('field')}</w:sdtContent></w:sdt>"),
            ["A ", "field"],
        ),
        (_p(_run("A ") + f"<w:ins {_CHANGE}>{_run('new')}</w:ins>"), ["A ", "new"]),
        (_p(f"<w:moveTo {_CHANGE}>{_run('moved')}</w:moveTo>"), ["moved"]),
        (f"<w:customXml w:element='e'>{_p(_run('custom'))}</w:customXml>", ["custom"]),
        (_p(f"<w:smartTag w:element='e'>{_run('smart')}</w:smartTag>"), ["smart"]),
        (_p(f'<w:bdo w:val="ltr">{_run("turned")}</w:bdo>'), ["turned"]),
        (_p(_run("co") + "<w:r><w:softHyphen/></w:r>" + _run("operate")), ["cooperate"]),
        (_p("<w:r><w:t>One</w:t><w:softHyphen/><w:t>two</w:t></w:r>"), ["Onetwo"]),
        (_p('<w:r><w:t>One</w:t><w:br w:type="page"/><w:t>two</w:t></w:r>'), ["One", "two"]),
        (_p('<w:r><w:t>One</w:t><w:footnoteReference w:id="2"/></w:r>'), ["One"]),
        (_p(_run("He") + '<w:proofErr w:type="spellStart"/>' + _run("llo")), ["Hello"]),
        (_p(_field('HYPERLINK "https://example.org"', _run("the link"))), ["the link"]),
        (_p(_field("FORMTEXT", _run("typed"))), ["typed"]),
        (
            _p(f"<w:fldSimple w:instr=' HYPERLINK \"x\" '>{_run('simple')}</w:fldSimple>"),
            ["simple"],
        ),
    ],
)
def test_a_text_is_translated_in_its_place(read: Save, block: str, expected: list[str]) -> None:
    source = read(block)
    assert list(source.segments) == expected and source.left == ()
    marked = _texts(_marked(source))
    assert marked and all(text.startswith("§") for text in marked)


@pytest.mark.parametrize(
    ("block", "left"),
    [
        (_p("<m:oMath><m:r><m:t>a=b</m:t></m:r></m:oMath>"), ("formulas", 1)),
        (_p(_field("TOC", _run("Contents 1"))), ("fields", 1)),
        (_p(f"<w:fldSimple w:instr=' TITLE '>{_run('Name')}</w:fldSimple>"), ("fields", 1)),
        (
            "<w:sdt><w:sdtPr><w:dropDownList/></w:sdtPr>"
            f"<w:sdtContent>{_p(_run('Choice'))}</w:sdtContent></w:sdt>",
            ("choices", 1),
        ),
        (
            "<w:sdt><w:sdtPr><w:showingPlcHdr/></w:sdtPr>"
            f"<w:sdtContent>{_p(_run('Click here'))}</w:sdtContent></w:sdt>",
            ("choices", 1),
        ),
        (_p("<w:r><w:drawing><c:chart/></w:drawing></w:r>"), ("charts", 1)),
        (_p("<w:r><w:drawing><dgm:relIds/></w:drawing></w:r>"), ("diagrams", 1)),
        ("<w:altChunk/>", ("other", 1)),
        (_p("<w:r><w:drawing><cx:chart/></w:drawing></w:r>"), ("charts", 1)),
        (_p('<w:r><w:pict><v:textpath string="DRAFT"/></w:pict></w:r>'), ("other", 1)),
        (
            _p(
                '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:ddList>'
                '<w:listEntry w:val="Yes"/></w:ddList></w:ffData></w:fldChar></w:r>'
                '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
            ),
            ("choices", 1),
        ),
    ],
)
def test_what_stays_is_counted_and_unchanged(read: Save, block: str, left: tuple[str, int]) -> None:
    source = read(block, _p(_run("Text")))
    assert source.segments == ("Text",) and source.left == (left,)
    before = [text for text in _texts(_part(source.path, "word/document.xml")) if text != "Text"]
    assert [text for text in _texts(_marked(source)) if text != "§Text"] == before


def test_numbers_of_pages_are_no_loss(read: Save) -> None:
    assert read(_p(_run("Page ") + _field("PAGE", _run("12")))).left == ()


def test_a_field_inside_a_link_stays(read: Save) -> None:
    nested = _field("HYPERLINK x", _run("See ") + _field("PAGEREF y", _run("page nine")))
    source = read(_p(nested))
    assert source.segments == ("See ",)
    # The words of a table of contents belong to Word, also its links.
    contents = _field("TOC", _field("HYPERLINK x", _run("Chapter")))
    assert read(_p(contents), _p(_run("Text"))).segments == ("Text",)


def test_a_field_can_reach_over_paragraphs_and_wrappers(read: Save) -> None:
    first = '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>TOC</w:instrText></w:r>'
    first += '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
    end = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    source = read(
        _p(first + _run("Chapter one")),
        f"<w:sdt><w:sdtContent>{_p(_run('Chapter two') + end)}</w:sdtContent></w:sdt>",
        _p(_run("Text")),
    )
    assert source.segments == ("Text",) and source.left == (("fields", 1),)


def test_changes_stay_marked_and_deleted_text_stays(read: Save) -> None:
    source = read(
        _p(
            _run("A ")
            + f"<w:ins {_CHANGE}>{_run('new')}</w:ins>"
            + f"<w:del {_CHANGE}><w:r><w:delText>old</w:delText></w:r></w:del>"
            + f"<w:moveFrom {_CHANGE}>{_run('away')}</w:moveFrom>"
        )
    )
    assert source.segments == ("A ", "new")
    body = _marked(source)
    assert _texts(next(body.iter(qn("w:ins")))) == ["§new"]
    assert next(body.iter(qn("w:delText"))).text == "old"
    assert _texts(next(body.iter(qn("w:moveFrom")))) == ["away"]


def test_both_copies_of_a_text_box_get_one_translation(read: Save) -> None:
    source = read(_p(_box("same") + _box("new", "old")))
    assert source.segments == ("same", "new")
    # A text that only old programs show cannot be told from the other one, so it stays.
    assert _texts(_marked(source)) == ["§same", "§same", "§new", "old"]


def test_divided_runs_keep_their_look(read: Save) -> None:
    bold = "<w:rPr><w:b/></w:rPr>"
    page = f'<w:r w:rsidR="00AA">{bold}<w:t>One</w:t><w:br w:type="page"/><w:t>two</w:t></w:r>'
    runs = list(_marked(read(_p(page))).iter(qn("w:r")))
    assert [len(run.findall(qn("w:br"))) for run in runs] == [0, 1, 0]
    assert all(run.find(f"{qn('w:rPr')}/{qn('w:b')}") is not None for run in runs)


def test_a_bound_control_keeps_its_translation(read: Save) -> None:
    def control(text: str) -> str:
        return (
            '<w:sdt><w:sdtPr><w:dataBinding w:xpath="/title" w:storeItemID="{1}"/><w:text/>'
            f"</w:sdtPr><w:sdtContent>{_p(_run(text))}</w:sdtContent></w:sdt>"
        )

    source = read(control("Title"), control("2026"))
    path = source.path.with_name("out.docx")
    source.save(path, ("Назва", "2026"))
    controls = list(_part(path, "word/document.xml").iter(qn("w:sdt")))
    bound = [next(item.iter(qn("w:dataBinding")), None) is not None for item in controls]
    # Word would write the old title again.
    assert bound == [False, True]


def test_controls_around_rows_and_cells(read: Save) -> None:
    cell = f"<w:tc>{_p(_run('{}'))}</w:tc>"
    merged = f"<w:tc><w:tcPr><w:vMerge/></w:tcPr>{_p(_run('hidden'))}</w:tc>"
    source = read(
        "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>"
        f"<w:tr>{cell.format('one')}<w:sdt><w:sdtContent>{cell.format('two')}</w:sdtContent>"
        f"</w:sdt></w:tr><w:sdt><w:sdtContent><w:tr>{cell.format('three')}{merged}</w:tr>"
        "</w:sdtContent></w:sdt></w:tbl>"
    )
    assert source.segments == ("one", "two", "three")


def _with_notes() -> WordDocument:
    document = _document(_p(_run("Text")))
    for kind, relation in (("footnote", RT.FOOTNOTES), ("endnote", RT.ENDNOTES)):
        mark = f"<w:r><w:{kind}Ref/></w:r>"
        root = (
            f"<w:{kind}s {_SPACES}>"
            f'<w:{kind} w:type="separator" w:id="0">{_p(_run("line"))}</w:{kind}>'
            f'<w:{kind} w:id="2">{_p(mark + _run(f" A {kind}."))}</w:{kind}>'
            f"</w:{kind}s>"
        )
        part = Part(
            PackURI(f"/word/{kind}s.xml"),
            f"application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}s+xml",
            root.encode(),
            document.part.package,
        )
        document.part.relate_to(part, relation)
    return document


def test_notes_are_translated_after_the_body(read: Save, tmp_path: Path) -> None:
    source = read(_with_notes())
    assert source.segments == ("Text", " A footnote.", " A endnote.")
    _marked(source)
    for kind in ("footnote", "endnote"):
        root = _part(tmp_path / "out.docx", f"word/{kind}s.xml")
        assert _texts(root) == ["line", f"§ A {kind}."]
        assert next(root.iter(qn(f"w:{kind}Ref")), None) is not None
    # python-docx has to open its own result.
    assert Document(str(tmp_path / "out.docx")).paragraphs


def test_comments_of_reviewers_are_counted(read: Save) -> None:
    document = _document(_p(_run("Text")))
    document.add_comment(document.paragraphs[0].runs, "Why?", author="A")
    document.add_comment(document.paragraphs[0].runs, "42", author="A")
    assert read(document).left == (("comments", 1),)


def test_a_note_about_a_text_box_stands_at_its_run(read: Save, tmp_path: Path) -> None:
    source = read(_p(_run("A ") + _box("boxed")), _p(_run("End")))
    notes = tuple((PhilologicalNote(NoteKind.IDIOM, text),) for text in source.segments)
    path = tmp_path / "out.docx"
    source.save(path, source.segments, segment_notes=notes, include_notes_comments=True)
    body = _part(path, "word/document.xml")
    starts = list(body.iter(qn("w:commentRangeStart")))
    assert len(starts) == 3
    assert not any(list(start.iterancestors(qn("w:txbxContent"))) for start in starts)
    texts = _texts(_part(path, "word/comments.xml"))
    assert [text for text in texts if text in source.segments] == list(source.segments)


def test_a_plain_document_is_divided_as_before(read: Save) -> None:
    document = Document()
    document.add_heading("Heading")
    paragraph = document.add_paragraph("One ")
    paragraph.add_run("bold").bold = True
    document.add_table(1, 2).cell(0, 1).text = "Cell"
    document.sections[0].header.paragraphs[0].text = "Header"
    assert read(document).segments == ("Heading", "One bold", "Cell", "Header")


def test_the_source_bytes_stay_untouched(read: Save) -> None:
    source = read(_p(_run("A ") + _box("boxed")))
    before = source.path.read_bytes()
    _marked(source)
    assert source.path.read_bytes() == before
    assert ZipFile(BytesIO(before)).testzip() is None


def test_a_field_without_an_end_hides_nothing(read: Save) -> None:
    begin = '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>REF</w:instrText></w:r>'
    begin += '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
    end = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    source = read(
        _p(begin + _run("Result") + f"<w:del {_CHANGE}>{end}</w:del>"),
        _p(_run("Text")),
        _p(_field("TOC", _run("Contents"))),
    )
    assert source.segments == ("Result", "Text") and source.left == (("fields", 1),)


def test_check_boxes_are_not_sent(read: Save) -> None:
    box = f"<w:sdt><w:sdtPr><w14:checkbox/></w:sdtPr><w:sdtContent>{_run(chr(0x2610))}"
    source = read(_p(_run("Agree ") + box + "</w:sdtContent></w:sdt>"))
    assert source.segments == ("Agree ",) and source.left == ()


def test_a_comment_among_the_properties_does_no_harm(read: Save) -> None:
    source = read(
        "<w:sdt><w:sdtPr><!-- made by a tool --><w:dataBinding w:xpath='/a'/></w:sdtPr>"
        f"<w:sdtContent>{_p(_run('Title'))}</w:sdtContent></w:sdt>"
    )
    assert _texts(_marked(source)) == ["§Title"]


def test_a_link_without_a_space_after_its_command(read: Save) -> None:
    assert read(_p(_field('HYPERLINK"http://x"', _run("the link")))).segments == ("the link",)


def test_versions_of_whole_runs(read: Save) -> None:
    block = f'<mc:AlternateContent><mc:Choice Requires="wps">{_run("new")}</mc:Choice>'
    source = read(_p(f"{block}<mc:Fallback>{_run('old')}</mc:Fallback></mc:AlternateContent>"))
    assert source.segments == ("new",)
    assert _texts(_marked(source)) == ["§new", "old"]


def test_the_old_copy_of_a_box_can_lack_a_paragraph(read: Save) -> None:
    def content(*texts: str) -> str:
        return f"<w:txbxContent>{''.join(_p(_run(text)) for text in texts)}</w:txbxContent>"

    source = read(
        _p(
            '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
            f"{content('one', 'two', 'three')}</w:drawing></mc:Choice><mc:Fallback><w:pict>"
            f"{content('one', 'three')}</w:pict></mc:Fallback></mc:AlternateContent></w:r>"
        )
    )
    assert _texts(_marked(source)) == ["§one", "§two", "§three", "§one", "§three"]


def test_a_divided_run_keeps_its_prefixes(read: Save) -> None:
    space = "urn:example:canvas"
    run = (
        f'<w:r xmlns:wpz="{space}"><w:t>One</w:t><mc:AlternateContent><mc:Choice Requires="wpz"/>'
        "</mc:AlternateContent></w:r>"
    )
    choice = next(_marked(read(_p(run))).iter("{*}Choice"))
    assert choice.nsmap.get(choice.get("Requires")) == space


def test_a_list_in_a_text_box_counts_once(read: Save) -> None:
    field = (
        '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:ddList><w:listEntry w:val="Yes"/>'
        '</w:ddList></w:ffData></w:fldChar></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )
    box = f"<w:r><w:pict><w:txbxContent>{_p(field)}</w:txbxContent></w:pict></w:r>"
    assert read(_p(_run("Text") + box)).left == (("choices", 1),)
