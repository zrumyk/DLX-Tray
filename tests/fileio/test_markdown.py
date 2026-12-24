"""Markdown keeps code, addresses, HTML and markup, and every document survives a round trip."""

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dlx_tray.fileio.markdown import parse_markdown
from dlx_tray.fileio.pieces import Pieces
from dlx_tray.fileio.translation import EmptyFileError, SourceFile


def texts(content: str) -> list[str]:
    return [piece.text for piece in parse_markdown(content).items]


def write(pieces: Pieces, translations: list[str]) -> str:
    parts = [
        item.render(text) + kept
        for item, text, kept in zip(pieces.items, translations, pieces.kept[1:], strict=True)
    ]
    return pieces.kept[0] + "".join(parts)


def translate(content: str) -> str:
    """Replace every letter of a text and nothing else."""
    pieces = parse_markdown(content)
    return write(pieces, ["".join("x" if c.isalpha() else c for c in p.text) for p in pieces.items])


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("# Garden *plan* #\n", "# xxxxxx *xxxx* #\n"),
        ("Title\n=====\n\nText\n---\n", "xxxxx\n=====\n\nxxxx\n---\n"),
        ("- [ ] Water `rm -rf` now\n  1. Two\n", "- [ ] xxxxx `rm -rf` xxx\n  1. xxx\n"),
        ("> Quoted\n> text\n>\n> - item\n", "> xxxxxx xxxx\n>\n> - xxxx\n"),
        ("One  \nTwo\\\nThree\n", "xxx  \nxxx\\\nxxxxx\n"),
        ('See [the guide](a/b_(c).md "Tip").\n', 'xxx [xxx xxxxx](a/b_(c).md "Tip").\n'),
        ("![A map](map.png) and [![b](c)](d)\n", "![x xxx](map.png) xxx [![x](c)](d)\n"),
        (
            "[Text][ref] [ref] [ref][] [free]\n\n[ref]: http://x.y 'T'\n",
            "[xxxx][ref] [ref] [ref][] \\[xxxx\\]\n\n[ref]: http://x.y 'T'\n",
        ),
        ("Note[^1]\n\n[^1]: A note\n", "xxxx[^1]\n\n[^1]: x xxxx\n"),
        (
            "Go to https://a.b/c_d_e. Or <http://q.r> or me@x.org\n",
            "xx xx https://a.b/c_d_e. xx <http://q.r> xx me@x.org\n",
        ),
        ("```py\nword = 1\n\n# more\n```\nAfter\n", "```py\nword = 1\n\n# more\n```\nxxxxx\n"),
        ("- a\n  ~~~\n  code\n  ~~~\n", "- x\n  ~~~\n  code\n  ~~~\n"),
        ("Text\n\n    code\n    more\n\nText\n", "xxxx\n\n    code\n    more\n\nxxxx\n"),
        ("- item\n\n  text\n\n      code\n", "- xxxx\n\n  xxxx\n\n      code\n"),
        ("| Name | A\\|B |\n|:--|--:|\n| `x|y` | two |\n", None),
        (
            "<div>\nhtml\n</div>\n\nText <b>bold</b> <!-- no -->\n",
            "<div>\nhtml\n</div>\n\nxxxx <b>xxxx</b> <!-- no -->\n",
        ),
        ("<b>Bold</b> start\n", "<b>xxxx</b> xxxxx\n"),
        (
            "<script>\nlet a\n\nlet b\n</script>\nText\n",
            "<script>\nlet a\n\nlet b\n</script>\nxxxx\n",
        ),
        ("<!-- a\n\nb -->\nText\n", "<!-- a\n\nb -->\nxxxx\n"),
        ("---\ntitle: Garden\n---\nText\n", "---\ntitle: Garden\n---\nxxxx\n"),
        (
            "$$\nE = mc\n$$\nThen $a+b$ costs $5 or $6\n",
            "$$\nE = mc\n$$\nxxxx $a+b$ xxxxx \\$5 xx \\$6\n",
        ),
        ("snake_case and 2 * 3 * 4\n", None),
        ("[[Page name]] {#anchor} {{ value }}\n", "[[Page name]] {#anchor} {{ value }}\n"),
        ("***\n* * *\n1986\n", "***\n* * *\n1986\n"),
        # Tables after a text, in a list and in a quote.
        ("Text\n| a | b |\n|---|---|\n| c | d |\n", "xxxx\n| x | x |\n|---|---|\n| x | x |\n"),
        ("- Do:\n  | a |\n  |---|\n  | b |\n", "- xx:\n  | x |\n  |---|\n  | x |\n"),
        ("> Do\n>\n> | a |\n> |---|\n> | b |\n", "> xx\n>\n> | x |\n> |---|\n> | x |\n"),
        # Inline code at the start of a line opens no block of code.
        ("```echo hi``` runs\n\nText\n", "```echo hi``` xxxx\n\nxxxx\n"),
        ("> text\n>\n>     code here\n", "> xxxx\n>\n>     code here\n"),
        ("# H\n    code here\n", "# x\n    code here\n"),
        ("* * *\n    code\n- ---\n\n      code\n", "* * *\n    code\n- ---\n\n      code\n"),
        ("* > ```\n  > code\n  > ```\n  > text\n", "* > ```\n  > code\n  > ```\n  > xxxx\n"),
        ("> [!NOTE]\n> Body\n> text\n", "> [!NOTE]\n> xxxx xxxx\n"),
        ("> One\ntwo\n\nThree\n", "> xxx xxx\n\nxxxxx\n"),
        ('[a b](/url\n"title") and [c](a(b(c)d)e)\n', '[x x](/url\n"title") xxx [x](a(b(c)d)e)\n'),
        ("[r]\n\n[r]:\n  /url\n  'Title'\nText\n", "[r]\n\n[r]:\n  /url\n  'Title'\nxxxx\n"),
        ("At ftp://a.b/c or file:///d/e\n", "xx ftp://a.b/c xx file:///d/e\n"),
        ("So $$x + word$$ is\n", "xx $$x + word$$ xx\n"),
        ("---\ntitle: A\n...\nText\n", "---\ntitle: A\n...\nxxxx\n"),
        (":::warning\nText\n:::\n", ":::warning\nxxxx\n:::\n"),
        ("!!! note\n    Text\n\nEnd\n", "!!! note\n    xxxx\n\nxxx\n"),
        ("[^1]: One\n\n    Two\n", "[^1]: xxx\n\n    xxx\n"),
        ("- a\n\t- b\n\t- c\n\t\t- d\n", "- x\n\t- x\n\t- x\n\t\t- x\n"),
        ("1. a\n\n\tpara\n\n\t\tcode\n", "1. x\n\n\txxxx\n\n\t\tcode\n"),
        ("- a\n\t> q\n\n\t```\n\tcode\n\t```\n", "- x\n\t> x\n\n\t```\n\tcode\n\t```\n"),
        # A tab after a quote mark, the end of a table and a number inside a text.
        (">\tcode\n>\n> * a\n>\n>\tb\n", ">\txxxx\n>\n> * x\n>\n>\tx\n"),
        ("| a |\n|---|\n| b |\nc\n    code\n", "| x |\n|---|\n| x |\nx\n    code\n"),
        ("Born in\n1986. It was\n1. One\n", "xxxx xx 1986. xx xxx\n1. xxx\n"),
        ("$$5 and text\n\nText\n", "\\$\\$5 xxx xxxx\n\nxxxx\n"),
        ("Term\n:   Words\n", "xxxx\n:   xxxxx\n"),
        ('=== "Tab"\n\n    Text\n', '=== "Tab"\n\n    xxxx\n'),
        ("[TOC]\n", "[TOC]\n"),
        ("1. One\n   two\n2. - Three\n", "1. xxx xxx\n2. - xxxxx\n"),
        ("-\n  Text\n-\tTab\n\n\tMore\n", "-\n  xxxx\n-\txxx\n\n\txxxx\n"),
    ],
)
def test_only_words_change(content: str, expected: str | None) -> None:
    pieces = parse_markdown(content)
    assert write(pieces, [piece.text for piece in pieces.items]) == content
    if expected is not None:
        assert translate(content) == expected
    # Windows line ends are kept too.
    windows = parse_markdown(content.replace("\n", "\r\n"))
    assert write(windows, [p.text for p in windows.items]) == content.replace("\n", "\r\n")


