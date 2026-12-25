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
from dataclasses import dataclass, field
from urllib.parse import urlsplit

NAME_TOKEN = "[NAME]"  # noqa: S105 (placeholders, not secrets)
EMAIL_TOKEN = "[EMAIL]"  # noqa: S105
PHONE_TOKEN = "[PHONE]"  # noqa: S105

HEADER_LINES = 6  # the name and contact line(s) live at the top

_EMAIL = re.compile(
    r"(?:mailto:)?\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"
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
    rf"|\b(?:[a-z0-9-]+\.)*(?:{_BARE_HOSTS})(?:/[^\s<>()\[\]{{}}|\"']*)?",
    re.IGNORECASE,
)
_URL_TRAILING = ".,;:!?)]}'\""
# Any domain, only in the header: "ashaverma.dev" next to an email is a personal site,
# while "socket.io" in a bullet is a library, so the body only uses the list above. The
# name before the ending has 2+ letters: "B.Tech" and "M.Com" are degrees, not sites.
_HEADER_DOMAIN = re.compile(
    r"\b(?!(?:asp|ado|vb)\.net\b)(?:[a-z0-9-]+\.)*[a-z0-9-]{2,}\.(?:com|in|dev|io|me|app|tech|xyz|org|net|co|ai|site|page|blog"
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

_NAME_WORD = re.compile(r"^[A-Za-z][A-Za-z.'\u2019-]*$")
_NOT_NAME_WORDS = frozenset(
    {
        "resume", "curriculum", "vitae", "cv", "profile", "summary", "objective",
        "experience", "education", "skills", "projects", "contact", "email", "phone",
        "mobile", "address", "linkedin", "github", "portfolio", "engineer", "developer",
        "student", "intern", "software", "university", "college", "institute",
    }
)  # fmt: skip
_HEADER_SEPARATORS = re.compile(r"\s*(?:\||•|·|◦|▪|,|;|–|—| - |\t)\s*")

_SOCIAL_HOSTS: tuple[str, ...] = (
    "linkedin.com", "github.com", "gitlab.com", "leetcode.com", "codeforces.com",
    "codechef.com", "hackerrank.com", "kaggle.com", "x.com", "twitter.com",
    "stackoverflow.com", "youtube.com", "medium.com",
)  # fmt: skip
_GITHUB_RESERVED = frozenset(
    {"orgs", "features", "topics", "collections", "trending", "sponsors", "settings", "about"}
)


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
    """NFKC fixes PDF ligatures (ﬁ → fi), full-width characters and odd spaces."""
    text = unicodedata.normalize("NFKC", text).replace("­", "")  # soft hyphen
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


def _looks_like_name(segment: str) -> bool:
    words = segment.split()
    if not 2 <= len(words) <= 5 or len(segment) > 60:
        return False
    return all(_NAME_WORD.match(w) and w.lower().strip(".") not in _NOT_NAME_WORDS for w in words)


def _find_name(lines: list[str]) -> str:
    for line in [ln for ln in lines if ln.strip()][:3]:
        first = _HEADER_SEPARATORS.split(line.strip())[0]
        if _looks_like_name(first):
            return first
    return ""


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


def split_contact(text: str, link_targets: list[str] | None = None) -> MaskedResume:
    """Mask contact details in resume text. `link_targets` are the PDF's hyperlink
    targets (often hidden behind words like "LinkedIn"); they're recorded, not shown."""
    contact = ContactDetails()
    text = normalize(text)
    name = _find_name(text.splitlines())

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
        text = _mask_name(text, name)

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
    return _mask_name(text, contact.name)
