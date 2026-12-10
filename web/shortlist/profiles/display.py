# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""How the Evidence page groups resume lines: one fold per entry, in resume order.

An item's source_ref says where it came from: "Experience › Acme › bullet 2",
"Skills › line 1", "Achievements › 3", "Education › IIT Delhi". Lines that end in a
counter group under their entry ("Acme"); the rest group under their section.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_COUNTER = re.compile(r"^(?:(?:bullet|line) )?\d+$")


@dataclass
class EvidenceGroup:
    section: str
    name: str
    items: list[Any] = field(default_factory=list)

    @property
    def title(self) -> str:
        return self.name or self.section

    @property
    def label(self) -> str:
        """The section, shown small above an entry's name ("" when the title is it)."""
        return self.section if self.name else ""


def _section(text: str) -> str:
    """'OPEN SOURCE' as written on the resume reads as 'Open Source' here."""
    text = " ".join(text.split()) or "Other"
    return text.title() if text.isupper() else text


def group(items: Iterable[Any]) -> list[EvidenceGroup]:
    groups: dict[tuple[str, str], EvidenceGroup] = {}
    for item in items:
        parts = [p.strip() for p in str(item.source_ref or "").split("›")]
        section = _section(parts[0])
        name = " › ".join(parts[1:-1]) if len(parts) > 1 and _COUNTER.match(parts[-1]) else ""
        key = (section.casefold(), name.casefold())
        if key not in groups:
            groups[key] = EvidenceGroup(section=section, name=name)
        groups[key].items.append(item)
    return list(groups.values())
