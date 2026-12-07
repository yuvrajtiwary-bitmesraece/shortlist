"""Resume PDF with Typst (spec 3.7).

`typst` compiles in-process to PDF bytes; the data goes in as JSON (sys.inputs.data).
Only the fonts embedded in the typst package are used (Libertinus Serif, SIL Open Font
License), so the output never depends on the machine's fonts.

Contact details are put back here, for the PDF only: the evidence and bullets the
model saw carry tokens such as [URL_2], and the header comes from the profile.

If the resume runs over one page, the lowest-ranked bullet is dropped and it's
rendered again, at most 3 more times (`MAX_RERENDERS`).
"""

import copy
import io
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

from ..resumes.content import drop_lowest_bullet, items
from ..resumes.store import Header

PAPER = "a4"  # spec 3.7: A4 by default
MAX_RERENDERS = 3
BULLETS_PER_PASS = 2
MAX_FILE_NAME = 120


@cache
def _template() -> bytes:
    return (files("shortlist_ai.pdf") / "templates" / "resume.typ").read_bytes()


def unmask(text: str, header: Header, phone: str) -> str:
    for token, url in header.url_map.items():
        text = text.replace(token, url)
    for token, value in (("[NAME]", header.name), ("[EMAIL]", header.email), ("[PHONE]", phone)):
        if value:
            text = text.replace(token, value)
    return text


def _link_text(url: str) -> str:
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", url).rstrip("/")


def _links(urls: list[str], plain: Callable[[str], str]) -> list[dict[str, str]]:
    """Web links only (after `plain` puts any masked value back), shown without scheme."""
    return [
        {"url": u, "text": _link_text(u)}
        for u in (plain(url) for url in urls)
        if u.startswith(("https://", "http://"))
    ]


def _span(start: str, end: str) -> str:
    return " – ".join(part for part in (start, end) if part)  # noqa: RUF001


def document(content: dict[str, Any], header: Header, phone: str) -> dict[str, Any]:
    """The JSON the template reads."""

    def plain(text: str) -> str:
        return unmask(text, header, phone)

    contact: list[dict[str, Any]] = []
    if header.email:
        contact.append({"text": header.email, "url": f"mailto:{header.email}"})
    if phone:
        contact.append({"text": phone, "url": None})
    if header.city:
        contact.append({"text": header.city, "url": None})
    for key in ("linkedin", "github", "portfolio"):
        url = header.links.get(key, "")
        if url.startswith(("https://", "http://")):
            contact.append({"text": _link_text(url), "url": url})

    education = []
    for e in content.get("education") or []:
        degree = e.get("degree") or ""
        if e.get("field"):
            degree = f"{degree} in {e['field']}" if degree else e["field"]
        detail = ", ".join(p for p in (degree, e.get("score") or "") if p)
        education.append(
            {"school": e.get("school") or "", "dates": _span(e.get("start", ""), e.get("end", "")),
             "detail": detail}
        )  # fmt: skip

    experience = []
    for x in items(content, "experience"):
        when = ", ".join(p for p in (x.get("location") or "", _span(x["start"], x["end"])) if p)
        experience.append(
            {"title": x["title"], "org": x["org"], "when": when,
             "bullets": [plain(b["text"]) for b in x["bullets"]]}
        )  # fmt: skip

    projects = []
    for p in items(content, "projects"):
        projects.append(
            {
                "name": p["name"],
                "tech": ", ".join(p.get("tech") or []),
                "links": _links(p.get("links") or ([p["url"]] if p.get("url") else []), plain),
                "bullets": [plain(b["text"]) for b in p["bullets"]],
            }
        )

    # Other sections keep the resume's own headings; entries under the same heading
    # (case aside) share one section, in the order they first appear.
    other: dict[str, dict[str, Any]] = {}
    for o in items(content, "other"):
        heading = " ".join((o.get("section") or "Other").split())
        group = other.setdefault(heading.casefold(), {"heading": heading, "items": []})
        group["items"].append(
            {
                "title": o.get("title") or "",
                "org": o.get("org") or "",
                "when": _span(o.get("start") or "", o.get("end") or ""),
                "links": _links(o.get("links") or [], plain),
                "bullets": [plain(b["text"]) for b in o["bullets"]],
            }
        )
    return {
        "paper": PAPER,
        "title": f"{header.name or 'Resume'}",
        "header": {"name": header.name or "Your name", "contact": contact},
        "education": education,
        "experience": experience,
        "projects": projects,
        "other": list(other.values()),
        "skills": ", ".join(content.get("skills") or []),
        "achievements": [plain(a) for a in content.get("achievements") or []],
    }


def compile_pdf(data: dict[str, Any]) -> bytes:
    import typst  # a 28 MB native module: load it only when rendering

    pdf: bytes = typst.compile(
        _template(),
        ignore_system_fonts=True,
        sys_inputs={"data": json.dumps(data, ensure_ascii=False)},
        format="pdf",
    )
    return pdf


def page_count(pdf: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(pdf)).pages)


@dataclass(frozen=True)
class Rendered:
    pdf: bytes
    pages: int
    content: dict[str, Any]  # what's actually on the page (after any dropped bullets)
    dropped: int  # bullets (or achievements, or projects) dropped to fit
    rerenders: int


def render(content: dict[str, Any], header: Header, phone: str) -> Rendered:
    """Render, and while it's over one page, drop the lowest-ranked bullets and render
    again (at most MAX_RERENDERS times)."""
    current = copy.deepcopy(content)
    dropped = rerenders = 0
    pdf = compile_pdf(document(current, header, phone))
    pages = page_count(pdf)
    while pages > 1 and rerenders < MAX_RERENDERS:
        removed = 0
        while removed < BULLETS_PER_PASS and drop_lowest_bullet(current):
            removed += 1
        if not removed:
            break  # nothing left to drop
        dropped += removed
        rerenders += 1
        pdf = compile_pdf(document(current, header, phone))
        pages = page_count(pdf)
    return Rendered(pdf=pdf, pages=pages, content=current, dropped=dropped, rerenders=rerenders)


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_")


def file_name(name: str, company: str, role: str) -> str:
    """<Name>_<Company>_<Role>.pdf with only letters, digits and underscores."""
    parts = [_slug(p) for p in (name or "Resume", company, role)]
    stem = "_".join(p for p in parts if p)[: MAX_FILE_NAME - 4].rstrip("_") or "Resume"
    return f"{stem}.pdf"
