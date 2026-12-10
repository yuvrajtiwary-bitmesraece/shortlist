# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Postgres advisory locks that stop a double click from spending credits twice.

`try_xact_lock()` takes a transaction-level lock, so it must run inside
`transaction.atomic()` and is released when that transaction ends. Session locks
wouldn't survive Supabase's transaction pooler; transaction locks do.
"""

import hashlib

from django.db import connection


def lock_key(*parts: object) -> int:
    """A stable signed 64-bit key for these parts ("referrers", user id, job id)."""
    text = ":".join(str(p) for p in parts)
    digest = hashlib.blake2b(text.encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def try_xact_lock(*parts: object) -> bool:
    """True if we got the lock; False if another transaction holds it."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [lock_key(*parts)])
        (locked,) = cursor.fetchone()
    return bool(locked)
