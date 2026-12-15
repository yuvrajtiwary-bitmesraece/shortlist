# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tech terms and numbers in a line of text (spec 3.6 verify_claims).

A tailored bullet may only use numbers and tech terms that its cited evidence also
contains. "Postgres" and "PostgreSQL" count as the same term (skills_aliases.yaml);
"2k" and "2,000" as the same number.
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

# Names that are also everyday words → what can't come right before and after them. In a
# written line they count only as a name: "Go", never "go" or "Go-live".
_EVERYDAY = {
    "Go": (r"(?<!no-)", r"(?![ /-](?:to|live|no|getter|above|ahead|beyond|through)\b)"),
    "Rust": ("", ""),
    "Helm": ("", ""),
    "Oracle": ("", ""),
    "Bootstrap": ("", ""),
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
    before, after = _EVERYDAY[spelling]
    return before + (escaped if any_case else f"(?-i:{escaped})") + after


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


_NUMBER = re.compile(
    r"(?<![A-Za-z0-9.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
    r"(?:\s?(%|percent\b|x\b|X\b|×|k\b|K\b|M\b|million\b|thousand\b|lakh\b|crore\b|\+))?"  # noqa: RUF001
)
_SCALE = {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "m": 1e6, "million": 1e6, "crore": 1e7}


def numbers_in(text: str) -> list[Number]:
    found = []
    for match in _NUMBER.finditer(text):
        value = float(match.group(1).replace(",", ""))
        suffix = (match.group(2) or "").lower()
        unit = ""
        if suffix in ("%", "percent"):
            unit = "%"
        elif suffix in ("x", "×"):  # noqa: RUF001
            unit = "x"
        elif suffix in _SCALE:
            value *= _SCALE[suffix]
        found.append(Number(match.group(0).strip(), value, unit))
    return found


def number_supported(number: Number, evidence: list[Number]) -> bool:
    """Same value, and the same unit unless the bullet gives none ("35" for "35%")."""
    return any(
        math.isclose(number.value, e.value, rel_tol=1e-9)
        and (number.unit == e.unit or not number.unit)
        for e in evidence
    )
