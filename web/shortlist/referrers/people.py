# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""People at a company, read from Exa's people search (delta 2026-12-08).

Someone is kept only if what Exa returned says they work at the company now: a current
role in their job history or, with no job history, their profile's title line ending
in the company. Every reason tag comes from that record, never from a guess:
- alumni: a school in their education history is the user's college, or a passage of
  their profile names it;
- same role, HR, recruiter and level tags: the words of their current job title;
- "Also worked at …": a past employer in their history is one of the user's.
No email, phone number or address is read.
"""

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from . import query as q
from . import ranking, roles

_STOP = frozenset({"of", "and", "the", "at", "for", "in"})
_COMPANY_NOISE = frozenset(
    {"pvt", "private", "ltd", "limited", "inc", "llc", "llp", "corp", "corporation", "co",
     "company", "technologies", "technology", "tech", "labs", "solutions", "software",
     "india", "services", "group", "global", "the"}
)  # fmt: skip

# Names many different companies start with: "Tata Technologies" isn't "Tata Consultancy
# Services", so nothing in such a name is left out, and the bare name is only itself.
HOUSES = frozenset(
    {"tata", "mahindra", "reliance", "adani", "aditya", "bajaj", "godrej", "larsen", "jindal",
     "hinduja", "murugappa", "piramal"}
)  # fmt: skip
_LEGAL = frozenset({"pvt", "private", "ltd", "limited", "inc", "llc", "llp", "corp", "co", "the"})

HR = re.compile(
    r"\b(recruit\w*|talent|hr|hrbp|human resources|people partner|people operations|"
    r"staffing)\b",
    re.I,
)
RECRUITER = re.compile(r"\b(recruit\w*|talent acquisition|sourc\w*|staffing)\b", re.I)
# Managers of something other than people ("Product Manager"): not a level.
_NOT_A_LEVEL = re.compile(
    r"\b(product|program|project|account|relationship|success|marketing|sales|hr|talent|"
    r"community|office|brand)\s+manager\b"
    # Nor is working for a founder or a chief being one.
    r"|\bfounder['\u2019]?s['\u2019]?\s+office\b|\boffice of (?:the )?[a-z-]+\b"
    r"|\b(?:executive|personal)\s+(?:assistant|secretary)\b.*|\bassistant to\b.*",
    re.I,
)
LEVELS = (
    ("cxo", re.compile(r"\b(chief|cto|ceo|cfo|coo|cpo|founder|co-?founder)\b", re.I)),
    ("vp", re.compile(r"\b(vp|vice president|svp|avp)\b", re.I)),
    ("director", re.compile(r"\b(director|head)\b", re.I)),
    ("manager", re.compile(r"\b(manager|mgr|team lead|tech lead|engineering lead)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr|staff|principal|lead)\b", re.I)),
)
_LINKEDIN_TAIL = re.compile(r"(?<!\s)\s*[|\-–—]\s*linkedin\s*$", re.I)
_SEPARATOR = re.compile(r"(?<!\s)\s+[|\-–—·]\s+")
MAX_BREAK_DAYS = 92  # between two roles at one company; dates are often just months
_OPEN_END = frozenset({"", "present", "current", "now", "none", "null"})


def _ascii(text: object) -> str:
    return unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()


def words(text: object) -> list[str]:
    return re.findall(r"[a-z0-9]+", _ascii(text))


def _contains(haystack: Sequence[str], needle: Sequence[str]) -> bool:
    n = len(needle)
    return n > 0 and any(
        tuple(haystack[i : i + n]) == tuple(needle) for i in range(len(haystack) - n + 1)
    )


# --- Companies ---


def _name_words(name: object) -> list[str]:
    """The words of a company's name: not what's in brackets ("(TCS)", "(YC W22)"), and not
    a leading "The"."""
    text = str(name or "")
    found = words(re.sub(r"\([^()]*\)", " ", text)) or words(text)
    return found[1:] if len(found) > 1 and found[0] == "the" else found


def company_key(name: object) -> tuple[str, ...]:
    """ "Razorpay Software Pvt. Ltd." → ("razorpay",). The first word always counts:
    "Tech Mahindra" isn't "Mahindra"."""
    found = _name_words(name)
    noise = _LEGAL if found[:1] and found[0] in HOUSES else _COMPANY_NOISE
    return tuple(w for i, w in enumerate(found) if i == 0 or w not in noise)


