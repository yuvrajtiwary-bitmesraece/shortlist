# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Two clicks at once: claims for slow work, and row locks for quick decisions.

`held()` writes a row to work_claims (common/models.py: WorkClaim) for as long as the
work runs, in statements of their own: no transaction stays open while Exa or a
company's site answers, so the work keeps no pooled connection busy (Supabase's
transaction pooler gives each open transaction a server connection of its own). A
function killed mid-work leaves its claim, which lapses after `seconds`: Vercel stops a
function after 300 s, so a claim never lapses while its work still runs.

`reread()` is for a button that looks at a row and then writes ("not marked sent yet →
mark it, and add it to the history"): two clicks at once would both have looked first.
"""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager

from django.core.exceptions import ObjectDoesNotExist
from django.db import connection
from django.db.models import Model

CLAIM_SECONDS = 300

# Taken if nobody holds it, or the last holder's time ran out; RETURNING says which.
_CLAIM = """
INSERT INTO work_claims (key, until) VALUES (%s, now() + make_interval(secs => %s))
ON CONFLICT (key) DO UPDATE SET until = EXCLUDED.until WHERE work_claims.until < now()
RETURNING until
"""
# Only our own claim: after ours lapsed, someone else's may stand in its place.
_RELEASE = "DELETE FROM work_claims WHERE key = %s AND until = %s"


def lock_key(*parts: object) -> int:
    """A stable signed 64-bit key for these parts ("referrers", user id, job id)."""
    text = ":".join(str(p) for p in parts)
    digest = hashlib.blake2b(text.encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def reread(row: Model, *fields: str) -> bool:
    """Lock `row` until the transaction ends (there must be one) and read these fields of
    it again: another click may have changed them since it was loaded. False if the row
    was deleted meanwhile."""
    fresh = type(row)._base_manager.select_for_update()
    try:
        row.refresh_from_db(fields=fields, from_queryset=fresh)
    except ObjectDoesNotExist:
        return False
    return True


@contextmanager
def held(*parts: object, seconds: int = CLAIM_SECONDS) -> Iterator[bool]:
    """Claim this work: yields True if it's ours, False if someone else is doing it.
    Ours is given up when the block ends, however it ends."""
    key = lock_key(*parts)
    with connection.cursor() as cursor:
        cursor.execute(_CLAIM, [key, seconds])
        row = cursor.fetchone()
    try:
        yield row is not None
    finally:
        if row is not None:
            with connection.cursor() as cursor:
                cursor.execute(_RELEASE, [key, row[0]])
