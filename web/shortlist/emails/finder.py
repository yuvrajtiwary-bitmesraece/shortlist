# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Finding work emails without anyone's key (delta 2026-12-08).

Shortlist finds addresses itself, only from public sources:

1. The company's email domain: the one saved on the job, an address or link in the job
   post, the job post's own site, or Exa's company search (one search, about $0.007).
2. Addresses published at that domain, looked for at the same time:
   - the company's own site: the usual pages (home, contact, careers, about, team,
     privacy, security.txt) and the ones its sitemap and home page link to that are
     likely to name people (team, leadership, press, news, blog authors), up to 30
     pages, as its robots.txt allows; including addresses Cloudflare hides;
   - pages across the web that mention "@domain" (one Exa "lite" search with page
     text, about $0.034), except GitHub's and LinkedIn's.
   Each address is paired with the name written next to it when the name fits it
   ("Priya Nair, priya@…"), which tells whose it is and how the company's look.
3. The company's pattern ("firstname.lastname@"), only when at least 2 people's public
   addresses agree and 60% of them fit it. Applied to someone's name it gives a
   *likely* address: shown as likely, because nothing checks it and it can bounce.
4. On request, one person: pages that mention their name and "@domain" (one Exa "lite"
   search, about $0.012). What turns up also helps work out the pattern.
5. When nothing public shows the pattern, a guess for one person, on request: the
   common forms one at a time (`next_guess`). The user sends one email and tells
   Shortlist whether it bounced; one that goes through shows the pattern for everyone
   (emails/services.py, delta 2026-12-08). The domain's mail provider, from its MX
   records, says how fast a bounce comes back.

Nothing is sent to anyone. Names and addresses are never logged, only counts.

