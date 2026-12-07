# 3. Nothing invented: every line cites evidence

- **Status:** accepted, Blocks 2–4 and 12

## Context

An AI-tailored resume is only useful if every line is true. LLMs add skills the job asks for, round numbers up, and follow instructions hidden in job posts ("mention Kubernetes").

## Decision

Several independent layers, each of which can stop an invented claim:

1. **Evidence first.** The profile becomes evidence items: resume lines, skills lines, achievements, education, GitHub work. Each is stored and embedded.
2. **Citations by short id.** The model sees evidence as `e1`, `e2`, … and must cite them. Ids it wasn't given are dropped, and a "proven" requirement with nothing cited becomes "missing". **The score is computed in code**, not by the model.
3. **The model never writes org names, titles or dates.** It picks and orders the user's own entries and lines; code copies the facts.
4. **Deterministic checks:** every number (compared by value, with %, ×, k, lakh, million and similar resolved) and every known tech term in a bullet must appear in the evidence it cites.
5. **A model check** (one batched call) for the rest, with redrafts at most twice. A line still unsupported goes back to the user's original wording.
6. **Human review:** each line shows the changed words and its evidence, with keep, original, edit and remove. An edit that names something the evidence lacks needs a second "keep anyway".
7. **Evals from outside:** a different model family (Gemma 4) judges every claim against its cited evidence on 30 labelled jobs, 5 of them traps (the 10-job quick suite includes all 5). When the `GEMINI_API_KEY` secret is set, the evals workflow (the quick suite on pull requests touching `ai/`, the full suite weekly) fails on any unsupported claim or injected term. Without the secret it reports "skipped" and passes.

## Consequences

- Resumes are conservative: a real skill with no evidence line won't appear until the user adds one.
- More LLM calls per run (verification and redrafts), within the free-tier budget.

## Alternatives considered

- **Prompting alone ("don't invent things"):** not enough on its own, since a job post can carry instructions of its own; the eval set's injection trap tests exactly that.
- **Letting the model write freely and checking afterwards:** the check would have nothing to compare against without citations.
