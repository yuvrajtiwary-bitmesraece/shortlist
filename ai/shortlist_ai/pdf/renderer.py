"""Resume PDF with Typst (spec 3.7).

`typst` compiles in-process to PDF bytes; the data goes in as JSON (sys.inputs.data).
Only the XCharter fonts in pdf/fonts are used (Bitstream Charter's free license, see
pdf/fonts/LICENSE.txt), so the output never depends on the machine's fonts.

Contact details are put back here, for the PDF only: the evidence and bullets the
model saw carry tokens such as [URL_2], and the header comes from the profile.

Links never print as raw addresses. A resume's hyperlinks come out of the PDF as the
link text followed by the address ("#870 https://github.com/…/pull/870"), so `rich()`
turns the address back into a link on that text: on the matching "#123" for a pull
request or issue, else on the word just before it. An address that is part of the
sentence ("at https://…") shows short, without its scheme or query.

If the resume runs over one page, the type and spacing tighten (up to `MAX_DENSITY`
steps), and only then the lowest-ranked bullets are dropped, two at a time, until it
fits (at most `MAX_DROPS`).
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
from urllib.parse import urlsplit

from ..resumes.content import drop_lowest_bullet, items
from ..resumes.store import Header

PAPER = "a4"  # spec 3.7: A4 by default
MAX_DENSITY = 4  # the template's tightest layout (0 is the roomiest)
BULLETS_PER_PASS = 2
MAX_DROPS = 16
MAX_FILE_NAME = 120
MAX_SHORT_URL = 48

# A word just before an address that isn't its link text: "at https://…" reads as a
# sentence, so the address stays visible (short).
# fmt: off
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "here", "in", "is", "of", "on",
    "or", "see", "the", "to", "via", "with",
})
# fmt: on
_URL_TOKEN = re.compile(r"^([(\[]?)(https?://\S+?)([.,;:!?)\]]*)$")
_WORD = re.compile(r"^([(\[\"'\u201c\u2018]*)(.*?)([.,;:!?)\]\"'\u201d\u2019]*)$")
_PUNCT_RUN = re.compile(r"[.,;:]{2,}")
_LABELS = {
    "github.com": "GitHub",
    "gitlab.com": "GitLab",
    "colab.research.google.com": "Colab",
    "kaggle.com": "Kaggle",
    "huggingface.co": "Hugging Face",
    "youtube.com": "Video",
    "youtu.be": "Video",
    "linkedin.com": "LinkedIn",
    "drive.google.com": "Drive",
    "docs.google.com": "Doc",
    "arxiv.org": "Paper",
    "medium.com": "Article",
    "devpost.com": "Devpost",
    "play.google.com": "Play Store",
    "apps.apple.com": "App Store",
    "npmjs.com": "npm",
    "pypi.org": "PyPI",
}


@cache
def _template() -> bytes:
    return (files("shortlist_ai.pdf") / "templates" / "resume.typ").read_bytes()


def _fonts() -> str:
    return str(files("shortlist_ai.pdf") / "fonts")


@cache
def _font_set() -> Any:
    """XCharter, plus typst's embedded fonts for any character it lacks. Loaded once."""
    import typst

    return typst.Fonts(
        include_system_fonts=False, include_embedded_fonts=True, font_paths=[_fonts()]
    )


def unmask(text: str, header: Header, phone: str) -> str:
    for token, url in header.url_map.items():
        text = text.replace(token, url)
    for token, value in (("[NAME]", header.name), ("[EMAIL]", header.email), ("[PHONE]", phone)):
        if value:
            text = text.replace(token, value)
    return text


def _link_text(url: str) -> str:
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", url).rstrip("/")


def short_url(url: str) -> str:
    """An address as it reads in a sentence: no scheme, www, query or fragment."""
    parts = urlsplit(url)
    text = _link_text(f"{parts.netloc}{parts.path}") or _link_text(url)
    return text if len(text) <= MAX_SHORT_URL else text[: MAX_SHORT_URL - 1] + "\u2026"


def label(url: str, kind: str) -> str:
    """What a link reads as on an entry's line: "GitHub", "Colab", "Live", …"""
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    for domain, name in _LABELS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return "Live" if kind == "projects" else "Link"


@dataclass
class _Word:
    pre: str
    core: str
    post: str
    url: str | None = None
    bold: bool = False


def _word(token: str) -> _Word:
    m = _WORD.match(token)
    if m is None or not m.group(2):
        return _Word("", token, "")
    return _Word(m.group(1), m.group(2), m.group(3))


def _tidy(post: str) -> str:
    """Punctuation left behind by a removed address: ". ," reads as ","."""

    def pick(m: re.Match[str]) -> str:
        run = m.group()
        return next(p for p in ",;:." if p in run)

    return _PUNCT_RUN.sub(pick, post)


def _anchor(word: _Word) -> bool:
    return (
        word.url is None
        and bool(re.search(r"\w", word.core))
        and not word.post.endswith(":")
        and word.core.casefold() not in _STOPWORDS
    )


