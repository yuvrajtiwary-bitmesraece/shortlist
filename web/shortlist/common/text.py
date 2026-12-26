# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Text from outside (PDFs, job pages, other services), made safe to store and to read."""

import re
from typing import Any

# Control characters (Word's line break is one) and halves of a broken emoji. Postgres
# refuses some of them, and lxml drops others, joining the words on either side.
_UNPRINTABLE = dict.fromkeys(
    [
        c
        for c in (*range(0x20), *range(0x7F, 0xA0), *range(0xD800, 0xE000))
        if chr(c) not in "\t\n\r"
    ],
    " ",
)
# Drawn as nothing: zero-width spaces (Google Docs, Canva) and writing-direction marks.
_INVISIBLE = dict.fromkeys(
    [0x200B, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2060, 0x206A), 0xFEFF]
)
# Zero-width joiners shape letters in Hindi and other scripts; next to a Latin letter or
# a digit they do nothing.
_IDLE_JOINER = re.compile(r"(?<=[ -~])[\u200c\u200d]+|[\u200c\u200d]+(?=[ -~])")


def printable(text: str) -> str:
    """Control characters as spaces, one for one."""
    return text.translate(_UNPRINTABLE)


def drop_unseen(text: str) -> str:
    """Without the characters nobody sees, which split a phone number or a name in two."""
    return _IDLE_JOINER.sub("", text.translate(_INVISIBLE))


def storable(value: Any) -> Any:
    """Another service's JSON with every text in it `printable`: one "\\u0000" anywhere
    and Postgres refuses the whole row."""
    if isinstance(value, str):
        return printable(value)
    if isinstance(value, list):
        return [storable(item) for item in value]
    if isinstance(value, dict):
        return {storable(key): storable(item) for key, item in value.items()}
    return value
