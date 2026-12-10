# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Job parsing: job text → ParsedJob (spec 3.5, Appendix D).

The job text is untrusted: it sits inside <job> tags, any look-alike tags inside it
are removed so it can't close the delimiter early, and the output is a fixed schema.
"""

import re

from ..llm import Generation, LLMClient
from ..profile.extract import prompt
from .schema import ParsedJob, clean

MAX_OUTPUT_TOKENS = 4096


def system_prompt() -> str:
    return prompt("job_parsing") + "\n" + prompt("common")


def user_prompt(job_text: str) -> str:
    safe = re.sub(r"</?\s*job\s*>", "", job_text, flags=re.IGNORECASE)
    return f"<job>\n{safe}\n</job>"


async def parse_job(llm: LLMClient, job_text: str) -> Generation[ParsedJob]:
    generation = await llm.structured(
        "parse_job",
        ParsedJob,
        system_prompt(),
        user_prompt(job_text),
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )
    return Generation(
        value=clean(generation.value),
        model=generation.model,
        input_tokens=generation.input_tokens,
        output_tokens=generation.output_tokens,
    )
