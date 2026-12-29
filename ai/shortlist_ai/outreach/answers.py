# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Application answers (spec 3.8, Appendix D; delta 2026-12-09).

The user pastes up to 5 questions from an application form. Each question gets its
own hybrid search over the user's evidence; one model call then drafts every answer
from that evidence and the job post, within the limit the question states ("(150
words)", "500 characters"), else 80 words. "Why do you want to join us?" is answered
by linking what the post says about the role and company to what the user has done:
facts about the company come only from the post, facts about the user only from
their evidence. An answer is kept only if it passes the deterministic checks (every
number and tool in it is in the evidence it cites, or in the post when it cites
it). What only the user knows (salary, notice period, visas, …) is left to them.
"""

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..db import Database
from ..embed.embedder import Embedder
from ..embed.search import search
from ..llm import Generation, LLMClient, LLMOverloaded
from ..profile.extract import prompt
from ..verify.checks import bullet_problems
from .why_me import strip_tags, tone_problems, without_links, words

MAX_QUESTIONS = 5
MAX_QUESTION_CHARS = 500
MAX_WORDS = 80  # when the question states no limit
MAX_ASKED_WORDS = 300  # the most a stated limit can ask for
CHARS_PER_WORD = 7  # to turn a character limit into words for the model
EVIDENCE_PER_QUESTION = 4
EVIDENCE_FOR_MOTIVATION = 6
MAX_JOB_CHARS = 4000  # of the post's text, for "why us" answers
MAX_OUTPUT_TOKENS = 4096
TOTAL_S = 48.0  # the search and the model together: web waits 55 s

_COUNT = r"(?<![\d,.])(?P<n>\d{1,3}(?:,\d{3})+|\d{2,5})(?!\d)"
_UNIT = r"(?P<unit>words?|characters?|chars?)\b"
# "(150 words)", "in 100-150 words", "a 150-word answer", "1,000 characters", "300 chars".
_LIMIT = re.compile(rf"{_COUNT}[\s-]*{_UNIT}", re.IGNORECASE)
# "Character limit: 300", "Word limit 200", "Max words: 60", "Characters: 300 max".
_LIMIT_AFTER = re.compile(
    rf"\b{_UNIT}(?:(?:\s+(?:allowed|count|left|limit|max|maximum|remaining)\b)+\s*(?:is|of|[:=(\u2013-])?"
    rf"|\s*[:=(\u2013-])\s*(?:max(?:imum)?\b\W*)?{_COUNT}",
    re.IGNORECASE,
)
# A form's counter ("0/300") or "Max length: 250": characters, which is what forms count.
_COUNTER = re.compile(
    rf"(?:(?<!\d)0\s*/\s*|\bmax(?:imum)?\.? length\s*(?:is|of|[:=(\u2013-])?\s*){_COUNT}",
    re.IGNORECASE,
)
# The words just before a length, put back with single spaces, that make it a minimum.
_LEAST_BEFORE = re.compile(r"(?:^| )(?:min|minimum|at least|not? less than)(?: of)?$", re.I)
_LEAST_AFTER = re.compile(r"(?:min|minimum|or more)(?: |$)", re.I)  # ...and just after
# Questions about why this job, this company or this candidate: their search also
# looks for evidence matching the job, since the question's own words match little.
_MOTIVATION = re.compile(
    r"\bwhy\b|\binterest|\bexcit|\bmotivat|\bjoin\b|\bfit\b|\bwant to work|\bdraws? you",
    re.IGNORECASE,
)

INSUFFICIENT = "You haven't shown this anywhere — answer yourself or add a note to your profile."
HELD_BACK = (
    "Our draft said something your evidence doesn't, so we left it out. "
    "Answer this yourself or add a note to your profile."
)
TOO_LONG = "Our draft ran over the limit, so we left it out. Try again, or answer this yourself."
STOCK = "Our draft used a stock phrase, so we left it out. Try again, or answer this yourself."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class DraftAnswer(_Strict):
    id: str = Field(description="Question id, for example q1.")
    answer: str | None = Field(
        default=None,
        description="Within the question's word limit. Null if it can't be answered honestly.",
    )
    cites: list[str] = Field(default_factory=list, description="Evidence ids the answer uses.")
    cites_job: bool = Field(
        default=False, description="True if the answer uses facts from the job post."
    )
    insufficient_evidence: bool = False


class DraftAnswers(_Strict):
    answers: list[DraftAnswer]


@dataclass(frozen=True)
class Answer:
    question: str
    answer: str = ""  # empty when the user has to answer it themselves
    insufficient: bool = True
    evidence_ids: tuple[str, ...] = ()
    note: str = INSUFFICIENT
    word_limit: int = MAX_WORDS
    char_limit: int | None = None  # when the question counts characters

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "insufficient": self.insufficient,
            "evidence_ids": list(self.evidence_ids),
            "note": self.note,
            "word_limit": self.word_limit,
            "char_limit": self.char_limit,
        }


@dataclass(frozen=True)
class Limit:
    words: int  # what the model is asked for, and checked against
    chars: int | None = None  # when the question counts characters
    least: int = 0  # the fewest words, when the question sets a minimum


def _stated(question: str) -> list[re.Match[str]]:
    """Every length the question states, in order."""
    found = list(_LIMIT.finditer(question))
    units = {m.start("unit") for m in found}
    found += [m for m in _LIMIT_AFTER.finditer(question) if m.start("unit") not in units]
    return sorted(found, key=lambda m: m.start()) or list(_COUNTER.finditer(question))


def _in_words(m: re.Match[str]) -> bool:
    return (m.groupdict().get("unit") or "").casefold().startswith("word")


def _is_least(question: str, m: re.Match[str]) -> bool:
    """Whether this length is a minimum: "minimum 100 words", "100 words or more"."""
    before = " ".join(re.findall(r"\w+", question[: m.start()])[-4:])
    after = " ".join(re.findall(r"\w+", question[m.end() :])[:2])
    return bool(_LEAST_BEFORE.search(before) or _LEAST_AFTER.match(after))


def limit_for(question: str) -> Limit:
    """The length the question asks for; 80 words when it says none. "100-150 words"
    reads as 150 (the last number before the unit). "Minimum 100 words" asks for 100 to
    150, unless the question names a maximum too."""
    stated = _stated(question)
    at_least = [m for m in stated if _is_least(question, m)]
    m = next((m for m in stated if m not in at_least), None)
    if m is None and at_least:
        n = int(at_least[0]["n"].replace(",", ""))
        least = min(n if _in_words(at_least[0]) else n // CHARS_PER_WORD, MAX_ASKED_WORDS)
        return Limit(max(MAX_WORDS, least * 3 // 2), least=least)
    n = int(m["n"].replace(",", "")) if m else 0
    if m is None or n < 10:  # "1 000 characters" ends in "000"
        return Limit(MAX_WORDS)
    if _in_words(m):
        return Limit(max(20, min(n, MAX_ASKED_WORDS)))
    chars = max(100, min(n, MAX_ASKED_WORDS * CHARS_PER_WORD))
    return Limit(max(15, chars // CHARS_PER_WORD), chars)


def is_motivation(question: str) -> bool:
    return bool(_MOTIVATION.search(question))


@dataclass(frozen=True)
class Found:
    """Evidence found per question, with the short ids the model sees."""

    per_question: list[list[str]]  # evidence ids, in question order
    texts: dict[str, str]  # evidence id → text
    short_ids: dict[str, str]  # evidence id → e1, e2, …


def clean_questions(questions: list[str]) -> list[str]:
    cleaned = [" ".join(q.split())[:MAX_QUESTION_CHARS] for q in questions]
    return [q for q in cleaned if q][:MAX_QUESTIONS]


def _job_focus(job: dict[str, Any]) -> str:
    """What the job is about, in a few words, for searching the user's evidence."""
    parsed = job.get("parsed") or {}
    musts = [str(r.get("text") or "") for r in parsed.get("must_have") or [] if isinstance(r, dict)]
    return " ".join([str(job.get("title") or ""), *musts])[:400]


