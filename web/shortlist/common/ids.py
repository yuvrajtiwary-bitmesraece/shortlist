# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""UUID v7 ids.

They're time-ordered, so new rows land at the end of the primary-key index instead
of at random places. Python 3.13 has no uuid7, so we use uuid-utils' stdlib-compatible one.
"""

import uuid

from uuid_utils.compat import uuid7 as _uuid7


def uuid7() -> uuid.UUID:
    return _uuid7()