Never GitHub (delta 2026-12-08): its Acceptable Use Policies and API terms forbid using
information from GitHub, through the API or otherwise, "for the purposes of sending
unsolicited emails to users". So no commit authors, no GitHub pages from the web search,
and no GitHub token is involved.
"""

import contextvars
import html
import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from shortlist.common import outside
from shortlist.jobs import fetch
from shortlist.referrers import exa
from shortlist.referrers.people import HOUSES, company_key, run_together
from shortlist.referrers.ranking import TITLES

logger = logging.getLogger(__name__)

# --- Addresses in text ---

_EMAIL = re.compile(
    r"(?<![\w.%+-])([a-z0-9][a-z0-9._%+-]{0,63})@([a-z0-9-]+(?:\.[a-z0-9-]+)+)", re.I
)
# Cloudflare's "email protection": the address XORed with the first byte, in hex.
_CF_EMAIL = re.compile(
    r"data-cfemail=\"([0-9a-f]{4,400})\"|/cdn-cgi/l/email-protection#([0-9a-f]{4,400})", re.I
)


def cf_decode(hexed: str) -> str:
    try:
        data = bytes.fromhex(hexed)
    except ValueError:
        return ""
    if len(data) < 2:
        return ""
    return bytes(b ^ data[0] for b in data[1:]).decode("utf-8", "ignore")


# Characters written as codes: in a page's scripts ("\\u003ecareers@", "\\ncareers@") and in
# links ("mailto:%20careers%40"). Read as they stand, they glue onto the address or hide it.
_CODED = re.compile(r"\\(?:u00|x)([0-7][0-9a-f])|\\[nrt]|%([2-7][0-9a-f]|0[9ad])", re.I)


def _decoded(text: str) -> str:
    def character(match: re.Match[str]) -> str:
        code = match.group(1) or match.group(2)
        return chr(int(code, 16)) if code else " "

    return _CODED.sub(character, html.unescape(text))


def addresses(text: str, domain: str) -> list[str]:
    """Addresses at exactly `domain` in text or HTML, lower-case, each once."""
    hidden = " ".join(cf_decode(a or b) for a, b in _CF_EMAIL.findall(text))
    found = []
    for local, host in _EMAIL.findall(f"{_decoded(text)} {hidden}"):
        local, host = local.lower().strip("."), host.lower().rstrip(".")
        if host == domain and local and ".." not in local:
            found.append(f"{local}@{host}")
    return list(dict.fromkeys(found))


# --- What an address is for ---

HIRING = "hiring"  # careers@, jobs@, recruiting@: write to these about a job
GENERAL = "general"  # hello@, contact@: fine at a small company
PERSON = "person"  # someone's own address
SKIP = "skip"  # support@, privacy@, noreply@: not for this

_HIRING = frozenset(
    {"careers", "career", "jobs", "job", "hiring", "hire", "recruiting", "recruitment",
     "recruiter", "recruiters", "talent", "hr", "people", "join", "joinus", "work",
     "workwithus", "internships", "internship", "interns", "campus", "ta", "resume",
     "resumes", "cv", "cvs", "apply", "applications", "hrd", "hrteam", "hrdesk", "hrdept",
     "hrindia", "hrops", "hradmin", "hroffice", "hrmanager", "hrhead", "hrinfo"}
)  # fmt: skip
_HIRING_START = ("career", "recruit", "talent", "hiring", "jobs", "internship")
# The same as one word of several: "hr.india", "campus.hiring". Not "job" or "cv", which
# are also in names ("job.varghese", "cv.raman").
_HIRING_WORDS = frozenset(
    {"careers", "career", "jobs", "hiring", "recruiting", "recruitment", "recruiter",
     "recruiters", "talent", "hr", "hrd", "internships", "internship", "resume", "resumes"}
)  # fmt: skip
_SKIP_WORDS = frozenset(
    {"support", "helpdesk", "security", "legal", "billing", "sales", "press", "grievance",
     "abuse", "eeo", "eeoc", "benefits", "ethics", "compliance", "gdpr", "dpo", "protection"}
)  # fmt: skip
_GENERAL = frozenset({"hello", "hi", "hey", "contact", "info", "team", "founders", "office"})
_SKIP = frozenset(
    {"support", "help", "privacy", "security", "legal", "abuse", "dpo", "press", "media",
     "pr", "sales", "billing", "admin", "webmaster", "postmaster", "hostmaster",
     "notifications", "notification", "feedback", "partners", "partnerships", "marketing",
     "investors", "ir", "compliance", "gdpr", "accounts", "accounting", "finance",
     "invoice", "invoices", "payments", "newsletter", "news", "events", "community",
     "devrel", "docs", "status", "ops", "it", "root", "test", "example", "email", "mail",
     "your", "yourname", "name", "user", "username", "firstname", "first.last", "you",
     "firstname.lastname", "first_last", "name.surname", "john.doe", "jane.doe", "johndoe",
     "grievance", "nodal", "escalation", "refunds", "orders", "service", "care",
     "customercare", "customer", "enquiry", "enquiries", "inquiries", "bugs", "bug",
     "reports", "report", "vulnerability", "hackerone", "bounty", "store", "shop"}
)  # fmt: skip
# Job posts also name an address for "reasonable accommodations", privacy, or fake recruiters.
_SKIP_PARTS = ("noreply", "no-reply", "donotreply", "do-not-reply", "bounce", "unsubscribe",
               "mailer", "daemon", "accommodat", "accomodat", "accessib", "disabilit",
               "privacy", "fraud", "phish")  # fmt: skip


def kind(email: str) -> str:
    local = email.split("@", 1)[0].split("+", 1)[0]
    if any(p in local for p in _SKIP_PARTS):
        return SKIP
    words = set(re.split(r"[._\d-]+", local))
    if local in _HIRING or local.startswith(_HIRING_START) or words & _HIRING_WORDS:
        return HIRING
    if local in _GENERAL:
        return GENERAL
    if local in _SKIP or words & _SKIP_WORDS:
        return SKIP
    if re.fullmatch(r"[0-9a-f]{12,}|\d+", local) or len(local) > 40:
        return SKIP
    return PERSON


# --- Names and the company's pattern ---


# Letters NFKD can't split into a plain letter and an accent.
_LETTERS = str.maketrans(
    {"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ß": "ss", "æ": "ae", "Æ": "AE",
     "œ": "oe", "Œ": "OE", "\u0131": "i"}
)  # fmt: skip


def fold(text: object) -> str:
    """ "Zoë O'Brien-Iyer" → "zoe obrien iyer": letters, lower-case, one space apart."""
    spelled = str(text or "").translate(_LETTERS)
    plain = unicodedata.normalize("NFKD", spelled).encode("ascii", "ignore").decode()
    plain = re.sub(r"['’`]", "", plain.lower())
    return " ".join(re.findall(r"[a-z]+", plain))


_TITLES = TITLES | {"ca"}
# After a surname: degrees, certificates, and Jr. or III. Ph.D. folds to two words.
_AFTER_NAME = frozenset(
    {"phd", "mba", "jr", "sr", "ii", "iii", "iv", "pmp", "cfa", "cpa", "msc", "mtech", "btech",
     "csm", "cissp", "shrm", "gphr"}
)  # fmt: skip
_AFTER_NAME_PAIRS = (["ph", "d"], ["m", "tech"], ["b", "tech"])
_NAME_ENDS = re.compile(r"[|•·]|\s[-–—]\s")  # "Amit Jain | Hiring SDEs"


def _only_name(name: object) -> str:
    """The name without "(She/Her)", what follows a "|", or ", PhD". "Verma, Asha" stays."""
    text = re.sub(r"\([^()]*\)", " ", str(name or ""))
    text = _NAME_ENDS.split(text, maxsplit=1)[0]
    before, _, _ = text.partition(",")
    return before if len(fold(before).split()) > 1 else text


def name_parts(name: object) -> tuple[str, str]:
    """(first, last): "Asha K. Verma" → ("asha", "verma"); "Ajinkya G." → ("ajinkya", "g")."""
    words = [w for w in fold(_only_name(name)).split() if w not in _TITLES]
    while len(words) > 1 and (words[-1] in _AFTER_NAME or words[-2:] in _AFTER_NAME_PAIRS):
        del words[-1 if words[-1] in _AFTER_NAME else -2 :]
    if not words:
        return "", ""
    return words[0], (words[-1] if len(words) > 1 else "")


# f: first name, s: surname
FORMATS: dict[str, Callable[[str, str], str]] = {
    "first": lambda f, s: f,
    "first.last": lambda f, s: f"{f}.{s}",
    "firstlast": lambda f, s: f + s,
    "flast": lambda f, s: f[0] + s,
    "f.last": lambda f, s: f"{f[0]}.{s}",
    "first_last": lambda f, s: f"{f}_{s}",
    "first-last": lambda f, s: f"{f}-{s}",
    "firstl": lambda f, s: f + s[0],
    "first.l": lambda f, s: f"{f}.{s[0]}",
    "last": lambda f, s: s,
    "last.first": lambda f, s: f"{s}.{f}",
    "lastf": lambda f, s: s + f[0],
}
LABELS = {
    "first": "firstname@",
    "first.last": "firstname.lastname@",
    "firstlast": "firstnamelastname@",
    "flast": "initial + lastname@",
    "f.last": "initial.lastname@",
    "first_last": "firstname_lastname@",
    "first-last": "firstname-lastname@",
    "firstl": "firstname + initial@",
    "first.l": "firstname.initial@",
    "last": "lastname@",
    "last.first": "lastname.firstname@",
    "lastf": "lastname + initial@",
}
_INITIAL_OF_LAST = frozenset({"firstl", "first.l"})
# Fitting one of these alone doesn't say whose address it is ("asha@" could be anyone
# called Asha), unless it's the company's pattern.
LOOSE_FORMS = frozenset({"first", "last"})


def usable(form: str, first: str, last: str) -> bool:
    if len(first) < 2:
        return False
    if form == "first":
        return True
    if form in _INITIAL_OF_LAST:
        return bool(last)
    return len(last) >= 2


def fits(local: str, first: str, last: str) -> set[str]:
    """The formats that turn this name into this address's local part."""
    return {
        f for f, make in FORMATS.items() if usable(f, first, last) and make(first, last) == local
    }