def run_together(label: str, name: object) -> bool:
    """Whether `label` is the company's name as a web address writes it: "techmahindra",
    or cut short in a word like "Technologies": "hcltech" for "HCL Technologies"."""
    found = _name_words(name)
    for i in range(1, len(found) + 1):
        head = "".join(found[:i])
        if label == head and i == len(found):
            return True
        rest = label[len(head) :] if label.startswith(head) else ""
        cut_short = i < len(found) and found[i] in _COMPANY_NOISE and found[i].startswith(rest)
        if cut_short and len(rest) >= 4:
            return True
    return False


def _initials_of(short: Sequence[str], name: Sequence[str]) -> bool:
    """("tcs",) for ("tata", "consultancy", "services"): three words or more."""
    letters = "".join(w[0] for w in name if w not in _LEGAL)
    return len(short) == 1 and len(letters) >= 3 and short[0] == letters


# A web address's ending written into a company's name: "Parsewave.ai", "Cal.com",
# "Zepto.co.in". Only endings startups use, so "Node.js" and "Pvt.Ltd" stay as they are.
_TLDS = (
    "ai|io|com|co|app|dev|so|xyz|in|tech|org|net|me|gg|sh|cc|us|uk|ly|to|cloud|run|"
    "build|studio|tools|fm|tv|vc|hq|money|health|finance|team|work|world|site|space"
)
_WEB_ENDING = re.compile(rf"(?<=[a-z0-9])\.(?:{_TLDS})(?:\.[a-z]{{2}})?(?![a-z0-9])", re.I)
_HOST_NAME = re.compile(rf"\s*[a-z0-9][a-z0-9-]*\.(?:{_TLDS})(?:\.[a-z]{{2}})?\s*", re.I)
# Words a job post adds that the company's profile page often leaves out: "CodeRabbit AI"
# is "CodeRabbit" on most of its people's profiles.
_NAME_ENDINGS = frozenset({"ai", "hq", "app", "io"})
_SHORTEST_ALIAS = 3  # letters: "X.ai" isn't "X"


def company_aliases(name: object) -> tuple[tuple[str, ...], ...]:
    """Other names people's profiles give the company (delta 2026-12-09):
    "Parsewave.ai" → ("parsewave",), "CodeRabbit AI" → ("coderabbit",)."""
    key = company_key(name)
    found = [company_key(_WEB_ENDING.sub("", str(name or "")))]
    if len(key) > 1 and key[-1] in _NAME_ENDINGS:
        found.append(key[:-1])
    return tuple(a for a in dict.fromkeys(found) if a != key and len("".join(a)) >= _SHORTEST_ALIAS)


def search_name(name: str) -> str:
    """The company's name as people type it into a search: a name that's a web address
    loses its ending ("Parsewave.ai" → "Parsewave"); any other stays as it is."""
    if not _HOST_NAME.fullmatch(name):
        return name
    bare = _WEB_ENDING.sub("", name).strip()
    return bare if len(bare) >= _SHORTEST_ALIAS else name


def host_name(name: str) -> str:
    """The web address a company's name is, if it is one: "Parsewave.ai" → "parsewave.ai"."""
    return name.strip().lower() if _HOST_NAME.fullmatch(name) else ""


@dataclass(frozen=True)
class Company:
    """The company to match people against: by its name (with more words after it, as in
    "Razorpay Software"), its website's name, and, word for word, its other names."""

    keys: tuple[tuple[str, ...], ...]
    aliases: tuple[tuple[str, ...], ...] = ()
    name: str = ""

    @classmethod
    def of(cls, name: str, domain: str = "") -> "Company":
        keys = [company_key(name)]
        host = domain.strip().lower().removeprefix("www.")
        if host:
            keys.append((host.split(".")[0],))
        found = tuple(dict.fromkeys(k for k in keys if k))
        return cls(found, tuple(a for a in company_aliases(name) if a not in found), name)

    def matches(self, name: object) -> bool:
        """The whole name is this company (maybe with more words after it), or exactly
        one of its other names, or its initials ("TCS")."""
        key = company_key(name)
        if not key:
            return False
        if key in self.aliases:
            return True
        mine, theirs = _name_words(self.name), _name_words(name)
        if _initials_of(key, mine) or any(_initials_of(t, theirs) for t in self.keys):
            return True
        if len(key) == 1 and run_together(key[0], self.name):
            return True  # "HCLTech" for "HCL Technologies"
        for t in self.keys:
            if "".join(key) == "".join(t) or (len(t) == 1 and run_together(t[0], name)):
                return True
            if key[: len(t)] == t and not (len(t) == 1 and t[0] in HOUSES):
                return True
        return False

    def named_in(self, text: object) -> bool:
        found = words(text)
        return any(_contains(found, t) for t in self.keys)


