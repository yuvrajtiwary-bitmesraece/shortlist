# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Resume PDF with Typst (spec 3.7).

`typst` compiles in-process to PDF bytes; the data goes in as JSON (sys.inputs.data).
Only the XCharter fonts in pdf/fonts are used (Bitstream Charter's free license, see
pdf/fonts/LICENSE.txt), so the output never depends on the machine's fonts.

Contact details are put back here, for the PDF only: the evidence and bullets the
model saw carry tokens such as [URL_2], and the header comes from the profile.

Links never print as raw addresses. A resume's hyperlinks come out of the PDF as the
link text followed by the address ("#870 https://github.com/…/pull/870"), so `rich()`
turns the address back into a link on that text: on the matching "#123" for a pull
request or issue, on a word naming its site ("CodeChef … https://codechef.com/…"),
else on the word just before it. An address that is part of the sentence
("on https://…") reads as its site's name when that is a name ("on LeetCode",
"PR #851"), else short, without its scheme or query. In a skills line every address
reads as its site's name ("Competitive Programming: CodeChef, LeetCode").

If the resume runs over one page, the type and spacing tighten (up to `MAX_DENSITY`
steps), and only then the lowest-ranked bullets are dropped, two at a time, until it
fits (at most `MAX_DROPS`). If even that isn't enough, nothing is dropped and it runs to
a second page.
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
_SEPARATORS = frozenset("-\u2013\u2014|:\u2022\u00b7")
_PUNCT_RUN = re.compile(r"[.,;:]{2,}")
_LABELS = {  # the first that matches wins: a subdomain before its domain
    "gist.github.com": "Gist",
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
    # Competitive programming profiles.
    "codechef.com": "CodeChef",
    "leetcode.com": "LeetCode",
    "leetcode.cn": "LeetCode",
    "codeforces.com": "Codeforces",
    "hackerrank.com": "HackerRank",
    "hackerearth.com": "HackerEarth",
    "atcoder.jp": "AtCoder",
    "geeksforgeeks.org": "GeeksforGeeks",
    "topcoder.com": "Topcoder",
    "interviewbit.com": "InterviewBit",
    "spoj.com": "SPOJ",
    "codolio.com": "Codolio",
    # Papers and publications.
    "doi.org": "Paper",
    "ieeexplore.ieee.org": "Paper",
    "dl.acm.org": "Paper",
    "link.springer.com": "Paper",
    "sciencedirect.com": "Paper",
    "researchgate.net": "Paper",
    "semanticscholar.org": "Paper",
    "openreview.net": "Paper",
    "ssrn.com": "Paper",
    "aclanthology.org": "Paper",
    "scholar.google.com": "Scholar",
    # Writing, certificates and design.
    "dev.to": "Article",
    "hashnode.dev": "Article",
    "substack.com": "Article",
    "credly.com": "Certificate",
    "coursera.org": "Certificate",
    "udemy.com": "Certificate",
    "behance.net": "Behance",
    "dribbble.com": "Dribbble",
    "figma.com": "Figma",
}
# A pull request or issue on GitHub reads "PR #851" / "Issue #12", not "GitHub".
_GITHUB_ITEM = re.compile(r"^/[^/]+/[^/]+/(pull|issues)/(\d+)")
_ITEM_WORDS = frozenset({"pr", "pull", "request", "issue"})
# In a sentence these keep the short address: common nouns ("at Paper" doesn't read),
# and code hosts, whose path names the project ("at github.com/asha/ledger").
_SHORT_IN_SENTENCES = frozenset(
    {
        "Video",
        "Drive",
        "Doc",
        "Paper",
        "Article",
        "Certificate",
        "Scholar",
        "GitHub",
        "GitLab",
        "Gist",
    }
)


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


