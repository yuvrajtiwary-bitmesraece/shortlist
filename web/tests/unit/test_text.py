# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Text from outside, made safe to store and to read (common/text.py)."""

import pytest

from shortlist.common.text import drop_unseen, printable, storable


def test_control_characters_become_spaces_one_for_one() -> None:
    text = "a\x00b\x0bc\ud83dd\te\nf"
    assert printable(text) == "a b c d\te\nf"
    assert len(printable(text)) == len(text)


def test_json_from_another_service_can_be_stored() -> None:
    # Postgres refuses a row with one \\u0000 anywhere in it.
    data = {"text": "a\x00b", "rows": [{"n\x00": 1, "ok": None, "deep": ["\x00"]}], "yes": True}
    assert storable(data) == {
        "text": "a b",
        "rows": [{"n ": 1, "ok": None, "deep": [" "]}],
        "yes": True,
    }


@pytest.mark.parametrize(
    ("raw", "seen"),
    [
        ("+91\u200b98765\u200b43210", "+919876543210"),
        ("\ufeffAsha\u2060 Verma\u200e", "Asha Verma"),
        ("98765\u200d43210", "9876543210"),
        ("\u0915\u094d\u200d\u0937", "\u0915\u094d\u200d\u0937"),  # a joiner Hindi uses
    ],
)
def test_unseen_characters_go(raw: str, seen: str) -> None:
    assert drop_unseen(raw) == seen