@dataclass(frozen=True)
class Pattern:
    form: str
    support: int  # people whose public address fits it (or, if `sent`, emails that went)
    samples: int  # people with a known full name and address (or emails sent and told)
    sent: bool = False  # shown by emails users sent, not by public addresses

    def address(self, name: object, domain: str) -> str:
        first, last = name_parts(name)
        if not usable(self.form, first, last):
            return ""
        return f"{FORMATS[self.form](first, last)}@{domain}"

    def describe(self, domain: str) -> str:
        return f"{LABELS[self.form]}{domain}"


MIN_SUPPORT = 2


def infer(named: Iterable[tuple[str, str]]) -> Pattern | None:
    """The pattern most of these (full name, address) pairs fit, if at least 2 do and
    they're 60% or more of them. Names need a first and a last name."""
    by_address: dict[str, set[str]] = {}
    for name, email in named:
        first, last = name_parts(name)
        if len(first) < 2 or len(last) < 2:
            continue
        local = email.split("@", 1)[0]
        by_address.setdefault(email, set()).update(fits(local, first, last))
    if not by_address:
        return None
    counts = Counter(f for forms in by_address.values() for f in forms)
    if not counts:
        return None
    order = list(FORMATS)
    form, support = max(counts.items(), key=lambda kv: (kv[1], -order.index(kv[0])))
    samples = len(by_address)
    if support < MIN_SUPPORT or support * 5 < samples * 3:
        return None
    return Pattern(form, support, samples)


def same_person(a: object, b: object) -> bool:
    """Same first name, and the same last name (or one is just the other's initial)."""
    fa, la = name_parts(a)
    fb, lb = name_parts(b)
    if not fa or fa != fb or not la or not lb:
        return False
    if la == lb:
        return True
    return (len(la) == 1 or len(lb) == 1) and la[0] == lb[0]


@dataclass(frozen=True)
class Seen:
    email: str
    name: str = ""  # whose: the name the page writes next to it, if it fits it
    where: str = ""  # the page it was on


PUBLIC = "public"
LIKELY = "likely"


@dataclass(frozen=True)
class Match:
    email: str
    how: str  # PUBLIC or LIKELY
    where: str = ""


def match(name: str, seen: Sequence[Seen], pattern: Pattern | None, domain: str) -> Match | None:
    """This person's address: one published with their name, one published without a
    name that fits theirs, or else the pattern's likely one."""
    first, last = name_parts(name)
    named = [s for s in seen if s.name and kind(s.email) == PERSON and same_person(s.name, name)]
    if len({s.email for s in named}) == 1:
        return Match(named[0].email, PUBLIC, named[0].where)
    for s in seen:
        if s.name or kind(s.email) != PERSON:
            continue
        forms = fits(s.email.split("@", 1)[0], first, last)
        if forms - LOOSE_FORMS or (pattern is not None and pattern.form in forms):
            return Match(s.email, PUBLIC, s.where)
    if pattern is not None:
        guess = pattern.address(name, domain)
        if guess:
            return Match(guess, LIKELY)
    return None


# --- Guessing, when nothing public shows the pattern ---

# The order guesses start in until Shortlist knows better: firstname@ first, since most
# jobs Shortlist users look at are at startups, where one name is usually enough, then
# the forms bigger companies use. Not a measured statistic: `guess_order` puts the forms
# Shortlist has seen work at other companies first.
GUESS_ORDER = ("first", "first.last", "flast", "firstlast", "f.last", "first_last", "firstl")