# --- Colleges ---


# Names that are many colleges until their place is added.
_MANY_CAMPUSES = (
    ["indian", "institute", "technology"], ["iit"],
    ["national", "institute", "technology"], ["nit"],
    ["indian", "institute", "information", "technology"], ["iiit"],
    ["indian", "institute", "management"], ["iim"],
    ["amity", "university"],
)  # fmt: skip


def _school_forms(name: object) -> list[list[str]]:
    """ "Birla Institute of Technology, Mesra, Ranchi" → its name, then with the parts
    after its commas: [birla institute technology], [... ranchi], [... mesra],
    [... mesra ranchi]. The last one is the full name."""
    text = re.sub(r"\([^)]*\)", " ", _ascii(name))
    forms: list[list[str]] = []
    so_far: list[str] = []
    for part in text.split(","):
        found = [w for w in words(part) if w not in _STOP]
        if found:
            so_far = so_far + found
            if len(forms) > 1:
                forms.insert(1, forms[0] + found)  # the name and just this part
            forms.append(so_far)
    return forms


def _covers(short: Sequence[str], long: Sequence[str]) -> bool:
    """Every word of `short`, in order, is the next word of `long` or the initials of
    the next 2+ words ("bit" = birla institute technology), using up all of `long`."""
    i = 0
    for word in short:
        if i < len(long) and long[i] == word:
            i += 1
            continue
        for j in range(i + 2, len(long) + 1):
            if "".join(w[0] for w in long[i:j]) == word:
                i = j
                break
        else:
            return False
    return i == len(long)


def same_school(a: object, b: object) -> bool:
    """ "BIT Mesra" and "Birla Institute of Technology, Mesra" are the same; "BIT Mesra"
    and "Birla Institute of Technology and Science, Pilani" aren't, and nor are two
    campuses: one of the two names has to match in full, place included."""
    mine, theirs = _school_forms(a), _school_forms(b)
    if not mine or not theirs:
        return False
    if mine[-1] == theirs[-1]:
        return True
    if mine[-1] in _MANY_CAMPUSES or theirs[-1] in _MANY_CAMPUSES:
        return False  # "Indian Institute of Technology": which one?
    return any(
        (fa is mine[-1] or fb is theirs[-1]) and (fa == fb or _covers(fa, fb) or _covers(fb, fa))
        for fa in mine
        for fb in theirs
    )


def school_phrases(names: Iterable[str]) -> list[tuple[str, ...]]:
    """Ways a profile's text may name the college, at least 2 words each: its forms (with
    a place, if it has one: without it, the words begin other colleges' names too), and
    each with its first 3+ words as initials ("bit mesra")."""
    found: set[tuple[str, ...]] = set()
    for name in names:
        forms = _school_forms(name)
        for form in forms[1:] or forms:
            if form in _MANY_CAMPUSES:
                continue
            found.add(tuple(form))
            for k in range(3, len(form)):
                found.add(("".join(w[0] for w in form[:k]), *form[k:]))
    return sorted(p for p in found if len(p) >= 2)


def names_school(text: str, phrases: Sequence[tuple[str, ...]]) -> bool:
    found = [w for w in words(text) if w not in _STOP]
    return any(_contains(found, p) for p in phrases)


# --- One search result ---


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    title: str  # their current job title at the company
    start: date | None  # when they started it, if their history says
    location: str
    url: str  # their profile
    schools: tuple[str, ...] = ()
    past_companies: tuple[str, ...] = ()
    passages: str = ""  # the parts of their profile Exa highlighted


