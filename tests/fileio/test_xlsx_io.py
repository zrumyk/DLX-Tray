"""A workbook keeps its formulas and everything else except the texts of its cells."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import lxml.etree as etree
import pytest

from dlx_tray.fileio import xlsx_io
from dlx_tray.fileio.translation import EmptyFileError, SourceFile

BOOK = Path(__file__).parents[1] / "fixtures" / "garden.xlsx"
GARDEN, ORDERS = "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"
STRINGS = "xl/sharedStrings.xml"


def parts(path: Path) -> dict[str, bytes]:
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def edited(tmp_path: Path, *changes: tuple[str, str, str]) -> Path:
    content = parts(BOOK)
    for name, old, new in changes:
        assert old in content[name].decode(), old
        content[name] = content[name].decode().replace(old, new, 1).encode()
    path = tmp_path / "edited.xlsx"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, data in content.items():
            archive.writestr(name, data)
    return path


def cells(path: Path, sheet: str) -> dict[str, str]:
    """The text of each cell as Excel shows it."""
    content = parts(path)
    strings = ["".join(item.itertext()) for item in etree.fromstring(content[STRINGS])]
    result: dict[str, str] = {}
    for cell in etree.fromstring(content[sheet]).iter("{*}c"):
        value = cell.findtext("{*}v")
        if value is not None:
            result[cell.get("r", "")] = strings[int(value)] if cell.get("t") == "s" else value
    return result


def formulas(path: Path, sheet: str) -> list[tuple[str | None, str | None]]:
    root = etree.fromstring(parts(path)[sheet])
    return [(cell.get("r"), cell.findtext("{*}f")) for cell in root.iter("{*}c")]


def translate(source: SourceFile, destination: Path) -> dict[str, str]:
    words = {text: text.replace("e", "é").replace("i", "ï") for text in source.segments}
    source.save(destination, tuple(words.values()))
    return words


def test_texts_without_a_role_in_the_workbook_are_read() -> None:
    source = SourceFile.read(BOOK)

    # "Sunny" is a choice of a list, "Tool" and "Count" name columns of a table, and "Plant",
    # "Beds" and "Price" name the fields of a pivot table.
    assert source.segments == (
        "Red tulip",
        "Blue iris",
        "White rose",
        "Total",
        "Water",
        "every",
        " morning",
        "Seed shop",
        "Spring season",
        "Spade",
        "Rake",
    )
    assert not source.compares_words


def test_only_the_texts_change(tmp_path: Path) -> None:
    destination = tmp_path / "out.xlsx"
    translate(SourceFile.read(BOOK), destination)

    before, after = parts(BOOK), parts(destination)
    assert list(before) == list(after)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {GARDEN, ORDERS, STRINGS, "xl/workbook.xml"}
    assert b'fullCalcOnLoad="1"' in after["xl/workbook.xml"]
    for sheet in (GARDEN, ORDERS):
        assert formulas(destination, sheet) == formulas(BOOK, sheet)
    garden = cells(destination, GARDEN)
    assert garden["A2"] == "Réd tulïp" and garden["A1"] == "Plant" and garden["D2"] == "Sunny"
    assert garden["C2"] == cells(BOOK, GARDEN)["C2"]
    # The bold and the red part of a cell keep their style.
    assert garden["A8"] == "Watér évéry mornïng"
    strings = etree.fromstring(after[STRINGS])
    mixed = next(item for item in strings if "".join(item.itertext()) == garden["A8"])
    original = etree.fromstring(before[STRINGS])[7]
    assert "".join(original.itertext()) == "Water every morning"
    assert [etree.tostring(style) for style in mixed.iter("{*}rPr")] == [
        etree.tostring(style) for style in original.iter("{*}rPr")
    ]
    assert strings.get("uniqueCount") == str(len(strings.findall("{*}si")))
    # A repeated word is translated the same way.
    orders = cells(destination, ORDERS)
    assert orders["A2"] == orders["A4"] == "Spadé" and orders["A1"] == "Tool"


def test_unchanged_texts_change_nothing(tmp_path: Path) -> None:
    source = SourceFile.read(BOOK)

    source.save(tmp_path / "same.xlsx", source.segments)

    assert parts(tmp_path / "same.xlsx") == parts(BOOK)
    with pytest.raises(ValueError, match="Invalid"):
        source.save(tmp_path / "short.xlsx", ("one",))


CELL = '"A3" t="s"><v>13</v>'


@pytest.mark.parametrize("label", ["Tool", "count", "Sunny", "shady", "Orders", "Plant"])
def test_a_cell_that_repeats_a_label_keeps_it(tmp_path: Path, label: str) -> None:
    # A formula can look for the header, the choice or the sheet that the cell names.
    text = f'"A3" t="inlineStr"><is><t>{label}</t></is>'

    segments = SourceFile.read(edited(tmp_path, (ORDERS, CELL, text))).segments

    assert label not in segments and "Spade" in segments and "Rake" not in segments


def test_the_value_of_a_filter_keeps_its_cells(tmp_path: Path) -> None:
    rule = (
        '<autoFilter ref="A1:C4"><filterColumn colId="0"><filters><filter val="Blue iris"/>'
        "</filters></filterColumn></autoFilter><mergeCells"
    )
    segments = SourceFile.read(edited(tmp_path, (GARDEN, "<mergeCells", rule))).segments
    assert "Blue iris" not in segments and "Red tulip" in segments


def test_a_pivot_source_can_be_a_defined_name(tmp_path: Path) -> None:
    pivot = "xl/pivotCache/pivotCacheDefinition1.xml"
    path = edited(
        tmp_path,
        (pivot, 'ref="A1:C4" sheet="Garden"', 'name="PlantData"'),
        (
            "xl/workbook.xml",
            "<definedNames>",
            "<definedNames><definedName name=\"PlantData\">'Garden'!$A$1:$C$4</definedName>",
        ),
    )
    assert not {"Plant", "Price"} & set(SourceFile.read(path).segments)


def test_cells_without_a_position_are_counted(tmp_path: Path) -> None:
    path = edited(tmp_path, (ORDERS, '<c r="A1" ', "<c "), (ORDERS, '<row r="1" ', "<row "))
    assert "Tool" not in SourceFile.read(path).segments


def test_a_carriage_return_is_not_sent(tmp_path: Path) -> None:
    path = edited(tmp_path, (STRINGS, "<t>Rake</t>", "<t>Rake_x000D_\nand hoe</t>"))
    source = SourceFile.read(path)
    assert "Rake\nand hoe" in source.segments
    source.save(tmp_path / "same.xlsx", source.segments)
    assert parts(tmp_path / "same.xlsx") == parts(path)


def test_inline_texts_addresses_and_missing_settings(tmp_path: Path) -> None:
    text = parts(BOOK)["xl/workbook.xml"].decode()
    settings = text[text.index("<calcPr") : text.index("/>", text.index("<calcPr")) + 2]
    path = edited(
        tmp_path,
        ("xl/workbook.xml", settings, ""),
        (
            GARDEN,
            '<c r="B1" t="s"><v>1</v></c>',
            '<c r="B1" t="inlineStr"><is><t>Beds</t></is></c>',
        ),
        (
            ORDERS,
            '<c r="A3" t="s"><v>13</v></c>',
            '<c r="A3" t="inlineStr"><is><t>Rake it</t></is></c>',
        ),
        (STRINGS, "<t>Seed shop</t>", "<t>https://example.com/seeds</t>"),
    )
    source = SourceFile.read(path)
    assert "Rake it" in source.segments and "https://example.com/seeds" not in source.segments

    translate(source, tmp_path / "out.xlsx")

    after = parts(tmp_path / "out.xlsx")
    assert "Raké ït" in "".join(etree.fromstring(after[ORDERS]).itertext())
    names = [etree.QName(item).localname for item in etree.fromstring(after["xl/workbook.xml"])]
    assert names.index("calcPr") == names.index("definedNames") + 1


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ('COUNTIF(A2:A4,"Red tulip")', True),
        ('IF(A2="Red tulip",1,2)', True),
        ('IF("tulip"&lt;&gt;A2,1,2)', True),
        ('VLOOKUP("Rake",Orders!A:B,2,FALSE)', True),
        ('SUMIFS(B2:B4,B2:B4,"&gt;2",A2:A4,"Blue iris")', True),
        ('IF(B6&gt;10,"Many beds","Few beds")', False),
        ('OR(A2={"Red","Blue"})', True),
        ('GETPIVOTDATA("Beds",Pivot!A3,"Plant","Red tulip")', True),
        ('COUNTIF(OFFSET(A1,MATCH(B1,INDEX(C:C,1),0),0),"Spade")', True),
        ('COUNTIF(B2:B4,"&gt;3")', False),
        ('IF(A2="","",B2)', False),
        ("VLOOKUP(A2,A2:B4,2,FALSE)", False),
    ],
)
def test_formulas_that_look_for_words_are_noticed(
    tmp_path: Path, formula: str, expected: bool
) -> None:
    path = edited(tmp_path, (GARDEN, "<f>SUM(B2:B4)</f>", f"<f>{formula}</f>"))
    assert SourceFile.read(path).compares_words == expected


def test_a_cell_over_the_limit_is_refused(tmp_path: Path) -> None:
    source = SourceFile.read(BOOK)
    with pytest.raises(ValueError, match="limit"):
        source.save(tmp_path / "out.xlsx", ("a" * 40_000, *source.segments[1:]))
    assert not (tmp_path / "out.xlsx").exists() and not list(tmp_path.iterdir())


def test_a_workbook_without_texts_is_empty(tmp_path: Path) -> None:
    text = parts(BOOK)["xl/workbook.xml"].decode()
    sheets = text[text.index("<sheets>") + 8 : text.index("</sheets>")]
    with pytest.raises(EmptyFileError):
        SourceFile.read(edited(tmp_path, ("xl/workbook.xml", sheets, "")))


@pytest.mark.parametrize(
    ("references", "expected"),
    [
        ("A1:B2 $C$3", [(1, 1, 2, 2), (3, 3, 3, 3)]),
        ("AA:AB", [(27, 1, 28, 1_048_576)]),
        ("2:3", [(1, 2, 16_384, 3)]),
        ("", []),
        ("#REF!", []),
    ],
)
def test_references_are_understood(references: str, expected: list[xlsx_io.Area]) -> None:
    assert xlsx_io._areas(references) == expected


def test_the_words_for_old_programs_are_no_text_box(tmp_path: Path) -> None:
    path = tmp_path / "book.xlsx"
    space = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    old = (
        f'<mc:AlternateContent xmlns:mc="{space}"><mc:Fallback><xdr:txBody><a:p><a:r><a:t>Not here'
        "</a:t></a:r></a:p></xdr:txBody></mc:Fallback></mc:AlternateContent></xdr:wsDr>"
    )
    with ZipFile(BOOK) as source, ZipFile(path, "w") as copy:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/drawings/drawing1.xml":
                assert b"</xdr:wsDr>" in data
                data = data.replace(b"</xdr:wsDr>", old.encode())
            copy.writestr(name, data)
    left = SourceFile.read(path).left
    assert left == SourceFile.read(BOOK).left == (("boxes", 1), ("charts", 1), ("comments", 2))