async def find_evidence(
    db: Database,
    embedder: Embedder,
    user_id: UUID,
    questions: list[str],
    job: dict[str, Any] | None = None,
) -> Found:
    focus = _job_focus(job or {})
    queries = [f"{q} {focus}".strip() if is_motivation(q) else q for q in questions]
    top = EVIDENCE_FOR_MOTIVATION if any(map(is_motivation, questions)) else EVIDENCE_PER_QUESTION
    results = await search(db, embedder, user_id, queries, top=top)
    texts: dict[str, str] = {}
    per_question: list[list[str]] = []
    for hits in results:
        ids = []
        for hit in hits:
            texts.setdefault(str(hit.id), hit.text)
            ids.append(str(hit.id))
        per_question.append(ids)
    short_ids = {evidence_id: f"e{n}" for n, evidence_id in enumerate(texts, start=1)}
    return Found(per_question, texts, short_ids)


def system_prompt() -> str:
    return prompt("answers") + "\n" + prompt("common")


def job_text(job: dict[str, Any]) -> str:
    """The post as the model reads it, and as an answer citing it is checked against."""
    return strip_tags(str(job.get("description") or ""))[:MAX_JOB_CHARS]


def user_prompt(job: dict[str, Any], questions: list[str], found: Found) -> str:
    lines = ["<job>", strip_tags(f"{job.get('title') or ''} at {job.get('company') or ''}")]
    post = job_text(job)
    if post:
        lines.append(f"The post: {post}")
    lines += ["</job>", "<questions>"]
    for n, (question, ids) in enumerate(zip(questions, found.per_question, strict=True), 1):
        shorts = ", ".join(found.short_ids[i] for i in ids) or "none"
        limit = limit_for(question)
        size = f"at most {limit.words} words"
        if limit.least:
            size = f"at least {limit.least} and " + size
        if limit.chars:
            size += f" and {limit.chars} characters"
        lines.append(f"q{n}: {strip_tags(question)} (evidence: {shorts}; {size})")
    lines += ["</questions>", "<evidence>"]
    for evidence_id, short in found.short_ids.items():
        lines.append(f"{short}: {without_links(strip_tags(found.texts[evidence_id]))}")
    lines.append("</evidence>")
    return "\n".join(lines)