def _date(value: object) -> date | None:
    text = str(value or "").strip().split("T", 1)[0]
    return q.parse_date(text)


def _span(item: dict[str, Any]) -> dict[str, Any]:
    span = item.get("dates")
    return span if isinstance(span, dict) else {}


def _is_current(item: dict[str, Any], *, first: bool) -> bool:
    """A role with no end date is current; a role with no dates at all, only if it's
    listed first (the latest)."""
    span = _span(item)
    if not span:
        return first
    return str(span.get("to") or "").strip().lower() in _OPEN_END


def _joined(role: dict[str, Any], there: Sequence[dict[str, Any]]) -> date | None:
    """When they joined: the start of the first of their roles there that led to this one
    without a break. A promotion starts a new role, not a new job."""
    start = _date(_span(role).get("from"))
    spans = [(_date(_span(w).get("from")), _date(_span(w).get("to"))) for w in there]
    dated = [(began, ended) for began, ended in spans if began is not None]
    for began, ended in sorted(dated, key=lambda e: e[0], reverse=True):
        if start is None or began >= start:
            continue
        if ended is not None and (start - ended).days > MAX_BREAK_DAYS:
            break  # they left, and came back
        start = began
    return start


def _company_name(item: dict[str, Any]) -> str:
    company = item.get("company")
    if isinstance(company, dict):
        return str(company.get("name") or "")
    return str(company or "")


def _institution(item: object) -> str:
    if not isinstance(item, dict):
        return ""
    institution = item.get("institution")
    if isinstance(institution, dict):
        return str(institution.get("name") or "").strip()
    return str(institution or "").strip()


def _location(value: object) -> str:
    if isinstance(value, dict):
        parts = (value.get(k) for k in ("name", "city", "region", "country"))
        return ", ".join(str(p) for p in parts if p)[:200]
    return str(value or "")[:200]


_PRONOUNS = re.compile(r"\((?:she|he|they)\b[^()]*\)", re.IGNORECASE)


def clean_name(value: object) -> str:
    """A person's name as shown, or "" if it doesn't look like one."""
    text = " ".join(_PRONOUNS.sub(" ", str(value or "")).split())
    if not 2 <= len(text) <= 80 or re.search(r"[\d@/:]", text):
        return ""
    return ranking.words_title(text)


def from_title(line: object, company: Company) -> tuple[str, str] | None:
    """(name, job title) from a profile's title line when it ends with the company:
    "Asha Verma - Software Engineer II - Razorpay | LinkedIn", or "… - SDE at Razorpay"."""
    text = _LINKEDIN_TAIL.sub("", " ".join(str(line or "").split()))
    parts = [p for p in _SEPARATOR.split(text) if p]
    if len(parts) < 2:
        return None
    name, rest = clean_name(parts[0]), parts[1:]
    last = rest[-1]
    title = ""
    if company.matches(last):
        title = rest[0] if len(rest) > 1 else ""
    else:
        role, at, where = last.rpartition(" at ")
        if not at or not company.matches(where):
            return None
        title = role
    if not name:
        return None
    return name, " ".join(title.split())[:200]


def _person_entity(result: dict[str, Any]) -> dict[str, Any] | None:
    for entity in result.get("entities") or []:
        if isinstance(entity, dict) and entity.get("type") == "person":
            props = entity.get("properties")
            return {**entity, "properties": props if isinstance(props, dict) else {}}
    return None


