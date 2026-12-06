# Hunter fixtures

Made-up responses in the shapes Hunter's API docs show
(<https://hunter.io/api-documentation/v2>, read in December 2026). No real people, no
real addresses: everyone is at `northwind.example`. They haven't been checked against
real responses yet; when Yuvraj's key works, replace them with trimmed real ones with
personal data removed (runbook §8).

| File | What it stands for |
|---|---|
| `account.json` | `GET /v2/account` on a free plan with one credits pool (`requests.credits`). The docs' example has both `credits` and `searches`; `remaining` is what to use. |
| `account_split.json` | The same without a shared pool: `searches` and `verifications` only. |
| `email_finder.json` | `GET /v2/email-finder` that found an address (`data.email`, `score`, `verification.status`). |
| `email_finder_none.json` | Our guess at "nothing found": the docs say no email comes back and nothing is charged, but not the exact body. We assume `"email": null`; a 404 is handled too. |
| `domain_search.json` | `GET /v2/domain-search?department=hr&type=personal&limit=3`: addresses are in `value`, with `confidence`. |
| `email_verifier.json` | `GET /v2/email-verifier` (`data.status`). |
| `error_*.json` | The documented error body, `{"errors": [{"id", "code", "details"}]}`. The `details` texts are the docs' own; the docs list no `id` for 401, 403 or 429, so those ids are made up. |
