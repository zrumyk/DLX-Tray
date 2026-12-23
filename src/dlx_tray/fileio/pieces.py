"""Divide a text document into parts to translate and parts to keep as they are."""

from __future__ import annotations

from collections.abc import Callable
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

    def keep(self, text: str) -> None:
        self.kept[-1] += text

    def add(self, raw: str, write: Callable[[str], str], text: str | None = None) -> None:
        """Take a part to translate, unless it has no letters."""
        content = raw if text is None else text
        body = raw.strip()
        if not body or not any(map(str.isalpha, content)):
            self.keep(raw)
            return
        start = raw.index(body)
        self.keep(raw[:start])
        self.items.append(Piece(" ".join(content.split()), body, write))
        self.kept.append(raw[start + len(body) :])
