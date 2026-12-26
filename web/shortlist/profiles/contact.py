# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Split contact details out of resume text before any AI call (spec 3.4, 7).

The AI only ever sees the masked text: the name becomes [NAME], emails [EMAIL], phone
numbers [PHONE] and links [URL_1], [URL_2], … The real values go to the profile (the
phone encrypted) and the token → URL map stays in our database, so links can be put
back on the user's own pages and PDF without the model ever seeing them.
"""

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from shortlist.common.text import drop_unseen, printable

NAME_TOKEN = "[NAME]"  # noqa: S105 (placeholders, not secrets)
EMAIL_TOKEN = "[EMAIL]"  # noqa: S105
PHONE_TOKEN = "[PHONE]"  # noqa: S105

HEADER_LINES = 6  # the name and contact line(s) live at the top

# The counts in these patterns are limits ({1,63} is the longest a part of an address can
# be): with "+", a long run such as "a.a.a.a…" was read again from each of its letters.
_EMAIL = re.compile(
    r"(?:mailto:)?\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"
)

# Hosts people write without http:// or www. on resumes.
_BARE_HOSTS = (
    r"linkedin\.com|github\.com|github\.io|gitlab\.com|bitbucket\.org|leetcode\.com"
    r"|codeforces\.com|codechef\.com|hackerrank\.com|kaggle\.com|medium\.com|dev\.to"
    r"|hashnode\.dev|substack\.com|behance\.net|dribbble\.com|vercel\.app|netlify\.app"
    r"|herokuapp\.com|onrender\.com|pages\.dev|streamlit\.app|huggingface\.co|x\.com"
    r"|twitter\.com|stackoverflow\.com|youtube\.com|youtu\.be|play\.google\.com"
    r"|apps\.apple\.com|npmjs\.com|pypi\.org"
)
_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>()\[\]{}|\"']+"
    rf"|\b(?:[a-z0-9-]{{1,63}}\.){{0,4}}(?:{_BARE_HOSTS})(?:/[^\s<>()\[\]{{}}|\"']*)?",
    re.IGNORECASE,
)
_URL_TRAILING = ".,;:!?)]}'\""
# Any domain, only in the header: "ashaverma.dev" next to an email is a personal site,
# while "socket.io" in a bullet is a library, so the body only uses the list above. The
# name before the ending has 2+ letters: "B.Tech" and "M.Com" are degrees, not sites.
_HEADER_DOMAIN = re.compile(
    r"\b(?!(?:asp|ado|vb)\.net\b)(?:[a-z0-9-]{1,63}\.){0,4}[a-z0-9-]{2,63}\.(?:com|in|dev|io|me|app|tech|xyz|org|net|co|ai|site|page|blog"
    r"|online|codes|cloud|live|space|work|info)(?:/[^\s<>()\[\]{}|\"']*)?(?![\w@])",
    re.IGNORECASE,
)
_SECTION_HEADING = re.compile(
    r"^\s*(?:professional\s+|career\s+|work\s+|technical\s+)?(?:summary|objective|profile|about"
    r"|experience|employment|education|projects|skills|achievements|certifications"
    r"|internships?|publications|awards)\b",
    re.IGNORECASE,
)

# A run of digits with phone-style separators, optionally led by + or (+91). A dot may
# come before it only as in "Mob.98…", and a slash only between two numbers.
_PHONE_CANDIDATE = re.compile(
    r"(?<![\w@+])(?<!(?<!\bno)(?<!\bph)(?<!\bmob)(?<!\btel)(?<!\bcell)(?<!\bphone)\.)(?<!\D/)"
    r"(?:\(\+?\d{1,4}\)|\+)?[\s.-]?\d[\d\s().\u2010\u2013-]{6,22}\d(?![\w@]|/(?!\s*\+?\d))",
    re.IGNORECASE,
)
_DIGIT_RUN = re.compile(r"\d+")
# Signs that a run of digits is a grade and its years ("8.5 2019 - 2023"), not a phone.
_GRADE = re.compile(r"(?<!\d)\d\.\d|\d\.\d(?!\d)")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_US_STYLE = re.compile(r"^\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}$")

_NAME_WORD = re.compile(r"^[^\W\d_](?:[^\W\d_]|[.'\u2019-])*$")  # any alphabet: José, Łukasz
_NOT_NAME_WORDS = frozenset(
    {
        "resume", "résumé", "curriculum", "vitae", "cv", "biodata", "bio-data", "profile",
        "summary", "objective", "experience", "education", "skills", "projects", "contact", "email",
        "phone", "mobile", "address", "linkedin", "github", "portfolio", "name", "page",
        "personal", "details", "info", "touch", "core", "key", "strengths", "highlights",
        "interests", "hobbies", "languages", "references", "competencies", "activities",
        # What people do or study, beside or above their name.
        "engineer", "engineering", "developer", "student", "intern", "software", "backend",
        "back-end", "frontend", "front-end", "full", "fullstack", "full-stack", "stack", "web",
        "data", "machine", "learning", "artificial", "intelligence", "open", "source", "cloud",
        "devops", "android", "ios", "java", "python", "react", "product", "research", "quality",
        "computer", "science", "technology", "information", "analyst", "designer", "manager",
        "consultant", "architect", "scientist", "researcher", "contributor", "enthusiast",
        "programmer", "graduate", "undergraduate", "fresher", "senior", "junior", "lead",
        "final", "year", "aspiring", "passionate", "bachelor", "bachelors", "master", "masters",
        "btech", "mtech", "bsc", "msc", "bca", "mca", "mba", "phd", "bcom", "beng", "meng",
        "university", "college", "institute",
        # Where they live, when it's on the same line.
        "india", "bangalore", "bengaluru", "mumbai", "delhi", "pune", "hyderabad", "chennai",
        "kolkata", "noida", "gurugram", "gurgaon", "jaipur", "ranchi", "ahmedabad",
    }
)  # fmt: skip
_NAME_LABEL = re.compile(
    r"^(?:(?:full |candidate(?:['\u2019]s)? )?name"
    r"|(?:resume|cv|curriculum vitae|bio-?data)(?: of)?)\s*(?:[:\u2013\u2014-]\s*|$)",
    re.IGNORECASE,
)
_NAME_TAIL = re.compile(
    r"(?: ?\([^()]*\)|(?:['\u2019]s)? (?:resume|cv|curriculum vitae))$", re.IGNORECASE
)
# How a contact line starts or reads, to tell a one-word name from a one-word heading.
_CONTACT_LINE = re.compile(r"@|\d{5}|linkedin|github|\+\d", re.IGNORECASE)
MAX_NAME_WORDS = 6
_HEADER_SEPARATORS = re.compile(r"\s{0,20}(?:\||•|·|◦|▪|,|;|–|—| - |\t)\s{0,20}")

_SOCIAL_HOSTS: tuple[str, ...] = (
    "linkedin.com", "github.com", "gitlab.com", "leetcode.com", "codeforces.com",
    "codechef.com", "hackerrank.com", "kaggle.com", "x.com", "twitter.com",
    "stackoverflow.com", "youtube.com", "medium.com",
)  # fmt: skip
# Where a username written as plain words ("LeetCode: asha_verma") leads.
_PROFILES = {
    "github": "github.com/",
    "gitlab": "gitlab.com/",
    "linkedin": "linkedin.com/in/",
    "leetcode": "leetcode.com/u/",
    "codeforces": "codeforces.com/profile/",
    "codechef": "codechef.com/users/",
    "hackerrank": "hackerrank.com/profile/",
    "kaggle": "kaggle.com/",
}
# The site, a link that sat on its name, the username, and a link that sat on that.
_USERNAME = re.compile(
    rf"\b(?P<site>{'|'.join(_PROFILES)})(?P<label> (?:profile|id|handle|username))?"
    r"(?P<before> \[URL_\d{1,3}\])?(?P<sep> ?[:|@\u2013-]? ?@?)"
    r"(?P<user>[a-z0-9][\w.-]{2,39})(?![\w@/'\u2019])(?P<after> \[URL_\d{1,3}\])?",
    re.IGNORECASE,
)
_GITHUB_RESERVED = frozenset(
    {"orgs", "features", "topics", "collections", "trending", "sponsors", "settings", "about"}
)


_POWER = re.compile(r"(?<=[\w)])[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+")


@dataclass
class ContactDetails:
    name: str = ""
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    urls: dict[str, str] = field(default_factory=dict)  # "[URL_1]" -> "https://…"
    linkedin: str = ""
    github: str = ""
    github_username: str = ""
    portfolio: str = ""

    @property
    def email(self) -> str:
        return self.emails[0] if self.emails else ""

    @property
    def phone(self) -> str:
        return self.phones[0] if self.phones else ""


@dataclass
class MaskedResume:
    text: str
    contact: ContactDetails


def normalize(text: str) -> str:
    """NFKC fixes PDF ligatures (ﬁ → fi), full-width characters and odd spaces. It would
    also flatten a power into another number (10⁶ → 106) and glue a trademark sign to its
    word (AWS™ → AWSTM), so those go first. Characters nobody sees go too: between two
    digits they hid a phone number from the masking."""
    text = _POWER.sub(lambda m: "^" + m.group(0), text).replace("™", "").replace("℠", "")
    text = drop_unseen(printable(text))
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "").replace("\u2010", "-")
    return "\n".join(line.rstrip() for line in text.splitlines())


def _url_key(url: str) -> str:
    """Compare URLs without scheme, www. or a trailing slash."""
    url = re.sub(r"^(?:https?://)?(?:www\.)?", "", url.strip(), flags=re.IGNORECASE)
    return url.rstrip("/").lower()


def _absolute(url: str) -> str:
    return url if re.match(r"^https?://", url, re.IGNORECASE) else "https://" + url


def _valid_phone(candidate: str) -> bool:
    digits = re.sub(r"\D", "", candidate)
    stripped = candidate.strip(" .-")
    if stripped.startswith(("+", "(+")):
        return 8 <= len(digits) <= 15  # E.164
    if _GRADE.search(stripped) or len(_YEAR.findall(stripped)) > 1:
        return False
    if len(digits) == 10:  # Indian mobile, or US style (415) 555-0132
        return digits[0] in "6789" or bool(_US_STYLE.match(stripped))
    if len(digits) == 11:  # trunk 0 + 10 digits (India, UK)
        return digits[0] == "0"
    if len(digits) == 12:  # 91 + Indian mobile without the +
        return digits.startswith("91") and digits[2] in "6789"
    return False


def _find_phone(candidate: str) -> tuple[int, int] | None:
    """The longest valid phone number inside a candidate run, as (start, end) offsets.

    A run can swallow neighbouring numbers ("98765 43210 2023"), so try windows of
    whole digit groups, longest first."""
    groups = [m.span() for m in _DIGIT_RUN.finditer(candidate)]
    for size in range(len(groups), 0, -1):
        for i in range(len(groups) - size + 1):
            start, end = groups[i][0], groups[i + size - 1][1]
            # Keep a leading "+", "(+91)" or "(415)" with the number.
            prefix = re.search(r"(?:\(\+?|\+)$", candidate[:start])
            if prefix:
                start = prefix.start()
            if _valid_phone(candidate[start:end]):
                return start, end
    return None


def _mask_emails(text: str, contact: ContactDetails) -> str:
    def repl(match: re.Match[str]) -> str:
        email = match.group(0).removeprefix("mailto:").lower()
        if email not in contact.emails:
            contact.emails.append(email)
        return EMAIL_TOKEN

    return _EMAIL.sub(repl, text)


def _add_url(url: str, contact: ContactDetails, keys: dict[str, str]) -> str:
    key = _url_key(url)
    if key not in keys:
        token = f"[URL_{len(contact.urls) + 1}]"
        keys[key] = token
        contact.urls[token] = _absolute(url)
    return keys[key]


def _mask_urls(
    text: str, contact: ContactDetails, keys: dict[str, str], pattern: re.Pattern[str] = _URL
) -> str:
    def repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        url = raw.rstrip(_URL_TRAILING)
        return _add_url(url, contact, keys) + raw[len(url) :]

    return pattern.sub(repl, text)


def _mask_phones(text: str, contact: ContactDetails) -> str:
    out: list[str] = []
    last = pos = 0
    while match := _PHONE_CANDIDATE.search(text, pos):
        found = _find_phone(match.group(0))
        if found is None:
            # Look again from the next number: a phone can start inside this run.
            first = _DIGIT_RUN.search(text, match.start())
            pos = first.end() if first else match.end()
            continue
        start, end = match.start() + found[0], match.start() + found[1]
        phone = re.sub(r"\s+", " ", text[start:end].strip())
        if phone not in contact.phones:
            contact.phones.append(phone)
        out.append(text[last:start])
        out.append(PHONE_TOKEN)
        last = pos = end  # what follows may be a second phone
    out.append(text[last:])
    return "".join(out)


def _name_word(word: str) -> str:
    """One word of a name as a pattern: "S." also as "S", "D'Souza" with either '."""
    bare = word.rstrip(".") or word
    dot = r"\.?" if bare != word else ""
    return re.sub(r"['\u2019]", "['\u2019]", re.escape(bare)) + dot


