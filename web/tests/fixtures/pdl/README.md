# PDL fixtures

Made-up people at a made-up company, in the response shapes PDL documents
(docs.peopledatalabs.com, read in December 2026):

- `person_search.json`: Person Search, `POST /v5/person/search`, with
  `data_include` limiting each record to the fields Shortlist uses
  (`shortlist/referrers/pdl.py` `SEARCH_FIELDS`).
- `company_clean.json`: Company Cleaner, `GET /v5/company/clean`.
- `school_clean.json`: School Cleaner, `GET /v5/school/clean`.
- `error_*.json`: PDL's error body (`status`, `error.type`, `error.message`).

**Not yet checked against real responses.** Yuvraj has no PDL key yet. Once he has
one (runbook §7), replace these with trimmed real responses: keep the shape, swap
every name, id and URL for made-up ones, and check the response headers
(`x-totallimit-remaining`, `x-call-credits-spent`).
