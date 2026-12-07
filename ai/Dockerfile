# syntax=docker/dockerfile:1
# Shortlist AI service (FastAPI), for docker-compose.yml and the CI smoke test (spec 10).
# Built in CI only; production runs on Vercel, not from this image.

FROM python:3.15-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_NO_DEV=1
WORKDIR /app

# Dependencies first, so this layer is reused until the lockfile changes. The "serve"
# group adds uvicorn.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project --group serve

COPY . .
# shortlist_ai isn't installed as a package; it's imported from /app. This only checks the
# lockfile still matches.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --group serve


FROM python:3.15-slim
RUN groupadd --system --gid 10001 shortlist \
 && useradd --system --uid 10001 --gid shortlist --create-home shortlist
WORKDIR /app
COPY --from=builder /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER shortlist
EXPOSE 8001
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=4)"]
CMD ["uvicorn", "shortlist_ai.app:app", "--host", "0.0.0.0", "--port", "8001"]