def guess_order(learned: Counter[str] | None = None) -> list[str]:
    """The forms to guess in: the ones known to work at more companies first (`learned`:
    form → companies), then the starting order."""
    counts = learned or Counter()
    start = list(GUESS_ORDER)
    return sorted(start, key=lambda f: (-counts.get(f, 0), start.index(f)))


def guess_parts(name: object) -> tuple[str, str]:
    """name_parts() for guessing: "S Karthik" is Karthik, with S as the initial."""
    first, last = name_parts(name)
    return (last, first) if len(first) == 1 and len(last) > 1 else (first, last)


def next_guess(
    name: object,
    domain: str,
    order: Sequence[str],
    *,
    tried: Iterable[str] = (),
    bounced_here: Iterable[str] = (),
) -> tuple[str, str] | None:
    """(form, address) to try next for this person: the first form in `order` that fits
    their name and wasn't tried for them; forms that bounced for someone else at this
    domain come last, since that person may simply have left."""
    first, last = guess_parts(name)
    done, later = set(tried), set(bounced_here)
    ranked = sorted((f for f in order if f not in done), key=lambda f: f in later)
    for form in ranked:
        if usable(form, first, last):
            return form, f"{FORMATS[form](first, last)}@{domain}"
    return None


def samples(seen: Sequence[Seen], names: Iterable[str]) -> list[tuple[str, str]]:
    """(name, address) pairs to learn the pattern from: published with a name, or
    without one but fitting someone's full name exactly."""
    pairs = [(s.name, s.email) for s in seen if s.name and kind(s.email) == PERSON]
    loose = [s for s in seen if not s.name and kind(s.email) == PERSON]
    for name in names:
        first, last = name_parts(name)
        for s in loose:
            if fits(s.email.split("@", 1)[0], first, last) - LOOSE_FORMS:
                pairs.append((name, s.email))
    return pairs


# --- Whose address it is: the name written next to it ---

_DROP = re.compile(r"<(script|style|noscript|svg|template|head)\b.*?</\1\s*>", re.I | re.S)
_ANGLED = re.compile(r"<([^<>\s@\"']{1,64}@[^<>\s\"']{1,255})>")  # Asha <asha@x.com>
# "[^<>]": a tag ends where the next one starts, so a page full of "<a" isn't read again
# from each of them.
_CF_TAG = re.compile(
    r"<a\b[^<>]*?href=[\"']?/cdn-cgi/l/email-protection#([0-9a-f]{4,400})[^<>]*>"
    r"|<[a-z]+\b[^<>]*?data-cfemail=[\"']?([0-9a-f]{4,400})[^<>]*>[^<]*</[a-z]+\s*>",
    re.I,
)
_MAILTO = re.compile(r"<a\b[^<>]*?href=[\"']?mailto:([^\"'?>\s]+)[^<>]*>", re.I)
_TAG = re.compile(r"<[^<>]*>")


def plain(page: str) -> str:
    """A page's words, one space apart, with each address written out where it was: in
    a mailto link, hidden by Cloudflare, or in angle brackets."""
    text = _DROP.sub(" ", page)
    text = _ANGLED.sub(r" \1 ", text)
    text = _CF_TAG.sub(lambda m: f" {cf_decode(m.group(1) or m.group(2))} ", text)
    text = _MAILTO.sub(lambda m: f" {unquote(m.group(1))} ", text)
    text = _TAG.sub(" ", text)
    return " ".join(html.unescape(text).split())


NEAR = 120  # characters either side of an address to look for its owner's name
_CAPITALISED = re.compile(r"[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]*\.?")
_TRIM = ',;:()[]{}<>|"“”·•–—/!?'
# Capitalised words beside an address that aren't names ("Contact Asha", "Email Ravi").
_NOT_NAMES = frozenset(
    {"contact", "email", "mail", "write", "reach", "call", "phone", "tel", "the", "our",
     "team", "hello", "hi", "dear", "for", "and", "or", "at", "to", "by", "from", "with",
     "ceo", "cto", "coo", "cfo", "founder", "cofounder", "co", "head", "lead", "vp",
     "director", "manager", "press", "media", "sales", "support", "careers", "jobs",
     "hiring", "office", "inquiries", "questions", "send", "about", "us", "via", "on"}
)  # fmt: skip


def name_near(words: str, email: str) -> str:
    """The name written closest to the address that fits it ("Priya Nair, priya@…"):
    two or three capitalised words, the middle one maybe an initial. Fitting it fully
    ("priya.nair@") beats fitting only a first or last name ("priya@")."""
    local = email.split("@", 1)[0]
    best: tuple[bool, int, str] | None = None
    for hit in list(re.finditer(re.escape(email), words, re.I))[:5]:
        start = max(0, hit.start() - NEAR)
        window = words[start : hit.end() + NEAR]
        at, end = hit.start() - start, hit.end() - start
        tokens = [(m.start(), m.end(), m.group().strip(_TRIM)) for m in re.finditer(r"\S+", window)]
        for i in range(len(tokens)):
            for size in (2, 3):
                span = tokens[i : i + size]
                if len(span) < size or not (span[-1][1] <= at or span[0][0] >= end):
                    continue
                texts = [t for _, _, t in span]
                if not all(_CAPITALISED.fullmatch(t) for t in texts):
                    continue
                if any(fold(t) in _NOT_NAMES for t in texts):
                    continue
                name = " ".join(t.rstrip(".") if len(t) > 2 else t for t in texts)
                forms = fits(local, *name_parts(name))
                if not forms:
                    continue
                distance = at - span[-1][1] if span[-1][1] <= at else span[0][0] - end
                rank = (not (forms - LOOSE_FORMS), distance, name)
                if best is None or rank < best:
                    best = rank
    return best[2] if best else ""


