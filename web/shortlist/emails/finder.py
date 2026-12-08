"""Finding work emails without anyone's key (delta 2026-12-08).

Hunter, like PDL, refuses personal and college email addresses at sign-up, so students
can't get a key. Shortlist finds addresses itself, only from public sources:

1. The company's email domain: PDL's, an address or link in the job post, the job
   post's own site, or Exa's company search (one search, about $0.007).
2. Addresses published at that domain, looked for at the same time:
   - the company's own site (home, contact, careers, about, team, privacy, security.txt),
     including addresses Cloudflare hides from scrapers;
   - pages across the web that mention "@domain" (one Exa search with page text, about
     $0.017);
   - commits to the company's public GitHub repositories (each commit names its author
     and their address), with Shortlist's read-only GitHub token.
3. The company's pattern ("firstname.lastname@"), only when at least 2 people's public
   addresses agree and 60% of them fit it. Applied to someone's name it gives a
   *likely* address: shown as likely, because nothing checks it and it can bounce.

Nothing is sent to anyone. Names and addresses are never logged, only counts.
"""

import contextvars
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from shortlist.common import outside
from shortlist.jobs import fetch
from shortlist.referrers import exa
from shortlist.referrers.people import company_key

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


def addresses(text: str, domain: str) -> list[str]:
    """Addresses at exactly `domain` in text or HTML, lower-case, each once."""
    hidden = " ".join(cf_decode(a or b) for a, b in _CF_EMAIL.findall(text))
    found = []
    for local, host in _EMAIL.findall(f"{text} {hidden}"):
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
     "workwithus", "internships", "internship", "interns", "campus", "ta"}
)  # fmt: skip
_HIRING_START = ("career", "recruit", "talent", "hiring", "jobs", "intern")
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
_SKIP_PARTS = ("noreply", "no-reply", "donotreply", "do-not-reply", "bounce", "unsubscribe",
               "mailer", "daemon")  # fmt: skip


def kind(email: str) -> str:
    local = email.split("@", 1)[0].split("+", 1)[0]
    if local in _HIRING or local.startswith(_HIRING_START):
        return HIRING
    if local in _GENERAL:
        return GENERAL
    if local in _SKIP or any(p in local for p in _SKIP_PARTS):
        return SKIP
    if re.fullmatch(r"[0-9a-f]{12,}|\d+", local) or len(local) > 40:
        return SKIP
    return PERSON


# --- Names and the company's pattern ---


def fold(text: object) -> str:
    """ "Zoë O'Brien-Iyer" → "zoe obrien iyer": letters, lower-case, one space apart."""
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    plain = re.sub(r"['’`]", "", plain.lower())
    return " ".join(re.findall(r"[a-z]+", plain))


_TITLES = frozenset({"dr", "mr", "mrs", "ms", "prof", "sir", "er", "ca"})


def name_parts(name: object) -> tuple[str, str]:
    """(first, last): "Asha K. Verma" → ("asha", "verma"); "Ajinkya G." → ("ajinkya", "g")."""
    words = [w for w in fold(name).split() if w not in _TITLES]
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
    support: int  # people whose public address fits it
    samples: int  # people with a known full name and address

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
    name: str = ""  # whose, when the source says (a commit's author)
    where: str = ""  # the page or repository it was on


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
    if label == joined:
        return True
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
SITE_MAX_BYTES = 1_000_000
_GITHUB_LINK = re.compile(
    r"https?://(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})(?![\w-])"
)
_NOT_ORGS = frozenset(
    {"sponsors", "features", "about", "pricing", "orgs", "login", "marketplace", "topics",
     "apps", "enterprise", "security", "site", "collections", "explore", "settings",
     "contact", "customer-stories", "readme", "team", "solutions", "resources",
     "open-source", "join", "signup", "trending", "events", "github"}
)  # fmt: skip


def _in_threads(jobs: Sequence[Callable[[], Any]], workers: int) -> list[Any]:
    """Run each at once; a thread only calls outside services, never the database."""
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(jobs)))) as pool:
        futures = [pool.submit(contextvars.copy_context().run, job) for job in jobs]
        return [future.result() for future in futures]


def _page(url: str) -> tuple[str, str]:
    try:
        got = fetch.fetch(url, max_bytes=SITE_MAX_BYTES, accept="text/html,text/plain")
    except fetch.FetchError:
        return url, ""
    return got.url, got.body.decode(got.encoding or "utf-8", "ignore")


def site(domain: str) -> tuple[list[Seen], list[str]]:
    """Addresses on the company's own pages, and the GitHub accounts they link to."""
    jobs = [partial(_page, f"https://{domain}/{path}") for path in SITE_PAGES]
    pages = _in_threads(jobs, len(jobs))
    seen: list[Seen] = []
    orgs: list[str] = []
    for url, text in pages:
        seen += [Seen(email, "", url) for email in addresses(text, domain)]
        orgs += [o for o in _GITHUB_LINK.findall(text) if o.lower() not in _NOT_ORGS]
    return seen, list(dict.fromkeys(orgs))


def web(key: str, domain: str, company: str) -> tuple[list[Seen], float]:
    """Pages anywhere that mention an address at the domain. Raises exa.ExaError."""
    answer = exa.search(
        key, f"{company} email address @{domain}", category=None, num_results=10, text_chars=6000
    )
    seen = [
        Seen(email, "", str(result.get("url") or "")[:500])
        for result in answer.results
        for email in addresses(str(result.get("text") or ""), domain)
    ]
    return seen, answer.cost_usd


