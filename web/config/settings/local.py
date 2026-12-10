# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Local development on the laptop: reads web/.env, debug on, talks to the dev Supabase."""

from pathlib import Path

import environ

# Only local development reads web/.env. Tests and production never do.
environ.Env.read_env(Path(__file__).resolve().parent.parent.parent / ".env")

from .base import *  # noqa: E402, F403

DEBUG = True
