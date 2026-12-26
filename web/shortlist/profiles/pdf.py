# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read text out of an uploaded resume PDF (spec 3.4: PDF only, ≤ 3 MB, ≤ 5 pages, 15 s).

Nothing here is stored: callers get the text and the link targets, mask the contact
details, and drop the rest.
"""

import io
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from math import hypot
from typing import TYPE_CHECKING, Any

from shortlist.common.text import printable

if TYPE_CHECKING:
    from pypdf import PageObject

logger = logging.getLogger(__name__)

MAX_BYTES = 3 * 1024 * 1024
MAX_PAGES = 5
TIMEOUT_S = 15.0
BIG_SIZES, BIG_LINES = 2, 6  # how many sizes, and lines in each, may hold the name
MIN_TEXT_CHARS = 50  # less than this from a whole resume means a scanned image

NO_TEXT = "We couldn't read text from this PDF. Export your resume as a text PDF and try again."
NOT_PDF = "That file isn't a PDF. Upload your resume as a PDF."
TOO_BIG = "That PDF is bigger than 3 MB. Export a smaller one and try again."
TOO_MANY_PAGES = "That PDF has more than 5 pages. Upload a resume of 5 pages or fewer."
UNREADABLE = "We couldn't open this PDF. Export it again (File › Save as PDF) and retry."
ENCRYPTED = "This PDF is password-protected. Export a copy without a password and try again."
TIMED_OUT = "This PDF took too long to read. Export a simpler version and try again."

# One worker per process: a slow PDF holds only this thread, never the request thread.
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pdf")


class ResumeFileError(ValueError):
    """A problem with the uploaded file. The message is safe to show to the user."""


@dataclass(frozen=True)
class PdfText:
    text: str
    page_count: int
    links: list[str] = field(default_factory=list)  # link targets, in page order
    # Where each http(s) link sits: (offset in `text` just after the linked words, target).
    anchors: list[tuple[int, str]] = field(default_factory=list)
    # The first page's lines in its biggest size, then those in the next: the name is
    # nearly always there, wherever the layout puts it (a sidebar's text comes first).
    big: list[list[str]] = field(default_factory=list)


# Icon fonts (FontAwesome in LaTeX resumes) name their glyphs, and pypdf writes the name
# out where a glyph has no letter: "/linkedinlinkedin.com/in/asha", "♂phone+91…".
_ICON_FONT = re.compile(r"awesome|icon|fa[-_]?(?:solid|brands|regular)|marvosym", re.IGNORECASE)
# Characters with no meaning outside their font: Word's bullets, and icons again.
_PRIVATE = re.compile("[\ue000-\uf8ff]")
_WORD_BULLETS = "\uf0b7\uf0a7\uf0a8\uf0d8\uf076\uf0fc\uf06e\uf071"

Chunk = tuple[str, float, float]  # a piece of text and where it starts on the page (x, y)
Sized = tuple[str, float, float]  # a piece of text, its size on the page and its y
Rect = tuple[float, float, float, float]  # x1, y1, x2, y2 with x1 <= x2 and y1 <= y2
Anchor = tuple[int, str]  # offset just after the linked words, link target


# What's left of a word whose first part is linked: "/30k+" when the link is on the
# "492" of "492/30k+". Separators end it, so "GitHub|Live" stays two words.
_REST_OF_WORD = re.compile(r"[^\s|,;·•]*")


def _blank_icons(page: "PageObject") -> None:
    """Have the page's icon fonts read as spaces."""
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

    resources = page.get("/Resources")
    fonts = resources.get_object().get("/Font") if resources is not None else None
    for ref in (fonts.get_object() if fonts is not None else {}).values():
        font = ref.get_object()
        if font.get("/Subtype") == "/Type0" or not _ICON_FONT.search(str(font.get("/BaseFont"))):
            continue
        spaces = [NumberObject(0), *[NameObject("/space")] * 256]
        font[NameObject("/Encoding")] = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Encoding"),
                NameObject("/Differences"): ArrayObject(spaces),
            }
        )
        font.pop("/ToUnicode", None)


