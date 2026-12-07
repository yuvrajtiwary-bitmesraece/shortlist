# syntax=docker/dockerfile:1
# Shortlist web (Django), for docker-compose.yml and the CI smoke test (spec 10). Built in
# CI only; production runs on Vercel, not from this image.

FROM python:3.15-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_NO_DEV=1
WORKDIR /app

# Dependencies first, so this layer is reused until the lockfile changes. The "serve"
# group adds gunicorn and WhiteNoise.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project --group serve

COPY . .
# The project itself isn't a package; this only checks the lockfile still matches.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --group serve

# Static files are collected here; WhiteNoise serves them (config/settings/container.py).
RUN DJANGO_SETTINGS_MODULE=config.settings.container DJANGO_SECRET_KEY=collectstatic-only \
    /app/.venv/bin/python manage.py collectstatic --noinput


FROM python:3.15-slim
RUN groupadd --system --gid 10001 shortlist \
 && useradd --system --uid 10001 --gid shortlist --create-home shortlist
WORKDIR /app
COPY --from=builder /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DJANGO_SETTINGS_MODULE=config.settings.prod

USER shortlist
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "60", "--access-logfile", "-"]