def check(output: DraftAnswers, questions: list[str], found: Found, post: str = "") -> list[Answer]:
    """The model's drafts → answers the user can trust, question by question. An answer
    rests on at least one piece of the user's evidence; one that cites the post (`post`)
    may also use the post's facts."""
    by_short = {short: evidence_id for evidence_id, short in found.short_ids.items()}
    drafts = {d.id.strip().lower(): d for d in output.answers}
    answers = []
    for n, question in enumerate(questions, start=1):
        limit = limit_for(question)
        draft = drafts.get(f"q{n}")
        text = without_links(draft.answer or "") if draft else ""
        if draft is None or draft.insufficient_evidence or not text:
            answers.append(Answer(question, word_limit=limit.words, char_limit=limit.chars))
            continue
        cites = [by_short[c.strip().lower()] for c in draft.cites if c.strip().lower() in by_short]
        cites = list(dict.fromkeys(cites))
        if not cites:
            answers.append(Answer(question, word_limit=limit.words, char_limit=limit.chars))
            continue
        cited_texts = [found.texts[c] for c in cites]
        if draft.cites_job and post:
            cited_texts.append(post)
        # A character limit is what the form enforces; its word count only guides the model.
        if (len(text) > limit.chars) if limit.chars else (words(text) > limit.words):
            answers.append(
                Answer(question, note=TOO_LONG, word_limit=limit.words, char_limit=limit.chars)
            )
            continue
        if bullet_problems(text, cited_texts):
            answers.append(
                Answer(question, note=HELD_BACK, word_limit=limit.words, char_limit=limit.chars)
            )
            continue
        if tone_problems(text):
            answers.append(
                Answer(question, note=STOCK, word_limit=limit.words, char_limit=limit.chars)
            )
            continue
        answers.append(
            Answer(
                question,
                text,
                insufficient=False,
                evidence_ids=tuple(cites),
                note="",
                word_limit=limit.words,
                char_limit=limit.chars,
            )
        )
    return answers


async def answer(
    db: Database,
    llm: LLMClient,
    embedder: Embedder,
    user_id: UUID,
    job: dict[str, Any],
    questions: list[str],
) -> tuple[list[Answer], Generation[DraftAnswers] | None]:
    """Raises LLMError when the model fails: the caller shows the message and the user
    tries again (nothing is saved)."""
    started = time.monotonic()
    found = await find_evidence(db, embedder, user_id, questions, job)
    if not found.texts:
        return [
            Answer(q, word_limit=limit_for(q).words, char_limit=limit_for(q).chars)
            for q in questions
        ], None
    try:
        # What a slow search used comes off the model's time: past 55 s nobody listens.
        async with asyncio.timeout(TOTAL_S - (time.monotonic() - started)):
            generation = await llm.structured(
                "answer_questions",
                DraftAnswers,
                system_prompt(),
                user_prompt(job, questions, found),
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
    except TimeoutError:
        raise LLMOverloaded() from None
    return check(generation.value, questions, found, job_text(job)), generation
