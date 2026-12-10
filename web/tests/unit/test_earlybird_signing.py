# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""HMAC between EarlyBird and Shortlist (spec 3.2, 9): the shared test vectors, the
300-second window and tampering."""

import json
from pathlib import Path
from typing import Any

import pytest

from shortlist.integrations.earlybird import signing

VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).parent.parent / "fixtures" / "earlybird" / "hmac_vectors.json").read_text(
        "utf-8"
    )
)
SECRET: str = VECTORS["secret"]
CASES = VECTORS["vectors"]


@pytest.mark.parametrize("case", CASES, ids=[str(c["t"]) for c in CASES])
def test_the_shared_vectors(case: dict[str, Any]) -> None:
    body = case["body"].encode("utf-8")
    assert signing.sign(body, SECRET, case["t"]) == case["header"]
    assert signing.verify(case["header"], body, SECRET, case["t"])


def test_the_window_is_300_seconds_either_way() -> None:
    case = CASES[0]
    body, t = case["body"].encode(), case["t"]
    assert signing.verify(case["header"], body, SECRET, t + 300)
    assert signing.verify(case["header"], body, SECRET, t - 300)
    assert not signing.verify(case["header"], body, SECRET, t + 301)
    assert not signing.verify(case["header"], body, SECRET, t - 301)


@pytest.mark.parametrize(
    "change",
    ["body", "secret", "timestamp", "hex"],
)
def test_anything_changed_fails(change: str) -> None:
    case = CASES[0]
    body, t, header = case["body"].encode(), case["t"], case["header"]
    secret = SECRET
    if change == "body":
        body = body.replace(b"4242", b"4243")
    elif change == "secret":
        secret = SECRET + "x"
    elif change == "timestamp":
        header = header.replace(f"t={t}", f"t={t + 1}")
    else:
        header = header[:-1] + ("0" if header[-1] != "0" else "1")
    assert not signing.verify(header, body, secret, t)


@pytest.mark.parametrize(
    "header",
    ["", "v1=abc", "t=,v1=abc", "t=abc,v1=abc", "t=1765000000", "t=-1765000000,v1=ab", "garbage"],
)
def test_malformed_headers_fail(header: str) -> None:
    assert not signing.verify(header, b"{}", SECRET, 1765000000)


def test_spaces_and_upper_case_hex_are_accepted() -> None:
    case = CASES[0]
    t, mac = case["header"].split(",")
    header = f"{t}, {mac.replace('v1=', 'v1=').upper().replace('V1=', 'v1=')}"
    assert signing.verify(header, case["body"].encode(), SECRET, case["t"])


def test_no_secret_means_nothing_passes() -> None:
    case = CASES[0]
    assert not signing.verify(case["header"], case["body"].encode(), "", case["t"])
