# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Synthetic resume PDFs for tests (fictional people only; never real resumes here).

Core PDF fonts are Latin-1, so these use plain ASCII bullets and dashes.
"""

from datetime import UTC, datetime

from fpdf import FPDF

# A fixed creation date, so the same lines always make the same bytes (fpdf stamps the
# current time, and "the same file again" tests failed when a second ticked over).
CREATED = datetime(2026, 1, 1, tzinfo=UTC)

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


def make_pdf(
    lines: list[str] | None = None,
    *,
    links: list[tuple[str, str]] | None = None,
    pages: int = 1,
    password: str | None = None,
) -> bytes:
    """A text PDF. `links` are (visible text, target) pairs added as hyperlinks."""
    pdf = FPDF()
    pdf.set_creation_date(CREATED)
    if password:
        pdf.set_encryption(owner_password="owner-" + password, user_password=password)
    for page in range(pages):
        pdf.add_page()
        pdf.set_font("Helvetica", size=10)
        for line in lines if lines is not None else RESUME_LINES:
            pdf.multi_cell(0, 5, line if page == 0 else f"{line} (page {page + 1})",
                           new_x="LMARGIN", new_y="NEXT")  # fmt: skip
        if page == 0:
            for text, target in links or []:
                pdf.cell(text=text + "  ", link=target)
    return bytes(pdf.output())


def blank_pdf() -> bytes:
    """Like a scanned resume: pages but no text layer."""
    pdf = FPDF()
    pdf.set_creation_date(CREATED)
    pdf.add_page()
    pdf.rect(20, 20, 100, 50)
    return bytes(pdf.output())


def make_linked_pdf(lines: list[list[tuple[str, str | None]]]) -> bytes:
    """A text PDF whose lines are runs of (text, link target or None), so words in the
    middle of a line can be hyperlinks, as resume builders write "GitHub | Live demo"."""
    pdf = FPDF()
    pdf.set_creation_date(CREATED)
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    for runs in lines:
        for text, target in runs:
            pdf.cell(text=text, link=target or "", new_x="RIGHT", new_y="TOP")
        pdf.ln(5)
    return bytes(pdf.output())


LINKED_RESUME: list[list[tuple[str, str | None]]] = [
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
