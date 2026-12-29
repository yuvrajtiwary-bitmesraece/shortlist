# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Whether a job is still the user's, for work that outlasts the click.

Finding people, looking for emails and writing messages take seconds, and the user can
delete the job meanwhile. What was made for it then has nowhere to go: a pasted job's rows
broke on its missing key (and what the search cost was never counted), and an EarlyBird
job's, which is shared, stayed behind after the user had deleted everything of theirs.
"""

from uuid import UUID

from .models import UserJob


def still_has(user_id: UUID, job_id: UUID) -> bool:
    """Within a transaction, before saving something for this job: whether the user still
    has it. Their row stays locked until the transaction ends, so a delete waits for it,
    and two tabs writing the same messages take turns instead of each adding a set."""
    return UserJob.objects.select_for_update().filter(user_id=user_id, job_id=job_id).exists()