def found_in(page: str, domain: str, where: str) -> list[Seen]:
    """The addresses at `domain` on a page (HTML or text), each with its owner's name
    when the page writes one next to it that fits."""
    emails = addresses(page, domain)
    if not emails:
        return []
    words = plain(page)
    return [Seen(e, name_near(words, e) if kind(e) == PERSON else "", where) for e in emails]


# --- The company's domain ---

# Job boards and applicant tracking systems: a job post there isn't on the company's site.
_NOT_COMPANY_SITES = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com",
    "myworkdayjobs.com", "workday.com", "linkedin.com", "naukri.com", "indeed.com",
    "wellfound.com", "angel.co", "instahyre.com", "cutshort.io", "hirist.tech", "hirist.com",
    "glassdoor.com", "glassdoor.co.in", "ycombinator.com", "workatastartup.com",
    "internshala.com", "unstop.com", "breezy.hr", "recruitee.com", "bamboohr.com",
    "zohorecruit.com", "zohorecruit.in", "freshteam.com", "keka.com", "darwinbox.in",
    "icims.com", "jobvite.com", "teamtailor.com", "hiredoor.com", "google.com", "gmail.com",
    "notion.site", "notion.so", "typeform.com", "airtable.com", "github.com", "gitlab.com",
    "medium.com", "substack.com", "x.com", "twitter.com", "facebook.com", "instagram.com",
    "youtube.com", "crunchbase.com", "wikipedia.org", "tracxn.com", "ambitionbox.com",
    "foundit.in", "shine.com", "timesjobs.com", "hirect.in", "apna.co", "simplyhired.com",
    "outlook.com", "yahoo.com", "hotmail.com", "rippling.com", "rippling-ats.com",
    "jobs.personio.de", "personio.de", "join.com", "dover.com", "gem.com", "pinpointhq.com",
)  # fmt: skip
_TWO_LEVEL = frozenset(
    {"co.in", "org.in", "net.in", "ac.in", "gov.in", "firm.in", "gen.in", "ind.in",
     "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "co.jp", "com.br", "com.sg",
     "com.my", "co.za", "co.nz", "com.mx", "com.cn", "com.hk", "co.kr", "com.tr", "co.id"}
)  # fmt: skip


def registrable(host: object) -> str:
    """ "careers.razorpay.com" → "razorpay.com"; "www.tcs.co.in" → "tcs.co.in"."""
    text = str(host or "").strip().lower().rstrip(".")
    labels = [p for p in text.split(".") if p]
    if len(labels) < 2 or not all(re.fullmatch(r"[a-z0-9-]{1,63}", p) for p in labels):
        return ""
    keep = 3 if ".".join(labels[-2:]) in _TWO_LEVEL and len(labels) >= 3 else 2
    return ".".join(labels[-keep:])


def not_a_company_site(domain: str) -> bool:
    return any(domain == s or domain.endswith(f".{s}") for s in _NOT_COMPANY_SITES)


def names_company(domain: str, company: str) -> bool:
    """The domain's name is the company's ("razorpay.com" for "Razorpay Software Pvt Ltd",
    "coderabbit.ai" for "CodeRabbit AI")."""
    label = domain.split(".", 1)[0].replace("-", "")
    joined = "".join(company_key(company))
    if not label or not joined:
        return False
    if label == joined or run_together(label, company):
        return True
    if label in HOUSES or joined in HOUSES:
        return False  # mahindra.com isn't Mahindra Finance's
    shorter = min(label, joined, key=len)
    return len(shorter) >= 5 and (joined.startswith(label) or label.startswith(joined))


_URL = re.compile(r"https?://([a-z0-9.-]+\.[a-z]{2,24})", re.I)


def domain_in_post(job_url: str, description: str, company: str) -> str:
    """The company's domain from the job post itself: an address in it, its own site,
    or a link in it. Only when the domain is named like the company."""
    hosts = [h for _, h in _EMAIL.findall(description or "")]
    hosts.append(urlsplit(job_url or "").hostname or "")
    hosts += _URL.findall(description or "")
    for host in hosts:
        domain = registrable(host)
        if domain and not not_a_company_site(domain) and names_company(domain, company):
            return domain
    return ""


