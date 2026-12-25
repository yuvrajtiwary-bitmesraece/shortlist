# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tech terms and numbers in a line of text (spec 3.6 verify_claims).

A tailored bullet may only use numbers and tech terms that its cited evidence also
contains. "Postgres" and "PostgreSQL" count as the same term (skills_aliases.yaml);
"2k" and "2,000" as the same number, and so do "1 lakh", "1,00,000" and "100,000".
"""

import math
import re
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

import yaml

_EDGE_BEFORE = r"(?<![A-Za-z0-9.])"  # "Node.js" doesn't also name "JS"
_EDGE_AFTER = r"(?![A-Za-z0-9+#])"


@dataclass(frozen=True)
class _Everyday:
    """What shows that a name is just the word. `before` and `after` count however it's
    written; `prose_before` and `prose_after` only when it isn't written as the name."""

    before: str = ""
    after: str = ""
    prose_before: str = ""
    prose_after: str = ""


# Names that are also everyday words. In a written line they count only as a name: "Go",
# never "go" or "Go-live"; "REST", never "at rest" or "the rest of".
_EVERYDAY = {
    "Go": _Everyday(
        before=r"(?<!no-)",
        after=r"(?![ /-](?:to|live|no|getter|above|ahead|beyond|through)\b)",
    ),
    "Rust": _Everyday(),
    "Helm": _Everyday(),
    "Oracle": _Everyday(),
    "Bootstrap": _Everyday(),
    "Spark": _Everyday(),
    "Jest": _Everyday(),
    "REST": _Everyday(before=r"(?<!at )", prose_before=r"(?<!the )", prose_after=r"(?! of\b)"),
    "React": _Everyday(prose_after=r"(?! (?:to|fast|faster|quick|quicker|quickly|sooner)\b)"),
    "Swift": _Everyday(prose_after=r"(?! (?:action|deliver|repl|resol|respon|turnaround))"),
    "Express": _Everyday(
        before=r"(?<!American )",
        after=r"(?! (?:checkout|delivery|entry|highway|interest|shipping|train)\b)",
    ),
    "Spring": _Everyday(after=r"(?! (?:'?\d\d|break|fest|intern|season|semester|term\b))"),
    "Snowflake": _Everyday(after=r"(?! schemas?\b)"),
    "Lambda": _Everyday(after=r"(?! (?:calculus|expressions?)\b)"),
    "Excel": _Everyday(prose_after=r"(?! (?:at|in)\b)"),
    "Airflow": _Everyday(prose_after=r"(?! (?:analys|around|over|rate|sensor|simul|through))"),
    "Angular": _Everyday(
        prose_after=r"(?! (?:acceleration|displacement|momentum|position|resolution|velocity)\b)"
    ),
}


@cache
def _aliases() -> dict[Any, Any]:
    """skills_aliases.yaml, read once. LibYAML's loader when it's there: the pure
    Python one takes ~20 ms of a cold start for this file."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    text = (files("shortlist_ai.verify") / "skills_aliases.yaml").read_text(encoding="utf-8")
    return dict(yaml.load(text, Loader=loader))  # noqa: S506 (a safe loader)


@cache
def vocabulary() -> dict[str, tuple[str, ...]]:
    """canonical term → its spellings (from skills_aliases.yaml)."""
    vocab: dict[str, tuple[str, ...]] = {}
    for canonical, aliases in _aliases().items():
        spellings = {str(a) for a in aliases or []}
        # The key itself counts too, unless it's only the lower-case form of a spelling:
        # "helm" next to "Helm" would undo that name's exact case.
        if str(canonical).casefold() not in {s.casefold() for s in spellings}:
            spellings.add(str(canonical))
        vocab[str(canonical)] = tuple(sorted(spellings, key=len, reverse=True))
    return vocab


def _spelling(spelling: str, any_case: bool) -> str:
    escaped = re.escape(spelling)
    if spelling not in _EVERYDAY:
        return escaped
    word = _EVERYDAY[spelling]
    name = f"(?-i:{escaped})"
    if any_case:
        name = f"(?:{name}|{word.prose_before}{escaped}{word.prose_after})"
    return word.before + name + word.after


@cache
def _patterns(any_case: bool) -> tuple[tuple[str, re.Pattern[str]], ...]:
    """One compiled pattern per term, matching any of its spellings."""
    return tuple(
        (
            canonical,
            re.compile(
                _EDGE_BEFORE
                + "(?:"
                + "|".join(_spelling(s, any_case) for s in spellings)
                + ")"
                + _EDGE_AFTER,
                re.IGNORECASE,
            ),
        )
        for canonical, spellings in vocabulary().items()
    )


def terms_in(text: str, *, any_case: bool = False) -> set[str]:
    """Canonical names of the tech terms in `text`. A term inside a longer one counts
    too ("React Native" also names React). `any_case` is for the user's own text: someone
    who wrote "python, go" does have Go, so a line naming it isn't flagged."""
    return {canonical for canonical, pattern in _patterns(any_case) if pattern.search(text)}


