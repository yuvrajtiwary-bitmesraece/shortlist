# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Outreach messages from the user's templates (spec 3.8, Appendix C).

No model writes these. The only model-written piece is the cold email's "why me" line
(why_me.py), and it's checked before it goes in.

Templates are filled by plain substitution of known placeholders, never `str.format`,
so a template can't reach into Python objects. A placeholder this kind doesn't know is
left exactly as typed (web's Settings form refuses those anyway).

A value can be missing (no location, a pasted job with no link, no GitHub). `render()`
then removes what would read badly: the label before an empty value ("LinkedIn:"), a
stray ". .", a line or " · " part left with nothing in it.
"""

import json
import re
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

KINDS = (
    "connection_note",
    "referral_request",
    "cold_email_subject",
    "cold_email_body",
    "followup",
)
COMMON = (
    "first_name",
    "company",
    "role",
    "location",
    "job_id",
    "job_link",
    "resume_link",
    "brief",
    "my_name",
)
ALLOWED: dict[str, frozenset[str]] = {kind: frozenset(COMMON) for kind in KINDS}
ALLOWED["cold_email_body"] = frozenset((*COMMON, "linkedin", "github", "why_me_line"))

NOTE_LIMIT = 200  # LinkedIn's limit for a connection note on a free account
NOTE_LIMIT_PREMIUM = 300
EMAIL_MAX_WORDS = 120
MAX_TEMPLATE_CHARS = 2000
# Until referrers arrive (Block 6) there's no name to greet: "Hi there".
GREETING_NAME = "there"

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
# "Resume: {resume_link}", "Brief about me : {brief}": a short label, then a value.
_LABELLED = re.compile(r"[A-Za-z][A-Za-z ]{0,30}?\s?:\s*\{([a-z_]+)\}")


@cache
def defaults() -> dict[str, str]:
    raw = (files("shortlist_ai.outreach") / "default_templates.json").read_text(encoding="utf-8")
    loaded: dict[str, str] = json.loads(raw)
    return loaded


def effective(templates: object) -> dict[str, str]:
    """The user's templates, with the defaults for any they haven't set."""
    out = dict(defaults())
    if isinstance(templates, dict):
        for kind in KINDS:
            value = templates.get(kind)
            if isinstance(value, str) and value.strip():
                out[kind] = value[:MAX_TEMPLATE_CHARS]
    return out


def fill(template: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(
        lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), template
    )


def drop_empty_labels(template: str, values: dict[str, str]) -> str:
    def drop(m: re.Match[str]) -> str:
        name = m.group(1)
        return "" if name in values and not values[name] else m.group(0)

    return _LABELLED.sub(drop, template)


def tidy_line(line: str) -> str:
    line = re.sub(r"\s+", " ", line).strip()
    line = re.sub(r"\(\s*\)\.?", "", line)  # "()" left by an empty value
    # "Pune. . Would" after an empty brief; "..." and "APIs. .NET" stay.
    line = re.sub(r"(?<!\.)(?!\.{3}(?!\.))\.(?:\s*\.)+(?!\w)", ".", line)
    line = re.sub(r"\s+([.,!?])(?=\s|$)", r"\1", line)
    line = re.sub(r"^(?:[,;:·]|\.(?!\w))\s*", "", line)  # ".NET Developer" keeps its dot
    line = re.sub(r"\s+[\u2014\u2013|\u00b7-]$", "", line)  # "Engineer application" + dash, no name
    line = re.sub(r"\s+", " ", line).strip()
    return line if re.search(r"[^\W_]", line) else ""


def render(template: str, values: dict[str, str]) -> str:
    """Fill a template, then tidy what empty values leave behind. A line (or a " · "
    part of one) that ends up with nothing in it is dropped; the template's own blank
    lines stay, at most one in a row."""
    out = []
    for line in template.replace("\r\n", "\n").split("\n"):
        if not line.strip():
            out.append("")
            continue
        parts = [tidy_line(fill(drop_empty_labels(p, values), values)) for p in line.split(" · ")]
        kept = [p for p in parts if p]
        if kept:
            out.append(" · ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def drop_location(template: str) -> str:
    template = re.sub(
        r"\s*,?\s*\b(?:based in|in|at|from|near)\s+\{location\}", "", template, flags=re.I
    )
    return template.replace("{location}", "")


def drop_role(template: str) -> str:
    template = re.sub(r"\{company\}'s \{role\} (role|position|job)", r"a \1 at {company}", template)
    template = re.sub(r"\b(?:the|a|an) \{role\} (role|position|job)", r"a \1", template)
    template = re.sub(r"\{role\} (role|position|job)", r"\1", template)
    return template.replace("{role}", "")


def drop_company(template: str) -> str:
    template = template.replace("{company}'s ", "the ")
    template = re.sub(r"\s*\b(?:at|with|for)\s+\{company\}", "", template)
    return template.replace("{company}", "")


def drop_job_id(template: str) -> str:
    template = re.sub(r"\(\s*Job ID:\s*\{job_id\}\s*\)\.?\s*", "", template)
    template = re.sub(r"Job ID:\s*\{job_id\}\.?\s*", "", template)
    return template.replace("{job_id}", "")


# "Remote", "Hybrid, Pune": how the job is done, so "role in Remote" isn't a place. Nor is
# "Multiple locations", "US - Remote", or a job board's list ("Bengaluru, India; Mumbai,
# India", "SF, NYC, Seattle, Toronto").
_NOT_A_PLACE = re.compile(
    r"\W*(?:(?:fully|100%)\s+)?"
    r"(?:remote|hybrid|on-?\s?site|in-?\s?office|anywhere|worldwide|work from home|wfh"
    r"|multiple|various|several|n/?a|tbd)\b|.*\bremote\b|[^;|]*[;|]|(?:[^,]*,){3}",
    re.I,
)
_ENDS_IN_S = re.compile(r"['\u2019]s$", re.I)  # "Dr. Reddy's", "BYJU'S"


def prepare(template: str, given: dict[str, str]) -> str:
    """Take out the phrases around job details this job doesn't have, so a missing
    company reads "the Backend Engineer role", not "'s Backend Engineer role"."""
    company = given.get("company") or ""
    if not company:
        template = drop_company(template)
    elif _ENDS_IN_S.search(company):
        template = re.sub(r"\{company\}['\u2019]s\b", "{company}", template)
    if not given.get("role"):
        template = drop_role(template)
    location = given.get("location") or ""
    if not location or _NOT_A_PLACE.match(location):
        template = drop_location(template)
    if not given.get("job_id"):
        template = drop_job_id(template)
    return template


# What a shortened brief can't end on: "B.Tech student @Vellore Institute of".
_LOOSE_END = re.compile(
    r"(?:(?<!\s)\s+(?:of|at|in|and|the|for|with|to|a|an|&|@|[-\u2013\u2014])|(?<![\s,;:(/&@-])[\s,;:(/&@-]+)$",
    re.I,
)


def _whole(words_kept: list[str]) -> str:
    text = " ".join(words_kept)
    while (shorter := _LOOSE_END.sub("", text)) != text:
        text = shorter
    return text


def brief_cuts(brief: str) -> list[str]:
    """Shorter and shorter versions of the brief: whole " | " parts off the end first,
    then words off the end of the first part (keeping at least two)."""
    parts = [p.strip() for p in brief.split("|") if p.strip()]
    cuts = [" | ".join(parts[:n]) for n in range(len(parts) - 1, 0, -1)]
    first = parts[0].split() if parts else []
    shorter = (_whole(first[:n]) for n in range(len(first) - 1, 1, -1))
    return [*cuts, *dict.fromkeys(text for text in shorter if " " in text)]


def cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    if " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:.") + "…"


@dataclass(frozen=True)
class Message:
    kind: str  # outreach_drafts.kind
    body: str
    subject: str = ""
    char_limit: int | None = None
    max_words: int | None = None
    shortened: tuple[str, ...] = ()  # what was cut to fit, in plain words

    @property
    def char_count(self) -> int:
        return len(self.body)

    @property
    def word_count(self) -> int:
        return words(self.body)


def _place(text: str) -> str:
    """A place as people write it: some job boards say "bangalore" or "Bangalore,India"."""
    text = re.sub(r",(?=\S)", ", ", text)
    return text.title() if text.islower() else text


def values(
    *,
    my_name: str,
    company: str,
    role: str,
    location: str = "",
    job_id: str = "",
    job_link: str = "",
    resume_link: str = "",
    brief: str = "",
    linkedin: str = "",
    github: str = "",
    why_me_line: str = "",
    first_name: str = GREETING_NAME,
) -> dict[str, str]:
    raw = {
        "first_name": first_name or GREETING_NAME,
        "company": company,
        "role": role,
        "location": _place(location),
        "job_id": job_id,
        "job_link": job_link,
        "resume_link": resume_link,
        "brief": brief.strip().rstrip("."),
        "my_name": my_name,
        "linkedin": linkedin,
        "github": github,
        "why_me_line": why_me_line,
    }
    return {k: " ".join(v.split()) for k, v in raw.items()}


def connection_note(template: str, given: dict[str, str], *, premium: bool) -> Message:
    """Shortened to LinkedIn's limit in the spec's order: the location, then the brief,
    then the role. The resume link is left out rather than sent in a note that doesn't
    fit; only then is the brief dropped, and as a last resort the text is cut."""
    limit = NOTE_LIMIT_PREMIUM if premium else NOTE_LIMIT
    v = dict(given)
    t = prepare(template, v)
    steps: list[str] = []

    def current() -> str:
        return render(t, v)

    text = current()
    if len(text) > limit and "{location}" in t:
        t = drop_location(t)
        steps.append("left out the location")
        text = current()
    cuts = brief_cuts(v.get("brief") or "")
    if len(text) > limit and cuts and "{brief}" in t:
        for shorter in cuts:
            v["brief"] = shorter
            text = current()
            if len(text) <= limit:
                break
        steps.append("shortened your brief")
    if len(text) > limit and "{role}" in t:
        t = drop_role(t)
        steps.append("left out the role")
        text = current()
    if len(text) > limit and v.get("resume_link") and "{resume_link}" in t:
        v["resume_link"] = ""
        steps.append("left out the resume link")
        text = current()
    if len(text) > limit and v.get("brief") and "{brief}" in t:
        v["brief"] = ""
        steps.append("left out your brief")
        text = current()
    if len(text) > limit:
        text = cut(text, limit)
        steps.append(f"cut it to {limit} characters")
    return Message("connection_note", text, char_limit=limit, shortened=tuple(steps))


def referral_request(template: str, given: dict[str, str]) -> Message:
    return Message("referral_request", render(prepare(template, given), given))


def cold_email(subject: str, body: str, given: dict[str, str]) -> Message:
    """Subject and body. Over 120 words, the brief is shortened; the user's own template
    text is never cut, so a long template shows its word count instead."""
    v = dict(given)
    subject, body = prepare(subject, v), prepare(body, v)
    title = " ".join(render(subject, v).split())
    text = render(body, v)
    steps: list[str] = []
    cuts = brief_cuts(v.get("brief") or "")
    if words(text) > EMAIL_MAX_WORDS and cuts and "{brief}" in body:
        for shorter in cuts:
            v["brief"] = shorter
            text = render(body, v)
            if words(text) <= EMAIL_MAX_WORDS:
                break
        steps.append("shortened your brief")
    return Message(
        "cold_email", text, subject=title, max_words=EMAIL_MAX_WORDS, shortened=tuple(steps)
    )