# Hyphens as some exporters write a plain "-" (its glyph is shared, and they name the
# other one). A soft hyphen shows only where it's drawn, and in a PDF it is.
_HYPHENS = str.maketrans("\u00ad\u2010\u2011", "---")


def _plain(text: str) -> str:
    """Private characters as a bullet or a space, control characters as spaces and every
    hyphen as "-", one for one: link offsets stay right."""
    text = printable(text).translate(_HYPHENS)
    return _PRIVATE.sub(lambda m: "•" if m.group(0) in _WORD_BULLETS else " ", text)


def _page_text(page: "PageObject") -> tuple[str, list[Chunk], list[Sized]]:
    """The page's text, and each piece of it with its position and size on the page."""
    chunks: list[Chunk] = []
    sized: list[Sized] = []

    def visit(text: str, cm: list[float], tm: list[float], _font: Any, size: float) -> None:
        if text.strip():
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            chunks.append((text, x, y))
            sized.append((text, size * hypot(tm[2], tm[3]) * hypot(cm[2], cm[3]), y))
        elif sized:  # a space of its own, between two words
            sized.append((text, sized[-1][1], sized[-1][2]))

    return page.extract_text(visitor_text=visit) or "", chunks, sized


def _biggest(sized: list[Sized]) -> list[list[str]]:
    """The lines in each of the page's `BIG_SIZES` biggest sizes, biggest first. A size
    with more than a few lines is the headings' or the text's, not a name's."""
    lines: list[tuple[float, float, str]] = []  # size, y, text
    for text, size, y in sized:
        if lines and abs(lines[-1][0] - size) < 0.5 and abs(lines[-1][1] - y) < size / 2:
            lines[-1] = (*lines[-1][:2], lines[-1][2] + text)
        else:
            lines.append((size, y, text))
    by_size: dict[int, list[str]] = {}
    for size, _y, text in lines:
        by_size.setdefault(round(size), []).append(_plain(text).strip())
    top = sorted(by_size, reverse=True)[:BIG_SIZES]
    return [by_size[size] for size in top if len(by_size[size]) <= BIG_LINES]


def _link_rects(page: "PageObject") -> list[tuple[str, Rect | None]]:
    """Each hyperlink's target and the box of the words it sits on."""
    found: list[tuple[str, Rect | None]] = []
    for annot_ref in page.get("/Annots") or []:
        annot = annot_ref.get_object()
        action = annot.get("/A")
        if annot.get("/Subtype") != "/Link" or action is None:
            continue
        uri = action.get_object().get("/URI")
        if not isinstance(uri, str) or not uri.strip():
            continue
        rect: Rect | None = None
        box = annot.get("/Rect")
        if box is not None and len(box) == 4:
            x1, y1, x2, y2 = (float(v) for v in box)
            rect = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        found.append((uri.strip(), rect))
    return found


def _anchor_offsets(
    text: str, chunks: list[Chunk], links: list[tuple[str, Rect | None]]
) -> list[Anchor]:
    """For each http(s) link, the offset in `text` just after the piece of text it covers.

    The visitor sees the pieces in the order they appear in `text`, so a forward search
    finds each one. A link's piece is the one on its line (baseline inside the box) that
    starts closest before the box's right edge: the linked word itself, or the whole
    line when the PDF writes a line in one piece. A piece that starts at that edge is the
    text after the link: some boxes end exactly there, and LaTeX's reach 1 pt past it.
    A link on part of a word goes after the whole word."""
    placed: list[tuple[int, float, float]] = []  # end offset, x, y
    cursor = 0
    for piece, x, y in chunks:
        piece = piece.strip()
        pos = text.find(piece, cursor)
        if pos < 0:
            continue
        cursor = pos + len(piece)
        placed.append((cursor, x, y))
    anchors: list[Anchor] = []
    for uri, rect in links:
        if rect is None or not uri.lower().startswith(("http://", "https://")):
            continue
        _x1, y1, x2, y2 = rect
        on_line = [(x, end) for end, x, y in placed if y1 - 1 <= y <= y2 and x < x2 - 1.5]
        if on_line:
            rest = _REST_OF_WORD.match(text, max(on_line)[1])
            anchors.append((rest.end() if rest else max(on_line)[1], uri))
    return anchors


