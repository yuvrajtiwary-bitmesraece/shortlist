# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Synthetic resume PDFs for tests (fictional people only; never real resumes here).

Written by hand rather than with a PDF library: these need only lines of text and links,
and the library brought an image package whose security advisories stopped CI. Courier,
because every letter is as wide as the next, so a link's box is simple to place. The same
lines always make the same bytes ("the same file again" is one of the tests).
"""

import textwrap
from io import BytesIO

from pypdf import PdfReader, PdfWriter

A4 = (595, 842)
MARGIN = 40
SIZE = 10
LETTER = SIZE * 0.6  # Courier's width
LEADING = 14
PER_LINE = int((A4[0] - 2 * MARGIN) / LETTER)

Run = tuple[str, str | None]  # text, and its link target or None

RESUME_LINES = [
    "ASHA VERMA",
    "Pune, India | +91 98765 43210 | asha.verma@example.com | github.com/ashav-test",
    "EXPERIENCE",
    "Software Engineering Intern, Northwind Labs    Jan 2025 - Jun 2025",
    "- Built an order-tracking API in Django REST Framework serving 2,000 daily users",
    "- Reduced nightly ETL runtime by 35% by batching upsert queries in PostgreSQL",
    "PROJECTS",
    "Habit Tracker | React, FastAPI | https://habits-demo.vercel.app",
    "- Shipped a habit tracker PWA with offline sync",
    "SKILLS",
    "Languages: Python, TypeScript, SQL",
    "EDUCATION",
    "Example Institute of Technology - B.Tech, Computer Science, 2021 - 2025, CGPA 8.4/10",
]


def _string(text: str) -> bytes:
    for special in "\\()":
        text = text.replace(special, "\\" + special)
    return b"(" + text.encode("latin-1") + b")"


def _pdf(pages: list[list[list[Run]]], drawing: bytes = b"") -> bytes:
    """A PDF of `pages`, each a list of lines, each line a list of runs."""
    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"]
    kids: list[int] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    for lines in pages:
        content, links = [drawing], []
        for number, runs in enumerate(lines):
            x, y = float(MARGIN), A4[1] - MARGIN - SIZE - number * LEADING
            for text, target in runs:
                content.append(b"BT /F1 %d Tf %.1f %d Td %s Tj ET" % (SIZE, x, y, _string(text)))
                end = x + len(text) * LETTER
                if target:
                    links.append(
                        b"<< /Type /Annot /Subtype /Link /Rect [%.1f %d %.1f %d] "
                        b"/A << /S /URI /URI %s >> >>" % (x, y - 2, end, y + SIZE, _string(target))
                    )
                x = end
        stream = b"\n".join(content)
        stream_id = add(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        annots = b" ".join(links)
        kids.append(
            add(
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                b"/Resources << /Font << /F1 3 0 R >> >> /Annots [%s] >>" % (*A4, stream_id, annots)
            )
        )
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    listed = b" ".join(b"%d 0 R" % kid for kid in kids)
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (listed, len(kids))

    out = BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    table = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)
    )
    return out.getvalue()


def make_pdf(
    lines: list[str] | None = None,
    *,
    links: list[tuple[str, str]] | None = None,
    pages: int = 1,
    password: str | None = None,
) -> bytes:
    """A text PDF. `links` are (visible text, target) pairs added as hyperlinks."""
    made: list[list[list[Run]]] = []
    for page in range(pages):
        page_lines: list[list[Run]] = []
        for line in lines if lines is not None else RESUME_LINES:
            text = line if page == 0 else f"{line} (page {page + 1})"
            page_lines += [[(part, None)] for part in textwrap.wrap(text, PER_LINE)]
        if page == 0 and links:
            page_lines.append(
                [run for text, target in links for run in ((text, target), ("  ", None))]
            )
        made.append(page_lines)
    data = _pdf(made)
    if not password:
        return data
    writer = PdfWriter(clone_from=PdfReader(BytesIO(data)))
    writer.encrypt(user_password=password, owner_password="owner-" + password)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def blank_pdf() -> bytes:
    """Like a scanned resume: pages but no text layer."""
    return _pdf([[]], drawing=b"20 20 100 50 re S")


def make_linked_pdf(lines: list[list[Run]]) -> bytes:
    """A text PDF whose lines are runs of (text, link target or None), so words in the
    middle of a line can be hyperlinks, as resume builders write "GitHub | Live demo"."""
    return _pdf([lines])


LINKED_RESUME: list[list[Run]] = [
    [("ASHA VERMA", None)],
    [("Pune, India | asha.verma@example.com | ", None),
     ("LinkedIn", "https://www.linkedin.com/in/asha-test")],
    [("PROJECTS", None)],
    [("Mock Interviewer | Next.js | ", None), ("GitHub", "https://github.com/ashav-test/mock"),
     (" | ", None), ("Live", "https://mock-demo.example.com")],
    [("- Built an interview simulator used by 300 students in two weeks", None)],
    [("Pixel Studio | PyTorch | ", None), ("Colab", "https://colab.research.google.com/drive/x1"),
     (" | https://github.com/ashav-test/pixel", None)],
    [("- Fine-tuned a diffusion model on 10k images with LoRA", None)],
]  # fmt: skip