def _mask_name(text: str, name: str) -> str:
    if not name.strip():
        return text
    pattern = r"(?<!\w)" + r"\s+".join(map(_name_word, name.split())) + r"(?!\w)"
    return re.sub(pattern, NAME_TOKEN, text, flags=re.IGNORECASE)


def _named_after(text: str, name: str, *, whole: bool) -> bool:
    """Whether a username or a site is made of the person's name: all of it (`whole`), or
    one word long enough to mean them."""
    words = [f for w in name.split() if len(f := _fold(w)) > 2]
    folded = _fold(text)
    if len(words) > 1 and all(w in folded for w in words):
        return True
    return not whole and any(len(w) > 3 and w in folded for w in words)


def _mask_usernames(text: str, contact: ContactDetails, keys: dict[str, str]) -> str:
    """Their name spelled as a username on a known site, or as their own site, becomes
    that link's token, wherever it's written."""

    def username(match: re.Match[str]) -> str:
        user = match["user"].rstrip(".-")
        if not _named_after(user, contact.name, whole=False):
            return match.group(0)
        start = match["site"] + (match["label"] or "")
        if match["before"]:
            return start + match["before"] + (match["after"] or "")
        token = match["after"] or _add_url(_PROFILES[match["site"].lower()] + user, contact, keys)
        return start + match["sep"].removesuffix("@") + token.strip() + match["user"][len(user) :]

    def site(match: re.Match[str]) -> str:
        url = match.group(0).rstrip(_URL_TRAILING)
        if not _named_after(url, contact.name, whole=True):
            return match.group(0)
        return _add_url(url, contact, keys) + match.group(0)[len(url) :]

    if not contact.name:
        return text
    return _HEADER_DOMAIN.sub(site, _USERNAME.sub(username, text))


