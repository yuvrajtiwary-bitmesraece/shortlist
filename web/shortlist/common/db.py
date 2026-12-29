# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The database connection, for passes that go on after one step failed."""

from django.db import connection


def drop_if_broken() -> None:
    """After an exception: let go of a connection the database closed, so the next step
    opens a new one. Not inside a transaction, where Django would drop a good one too."""
    if not connection.in_atomic_block:
        connection.close_if_unusable_or_obsolete()