def domain_from_exa(key: str, company: str) -> tuple[str, float]:
    """Exa's company search: the first result whose site is named like the company, or
    whose page is titled with its name. Raises exa.ExaError."""
    answer = exa.search(key, company, category="company", num_results=5)
    wanted = company_key(company)
    for result in answer.results:
        domain = registrable(urlsplit(str(result.get("url") or "")).hostname)
        if not domain or not_a_company_site(domain):
            continue
        title = company_key(result.get("title"))
        if names_company(domain, company) or (wanted and title[: len(wanted)] == wanted):
            return domain, answer.cost_usd
    return "", answer.cost_usd


# --- Looking for addresses ---

SITE_PAGES = (
    "", "contact", "contact-us", "careers", "jobs", "about", "about-us", "team", "company",
    "privacy", "privacy-policy", "legal", "imprint", ".well-known/security.txt",
)  # fmt: skip
SITE_MAX_PAGES = 30  # pages read on the company's site, besides robots.txt and sitemaps
SITE_MAX_BYTES = 1_000_000
SITEMAP_MAX_BYTES = 5_000_000
SITEMAPS_AT_ONCE = 3  # sitemaps read from an index, or that robots.txt lists, per round
# The whole crawl, all three rounds (robots.txt and the home page, sitemaps, pages): each
# fetch gets what's left of it, and none starts with less than MIN_FETCH_S. Without it a
# slow site took up to ~40 s (8 s a fetch, a round after another).
SITE_BUDGET_S = 15.0
MIN_FETCH_S = 1.0
SITE_THREADS = 16
AGENT = "Shortlist"  # our name in robots.txt rules (fetch.USER_AGENT has it)
_XML = "application/xml,text/xml,text/plain"

# Pages likely to name people. A link scores its best part (the whole part, or a word of a
# short one: "our-people", not a blog post titled "…-the-people-who-…"), less 3 a level
# below the top, so posts and articles under /blog or /newsroom rarely make it.
_PEOPLE_WORDS = {
    "team": 10, "our-team": 10, "meet-the-team": 10, "people": 10, "leadership": 10,
    "founders": 10, "staff": 9, "management": 9, "contact": 9, "contact-us": 9,
    "about": 8, "about-us": 8, "who-we-are": 8, "press": 7, "newsroom": 7, "imprint": 7,
    "impressum": 7, "directory": 7, "company": 6, "careers": 6, "board": 6, "advisors": 6,
    "author": 6, "authors": 6, "media": 5, "jobs": 5, "news": 4, "speakers": 4,
    "legal": 3, "investors": 3, "blog": 2,
}  # fmt: skip
# A quick first look at each link: one that doesn't contain any of the words above as
# text can't score, so it's dropped before the slower scoring. A shop's sitemaps list tens
# of thousands of pages, and scoring 50,000 took 2 s of CPU (measured 2026-12-13).
_MAYBE_PEOPLE = re.compile("|".join(sorted(map(re.escape, _PEOPLE_WORDS), key=len, reverse=True)))
SHORT_PART = 2  # words in a path part whose single words count ("our-people")
LEVEL_COST = 3
_ENGLISH = frozenset({"en", "en-us", "en-gb", "en-in", "us", "in", "uk"})
_FILE = re.compile(r"\.(?!html?$)[a-z0-9]{2,5}$")
_HREF = re.compile(r"<a\b[^<>]*?href=[\"']?([^\"'\s>#]+)", re.I)
_LOC = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", re.I)
_INDEX = re.compile(r"<sitemapindex\b", re.I)
_GOOD_MAPS = ("page", "team", "company", "about", "people", "static", "main", "author")


def _in_threads(jobs: Sequence[Callable[[], Any]], workers: int) -> list[Any]:
    """Run each at once; a thread only calls outside services, never the database."""
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(jobs)))) as pool:
        futures = [pool.submit(contextvars.copy_context().run, job) for job in jobs]
        return [future.result() for future in futures]


def _page(
    url: str,
    *,
    accept: str = "text/html,text/plain",
    max_bytes: int = SITE_MAX_BYTES,
    deadline: float | None = None,
) -> tuple[str, str]:
    """(where it ended up, its text), or (url, "") if it couldn't be read, or the crawl's
    time (`deadline`, time.monotonic()) is nearly up."""
    timeout = fetch.TIMEOUT_S
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout < MIN_FETCH_S:
            return url, ""
    try:
        got = fetch.fetch(url, max_bytes=max_bytes, accept=accept, timeout=timeout)
    except fetch.FetchError:
        return url, ""
    return got.url, got.body.decode(got.encoding or "utf-8", "ignore")


