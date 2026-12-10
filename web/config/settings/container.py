# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Docker: docker-compose.yml and the CI smoke test (spec 10). Never used on Vercel.

Production behaviour, with two differences that only make sense inside the compose network:
- plain HTTP on localhost, so cookies aren't marked Secure and there's no HSTS;
- WhiteNoise serves the static files that the image collected at build time (on Vercel
  the CDN serves them).
"""

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import MIDDLEWARE, SECRET_KEY

DEBUG = False

# Right after SecurityMiddleware, as WhiteNoise's documentation asks.
_AFTER = MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1
MIDDLEWARE = [
    *MIDDLEWARE[:_AFTER],
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *MIDDLEWARE[_AFTER:],
]

if not SECRET_KEY:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY (docker-compose.yml sets a throwaway one).")