def _is_name_word(word: str) -> bool:
    """A word a name can have: not "Engineer", "B.Tech" or "Pune"."""
    plain = word.lower().strip(".")
    return bool(_NAME_WORD.match(word)) and not ({plain, plain.replace(".", "")} & _NOT_NAME_WORDS)


def _leading_name(segment: str) -> str:
    """The name a piece of the header starts with, or "". What follows it on the same
    line is left out: "Asha Verma Backend Developer", "Asha Verma 📍 Pune"."""
    words = _NAME_TAIL.sub("", " ".join(segment.split())).split()
    count = next((i for i, w in enumerate(words) if not _is_name_word(w)), len(words))
    if not 2 <= count <= MAX_NAME_WORDS or len(" ".join(words[:count])) > 60:
        return ""
    # Any phrase is made of such words ("Results-driven problem solver"): capitals at both
    # ends make it a name ("Asha de Souza"), or a short line all in small letters.
    name = " ".join(words[:count])
    if words[0][0].isupper() and words[count - 1][0].isupper():
        return name
    return name if name.islower() and count == len(words) <= 3 else ""


def _spaced_out(line: str) -> str:
    """ "A S H A  V E R M A" → "ASHA VERMA": some templates letterspace the name."""
    if not re.fullmatch(r"(?:[^\W\d_] +){3,}[^\W\d_]", line):
        return ""
    words = [re.sub(r" ", "", w) for w in re.split(r" {2,}", line)]
    return " ".join(words) if len(words) > 1 else ""


