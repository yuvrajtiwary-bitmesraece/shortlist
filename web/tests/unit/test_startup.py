# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A cold start loads only what every request needs. pypdf (~170 ms), jwt (~70 ms),
qstash (~60 ms), httpx (~65 ms with httpcore) and cryptography (~50 ms) load when a
resume is read, a token signed, a task sent, someone outside called or a secret read.
Checked in a fresh interpreter: this one has imported everything already."""

import subprocess
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[2]
BOOT = """
import os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
from django.core.wsgi import get_wsgi_application
get_wsgi_application()
from django.urls import get_resolver
get_resolver().url_patterns  # every view module, as the first request loads them
LATER = ("pypdf", "jwt", "qstash", "httpx", "httpcore", "cryptography")
print(" ".join(m for m in LATER if m in sys.modules))
"""


def test_a_cold_start_leaves_the_heavy_libraries_for_later() -> None:
    done = subprocess.run(  # noqa: S603 (this interpreter, a fixed script)
        [sys.executable, "-c", BOOT],
        cwd=WEB,
        capture_output=True,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
        check=True,
    )
    assert done.stdout.strip() == ""
