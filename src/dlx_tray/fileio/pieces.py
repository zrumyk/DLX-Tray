"""Divide a text document into parts to translate and parts to keep as they are."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Piece:
    # On one line, without the markup around it.
    text: str
    # The same part as it stands in the document.
    raw: str
    # Puts a translation into the form of the document.
    write: Callable[[str], str]

    def render(self, translation: str) -> str:
        return self.raw if translation == self.text else self.write(" ".join(translation.split()))


@dataclass(slots=True)
class Pieces:
    """The parts of a document in their order, with the kept text between them."""

    items: list[Piece] = field(default_factory=list)
    # What stands before the first part and after each one.
    kept: list[str] = field(default_factory=lambda: [""])
    # How the same parts read without the markup of the document.
    plain: list[str] = field(default_factory=lambda: [""])

    def keep(self, text: str, plain: str | None = None) -> None:
        self.kept[-1] += text
        self.plain[-1] += text if plain is None else plain

    def add(
        self,
        raw: str,
        write: Callable[[str], str],
        text: str | None = None,
        *,
        joins_lines: bool = False,
    ) -> None:
        """Take a part to translate, unless it has no letters."""
        content = raw if text is None else text
        body = raw.strip()
        start = raw.index(body)
        before, after = raw[:start], raw[start + len(body) :]
        space = " " if joins_lines else None
        flat = " ".join(content.split())
        self.keep(before, before and space)
        if body and any(map(str.isalpha, content)):
            self.items.append(Piece(flat, body, write))
            self.kept.append("")
            self.plain.append("")
        else:
            self.keep(body, flat)
        self.keep(after, after and space)

    def as_plain_text(self, translations: Sequence[str]) -> str:
        """The translated texts between the kept parts, without the markup."""
        parts = [self.plain[0]]
        for translation, following in zip(translations, self.plain[1:], strict=True):
            parts += " ".join(translation.split()), following
        return "".join(parts).replace("\r\n", "\n").replace("\r", "\n")