def _fold(word: str) -> str:
    """Compare names without case, accents or dots."""
    plain = unicodedata.normalize("NFKD", word).casefold()
    return "".join(c for c in plain if c.isalnum())


def _runs(words: list[str], known: set[str]) -> Iterator[str]:
    """Runs of name words that start and end with a known one, with up to two others
    between two of them."""
    run: list[str] = []
    between: list[str] = []
    for word in [*words, ""]:
        if _is_name_word(word) and _fold(word) in known:
            run += [*between, word]
            between = []
        elif run and _is_name_word(word) and len(between) < 2:
            between.append(word)
        else:
            if len({_fold(w) for w in run} & known) >= 2:
                yield " ".join(run)
            run, between = [], []


def _account_name(lines: list[str], account: str) -> str:
    """The lines' words that match the name on the user's account ("Asha K. Verma" for
    "Asha Verma"), or ""."""
    known = {f for w in account.split() if len(f := _fold(w)) > 1 and f.isalpha()}
    if len(known) < 2:
        return ""
    for i, line in enumerate(lines):
        # A big name is often set on two lines.
        words = " ".join([line, *lines[i + 1 : i + 2]]).split()
        if best := max(_runs(words, known), key=len, default=""):
            return best
    return ""


_HANDLE = re.compile(
    r"(?:linkedin\.com/in|github\.com)/([\w%-]+)|(?<![\w.+-])([\w.+-]{1,64})@", re.IGNORECASE
)