# Emoji, their joiners, icon-font characters, and the symbols among U+2600-27BF that
# neither XCharter nor typst's own fonts have (rendered one by one, 2026-12-26): each
# would print as an empty box.
_NO_GLYPH = re.compile(
    "[\U0001f000-\U0001faff\ue000-\uf8ff\ufe0f\u200d"
    "\u2607\u2608\u2630-\u2637\u268c-\u268f\u269d-\u269f\u26a8\u26a9\u26b0\u26b1\u26b3-\u26ff"
    "\u2700\u2705\u270a\u270b\u2727-\u2729\u274c\u274e\u2753-\u2755\u2757\u275f\u2760"
    "\u2780-\u2793\u2795-\u2797\u27b0]"
)
_TIMES = str.maketrans("\u2715\u2716", "\u00d7\u00d7")  # "3\u2715 faster": the same box
# A power reaches the evidence as "10^6" (the resume reader keeps it apart from "106"):
# on the page it's raised again.
_POWER = re.compile(r"(?<=[A-Za-z0-9)])\^(-?\d{1,3})(?![\w.])")
_RAISED = str.maketrans(
    "0123456789-", "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207b"
)


def _printed(text: str) -> str:
    """The text with only what the PDF's fonts can print."""
    text = _NO_GLYPH.sub("", text.translate(_TIMES))
    return _POWER.sub(lambda m: m.group(1).translate(_RAISED), text)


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


def _site(url: str) -> str:
    """The site's name for a link ("PR #851", "CodeChef", "Paper"), or "" if unknown."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    if host == "github.com":
        m = _GITHUB_ITEM.match(parts.path)
        if m:
            return f"{'PR' if m.group(1) == 'pull' else 'Issue'} #{m.group(2)}"
    for domain, name in _LABELS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return ""


def label(url: str, kind: str) -> str:
    """What a link reads as on an entry's line: "GitHub", "PR #851", "Live", …"""
    return _site(url) or ("Live" if kind == "projects" else "Link")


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


def _numbered(words: list[_Word], url: str) -> _Word | None:
    """The "#870" (or the "870" of "PR 870") a pull request or issue link belongs on."""
    number = re.search(r"/(\d+)/?$", urlsplit(url).path)
    if not number:
        return None
    n = number.group(1)
    for i, w in enumerate(words):
        if w.url is not None:
            continue
        if w.core == f"#{n}" or (w.core == n and i and words[i - 1].core.casefold() in _ITEM_WORDS):
            return w
    return None


def _named(words: list[_Word], url: str) -> _Word | None:
    """An unlinked word earlier in the same clause that names the link's site, so
    "CodeChef (max 1650) https://codechef.com/…" links "CodeChef", not "1650)"."""
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    names = {n for n in (_site(url).casefold(), host.split(".")[0]) if n}
    for i in range(len(words) - 1, -1, -1):
        w = words[i]
        if w.url is None and w.core.casefold() in names:
            return w
        if i < len(words) - 1 and any(p in w.post for p in ",;:"):
            return None  # an earlier clause: "Programming:", "LeetCode,"
    return None


def _after_item(word: _Word) -> bool:
    """A word a pull request's number can follow alone: "PRs", "issues", or "#851"."""
    core = word.core.casefold()
    return (
        core in _ITEM_WORDS
        or core.rstrip("s") in _ITEM_WORDS
        or (word.url is not None and core.startswith("#"))
    )


def _shown(url: str, labels: bool) -> str:
    """How an address with no word of its own reads. In a list (`labels`) every known
    site reads as its name; in a sentence only names and pull requests do ("on LeetCode",
    "in PR #851"), and other addresses show short ("at github.com/asha/ledger")."""
    site = _site(url)
    if site and (labels or site not in _SHORT_IN_SENTENCES):
        return site
    return short_url(url)