def rich(text: str, bold_words: int = 0) -> list[dict[str, Any]]:
    """`text` as runs {t, url, bold} for the template, addresses turned into links."""
    words: list[_Word] = []
    for token in text.split():
        m = _URL_TOKEN.match(token)
        if m is None:
            words.append(_word(token))
            continue
        lead, url, trail = m.groups()
        target = None
        number = re.search(r"/(\d+)/?$", urlsplit(url).path)
        if number:
            tag = f"#{number.group(1)}"
            target = next((w for w in words if w.url is None and w.core == tag), None)
        if target is None and words and not lead and _anchor(words[-1]):
            target = words[-1]
        if target is None:
            words.append(_Word(lead, short_url(url), trail, url))
            continue
        target.url = url
        if trail and words:
            words[-1].post = _tidy(words[-1].post + trail)
    for w in words[:bold_words]:
        w.bold = True

    runs: list[dict[str, Any]] = []

    def add(t: str, url: str | None, bold: bool) -> None:
        if not t:
            return
        if url is None and runs and runs[-1]["url"] is None and runs[-1]["bold"] == bold:
            runs[-1]["t"] += t
        else:
            runs.append({"t": t, "url": url, "bold": bold})

    for i, w in enumerate(words):
        if i:
            add(" ", None, w.bold and words[i - 1].bold)
        add(w.pre, None, w.bold)
        add(w.core, w.url, w.bold)
        add(w.post, None, w.bold)
    return runs


def _urls(runs: list[dict[str, Any]]) -> set[str]:
    return {r["url"].rstrip("/") for r in runs if r["url"]}


def _links(
    urls: list[str], plain: Callable[[str], str], kind: str, skip: set[str] | None = None
) -> list[dict[str, str]]:
    """Web links only (after `plain` puts any masked value back), each labelled by its
    site; "GitHub 2" when a site comes twice. `skip`: links already shown in the text."""
    out: list[dict[str, str]] = []
    seen: dict[str, int] = {}
    for raw in urls:
        url = plain(raw)
        if not url.startswith(("https://", "http://")) or url.rstrip("/") in (skip or set()):
            continue
        if any(link["url"] == url for link in out):
            continue
        name = label(url, kind)
        seen[name] = seen.get(name, 0) + 1
        out.append({"url": url, "label": name if seen[name] == 1 else f"{name} {seen[name]}"})
    return out


def _span(start: str, end: str) -> str:
    return " – ".join(part for part in (start, end) if part)  # noqa: RUF001


def _score(score: str) -> str:
    """A bare CGPA reads "CGPA: 7.59"; anything else as written."""
    s = score.strip()
    if re.fullmatch(r"\d{1,2}(?:\.\d+)?", s) and float(s) <= 10:
        return f"CGPA: {s}"
    return s


def _heading(text: str) -> tuple[str, str]:
    """ "Open Source (30 merged pull requests)" → the heading and a note for the right."""
    m = re.fullmatch(r"(.+?)\s*\(([^()]{1,40})\)\s*", text)
    return (m.group(1), m.group(2)) if m else (text, "")


def _lead(title: str, org: str) -> int:
    """How many words of a one-line entry are bold: its project or venue."""
    if org and title.casefold().startswith(org.casefold()):
        return len(org.split())
    head = title.split(":", 1)[0] if ":" in title[:80] else ""
    if head and len(head) <= 60:
        return len(head.split())
    return 0


def _skills(lines: list[str]) -> list[dict[str, str]]:
    out = []
    for line in lines:
        text = " ".join(line.split())
        m = re.match(r"([^:]{1,40}):\s*(.+)", text)
        out.append({"label": m.group(1), "text": m.group(2)} if m else {"label": "", "text": text})
    return [line for line in out if line["text"]]