def _key(url: str) -> str:
    """One page whatever its spelling: "https://www.x.com/Team/" → "x.com/team"."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return f"{host}{parts.path.lower().rstrip('/')}"


def _on_site(url: str, domain: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and registrable(parts.hostname) == domain


def score(url: str, domain: str) -> int:
    """How likely a page on the company's site is to name people with their addresses:
    0 for none, files, other sites and other languages."""
    if not _on_site(url, domain):
        return 0
    path = urlsplit(url).path.lower().rstrip("/")
    segments = [s for s in path.split("/") if s]
    if not segments or len(segments) > 3 or _FILE.search(path):
        return 0
    if re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", segments[0]):
        if segments[0] not in _ENGLISH:
            return 0
        segments = segments[1:] or segments
    best = 0
    for segment in segments:
        words = re.split(r"[-_.]", segment)
        parts = {segment, *words} if len(words) <= SHORT_PART else {segment}
        best = max(best, *(_PEOPLE_WORDS.get(w, 0) for w in parts))
    return max(0, best - LEVEL_COST * (len(segments) - 1))


def pick(urls: Iterable[str], domain: str, skip: Iterable[str], limit: int) -> list[str]:
    """The best `limit` pages to read, none of them in `skip` (keys)."""
    done = set(skip)
    best: dict[str, tuple[int, str]] = {}
    for url in urls:
        if not _MAYBE_PEOPLE.search(url.lower()):
            continue
        key = _key(url)
        if key in done or key in best:
            continue
        points = score(url, domain)
        if points > 0:
            best[key] = (points, url)
    ranked = sorted(best.values(), key=lambda p: (-p[0], len(p[1]), p[1]))
    return [url for _, url in ranked[: max(0, limit)]]


def _links(page: str, base: str) -> list[str]:
    return [urljoin(base, html.unescape(h)) for h in _HREF.findall(page)][:2000]


def _locs(xml: str) -> list[str]:
    return [html.unescape(u) for u in _LOC.findall(xml)][:50_000]


def _people_locs(xml: str) -> list[str]:
    """The pages a sitemap lists that might name people: all of them are looked at, not
    only the first 50,000 (a team page listed after a shop's products was never read)."""
    return [html.unescape(u) for u in _LOC.findall(xml) if _MAYBE_PEOPLE.search(u.lower())]


def _rules(robots_txt: str) -> RobotFileParser | None:
    if not robots_txt.strip() or "<html" in robots_txt[:500].lower():
        return None
    rules = RobotFileParser()
    rules.parse(robots_txt.splitlines())
    return rules


def _allowed(rules: RobotFileParser | None, url: str) -> bool:
    return rules is None or rules.can_fetch(AGENT, url)


def _sitemap_pages(
    first: str, listed: Sequence[str], domain: str, deadline: float | None = None
) -> list[str]:
    """Page addresses from the site's sitemaps: /sitemap.xml (already read), those its
    robots.txt lists, and a few an index points to (pages and team ones first), two
    levels deep at most."""
    docs, read, pages = [first], set(), []
    queue = list(listed)
    for depth in range(3):
        for doc in docs:
            if _INDEX.search(doc[:3000]):
                maps = _locs(doc)
                queue += sorted(maps, key=lambda u: not any(w in u.lower() for w in _GOOD_MAPS))
            else:
                pages += _people_locs(doc)
        queue = [u for u in dict.fromkeys(queue) if u not in read and _on_site(u, domain)]
        queue = queue[:SITEMAPS_AT_ONCE]
        if not queue or depth == 2:
            break
        read.update(queue)
        jobs = [
            partial(_page, u, accept=_XML, max_bytes=SITEMAP_MAX_BYTES, deadline=deadline)
            for u in queue
        ]
        docs = [text for _, text in _in_threads(jobs, len(jobs))]
        queue = []
    return pages


def site(domain: str) -> list[Seen]:
    """Addresses on the company's own pages: the usual ones, and the ones its home page
    and sitemap link to that are likely to name people, as robots.txt allows."""
    home = f"https://{domain}/"
    deadline = time.monotonic() + SITE_BUDGET_S
    first = [
        partial(_page, f"https://{domain}/robots.txt", accept="text/plain", deadline=deadline),
        partial(
            _page,
            f"https://{domain}/sitemap.xml",
            accept=_XML,
            max_bytes=SITEMAP_MAX_BYTES,
            deadline=deadline,
        ),
        partial(_page, home, deadline=deadline),
    ]
    (_, robots_txt), (_, sitemap), (home_url, home_page) = _in_threads(first, 3)
    rules = _rules(robots_txt)
    if not _allowed(rules, home):
        return []  # the site asks not to be read
    listed = [u for u in (rules.site_maps() or []) if _on_site(u, domain)] if rules else []
    mapped = _sitemap_pages(sitemap, listed, domain, deadline)
    usual = [f"https://{domain}/{path}" for path in SITE_PAGES if path]
    skip = {_key(home), _key(home_url), *(_key(u) for u in usual)}
    room = SITE_MAX_PAGES - len(usual)
    linked = pick([*_links(home_page, home_url), *mapped], domain, skip, room)
    urls = [u for u in [*usual, *linked] if _allowed(rules, u)]
    reads = [partial(_page, u, deadline=deadline) for u in urls]
    pages = [(home_url, home_page), *_in_threads(reads, SITE_THREADS)]
    logger.info(
        "email site pages=%d read=%d linked=%d sitemap=%d robots=%s",
        len(urls) + 1, sum(1 for _, text in pages if text), len(linked), len(mapped),
        rules is not None,
    )  # fmt: skip
    return dedupe(s for url, text in pages for s in found_in(text, domain, url))


# Left out of the web searches: GitHub's policies forbid using its information for
# unsolicited email (module docstring), and LinkedIn's pages are for LinkedIn.
_NOT_FOR_EMAIL = ("github.com", "githubusercontent.com", "github.io", "linkedin.com")
WEB_RESULTS = 20  # $0.004 a search, plus $0.001 a result beyond 10 and $0.001 a page's text
PERSON_RESULTS = 8
PAGE_CHARS = 10_000


def _left_out(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith(f".{h}") for h in _NOT_FOR_EMAIL)


def _on_pages(results: Iterable[dict[str, Any]], domain: str) -> list[Seen]:
    return dedupe(
        s
        for result in results
        if not _left_out(url := str(result.get("url") or ""))
        for s in found_in(str(result.get("text") or ""), domain, url[:500])
    )


def web(key: str, domain: str, company: str) -> tuple[list[Seen], float]:
    """Pages anywhere that mention an address at the domain (about $0.034). Raises
    exa.ExaError."""
    answer = exa.search(
        key,
        f'"@{domain}" {company} email',
        category=None,
        search_type="lite",
        num_results=WEB_RESULTS,
        text_chars=PAGE_CHARS,
        exclude_domains=_NOT_FOR_EMAIL,
    )
    return _on_pages(answer.results, domain), answer.cost_usd


def person(key: str, name: str, domain: str) -> tuple[list[Seen], float]:
    """Pages that mention this person and an address at the domain (about $0.012):
    every address at the domain on them, named where the page names it. Raises
    exa.ExaError."""
    plain_name = " ".join(re.sub(r"[\"“”]", " ", name).split())
    answer = exa.search(
        key,
        f'"{plain_name}" "@{domain}"',
        category=None,
        search_type="lite",
        num_results=PERSON_RESULTS,
        text_chars=PAGE_CHARS,
        exclude_domains=_NOT_FOR_EMAIL,
    )
    return _on_pages(answer.results, domain), answer.cost_usd


GOOGLE = "google"
MICROSOFT = "microsoft"
ZOHO = "zoho"
# Who runs a domain's mail, by its MX hosts' names.
_PROVIDERS = (
    (GOOGLE, ("google.com", "googlemail.com")),
    (MICROSOFT, ("outlook.com",)),  # *.mail.protection.outlook.com
    (ZOHO, ("zoho.com", "zoho.in", "zoho.eu", "zohomail.com")),
)
PROVIDER_NAMES = {GOOGLE: "Google Workspace", MICROSOFT: "Microsoft 365", ZOHO: "Zoho Mail"}


def provider_of(hosts: Iterable[str]) -> str:
    """ "aspmx.l.google.com." → "google"; "" if none of the big ones (or a mix)."""
    found = set()
    for host in hosts:
        name = host.strip().lower().rstrip(".")
        for provider, suffixes in _PROVIDERS:
            if any(name == s or name.endswith(f".{s}") for s in suffixes):
                found.add(provider)
    return found.pop() if len(found) == 1 else ""


def mail_server(domain: str) -> tuple[bool | None, str]:
    """Whether the domain takes email (it has an MX record), and who runs it, by Google's
    public DNS. (None, "") if that couldn't be checked."""
    import httpx

    outside.guard("DNS")
    try:
        response = outside.client().get(
            "https://dns.google/resolve",
            params={"name": domain, "type": "MX"},
            timeout=httpx.Timeout(4.0, connect=2.0),
        )
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None, ""
    if not isinstance(data, dict) or data.get("Status") not in (0, 3):
        return None, ""
    records = [a for a in data.get("Answer") or [] if isinstance(a, dict) and a.get("type") == 15]
    hosts = [(str(a.get("data") or "").split() or [""])[-1] for a in records]
    return bool(records), provider_of(hosts)


@dataclass
class Found:
    """What the public sources say about a domain."""

    domain: str
    mx: bool | None = None
    provider: str = ""
    seen: list[Seen] = field(default_factory=list)
    cost_usd: float = 0.0
    counts: dict[str, int] = field(default_factory=dict)
    exa_error: str = ""


def dedupe(seen: Iterable[Seen]) -> list[Seen]:
    """One entry per address, keeping the first one that has a name."""
    out: dict[str, Seen] = {}
    for s in seen:
        if s.email not in out or (s.name and not out[s.email].name):
            out[s.email] = s
    return list(out.values())


def discover(domain: str, company: str, *, exa_key: str) -> Found:
    """Every source at once (about as long as the slowest, 15 seconds at most)."""

    def on_web() -> tuple[list[Seen], float, str]:
        if not exa_key:
            return [], 0.0, ""
        try:
            seen, cost = web(exa_key, domain, company)
        except exa.ExaError as exc:
            return [], 0.0, exc.kind
        return seen, cost, ""

    jobs: list[Callable[[], Any]] = [partial(site, domain), on_web, partial(mail_server, domain)]
    on_site, (on_web_seen, cost, exa_error), (mx, provider) = _in_threads(jobs, 3)
    found = Found(
        domain=domain,
        mx=mx,
        provider=provider,
        seen=dedupe([*on_site, *on_web_seen])[:300],
        cost_usd=cost,
        counts={"site": len(on_site), "web": len(on_web_seen)},
        exa_error=exa_error,
    )
    logger.info(
        "email lookup site=%d web=%d mx=%s cost=%.4f", len(on_site), len(on_web_seen), mx, cost
    )
    return found