def rich(text: str, bold_words: int = 0, *, labels: bool = False) -> list[dict[str, Any]]:
    """`text` as runs {t, url, bold} for the template, addresses turned into links.

    `labels`: the text is a list (a skills line), so an address never links the word
    before it unless that word names its site; it reads as the site's name instead."""
    words: list[_Word] = []
    for token in text.split():
        m = _URL_TOKEN.match(token)
        if m is None:
            words.append(_word(token))
            continue
        lead, url, trail = m.groups()
        target = _numbered(words, url) or _named(words, url)
        if target is None and not labels and words and not lead and _anchor(words[-1]):
            target = words[-1]
        if target is None:
            shown = _shown(url, labels)
            if shown.startswith(("PR #", "Issue #")) and words and _after_item(words[-1]):
                shown = shown[shown.index("#") :]  # "PRs #851 #756", not "PRs PR #851 PR #756"
            words.append(_Word(lead, shown, trail, url))
            continue
        target.url = url
        if words[-1] is not target and words[-1].core in _SEPARATORS:
            words.pop()  # "GitHub | https://…": it stood between the two
        if lead and trail[:1] in (")", "]"):
            trail = trail[1:]  # "(https://…)" goes with both its brackets
        if trail and words:
            words[-1].post = _tidy(words[-1].post + trail)
    # "LeetCode: https://… (Knight)": the colon announced the address, now on the word.
    for i, w in enumerate(words):
        after = words[i + 1] if i + 1 < len(words) else None
        if w.url and w.post == ":" and (after is None or after.url or after.pre.startswith("(")):
            w.post = "," if after and after.url else ""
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
    """A bare CGPA reads "CGPA: 7.59", and one of 4 or less "GPA: 3.8" (the 4-point
    scale); anything else as written."""
    s = score.strip()
    if re.fullmatch(r"\d{1,2}(?:\.\d+)?", s) and float(s) <= 10:
        return f"{'GPA' if float(s) <= 4 else 'CGPA'}: {s}"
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


def _skills(lines: list[str]) -> list[dict[str, Any]]:
    """ "Label: the rest" lines, links in the rest read as their site's name
    ("Competitive Programming: CodeChef, LeetCode", in link blue)."""
    out = []
    for line in lines:
        text = " ".join(line.split())
        m = re.match(r"([^:]{1,40}):(?!//)\s*(.+)", text)  # not the colon of "https://"
        name, rest = (m.group(1), m.group(2)) if m else ("", text)
        if rest:
            out.append({"label": name, "runs": rich(rest, labels=True)})
    return out


def document(
    content: dict[str, Any], header: Header, phone: str, density: int = 0
) -> dict[str, Any]:
    """The JSON the template reads."""

    def plain(text: str) -> str:
        # Before the contact details go back in: a link's own text is never changed.
        return " ".join(unmask(_printed(text or ""), header, phone).split())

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
        skills = [
            {"label": "", "runs": rich(", ".join(plain(s) for s in content["skills"]), labels=True)}
        ]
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
    bullets and render again. A resume that dropping `MAX_DROPS` lines can't bring down to
    one page keeps them all: it's a longer resume, and losing lines wouldn't change that."""
    current = copy.deepcopy(content)
    dropped = 0
    pdf = compile_pdf(document(current, header, phone))
    pages = page_count(pdf)
    whole = [(pages, 0, pdf)]  # everything in it, at each density tried
    while pages > 1 and len(whole) <= MAX_DENSITY:
        density = len(whole)
        pdf = compile_pdf(document(current, header, phone, density))
        pages = page_count(pdf)
        whole.append((pages, density, pdf))
    rerenders = density = len(whole) - 1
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
    if pages > 1:  # the fewest pages, then the roomiest layout
        pages, density, pdf = min(whole, key=lambda w: w[:2])
        current, dropped = copy.deepcopy(content), 0
    return Rendered(
        pdf=pdf, pages=pages, content=current, dropped=dropped, rerenders=rerenders,
        density=density,
    )  # fmt: skip


# Letters NFKD can't split into a plain letter and an accent.
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ß": "ss"})


def _slug(text: str) -> str:
    spelled = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    ascii_text = spelled.encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_")


def file_name(name: str, company: str, role: str) -> str:
    """<Name>_<Company>_<Role>.pdf with only letters, digits and underscores."""
    parts = [_slug(p) for p in (name or "Resume", company, role)]
    stem = "_".join(p for p in parts if p)[: MAX_FILE_NAME - 4].rstrip("_") or "Resume"
    return f"{stem}.pdf"