def test_a_paragraph_is_one_sentence_for_the_translation() -> None:
    assert texts("The boats\nleave at nine.\n\nTom &amp; Ann \\* wait\n") == [
        "The boats leave at nine.",
        "Tom & Ann * wait",
    ]
    assert texts("Press **Save** to go on\n") == ["Press", "Save", "to go on"]


@pytest.mark.parametrize(
    ("content", "translation", "expected"),
    [
        ("Word\n", "a*b* [c] <d> `e` _f_", r"a\*b\* \[c\] \<d\> \`e\` \_f\_" + "\n"),
        ("Word\n", "# one", "\\# one\n"),
        ("Word\n", "1. one", "1\\. one\n"),
        ("Word\n", "- one", "\\- one\n"),
        ("Word\n", "my_name &amp; x", "my_name \\&amp; x\n"),
        ("| Word |\n|---|\n", "a|b", "| a\\|b |\n|---|\n"),
        ("A *word*\n", "- b", None),
    ],
)
def test_a_translation_cannot_become_markup(
    content: str, translation: str, expected: str | None
) -> None:
    pieces = parse_markdown(content)
    result = write(pieces, [translation] * len(pieces.items))
    assert result == (expected or "\\- b *- b*\n")


@given(st.text(alphabet='ab1 \n\r\t#>*-+_`~[]()!<>|\\$&;:=."/@{}', max_size=80))
def test_any_document_survives_a_round_trip(content: str) -> None:
    pieces = parse_markdown(content)
    assert write(pieces, [piece.text for piece in pieces.items]) == content


def test_old_line_ends_are_kept() -> None:
    assert translate("# Head\r> a\r> b\r") == "# xxxx\r> x x\r"


def test_a_long_document_is_read_quickly() -> None:
    content = "Some *words* with `code`, [a link](x) and an e-mail a@b.cd here.\n\n" * 5000

    assert len(texts(content)) > 20_000
    assert texts("> " * 5000 + "a\n") == []
    assert len(texts("> a **b**\n" * 4000)) == 8000
    # Many links to definitions in one paragraph.
    linked = "".join(f"[r{n}]: /{n}\n" for n in range(4000))
    assert len(texts(linked + "\n" + "word [r1] " * 4000 + "\n")) == 4000
    assert len(texts("[" * 20_000 + "`" * 20_000 + "a" * 20_000 + "\n")) == 1


def test_a_markdown_file_is_saved(tmp_path: Path) -> None:
    path = tmp_path / "guide.markdown"
    path.write_text("# Garden\n\nWater it.\n", encoding="utf-8")
    source = SourceFile.read(path)
    assert source.output_suffixes == (".markdown", ".txt")

    source.save(tmp_path / "out.markdown", ("Сад", "Йди гуляй."))

    assert (tmp_path / "out.markdown").read_text(encoding="utf-8") == "# Сад\n\nЙди гуляй.\n"
    path.write_text("```\ncode\n```\n", encoding="utf-8")
    with pytest.raises(EmptyFileError):
        SourceFile.read(path)
