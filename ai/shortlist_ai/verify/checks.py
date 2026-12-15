# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Deterministic claim checks (spec 3.6 node 7). No model is involved.

- every bullet cites at least one of the user's evidence items;
- every number in a bullet appears in its cited evidence;
- every tech term in a bullet appears (in any spelling) in its cited evidence;
- every skill in the Skills section is in the user's skills or evidence.

Problems are short, plain sentences: the review screen shows them, and the redraft
prompt passes them back to the model.
"""

import re

from .terms import canonical_term, display_name, number_supported, numbers_in, terms_in


def bullet_problems(text: str, cited_texts: list[str]) -> list[str]:
    if not cited_texts:
        return ["It doesn't cite any of your evidence."]
    evidence = "\n".join(cited_texts)
    problems = []
    evidence_numbers = numbers_in(evidence)
    for number in numbers_in(text):
        if not number_supported(number, evidence_numbers):
            problems.append(f'"{number.raw}" isn\'t in the evidence it cites.')
    for term in sorted(terms_in(text) - terms_in(evidence, any_case=True)):
        problems.append(f'"{display_name(term)}" isn\'t in the evidence it cites.')
    return problems


def unsupported_skills(
    skills: list[str], known_skills: list[str], evidence_texts: list[str]
) -> list[str]:
    """Skills the user never listed and no evidence mentions."""
    known = {s.strip().casefold() for s in known_skills}
    corpus = "\n".join([*known_skills, *evidence_texts])
    corpus_terms = terms_in(corpus, any_case=True)
    missing = []
    for skill in skills:
        name = skill.strip()
        if not name or name.casefold() in known:
            continue
        canonical = canonical_term(name)
        if canonical is not None:
            if canonical in corpus_terms:
                continue
        elif re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", corpus, re.I):
            continue
        missing.append(name)
    return missing
