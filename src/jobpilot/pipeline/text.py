"""HTML -> readable plain text for job descriptions (stdlib only, deterministic)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Final

_BLOCK: Final = frozenset(
    {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section",
     "article", "header", "footer", "blockquote", "pre", "table", "hr"}
)  # fmt: skip
_SKIP: Final = frozenset({"script", "style", "noscript", "template", "svg"})


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self._skip_depth += 1
        elif tag == "li":
            self.parts.append("\n• ")
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK and tag != "li":  # the next <li> starts its own line
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(markup: str | None, *, unescape_first: bool = False) -> str | None:
    """Convert HTML to text with paragraph/bullet structure kept as newlines.

    ``unescape_first`` handles APIs (Greenhouse) that return entity-escaped HTML,
    e.g. ``&lt;p&gt;Hello&lt;/p&gt;``.
    """
    if not markup or not markup.strip():
        return None
    if unescape_first:
        markup = html.unescape(markup)
    parser = _Extractor()
    parser.feed(markup)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line in {"", "•"}:
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(line)
    result = "\n".join(out).strip()
    return result or None