def document(
    content: dict[str, Any], header: Header, phone: str, density: int = 0
) -> dict[str, Any]:
    """The JSON the template reads."""

    def plain(text: str) -> str:
        return " ".join(unmask(text or "", header, phone).split())

    first: list[dict[str, Any]] = []
    if header.city:
        first.append({"text": header.city, "url": None})
    if phone:
        first.append({"text": phone, "url": None})
    if header.email:
        first.append({"text": header.email, "url": f"mailto:{header.email}"})
    second: list[dict[str, Any]] = []
    for key in ("linkedin", "github", "portfolio"):
        url = header.links.get(key, "")
        if url.startswith(("https://", "http://")):
            second.append({"text": _link_text(url), "url": url})
    lines = [line for line in (first, second) if line]

    education = []
    for e in content.get("education") or []:
        degree = plain(e.get("degree") or "")
        if e.get("field"):
            degree = f"{degree} in {plain(e['field'])}" if degree else plain(e["field"])
        detail = ", ".join(p for p in (degree, _score(plain(e.get("score") or ""))) if p)
        education.append(
            {
                "school": plain(e.get("school") or ""),
                "dates": _span(e.get("start", ""), e.get("end", "")),
                "sub": [p for p in (detail, plain(e.get("location") or "")) if p],
            }
        )

    experience = []
    for x in items(content, "experience"):
        org, title = plain(x.get("org") or ""), plain(x.get("title") or "")
        experience.append(
            {
                "org": org or title,
                "dates": _span(x.get("start") or "", x.get("end") or ""),
                "sub": [p for p in (title if org else "", plain(x.get("location") or "")) if p],
                "bullets": [rich(plain(b["text"])) for b in x["bullets"]],
            }
        )

    projects = []
    for p in items(content, "projects"):
        bullets = [rich(plain(b["text"])) for b in p["bullets"]]
        said = " ".join(r["t"] for runs in bullets for r in runs).casefold()
        tech = [t for t in p.get("tech") or [] if t]
        shown_tech = "" if all(t.casefold() in said for t in tech) else ", ".join(tech)
        projects.append(
            {
                "name": plain(p.get("name") or ""),
                "tech": shown_tech,
                "links": _links(
                    p.get("links") or ([p["url"]] if p.get("url") else []),
                    plain,
                    "projects",
                    set().union(*(_urls(r) for r in bullets)) if bullets else set(),
                ),
                "dates": _span(p.get("start") or "", p.get("end") or ""),
                "bullets": bullets,
            }
        )

    # Other sections keep the resume's own headings; entries under the same heading
    # (case aside) share one section, in the order they first appear. An entry with no
    # bullets is one line, as the resume wrote it (an open-source contribution, a paper).
    other: dict[str, dict[str, Any]] = {}
    for o in items(content, "other"):
        heading, note = _heading(" ".join((o.get("section") or "Other").split()))
        group = other.setdefault(
            heading.casefold(), {"heading": heading, "note": note, "items": []}
        )
        group["note"] = group["note"] or note
        title, org = plain(o.get("title") or ""), plain(o.get("org") or "")
        when = _span(o.get("start") or "", o.get("end") or "")
        if not o["bullets"]:
            text = title if not org or org.casefold() in title.casefold() else f"{title}, {org}"
            if when:
                text = f"{text} ({when})"
            line = rich(text, _lead(title, org))
            for link in _links(o.get("links") or [], plain, "other", _urls(line)):
                line += [{"t": " | ", "url": None, "bold": False},
                         {"t": link["label"], "url": link["url"], "bold": False}]  # fmt: skip
            group["items"].append({"line": line})
            continue
        group["items"].append(
            {
                "line": None,
                "name": org or title,
                "sub": [title] if org and title else [],
                "dates": when,
                "links": _links(o.get("links") or [], plain, "other"),
                "bullets": [rich(plain(b["text"])) for b in o["bullets"]],
            }
        )

    lines_of_skills = [plain(s) for s in content.get("skill_lines") or []]
    skills = _skills(lines_of_skills)
    if not skills and content.get("skills"):
        skills = [{"label": "", "text": ", ".join(plain(s) for s in content["skills"])}]
    return {
        "paper": PAPER,
        "density": max(0, min(density, MAX_DENSITY)),
        "title": f"{header.name or 'Resume'}",
        "header": {"name": header.name or "Your name", "lines": lines},
        "education": education,
        "experience": experience,
        "projects": projects,
        "other": list(other.values()),
        "achievements": [rich(plain(a)) for a in content.get("achievements") or []],
        "skills": skills,
        "skills_heading": "Technical Skills" if any(s["label"] for s in skills) else "Skills",
    }


def compile_pdf(data: dict[str, Any]) -> bytes:
    import typst  # a 28 MB native module: load it only when rendering

    pdf: bytes = typst.compile(
        _template(),
        font_paths=_font_set(),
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
    density: int = 0  # how far the layout tightened to fit (0: not at all)


def render(content: dict[str, Any], header: Header, phone: str) -> Rendered:
    """Render; while it's over one page, tighten the layout, then drop the lowest-ranked
    bullets and render again."""
    current = copy.deepcopy(content)
    dropped = rerenders = density = 0
    pdf = compile_pdf(document(current, header, phone, density))
    pages = page_count(pdf)
    while pages > 1 and density < MAX_DENSITY:
        density += 1
        rerenders += 1
        pdf = compile_pdf(document(current, header, phone, density))
        pages = page_count(pdf)
    while pages > 1 and dropped < MAX_DROPS:
        removed = 0
        while removed < BULLETS_PER_PASS and drop_lowest_bullet(current):
            removed += 1
        if not removed:
            break  # nothing left to drop
        dropped += removed
        rerenders += 1
        pdf = compile_pdf(document(current, header, phone, density))
        pages = page_count(pdf)
    return Rendered(
        pdf=pdf, pages=pages, content=current, dropped=dropped, rerenders=rerenders,
        density=density,
    )  # fmt: skip


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_")


def file_name(name: str, company: str, role: str) -> str:
    """<Name>_<Company>_<Role>.pdf with only letters, digits and underscores."""
    parts = [_slug(p) for p in (name or "Resume", company, role)]
    stem = "_".join(p for p in parts if p)[: MAX_FILE_NAME - 4].rstrip("_") or "Resume"
    return f"{stem}.pdf"
