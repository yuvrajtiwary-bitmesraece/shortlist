"""The tailored resume as plain JSON (resume_versions.content, spec 3.3).

    {"sections": [{"kind": "experience" | "projects" | "other", "items": [item, …]}],
     "education": [{school, degree, field, start, end, score}],
     "skills": ["Python", …],
     "achievements": ["…", …]}

An experience item: entry_id, org, title, location, start, end, bullets.
A project item: entry_id, name, tech, url (the first link), links, bullets. Items saved
before `links` existed have only url.
An other item (open source, publications, leadership, …): entry_id, section (the
resume's heading for it), title, org, start, end, links, bullets. Content saved before
other sections existed has no "other" section.
A bullet: id (b1, b2, …), text, evidence_ids (UUIDs), source_id (the evidence item it
started from), original_text, change ("none" | "edited" | "edited_by_you"), note.

Org names, titles and dates are copied from profile_entries by code. The model only
picks entries and bullets and words the bullets.
"""

import re
import unicodedata
from collections.abc import Iterator
from typing import Any

SECTION_KINDS = ("experience", "projects", "other")
_PUNCTUATION = str.maketrans("‘’“”–—", "''\"\"--")  # noqa: RUF001


def normalize(text: str) -> str:
    """For comparing wording: NFKC, plain quotes and dashes, single spaces."""
    text = unicodedata.normalize("NFKC", text).translate(_PUNCTUATION)
    return " ".join(text.split())


def same_wording(a: str, b: str) -> bool:
    return normalize(a).casefold().rstrip(".") == normalize(b).casefold().rstrip(".")


def sections(content: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = content.get("sections") or []
    return found


def items(content: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    for section in sections(content):
        if section.get("kind") == kind:
            found: list[dict[str, Any]] = section.get("items") or []
            return found
    return []


def iter_bullets(content: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(section kind, item, bullet) for every bullet, in resume order."""
    for section in sections(content):
        for item in section.get("items") or []:
            for bullet in item.get("bullets") or []:
                yield section["kind"], item, bullet


def all_text(content: dict[str, Any]) -> str:
    """Every bullet and skill, for coverage checks."""
    lines = [b["text"] for _, _, b in iter_bullets(content)]
    lines.extend(content.get("skills") or [])
    return "\n".join(lines)


def renumber(content: dict[str, Any]) -> None:
    """Bullet ids b1, b2, … in resume order (after bullets were added or removed)."""
    for n, (_, _, bullet) in enumerate(iter_bullets(content), start=1):
        bullet["id"] = f"b{n}"


def word_set(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", normalize(text).casefold()))


def drop_lowest_bullet(content: dict[str, Any]) -> bool:
    """Remove the lowest-ranked bullet: the last one of the entry with the most bullets
    (other sections, then projects, then experience on a tie; later entries first), never
    an entry's only bullet. Then achievements from the end, then whole projects from the
    end, then whole other entries from the end."""
    candidates = []
    for priority, kind in enumerate(SECTION_KINDS):
        for index, item in enumerate(items(content, kind)):
            if len(item["bullets"]) > 1:
                candidates.append((len(item["bullets"]), priority, index, item))
    if candidates:
        candidates.sort(key=lambda c: c[:3])
        candidates[-1][3]["bullets"].pop()
        return True
    if content.get("achievements"):
        content["achievements"].pop()
        return True
    for kind in ("projects", "other"):
        found = items(content, kind)
        if found:
            found.pop()
            return True
    return False
