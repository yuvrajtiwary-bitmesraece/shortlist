# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Form fields shared by the apps."""

from typing import Any

from django import forms


def plain_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class LongTextField(forms.CharField):
    """Text with line breaks. A browser sends each one as two characters ("\\r\\n") but
    counts one in the box, so text the box allowed would be refused as too long."""

    def to_python(self, value: Any) -> str:
        return plain_newlines(super().to_python(value) or "")
