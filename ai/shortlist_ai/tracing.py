# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Langfuse tracing of runs (spec 3.18).

One trace per run: the trace id is the run id, so every segment of a run (the start,
the answer to a deal-breaker question, the review) lands in the same trace. Each
segment is a span; LangChain's callback handler adds a span per graph node and a
generation per model call, with its token usage.

Everything is masked inside the SDK before it's exported:
- email addresses, phone numbers and links become [email], [phone] and [link];
- the user's own name, wherever it appears (the outreach drafts carry it), becomes
  [name], for every run in progress;
- user ids are a salted hash (an HMAC keyed with AI_JWT_SECRET), never the raw id;
- values under keys that hold secrets or identifiers (share tokens, keys, phone,
  email) are dropped.

Contact details never reach Gemini in the first place (spec 3.11); the mask is the
second line. With LANGFUSE_PUBLIC_KEY or LANGFUSE_SECRET_KEY unset, the SDK isn't even
imported and nothing is sent.
"""

import hashlib
import hmac
import logging
import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.resources import files
from typing import Any
from uuid import UUID

from .settings import Settings

logger = logging.getLogger(__name__)

EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
LINK = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
# 9 to 15 digits with spaces, dots, dashes or brackets between them; not part of a
# word, a decimal or a time (so dates like 2026-12-07 10:30 stay). A full stop after
# the number (the end of a sentence) is fine.
PHONE = re.compile(r"(?<!\w)(?<!\d[.:])\+?\d(?:[\s().-]*\d){8,14}(?!\w|[.:]\d)")
_DROP_KEYS = re.compile(
    r"secret|password|authorization|cookie|(?:^|_)(?:token|api_?key|key|phone|phone_enc|email)$",
    re.IGNORECASE,
)
_USER_KEYS = {"user_id", "userid"}
MAX_DEPTH = 40
# Name parts shorter than this aren't masked on their own (initials, "Al").
MIN_NAME_PART = 3


class _Names:
    """The names of users whose runs are in progress in this process. A trace is masked
    for all of them: the SDK's mask can't tell which run a span belongs to, and masking
    a name that isn't there costs nothing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[UUID, re.Pattern[str]] = {}

    def add(self, run_id: UUID, name: str) -> None:
        pattern = name_pattern(name)
        if pattern is not None:
            with self._lock:
                self._active[run_id] = pattern

    def remove(self, run_id: UUID) -> None:
        with self._lock:
            self._active.pop(run_id, None)

    def patterns(self) -> list[re.Pattern[str]]:
        with self._lock:
            return list(self._active.values())


NAMES = _Names()


def name_pattern(name: str) -> re.Pattern[str] | None:
    parts = sorted(
        {p for p in re.split(r"[^\w'-]+", name.strip()) if len(p) >= MIN_NAME_PART},
        key=len,
        reverse=True,
    )
    if not parts:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(p) for p in parts) + r")\b", re.I)


def mask_text(text: str, names: list[re.Pattern[str]] | None = None) -> str:
    text = EMAIL.sub("[email]", text)
    text = LINK.sub("[link]", text)
    text = PHONE.sub("[phone]", text)
    for pattern in names if names is not None else NAMES.patterns():
        text = pattern.sub("[name]", text)
    return text


def _mask(data: Any, names: list[re.Pattern[str]], salt: bytes, depth: int) -> Any:
    if depth > MAX_DEPTH:
        return "[deep]"
    if isinstance(data, str):
        return mask_text(data, names)
    if isinstance(data, Mapping):
        out: dict[Any, Any] = {}
        for key, value in data.items():
            name = str(key)
            if name.lower() in _USER_KEYS and value:
                out[key] = hash_user(str(value), salt)
            elif _DROP_KEYS.search(name):
                out[key] = "[removed]"
            else:
                out[key] = _mask(value, names, salt, depth + 1)
        return out
    if isinstance(data, list | tuple | set | frozenset):
        return [_mask(item, names, salt, depth + 1) for item in data]
    if isinstance(data, UUID | int | float | bool) or data is None:
        return data
    if hasattr(data, "model_dump"):  # pydantic models (structured output)
        return _mask(data.model_dump(mode="json"), names, salt, depth + 1)
    if hasattr(data, "content"):  # LangChain messages
        return _mask(
            {"type": getattr(data, "type", ""), "content": data.content}, names, salt, depth + 1
        )
    return mask_text(str(data), names)


