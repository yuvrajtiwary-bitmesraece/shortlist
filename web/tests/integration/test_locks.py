# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Claims on work (common/locks.py): one holder at a time, given up when the work ends
however it ends, taken over once lapsed, and never someone else's given up. Needs
Postgres (CI)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from shortlist.common import locks
from shortlist.common.models import WorkClaim

pytestmark = pytest.mark.django_db


def test_one_holder_at_a_time_and_given_up_after() -> None:
    with locks.held("referrers", 1, "job") as first:
        assert first
        with locks.held("referrers", 1, "job") as second:
            assert not second  # a double click
        with locks.held("referrers", 1, "other-job") as elsewhere:
            assert elsewhere  # other work isn't held up
        assert WorkClaim.objects.filter(key=locks.lock_key("referrers", 1, "job")).exists()
    assert not WorkClaim.objects.exists()
    with locks.held("referrers", 1, "job") as again:
        assert again


def test_given_up_when_the_work_fails() -> None:
    with pytest.raises(RuntimeError), locks.held("emails", 1, "job"):
        raise RuntimeError("Exa went away")
    assert not WorkClaim.objects.exists()


def test_a_lapsed_claim_can_be_taken_over() -> None:
    with locks.held("emails", 1, "job"):  # a function stopped here: its claim stays
        WorkClaim.objects.update(until=timezone.now() - timedelta(minutes=1))
        with locks.held("emails", 1, "job") as taken:
            assert taken
    assert not WorkClaim.objects.exists()


def test_ending_late_doesnt_end_someone_elses_claim() -> None:
    key = locks.lock_key("emails", 1, "job")
    with locks.held("emails", 1, "job"):
        # Ours lapsed and someone else claimed the work meanwhile.
        later = timezone.now() + timedelta(minutes=5)
        WorkClaim.objects.filter(key=key).update(until=later)
    assert WorkClaim.objects.get(key=key).until == later