def _handles(lines: list[str]) -> list[str]:
    """What the person calls themselves in their links and email: "ashaverma12"."""
    return [_fold(a or b) for a, b in _HANDLE.findall("\n".join(lines))]


def _backed(name: str, handles: list[str]) -> bool:
    """Whether a link or email of theirs is made of this name's words."""
    words = [f for w in name.split() if len(f := _fold(w)) > 2]
    return bool(words) and any(all(w in handle for w in words) for handle in handles)


def _big_name(lines: list[str], big: list[list[str]], handles: list[str]) -> tuple[str, str]:
    """The name among the page's biggest lines. One that their links don't back has to be
    the only one of its size: several are headings or companies."""
    text = " ".join(" ".join(lines).split())
    for group in big:
        rows = [row for row in group if not _SECTION_HEADING.match(row)]
        found: dict[str, str] = {}  # the name -> how it's written
        for row in [" ".join(rows), *rows]:  # a big name is often set on two lines
            if spaced := _spaced_out(row):
                found.setdefault(
                    spaced, next((ln for ln in lines if spaced == _spaced_out(ln)), "")
                )
            elif (name := _leading_name(row)) and name in text:
                found.setdefault(name, name)
                if row not in rows:
                    break
            elif " " not in row and _is_name_word(row) and _backed(row, handles):
                found.setdefault(row, row)
        for name, written in found.items():
            if written and (len(found) == 1 or _backed(name, handles)):
                return name, written
    return "", ""


def _elsewhere(
    lines: list[str], account: str, big: list[list[str]], handles: list[str]
) -> tuple[str, str]:
    """A name below the first lines, as in a resume with a sidebar, whose text comes
    first: the account's, else the page's biggest words, else a line their links back."""
    if known := _account_name(lines, account):
        return known, known
    name, written = _big_name(lines, big, handles)
    if name:
        return name, written
    for line in lines:
        name = _leading_name(line)
        if name and _backed(name, handles):
            return name, name
    return "", ""