def hash_user(user_id: str, salt: bytes) -> str:
    """The same user always gets the same opaque id; it can't be turned back into the
    real id without AI_JWT_SECRET."""
    digest = hmac.new(salt, b"langfuse-user:" + user_id.encode(), hashlib.sha256)
    return "u_" + digest.hexdigest()[:20]


def salt_for(settings: Settings) -> bytes:
    secret = settings.ai_jwt_secret.get_secret_value().encode()
    return hmac.new(secret, b"shortlist-langfuse-salt", hashlib.sha256).digest()


def make_mask(salt: bytes) -> Any:
    def mask(*, data: Any, **_: Any) -> Any:
        return _mask(data, NAMES.patterns(), salt, 0)

    return mask


@lru_cache
def prompts_hash() -> str:
    """A hash of every prompt file, so a trace says which prompts produced it."""
    digest = hashlib.sha256()
    folder = files("shortlist_ai.graphs.application") / "prompts"
    for item in sorted(folder.iterdir(), key=lambda p: p.name):
        if item.name.endswith(".md"):
            digest.update(item.name.encode() + b"\0" + item.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def prompt_version(settings: Settings) -> str:
    return f"{settings.git_sha[:7]}-{prompts_hash()[:8]}"


_CLIENT_LOCK = threading.Lock()
_CLIENTS: dict[str, Any] = {}


def client(settings: Settings) -> Any:
    """The Langfuse client for these keys (one per process), or None when tracing is off."""
    if not settings.tracing_enabled or settings.langfuse_secret_key is None:
        return None
    public_key = str(settings.langfuse_public_key)
    with _CLIENT_LOCK:
        found = _CLIENTS.get(public_key)
        if found is None:
            from langfuse import Langfuse

            found = Langfuse(
                public_key=public_key,
                secret_key=settings.langfuse_secret_key.get_secret_value(),
                base_url=settings.langfuse_base_url,
                release=settings.git_sha,
                environment=settings.sentry_environment.lower(),
                mask=make_mask(salt_for(settings)),
            )
            _CLIENTS[public_key] = found
        return found


@dataclass
class Segment:
    """What a traced segment adds to the graph's config. `callbacks` is empty when
    tracing is off."""

    callbacks: list[Any] = field(default_factory=list)

    def config(self, config: Any) -> Any:  # a LangGraph RunnableConfig
        return {**config, "callbacks": self.callbacks} if self.callbacks else config


@contextmanager
def segment(
    settings: Settings,
    *,
    run_id: UUID,
    user_id: UUID,
    kind: str,
    billing: str,
    user_name: str = "",
) -> Iterator[Segment]:
    """A span for one segment of a run, in the run's trace. Never raises because of
    tracing: if Langfuse misbehaves the run goes on untraced."""
    langfuse = None
    try:
        langfuse = client(settings)
    except Exception:
        logger.warning("Langfuse client failed to start; tracing off", exc_info=True)
    if langfuse is None:
        yield Segment()
        return

    from langfuse import propagate_attributes
    from langfuse.langchain import CallbackHandler

    NAMES.add(run_id, user_name)
    version = prompt_version(settings)
    stack = ExitStack()
    try:
        stack.enter_context(
            langfuse.start_as_current_observation(
                trace_context={"trace_id": run_id.hex},
                name=f"run.{kind}",
                version=version,
                metadata={"billing": billing, "segment": kind},
            )
        )
        stack.enter_context(
            propagate_attributes(
                user_id=hash_user(str(user_id), salt_for(settings)),
                session_id=run_id.hex,
                trace_name="application-run",
                version=version,
                metadata={"git_sha": settings.git_sha, "prompts": prompts_hash()},
                tags=[billing] if billing else None,
            )
        )
        handler = CallbackHandler(public_key=settings.langfuse_public_key)
    except Exception:
        logger.warning("Langfuse span failed to start; this segment isn't traced", exc_info=True)
        with suppress(Exception):
            stack.close()
        NAMES.remove(run_id)
        yield Segment()
        return
    try:
        with stack:
            yield Segment(callbacks=[handler])
    finally:
        NAMES.remove(run_id)


def flush(settings: Settings) -> None:
    """Send what's buffered (at the end of a segment: a serverless function may freeze
    right after the response ends). Never raises."""
    found = _CLIENTS.get(str(settings.langfuse_public_key)) if settings.tracing_enabled else None
    if found is None:
        return
    try:
        found.flush()
    except Exception:
        logger.warning("Langfuse flush failed", exc_info=True)
