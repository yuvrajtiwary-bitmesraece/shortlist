# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What the review screen shows for a draft (spec 3.6 human_review).

For each bullet: the tailored line with the words that changed marked against the
user's original, the evidence it cites (only the user's own items), any note from the
checks, any warning about the user's own edits, and the choice they made last time.
"""

import difflib
from dataclasses import dataclass, field
from typing import Any

SECTION_TITLES = {"experience": "Experience", "projects": "Projects"}
ACTIONS = ("keep", "original", "edit", "remove")


@dataclass(frozen=True)
class Segment:
    op: str  # "same", "del" or "ins"
    text: str


@dataclass
class BulletView:
    id: str
    text: str
    original_text: str
    change: str
    note: str
    diff: list[Segment]
    evidence: list[Any]
    warnings: list[str]
    action: str
    edit_text: str

    @property
    def changed(self) -> bool:
        return self.change != "none"


@dataclass
class ItemView:
    heading: str
    detail: str
    bullets: list[BulletView] = field(default_factory=list)


@dataclass
class SectionView:
    kind: str
    title: str
    items: list[ItemView] = field(default_factory=list)


def word_diff(original: str, tailored: str) -> list[Segment]:
    """Word-level changes from `original` to `tailored`, runs of the same kind merged."""
    before, after = original.split(), tailored.split()
    segments: list[Segment] = []

    def add(op: str, words: list[str]) -> None:
        if words:
            segments.append(Segment(op, " ".join(words)))

    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            add("same", after[j1:j2])
        else:
            add("del", before[i1:i2])
            add("ins", after[j1:j2])
    return segments


def _join(*parts: str) -> str:
    return " · ".join(p for p in parts if p)


def _span(start: str, end: str) -> str:
    return " – ".join(p for p in (start, end) if p)


def reworded(sections: list[SectionView]) -> int:
    """How many lines the draft reworded, for the count above the review."""
    return sum(b.changed for s in sections for item in s.items for b in item.bullets)


def evidence_ids(content: dict[str, Any]) -> set[str]:
    return {
        str(i)
        for section in content.get("sections") or []
        for item in section.get("items") or []
        for bullet in item.get("bullets") or []
        for i in bullet.get("evidence_ids") or []
    }


def _section_title(kind: str, item: dict[str, Any]) -> str:
    """Other entries (open source, publications, …) keep the resume's own heading."""
    if kind == "other":
        return " ".join(str(item.get("section") or "Other").split())
    return SECTION_TITLES.get(kind, kind.title())


def _item_heading(kind: str, item: dict[str, Any]) -> tuple[str, str]:
    """(heading, detail) for one entry."""
    if kind in ("experience", "other"):
        heading = ", ".join(p for p in (item.get("title"), item.get("org")) if p)
        when = _span(item.get("start", ""), item.get("end", ""))
        return heading, _join(item.get("location", ""), when)
    return item.get("name", ""), ", ".join(item.get("tech") or [])


def build(
    content: dict[str, Any],
    evidence: dict[str, Any],
    warnings: dict[str, list[str]],
    decisions: dict[str, dict[str, Any]],
) -> list[SectionView]:
    """`evidence`: the user's own evidence items by id (anything else isn't shown).
    Other entries under the same heading (case aside) share one section."""
    out: list[SectionView] = []
    views: dict[tuple[str, str], SectionView] = {}
    for section in content.get("sections") or []:
        kind = section.get("kind", "")
        for item in section.get("items") or []:
            title = _section_title(kind, item)
            view = views.get((kind, title.casefold()))
            if view is None:
                view = views[(kind, title.casefold())] = SectionView(kind=kind, title=title)
                out.append(view)
            heading, detail = _item_heading(kind, item)
            item_view = ItemView(heading=heading, detail=detail)
            for bullet in item.get("bullets") or []:
                bullet_id = str(bullet.get("id", ""))
                text = str(bullet.get("text", ""))
                original = str(bullet.get("original_text", ""))
                change = str(bullet.get("change", "none"))
                decision = decisions.get(bullet_id) or {}
                action = decision.get("action") if decision.get("action") in ACTIONS else "keep"
                item_view.bullets.append(
                    BulletView(
                        id=bullet_id,
                        text=text,
                        original_text=original,
                        change=change,
                        note=str(bullet.get("note", "")),
                        diff=word_diff(original, text) if change != "none" else [],
                        evidence=[
                            evidence[str(i)]
                            for i in bullet.get("evidence_ids") or []
                            if str(i) in evidence
                        ],
                        warnings=[str(w) for w in warnings.get(bullet_id) or []],
                        action=str(action),
                        edit_text=str(decision.get("text") or text),
                    )
                )
            view.items.append(item_view)
    return out