def parse(result: dict[str, Any], company: Company) -> Person | None:
    """The person in one search result, or None unless they work at `company` now."""
    url = str(result.get("url") or "").strip()[:500]
    passages = " … ".join(h for h in result.get("highlights") or [] if isinstance(h, str))
    entity = _person_entity(result)
    props: dict[str, Any] = entity["properties"] if entity else {}
    work = [w for w in props.get("workHistory") or [] if isinstance(w, dict)]
    start: date | None = None
    past: tuple[str, ...] = ()
    if work:
        current = [
            w
            for n, w in enumerate(work)
            if company.matches(_company_name(w)) and _is_current(w, first=n == 0)
        ]
        if not current:
            return None
        role = max(current, key=lambda w: _date(_span(w).get("from")) or date.min)
        title = " ".join(str(role.get("title") or "").split())[:200]
        start = _joined(role, [w for w in work if company.matches(_company_name(w))])
        name = clean_name(
            props.get("name") or f"{props.get('firstName') or ''} {props.get('lastName') or ''}"
        )
        if not name:
            from_line = from_title(result.get("title"), company)
            name = from_line[0] if from_line else ""
        others = (_company_name(w) for w in work if w is not role)
        past = tuple(dict.fromkeys(c for c in others if c.strip() and not company.matches(c)))
    else:
        from_line = from_title(result.get("title"), company)
        if from_line is None:
            return None
        name, title = from_line
        name = clean_name(props.get("name")) or name
    if not name:
        return None
    ident = str(entity.get("id") or "") if entity else ""
    if not ident:
        if not url:
            return None
        ident = "u:" + hashlib.sha256(url.encode()).hexdigest()[:40]
    return Person(
        id=ident[:100],
        name=name[:200],
        title=title,
        start=start,
        location=_location(props.get("location")),
        url=url,
        schools=tuple(
            s for s in (_institution(e) for e in props.get("educationHistory") or []) if s
        ),
        past_companies=past[:10],
        passages=passages[:2000],
    )


# --- What the record shows, in the cascade's terms ---


def levels(title: str) -> tuple[str, ...]:
    text = _NOT_A_LEVEL.sub(" ", title)
    return tuple(level for level, pattern in LEVELS if pattern.search(text))


@dataclass(frozen=True)
class College:
    names: tuple[str, ...]  # the user's spellings of it
    phrases: tuple[tuple[str, ...], ...]

    @classmethod
    def of(cls, *names: str) -> "College":
        kept = tuple(n for n in dict.fromkeys(n.strip() for n in names) if n)
        return cls(kept, tuple(school_phrases(kept)))

    def includes(self, person: Person) -> bool:
        if any(same_school(s, n) for s in person.schools for n in self.names):
            return True
        return bool(person.passages) and names_school(person.passages, self.phrases)


def facts(person: Person, t: q.Target, college: College) -> q.Facts:
    """What ranking and reasons need about a person found by web search: the role comes
    from the words of their title, in the role names of roles.py."""
    title = person.title
    hr = bool(HR.search(title))
    pattern = re.compile(rf"\b{t.role.titles}\b", re.I) if t.role and t.role.titles else None
    if t.role and pattern and not hr and pattern.search(title):
        role, sub_role = t.role.role, (t.role.sub_roles[0] if t.role.sub_roles else "")
    elif hr:
        role = roles.HR_ROLE
        sub_role = roles.RECRUITING if RECRUITER.search(title) else roles.HR_ROLE
    else:
        role, sub_role = "", ""
    location = _ascii(person.location)
    return q.Facts(
        id=person.id,
        role=role,
        sub_role=sub_role,
        levels=levels(title),
        start=person.start,
        alumni=bool(college.names) and college.includes(person),
        in_city=bool(location) and any(city in location for city in t.cities),
    )


@dataclass(frozen=True)
class Pick:
    person: Person
    facts: q.Facts
    bucket: str


def _order(person: Person, f: q.Facts, bucket: str) -> tuple[Any, ...]:
    return ranking.sort_key(bucket, f.start, f.sub_role, f.levels)


def choose(found: Sequence[tuple[Person, q.Facts]], t: q.Target) -> list[Pick]:
    """Everyone found, in order: alumni, long-serving people in the same role, the same
    role, HR in the job's city, then the rest by time at the company."""
    pool = [Pick(p, f, q.ALUMNI if f.alumni else q.classify(f, t)) for p, f in found]
    pool.sort(key=lambda pick: _order(pick.person, pick.facts, pick.bucket))
    return pool


_NO_EMPLOYER = re.compile(
    r"^\W*(?:freelanc\w*|self[- ]?employed|independent|upwork|fiverr|stealth|confidential|"
    r"personal projects?|various)\b",
    re.I,
)


def worked_together(person: Person, my_companies: Sequence[str]) -> str:
    """The first of the user's past employers this person also worked at, as the user
    writes it, or "". Working for oneself isn't a shared employer."""
    for mine in my_companies:
        if _NO_EMPLOYER.search(mine):
            continue
        target = Company.of(mine)
        if target.keys and any(target.matches(theirs) for theirs in person.past_companies):
            return mine
    return ""