def _find_name(
    lines: list[str], account: str, big: list[list[str]], links: list[str]
) -> tuple[str, str]:
    """The name on the resume, and how it's written there. It's looked for in the first
    lines, and in the rest of the page when no link of theirs backs what's found there."""
    top = [ln.strip() for ln in lines if ln.strip()]
    guess = ""
    for line in top[:3]:
        if spaced := _spaced_out(line):
            return spaced, line
        pieces = [p for p in _HEADER_SEPARATORS.split(_NAME_LABEL.sub("", line)) if p]
        guess = _leading_name(pieces[0]) if pieces else ""
        if guess:
            break
    known = _account_name(top[:HEADER_LINES], account)
    if known and _fold(known) not in _fold(guess):
        return known, known
    handles = _handles([*lines, *links])
    if not known and not _backed(guess, handles):
        name, written = _elsewhere(top, account, big, handles)
        if name and _fold(name) not in _fold(guess):
            return name, written
    if guess:
        return guess, guess
    # One word a line: "ASHA" over "VERMA", or a single name over the contact line.
    single = [ln for ln in top[:2] if len(ln) > 2 and " " not in ln and _is_name_word(ln)]
    if len(single) == 2 and all(w[0].isupper() for w in single):
        return " ".join(single), " ".join(single)
    if single and single[0] == top[0] and any(map(_CONTACT_LINE.search, top[1:3])):
        return single[0], single[0]
    return "", ""


def _header_end(lines: list[str]) -> int:
    """Index of the first line after the header: the first section heading, or the
    line after HEADER_LINES non-empty lines."""
    non_empty = 0
    for i, line in enumerate(lines):
        if _SECTION_HEADING.match(line):
            return i
        if line.strip():
            non_empty += 1
            if non_empty > HEADER_LINES:
                return i
    return len(lines)


def _classify_links(contact: ContactDetails, header_tokens: list[str], hidden: list[str]) -> None:
    """LinkedIn and GitHub profiles can be anywhere; a portfolio is a non-social link in
    the header or, failing that, a hidden link to a site's home page."""
    for url in contact.urls.values():  # text order, then hidden links
        parts = urlsplit(url)
        host = parts.netloc.lower().removeprefix("www.")
        segments = [s for s in parts.path.split("/") if s]
        linkedin = host == "linkedin.com" or host.endswith(".linkedin.com")  # in.linkedin.com too
        if linkedin and segments[:1] == ["in"] and not contact.linkedin:
            contact.linkedin = url
        elif (
            host == "github.com"
            and len(segments) == 1
            and segments[0].lower() not in _GITHUB_RESERVED
            and not contact.github
        ):
            contact.github = url
            contact.github_username = segments[0]
    header_urls = [contact.urls[t] for t in header_tokens]
    site_roots = [u for u in hidden if urlsplit(u).path in ("", "/")]
    for url in header_urls + site_roots:
        host = urlsplit(url).netloc.lower().removeprefix("www.")
        if not any(host == s or host.endswith("." + s) for s in _SOCIAL_HOSTS):
            contact.portfolio = url
            break


def place_links(text: str, anchors: list[tuple[int, str]]) -> str:
    """Write each hidden link's target right after the words it sits on ("GitHub",
    "Live demo"), so the model can tell which project a link belongs to; masking then
    turns it into a [URL_n] token like any written link. Links in the header stay
    hidden: the name is found there, and contact links are sorted out as before. A
    target already written out in the text isn't added again."""
    lines = text.splitlines(keepends=True)
    body_start = sum(len(line) for line in lines[: _header_end([x.rstrip() for x in lines])])
    lowered = text.lower()
    placed = [
        (offset, i, uri)
        for i, (offset, uri) in enumerate(anchors)
        if body_start <= offset <= len(text)
        and re.match(r"^https?://", uri, re.IGNORECASE)
        and _url_key(uri) not in lowered
    ]
    for offset, _i, uri in sorted(placed, reverse=True):  # from the end: offsets stay valid
        text = f"{text[:offset]} {uri}{text[offset:]}"
    return text


