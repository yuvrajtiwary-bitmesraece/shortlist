# 4. Contact details never reach the LLM

- **Status:** accepted, Block 2 (masking) and Block 12 (traces)

## Context

On Gemini's free tier, Google may use what's sent to improve its products. Resumes are full of personal data: names, emails, phone numbers, profile links.

## Decision

- The web service reads the PDF and replaces the name, emails, phone numbers and links with `[NAME]`, `[EMAIL]`, `[PHONE]` and `[URL_n]` **before** anything leaves for the AI service. The PDF and the raw text are dropped.
- The real values are put back only where the user sees them: the confirm screen, and the PDF header at render time. The phone number is encrypted at rest.
- Traces (Langfuse) are masked again inside the SDK, on everything it exports, and user ids become a salted HMAC. Error reports (Sentry) collect no user, cookies, headers, bodies or local variables.
- The privacy page says plainly that the free tier may use the data.

## Consequences

- A link inside a resume line travels as `[URL_n]`. The confirm screen and the PDF renderer put the real link back, so the user never sees a placeholder and the model never sees the link.
- Messages the model writes (follow-ups) come back with placeholders such as `{first_name}` and `{company}`; code fills them for each person. The model never sees anyone's name.
- Masking is pattern-based, so it can miss an unusual format (a phone number written out in words, say).

## Alternatives considered

- **A paid tier with data-use guarantees:** ruled out (no billing, ever).
- **Masking only in prompts we write:** traces also capture graph state and drafted messages, so masking had to happen in the tracing SDK too.
