# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Messages without a revoked resume link.

Messages are written with the resume's share link in them. Revoke the link and the
stored text still has it, so a recruiter would get a page that says "not found". The
text is left as it was written; what's shown and copied leaves the link out, with its
label ("Resume: ...").
"""

import re
from typing import Any
from uuid import UUID

from shortlist.resumes.models import ResumeVersion

from .models import OutreachDraft

# "Resume:" or "My tailored resume:" at the start of a line or a sentence, else just the
# one word before the colon.
_LABEL = r"(?:(?:(?:^|(?<=[.,;·|!?] ))[A-Za-z]+(?: [A-Za-z]+){0,2}|\b[A-Za-z]+) ?: ?)?"


def tokens(user: Any, job_id: UUID) -> list[str]:
    """The share links of this job's resumes that no longer open."""
    found = ResumeVersion.objects.filter(user=user, job_id=job_id, share_enabled=False)
    return [t for t in found.values_list("share_token", flat=True) if t]


def without_links(text: str, dead: list[str]) -> str:
    """`text` with these share links left out; a line left with nothing goes too."""
    if not any(token in text for token in dead):
        return text
    links = "|".join(re.escape(token) for token in dead)
    link = re.compile(rf"{_LABEL}\(?https?://[^\s()]*(?:{links})/?\)?", re.IGNORECASE)
    out = []
    for line in text.split("\n"):
        kept = link.sub("", line)
        if kept != line:
            kept = re.sub(r"(?:\s*·\s*){2,}", " · ", kept).strip(" ·")
            kept = re.sub(r"(?<=[.!?])\s*\.(?=\s|$)", "", kept)  # "considered. . Thanks"
            kept = re.sub(r" {2,}", " ", kept).strip()
            kept = re.sub(r" ([.,;!?])(?= |$)", r"\1", kept)
            if not re.search(r"\w", kept):
                continue
        out.append(kept)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def clean(drafts: list[OutreachDraft], dead: list[str]) -> None:
    """Leave dead links out of these messages as they're shown (nothing is saved)."""
    for draft in drafts:
        body = without_links(draft.body, dead)
        if body != draft.body:
            draft.body = body
            draft.char_count = len(body)
            if "word_count" in (draft.meta or {}):
                draft.meta = {**draft.meta, "word_count": len(body.split())}
