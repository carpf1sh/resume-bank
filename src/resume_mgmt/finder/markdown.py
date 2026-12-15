"""Job-board HTML → Markdown that keeps headings and lists, as the posting contract asks.

Stdlib only. Job boards send a small, predictable subset of HTML (headings,
paragraphs, divs, lists, emphasis, links), so this handles that subset and
drops the rest (scripts, styles, tables become plain text).
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK = {"p", "div", "section", "article", "header", "footer", "blockquote", "table", "tr", "dl", "dt", "dd"}
_SKIP = {"script", "style", "head", "title", "noscript", "svg"}
_EMPHASIS = {"strong": "**", "b": "**", "em": "*", "i": "*"}
_HEADINGS = {"h1": "##", "h2": "##", "h3": "###", "h4": "###", "h5": "###", "h6": "###"}


class _Converter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.s = ""
        self.lists = 0
        self.heading = False
        self.skip = 0
        self.marks: list[tuple[str, int, str | None]] = []  # (tag, start offset, link href)

    # -- output helpers -----------------------------------------------------

    def _newlines(self, n: int) -> None:
        """End the current line, then make sure there are at least n newlines."""
        self.s = self.s.rstrip(" ")
        if not self.s:
            return
        have = len(self.s) - len(self.s.rstrip("\n"))
        self.s += "\n" * max(0, n - have)

    def _at_line_start(self) -> bool:
        return not self.s or self.s.endswith("\n") or self.s.endswith("- ")

    def _wrap(self, start: int, before: str, after: str) -> None:
        """Wrap s[start:] in markers, moving edge whitespace outside them (`** a **` isn't bold)."""
        inner = self.s[start:]
        if not inner.strip():
            return
        lead = inner[: len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()):]
        self.s = self.s[:start] + lead + before + inner.strip() + after + trail

    # -- parser callbacks ---------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip += 1
        elif self.skip:
            return
        elif tag in _HEADINGS:
            self._newlines(2)
            self.s += _HEADINGS[tag] + " "
            self.heading = True
        elif tag in ("ul", "ol"):
            self._newlines(1 if self.lists else 2)
            self.lists += 1
        elif tag == "li":
            self._newlines(1)
            self.s += "  " * max(0, self.lists - 1) + "- "
        elif tag == "br":
            if self.lists:
                self.s += " "
            else:
                self._newlines(1)
        elif tag in _BLOCK:
            if not self.lists:
                self._newlines(2)
        elif tag in _EMPHASIS and not self.heading:
            self.marks.append((tag, len(self.s), None))
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self.marks.append((tag, len(self.s), href if re.match(r"https?://", href) else None))

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif tag in _HEADINGS:
            self.heading = False
            self._newlines(2)
        elif tag in ("ul", "ol"):
            self.lists = max(0, self.lists - 1)
            self._newlines(1 if self.lists else 2)
        elif tag == "li":
            self._newlines(1)
        elif tag in _BLOCK:
            if not self.lists:
                self._newlines(2)
        elif tag in _EMPHASIS or tag == "a":
            for i in range(len(self.marks) - 1, -1, -1):
                if self.marks[i][0] == tag:
                    _, start, href = self.marks.pop(i)
                    if tag == "a":
                        text = self.s[start:].strip()
                        if href and text and text != href:
                            self._wrap(start, "[", f"]({href})")
                    else:
                        self._wrap(start, _EMPHASIS[tag], _EMPHASIS[tag])
                    break

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        text = re.sub(r"\s+", " ", data.replace("\xa0", " "))
        if self._at_line_start():
            text = text.lstrip()
        self.s += text


def html_to_markdown(html: str) -> str:
    conv = _Converter()
    conv.feed(html)
    conv.close()
    lines = [line.rstrip() for line in conv.s.splitlines()]
    lines = [line for line in lines if line.strip() not in ("-", "##", "###")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text + "\n" if text else ""
