"""Application answers (spec 3.8, Appendix D).

The user pastes up to 5 questions from an application form. Each question gets its
own hybrid search over the user's evidence; one model call then drafts every answer
(at most 80 words each) from that evidence only. An answer is kept only if it passes
the deterministic checks (every number and tool in it is in the evidence it cites).
Anything the evidence doesn't cover is flagged for the user to answer themselves.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..db import Database
from ..embed.embedder import Embedder
from ..embed.search import search
from ..llm import Generation, LLMClient
from ..profile.extract import prompt
from ..verify.checks import bullet_problems
from .why_me import strip_tags, tone_problems, words

MAX_QUESTIONS = 5
MAX_QUESTION_CHARS = 500
MAX_WORDS = 80
EVIDENCE_PER_QUESTION = 4
MAX_OUTPUT_TOKENS = 2048

INSUFFICIENT = "You haven't shown this anywhere — answer yourself or add a note to your profile."
HELD_BACK = (
    "Our draft said something your evidence doesn't, so we left it out. "
    "Answer this yourself or add a note to your profile."
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class DraftAnswer(_Strict):
    id: str = Field(description="Question id, for example q1.")
    answer: str | None = Field(
        default=None, description="At most 80 words. Null if the evidence doesn't cover it."
    )
    cites: list[str] = Field(default_factory=list, description="Evidence ids the answer uses.")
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "insufficient": self.insufficient,
            "evidence_ids": list(self.evidence_ids),
            "note": self.note,
        }


@dataclass(frozen=True)
class Found:
    """Evidence found per question, with the short ids the model sees."""

    per_question: list[list[str]]  # evidence ids, in question order
    texts: dict[str, str]  # evidence id → text
    short_ids: dict[str, str]  # evidence id → e1, e2, …


def clean_questions(questions: list[str]) -> list[str]:
    cleaned = [" ".join(q.split())[:MAX_QUESTION_CHARS] for q in questions]
    return [q for q in cleaned if q][:MAX_QUESTIONS]


async def find_evidence(
    db: Database, embedder: Embedder, user_id: UUID, questions: list[str]
) -> Found:
    results = await search(db, embedder, user_id, questions, top=EVIDENCE_PER_QUESTION)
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


def user_prompt(job: dict[str, Any], questions: list[str], found: Found) -> str:
    lines = ["<job>", strip_tags(f"{job.get('title') or ''} at {job.get('company') or ''}")]
    lines += ["</job>", "<questions>"]
    for n, (question, ids) in enumerate(zip(questions, found.per_question, strict=True), 1):
        shorts = ", ".join(found.short_ids[i] for i in ids) or "none"
        lines.append(f"q{n}: {strip_tags(question)} (evidence: {shorts})")
    lines += ["</questions>", "<evidence>"]
    for evidence_id, short in found.short_ids.items():
        lines.append(f"{short}: {strip_tags(found.texts[evidence_id])}")
    lines.append("</evidence>")
    return "\n".join(lines)


def check(output: DraftAnswers, questions: list[str], found: Found) -> list[Answer]:
    """The model's drafts → answers the user can trust, question by question."""
    by_short = {short: evidence_id for evidence_id, short in found.short_ids.items()}
    drafts = {d.id.strip().lower(): d for d in output.answers}
    answers = []
    for n, question in enumerate(questions, start=1):
        draft = drafts.get(f"q{n}")
        text = " ".join((draft.answer or "").split()) if draft else ""
        if draft is None or draft.insufficient_evidence or not text:
            answers.append(Answer(question))
            continue
        cites = [by_short[c.strip().lower()] for c in draft.cites if c.strip().lower() in by_short]
        cites = list(dict.fromkeys(cites))
        if not cites:
            answers.append(Answer(question))
            continue
        cited_texts = [found.texts[c] for c in cites]
        if words(text) > MAX_WORDS or bullet_problems(text, cited_texts) or tone_problems(text):
            answers.append(Answer(question, note=HELD_BACK))
            continue
        answers.append(
            Answer(question, text, insufficient=False, evidence_ids=tuple(cites), note="")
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
    found = await find_evidence(db, embedder, user_id, questions)
    if not found.texts:
        return [Answer(q) for q in questions], None
    generation = await llm.structured(
        "answer_questions",
        DraftAnswers,
        system_prompt(),
        user_prompt(job, questions, found),
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )
    return check(generation.value, questions, found), generation