@cache
def _display_names() -> dict[str, str]:
    return {str(k): str((v or [k])[0]) for k, v in _aliases().items()}


def display_name(canonical: str) -> str:
    """How a term is written for people: the first spelling in skills_aliases.yaml."""
    return _display_names().get(canonical, canonical)


def canonical_term(name: str) -> str | None:
    """The canonical name if `name` is exactly one known spelling."""
    key = name.strip().casefold()
    for canonical, spellings in vocabulary().items():
        if any(s.casefold() == key for s in spellings):
            return canonical
    return None


@dataclass(frozen=True)
class Number:
    raw: str
    value: float
    unit: str  # "%", "x", or "" for a plain count


# The digits (1,00,000 as well as 100,000), then what they count in. "L" and "B" only right
# after the digits and in capitals, so "16 GB", "2 B2B" and "5 b" aren't scales. What
# comes before may be a full stop or a rupee sign in letters ("Rs.50,000", "Rs50,000",
# "No.1"), but not a letter or "_" ("K8s", "[URL_5]"), or the rest of a longer number.
_NUMBER = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?<!\d\.)|(?<=\b[Rr][Ss])|(?<=\bINR))"
    r"((?:\d{1,2}(?:,\d{2})+,\d{3}|\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?:\s?(%|(?i:per\s?cent|x|k|millions?|mn|billions?|bn|thousands?|lakhs?|lacs?|crores?|cr)\b"
    r"|×|M\b|\+)|([BL])\b)?"  # noqa: RUF001
)
_SCALE = {
    "k": 1e3, "thousand": 1e3, "l": 1e5, "lakh": 1e5, "lac": 1e5, "m": 1e6, "mn": 1e6,
    "million": 1e6, "cr": 1e7, "crore": 1e7, "b": 1e9, "bn": 1e9, "billion": 1e9,
}  # fmt: skip
_DASH = re.compile(r"[-–—]")  # noqa: RUF001 (a range has no spaces: "5 - 20%" is a dash)


def _joined(text: str, left: re.Match[str], right: re.Match[str]) -> str:
    """How two neighbouring numbers make a range: "dash", "words" or "" (they don't)."""
    between = text[left.end() : right.start()]
    if _DASH.fullmatch(between):
        return "dash"
    word = between.strip().lower()
    if word == "to":
        return "words"
    if word == "and" and text[: left.start()].rstrip().lower().endswith("between"):
        return "words"
    return ""


def numbers_in(text: str) -> list[Number]:
    matches = list(_NUMBER.finditer(text))
    bases = [float(m.group(1).replace(",", "")) for m in matches]
    found: list[Number] = []
    for i, match in enumerate(matches):
        suffix = re.sub(r"\s", "", match.group(2) or match.group(3) or "").lower()
        unit, scale = "", 1.0
        if suffix in ("%", "percent"):
            unit = "%"
        elif suffix in ("x", "×"):  # noqa: RUF001
            unit = "x"
        else:
            scale = _SCALE.get(suffix.removesuffix("s"), 1.0)
        found.append(Number(match.group(0).strip(), bases[i] * scale, unit))
        # "10-20%" is 10% to 20%, and "1-2 million" starts at a million. But "500-2k"
        # starts at 500, and "5 to 10k" can be read either way, so those stay as written.
        if i == 0 or matches[i - 1].group(2) or matches[i - 1].group(3):
            continue
        joined = _joined(text, matches[i - 1], match)
        before = found[i - 1]
        if joined and unit:
            found[i - 1] = Number(before.raw, before.value, unit)
        elif joined == "dash" and bases[i - 1] < bases[i]:
            found[i - 1] = Number(before.raw, bases[i - 1] * scale, "")
    return found


def number_supported(number: Number, evidence: list[Number]) -> bool:
    """Same value, and the same unit unless the bullet gives none ("35" for "35%")."""
    return any(
        math.isclose(number.value, e.value, rel_tol=1e-9)
        and (number.unit == e.unit or not number.unit)
        for e in evidence
    )