GITHUB = "https://api.github.com"
GITHUB_TIMEOUT = httpx.Timeout(6.0, connect=3.0)
GITHUB_REPOS = 3


def _gh(http: httpx.Client, path: str, params: dict[str, Any] | None = None) -> Any:
    try:
        response = http.get(f"{GITHUB}{path}", params=params)
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        if response.status_code in (403, 429):
            logger.warning("github email lookup refused status=%s", response.status_code)
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _org_is_company(info: dict[str, Any], domain: str, company: str, linked: bool) -> bool:
    blog = str(info.get("blog") or "").strip()
    site_domain = registrable(urlsplit(blog if "//" in blog else f"https://{blog}").hostname)
    email = str(info.get("email") or "").lower()
    named = names_company(str(info.get("login") or ""), company) or bool(
        company_key(info.get("name")) and company_key(info.get("name")) == company_key(company)
    )
    return site_domain == domain or email.endswith(f"@{domain}") or (linked and named)


def github(domain: str, company: str, linked: Sequence[str], token: str) -> tuple[list[Seen], str]:
    """Addresses at the domain in the company's public commits, with their authors'
    names. The org is one the company's site links to, or GitHub's search finds; either
    way its website, address or name must be the company's."""
    outside.guard("GitHub")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Shortlist",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    seen: list[Seen] = []
    with httpx.Client(headers=headers, timeout=GITHUB_TIMEOUT) as http:
        candidates = [(login, True) for login in linked[:3]]
        if not candidates:
            found = _gh(http, "/search/users", {"q": f"{company} type:org", "per_page": 5})
            items = found.get("items") if isinstance(found, dict) else None
            candidates = [
                (str(i["login"]), False)
                for i in (items or [])[:5]
                if isinstance(i, dict) and i.get("login")
            ]
        org = ""
        for login, linked_here in candidates:
            info = _gh(http, f"/orgs/{quote(login)}")
            if isinstance(info, dict) and _org_is_company(info, domain, company, linked_here):
                org = str(info.get("login") or login)
                email = str(info.get("email") or "").lower()
                if email.endswith(f"@{domain}"):
                    seen.append(Seen(email, "", f"https://github.com/{org}"))
                break
        if not org:
            return seen, ""
        repos = _gh(
            http, f"/orgs/{quote(org)}/repos", {"type": "public", "sort": "pushed", "per_page": 10}
        )
        names = [
            str(r["full_name"])
            for r in (repos if isinstance(repos, list) else [])
            if isinstance(r, dict)
            and r.get("full_name")
            and not r.get("fork")
            and not r.get("archived")
        ][:GITHUB_REPOS]
        jobs = [partial(_gh, http, f"/repos/{full}/commits", {"per_page": 100}) for full in names]
        for full, commits in zip(names, _in_threads(jobs, GITHUB_REPOS), strict=True):
            for item in commits if isinstance(commits, list) else []:
                commit = item.get("commit") if isinstance(item, dict) else None
                for who in (commit or {}).get("author"), (commit or {}).get("committer"):
                    if not isinstance(who, dict):
                        continue
                    email = str(who.get("email") or "").strip().lower()
                    if email.endswith(f"@{domain}") and addresses(email, domain):
                        name = " ".join(str(who.get("name") or "").split())[:200]
                        seen.append(Seen(email, name, f"https://github.com/{full}"))
    return dedupe(seen), org


def mail_server(domain: str) -> bool | None:
    """Whether the domain takes email (it has an MX record), by Google's public DNS.
    None if that couldn't be checked."""
    outside.guard("DNS")
    try:
        response = httpx.get(
            "https://dns.google/resolve",
            params={"name": domain, "type": "MX"},
            timeout=httpx.Timeout(4.0, connect=2.0),
        )
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("Status") not in (0, 3):
        return None
    return any(isinstance(a, dict) and a.get("type") == 15 for a in data.get("Answer") or [])


@dataclass
class Found:
    """What the public sources say about a domain."""

    domain: str
    mx: bool | None = None
    seen: list[Seen] = field(default_factory=list)
    org: str = ""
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


def discover(domain: str, company: str, *, exa_key: str, github_token: str) -> Found:
    """Every source at once (about as long as the slowest, 15 seconds at most)."""

    def site_and_github() -> tuple[list[Seen], list[Seen], str]:
        on_site, linked = site(domain)
        in_commits, org = github(domain, company, linked, github_token)
        return on_site, in_commits, org

    def on_web() -> tuple[list[Seen], float, str]:
        if not exa_key:
            return [], 0.0, ""
        try:
            seen, cost = web(exa_key, domain, company)
        except exa.ExaError as exc:
            return [], 0.0, exc.kind
        return seen, cost, ""

    jobs: list[Callable[[], Any]] = [site_and_github, on_web, lambda: mail_server(domain)]
    (on_site, in_commits, org), (on_web_seen, cost, exa_error), mx = _in_threads(jobs, 3)
    found = Found(
        domain=domain,
        mx=mx,
        seen=dedupe([*in_commits, *on_site, *on_web_seen])[:300],
        org=org,
        cost_usd=cost,
        counts={"site": len(on_site), "github": len(in_commits), "web": len(on_web_seen)},
        exa_error=exa_error,
    )
    logger.info(
        "email lookup site=%d github=%d web=%d org=%s mx=%s cost=%.4f",
        len(on_site),
        len(in_commits),
        len(on_web_seen),
        bool(org),
        mx,
        cost,
    )
    return found
