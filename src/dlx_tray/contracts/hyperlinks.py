"""Parse the inline hyperlink placeholders used by AI DOCX jobs."""

import re
from xml.sax.saxutils import unescape

_TAG = re.compile(r"<\s*/?\s*hl(?=[\s/>]|$)[^<>]*(?:>|(?=<|$))", re.IGNORECASE)
_ESCAPED_TAG = re.compile(
    r"&lt;\s*/?\s*hl(?=\s|/|&gt;)(?:(?!&lt;|&gt;).)*&gt;", re.IGNORECASE | re.DOTALL
)
_OPEN = re.compile(r'<hl id="([1-9][0-9]*)">')


def plain_hyperlink_text(text: str) -> str:
    return unescape(_TAG.sub("", text))


def strip_residual_hyperlinks(text: str) -> str:
    return _TAG.sub("", plain_hyperlink_text(text))


def contains_hyperlink_markup(text: str) -> bool:
    return bool(_TAG.search(text) or _ESCAPED_TAG.search(text))


def strip_model_hyperlink_tags(text: str) -> str:
    """Remove leaked tags from plain text without decoding other escaped characters."""
    return _ESCAPED_TAG.sub("", _TAG.sub("", text))


def hyperlink_spans(text: str) -> list[tuple[str | None, str]] | None:
    """Split into plain and linked spans, rejecting malformed or duplicate placeholders."""
    spans: list[tuple[str | None, str]] = []
    seen: set[str] = set()
    active: str | None = None
    start = 0
    for match in _TAG.finditer(text):
        tag = match[0]
        content = unescape(text[start : match.start()])
        if active is not None:
            if tag != "</hl>" or not content.strip():
                return None
            spans.append((active, content))
            active = None
        else:
            opening = _OPEN.fullmatch(tag)
            if opening is None or (key := opening.group(1)) is None or key in seen:
                return None
            if content:
                spans.append((None, content))
            active = key
            seen.add(key)
        start = match.end()
    if active is not None:
        return None
    if start < len(text):
        spans.append((None, unescape(text[start:])))
    return spans


def hyperlink_ids(text: str) -> set[str] | None:
    spans = hyperlink_spans(text)
    return None if spans is None else {key for key, _ in spans if key is not None}
