# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Job text helpers: HTML fragments and whole pages → plain text, and the length cap."""

import re
import unicodedata

from .models import DESCRIPTION_MAX

MIN_JOB_CHARS = 200  # less than this from a page usually means it's rendered by JavaScript

NO_JOB_TEXT = "We couldn't find the job text on that page. Paste it instead."

_BLOCK_TAGS = (
    "p", "div", "section", "article", "header", "footer", "ul", "ol", "table", "tr",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre",
)  # fmt: skip


# Control characters (Word's line break is one) and halves of a broken emoji. Postgres
# refuses some of them, and lxml drops others, joining the words on either side.
_UNPRINTABLE = dict.fromkeys(
    [
        c
        for c in (*range(0x20), *range(0x7F, 0xA0), *range(0xD800, 0xE000))
        if chr(c) not in "\t\n\r"
    ],
    " ",
)


def printable(text: str) -> str:
    return text.translate(_UNPRINTABLE)


def tidy(text: str) -> str:
    """NFKC (non-breaking spaces become spaces), collapse spaces, at most one blank line."""
    text = unicodedata.normalize("NFKC", printable(text)).replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def html_to_text(fragment: str) -> str:
    """An ATS description (an HTML fragment) → text, keeping paragraphs and list items."""
    if not fragment.strip():
        return ""
    from lxml import html as lxml_html  # installed with trafilatura

    root = lxml_html.fragment_fromstring(printable(fragment), create_parent="div")
    for bad in root.xpath("//script|//style"):
        bad.drop_tree()
    for br in root.iter("br"):
        br.tail = "\n" + (br.tail or "")
    for el in root.iter(*_BLOCK_TAGS):
        el.text = "\n" + (el.text or "")
        el.tail = "\n" + (el.tail or "")
    for cell in root.iter("td", "th"):
        cell.tail = " " + (cell.tail or "")
    for li in root.iter("li"):
        li.text = "\n- " + (li.text or "").lstrip()
        li.tail = "\n" + (li.tail or "")
    text = tidy(root.text_content())
    # <li><p>Python</p></li> leaves the bullet's dash on a line of its own.
    text = re.sub(r"(?m)^-\n+(?=- )|\s*^-\Z", "", text)
    return re.sub(r"(?m)^-\n+", "- ", text)


def page_to_text(body: bytes, url: str) -> str:
    """A whole job page → its main text (trafilatura drops navigation and footers)."""
    import trafilatura  # heavy: only the job-adding view needs it

    text = trafilatura.extract(
        body, url=url, include_comments=False, include_tables=True, favor_recall=True
    )
    return tidy(text or "")


def clip(text: str, limit: int = DESCRIPTION_MAX) -> str:
    """Cut to `limit` characters at a line break, so no sentence is half cut."""
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    return text[: cut if cut > limit // 2 else limit].rstrip()