def _join(pages: list[tuple[str, list[Anchor]]]) -> tuple[str, list[Anchor]]:
    """The pages joined by newlines and stripped, with the anchors moved along."""
    parts: list[str] = []
    anchors: list[Anchor] = []
    offset = 0
    for page_text, page_anchors in pages:
        body = page_text.strip("\n")
        lead = len(page_text) - len(page_text.lstrip("\n"))
        if parts:
            offset += 1  # the newline between pages
        anchors += [(offset + end - lead, uri) for end, uri in page_anchors if end >= lead]
        parts.append(body)
        offset += len(body)
    joined = "\n".join(parts)
    lead = len(joined) - len(joined.lstrip())
    text = joined.strip()
    return text, [(o - lead, u) for o, u in anchors if lead <= o <= lead + len(text)]


def check_upload(data: bytes) -> None:
    """Cheap checks before parsing anything."""
    if len(data) > MAX_BYTES:
        raise ResumeFileError(TOO_BIG)
    # PDF readers accept the %PDF- header anywhere in the first 1,024 bytes.
    if b"%PDF-" not in data[:1024]:
        raise ResumeFileError(NOT_PDF)


def _read(data: bytes) -> PdfText:
    # Imported here: ~170 ms that every other request would pay at a cold start.
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # Many "protected" PDFs open with an empty password (print restrictions only).
            try:
                if not reader.decrypt(""):
                    raise ResumeFileError(ENCRYPTED)
            except (PdfReadError, NotImplementedError) as exc:
                raise ResumeFileError(ENCRYPTED) from exc
        page_count = len(reader.pages)
        if page_count > MAX_PAGES:
            raise ResumeFileError(TOO_MANY_PAGES)
        pages: list[tuple[str, list[Anchor]]] = []
        links: list[str] = []
        big: list[list[str]] = []
        for number, page in enumerate(reader.pages):
            try:
                _blank_icons(page)
            except Exception as exc:  # an odd font list: read the page as it is
                logger.info("pdf icon fonts unreadable: %s", type(exc).__name__)
            page_text, chunks, sized = _page_text(page)
            if number == 0:
                big = _biggest(sized)
            page_links = _link_rects(page)
            for uri, _rect in page_links:
                if uri not in links:
                    links.append(uri)
            try:
                page_anchors = _anchor_offsets(page_text, chunks, page_links)
            except Exception as exc:  # positions are a bonus: never fail an upload on them
                logger.info("pdf link positions unreadable: %s", type(exc).__name__)
                page_anchors = []
            pages.append((page_text, page_anchors))
    except ResumeFileError:
        raise
    except Exception as exc:  # pypdf raises many types on malformed files
        logger.info("pdf unreadable: %s", type(exc).__name__)
        raise ResumeFileError(UNREADABLE) from exc
    text, anchors = _join([(_plain(page_text), found) for page_text, found in pages])
    if len("".join(text.split())) < MIN_TEXT_CHARS:
        raise ResumeFileError(NO_TEXT)
    return PdfText(text=text, page_count=page_count, links=links, anchors=anchors, big=big)


def extract_text(data: bytes, timeout_s: float = TIMEOUT_S) -> PdfText:
    """Text and link targets of a resume PDF, or ResumeFileError with a user-facing message."""
    check_upload(data)
    future = _executor.submit(_read, data)
    try:
        return future.result(timeout=timeout_s)
    except FutureTimeout as exc:
        future.cancel()
        raise ResumeFileError(TIMED_OUT) from exc
