# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The fingerprint a deleted account's free use is kept under (delta 2026-12-09)."""

from shortlist.accounts import free_uses


def test_gmail_addresses_match_the_way_google_treats_them() -> None:
    assert free_uses.canonical(" A.Sha+jobs@GMail.com ") == "asha@gmail.com"
    assert free_uses.canonical("asha@googlemail.com") == "asha@gmail.com"
    # Elsewhere a dot or a +tag can be a different inbox: only the case is ignored.
    assert free_uses.canonical("A.Sha+x@BITMesra.ac.in") == "a.sha+x@bitmesra.ac.in"


def test_the_fingerprint_is_keyed_and_never_the_email() -> None:
    mark = free_uses.fingerprint("a.sha@gmail.com")
    assert len(mark) == 64 and int(mark, 16) >= 0  # SHA-256, in hex
    assert mark == free_uses.fingerprint("asha+again@gmail.com")
    assert mark != free_uses.fingerprint("asha@example.com")
    assert "asha" not in mark


def test_counts_merge_to_the_higher_one() -> None:
    day = "2026-12-09T00:00:00+00:00"
    earlier = [["referrer_exa", day, 4], ["email_search", day, 1]]
    assert free_uses._merge(earlier, [["referrer_exa", day, 2], ["answers", day, 3]]) == [
        ["answers", day, 3],
        ["email_search", day, 1],
        ["referrer_exa", day, 4],
    ]