def split_contact(
    text: str,
    link_targets: list[str] | None = None,
    account_name: str = "",
    big: list[list[str]] | None = None,
) -> MaskedResume:
    """Mask contact details in resume text. `link_targets` are the PDF's hyperlink
    targets (often hidden behind words like "LinkedIn"); they're recorded, not shown.
    `account_name` (from the sign-in) and `big` (the page's biggest lines) help to find
    the name when it isn't where most resumes have it."""
    contact = ContactDetails()
    text = normalize(text)
    biggest = [[normalize(line) for line in group] for group in big or []]
    name, as_written = _find_name(text.splitlines(), account_name, biggest, link_targets or [])

    # Emails first (their domains look like links), then links (they contain digits).
    text = _mask_emails(text, contact)
    url_keys: dict[str, str] = {}
    text = _mask_urls(text, contact, url_keys)

    lines = text.splitlines()
    header_end = _header_end(lines)
    header = "\n".join(lines[:header_end])
    header = _mask_urls(header, contact, url_keys, _HEADER_DOMAIN)
    text = "\n".join([header, *lines[header_end:]]) if header_end else text
    header_tokens = [t for t in contact.urls if t in header]

    text = _mask_phones(text, contact)

    hidden: list[str] = []
    for raw_target in link_targets or []:
        target = raw_target.strip()
        lowered = target.lower()
        if lowered.startswith("mailto:"):
            email = target[7:].split("?")[0].lower()
            if email and email not in contact.emails:
                contact.emails.append(email)
        elif lowered.startswith("tel:"):
            phone = target[4:].strip()
            if phone and phone not in contact.phones:
                contact.phones.append(phone)
        elif re.match(r"^https?://", target, re.IGNORECASE) and _url_key(target) not in url_keys:
            _add_url(target, contact, url_keys)
            hidden.append(target)

    # A personal domain found in the header or a hidden link, written out in the body.
    for url in list(contact.urls.values()):
        host = urlsplit(url).netloc.lower().removeprefix("www.")
        if host and not _URL.fullmatch(host):
            written = re.compile(
                rf"(?<![\w./@])(?:https?://)?(?:www\.)?{re.escape(host)}"
                r"(?:/[^\s<>()\[\]{}|\"']*)?(?![\w@])",
                re.IGNORECASE,
            )
            text = _mask_urls(text, contact, url_keys, written)

    if name:
        contact.name = name.title() if name.isupper() else name
        text = _mask_name(_mask_name(text, as_written), name)
        linked = len(contact.urls)
        text = _mask_usernames(text, contact, url_keys)
        # "ashaverma.dev" is their portfolio wherever it's written; a project's address
        # on it ("radar.ashaverma.dev") isn't.
        for url in list(contact.urls.values())[linked:]:
            if _named_after(urlsplit(url).netloc.split(".")[0], name, whole=True):
                hidden.append(url)

    _classify_links(contact, header_tokens, hidden)
    return MaskedResume(text=text, contact=contact)


def unmask(text: str, contact: ContactDetails) -> str:
    """Put the real values back, for showing text to its owner (never to the AI)."""
    for token, url in contact.urls.items():
        text = text.replace(token, url)
    for token, value in (
        (NAME_TOKEN, contact.name),
        (EMAIL_TOKEN, contact.email),
        (PHONE_TOKEN, contact.phone),
    ):
        if value:
            text = text.replace(token, value)
    return text


def mask_private(text: str) -> str:
    """Emails and phone numbers only, for third-party text such as GitHub descriptions
    (their links are project links, not contact details)."""
    return _mask_phones(_EMAIL.sub(EMAIL_TOKEN, normalize(text)), ContactDetails())


def mask_known(text: str, contact: ContactDetails) -> str:
    """Mask text the user edited on the confirm screen before it's stored as evidence
    (evidence snippets go to the AI later). Known links keep their tokens; a new link
    gets the next token and is added to `contact.urls`, which the caller saves."""
    text = normalize(text)
    text = _mask_emails(text, contact)
    url_keys = {_url_key(url): token for token, url in contact.urls.items()}
    text = _mask_urls(text, contact, url_keys)
    text = _mask_phones(text, contact)
    return _mask_usernames(_mask_name(text, contact.name), contact, url_keys)
