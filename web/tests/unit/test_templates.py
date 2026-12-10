# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Template source checks that the renderer itself never complains about."""

import re
from pathlib import Path

import pytest

TEMPLATES = sorted((Path(__file__).parents[2] / "templates").rglob("*.html"))


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_comments_close_on_the_line_they_open(path: Path) -> None:
    """Django's {# #} is one line only. Across lines it is page text, and any tag inside it
    runs: an include in a usage note made a partial include itself forever."""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        assert not re.search(r"\{#(?!.*#\})", line), f"{path.name}:{number}: use {{% comment %}}"
