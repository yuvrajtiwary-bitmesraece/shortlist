# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Every SQL statement the AI service runs (spec 3.1).

Django owns the schema. Keeping the statements in one place lets the CI contract test
(tests/test_contract.py) run each of them against web's migrated schema, so a
migration that renames a column fails CI instead of production.
"""

# Evidence that needs an embedding: new, or embedded with a different model.
EVIDENCE_TO_EMBED = """
SELECT id, text
FROM evidence_items
WHERE user_id = %(user_id)s
  AND archived_at IS NULL
  AND (embedding IS NULL OR embedding_model <> %(model)s)
  AND (%(ids)s::uuid[] IS NULL OR id = ANY(%(ids)s::uuid[]))
ORDER BY created_at, id
LIMIT %(limit)s
"""

# One round trip for a whole batch.
SET_EMBEDDINGS = """
UPDATE evidence_items AS e
SET embedding = v.embedding::vector, embedding_model = %(model)s
FROM unnest(%(ids)s::uuid[], %(embeddings)s::text[]) AS v(id, embedding)
WHERE e.id = v.id AND e.user_id = %(user_id)s
"""

# HNSW plus a user filter can return fewer rows than asked; iterative scans
# (pgvector 0.8) keep scanning until the LIMIT is met. Local to the transaction.
ITERATIVE_SCAN = "SET LOCAL hnsw.iterative_scan = relaxed_order"

# Hybrid search, part 1 (spec 3.4): the vector top 20 and the full-text top 20 for one
# query, with each item's rank in each list. Fusion happens in Python (search.py).
HYBRID_CANDIDATES = """
WITH vec AS (
    SELECT id, row_number() OVER (ORDER BY distance) AS rank
    FROM (
        SELECT id, embedding <=> %(embedding)s::vector AS distance
        FROM evidence_items
        WHERE user_id = %(user_id)s AND archived_at IS NULL AND embedding IS NOT NULL
        ORDER BY distance
        LIMIT %(per_list)s
    ) AS nearest
),
fts AS (
    SELECT id, row_number() OVER (ORDER BY score DESC, id) AS rank
    FROM (
        SELECT id, ts_rank_cd(tsv, query) AS score
        FROM evidence_items, websearch_to_tsquery('english', %(text_query)s) AS query
        WHERE user_id = %(user_id)s AND archived_at IS NULL AND tsv @@ query
        ORDER BY score DESC
        LIMIT %(per_list)s
    ) AS matched
)
SELECT e.id, e.text, e.source, e.source_ref, e.url, vec.rank AS vector_rank,
       fts.rank AS text_rank
FROM (SELECT id FROM vec UNION SELECT id FROM fts) AS hits
JOIN evidence_items AS e ON e.id = hits.id
LEFT JOIN vec ON vec.id = hits.id
LEFT JOIN fts ON fts.id = hits.id
"""

# The same search without a query vector (Google's embedding limit was hit): words only.
WORD_CANDIDATES = """
SELECT id, text, source, source_ref, url, NULL::bigint AS vector_rank,
       row_number() OVER (ORDER BY score DESC, id) AS text_rank
FROM (
    SELECT id, text, source, source_ref, url, ts_rank_cd(tsv, query) AS score
    FROM evidence_items, websearch_to_tsquery('english', %(text_query)s) AS query
    WHERE user_id = %(user_id)s AND archived_at IS NULL AND tsv @@ query
    ORDER BY score DESC, id
    LIMIT %(per_list)s
) AS matched
"""

# --- Jobs (spec 3.5) ---

# A job the user has in their inbox (user_jobs), never anyone else's.
JOB_FOR_USER = """
SELECT j.id, j.title, j.company, j.location_raw, j.description, j.parsed, j.parsed_model
FROM jobs AS j
JOIN user_jobs AS uj ON uj.job_id = j.id
WHERE j.id = %(job_id)s AND uj.user_id = %(user_id)s
"""

# Parsed once, shared by everyone who has the job. Empty display fields are filled in.
SAVE_PARSED_JOB = """
UPDATE jobs
SET parsed = %(parsed)s, parsed_model = %(model)s, parsed_at = now(),
    title = CASE WHEN title = '' THEN %(title)s ELSE title END,
    company = CASE WHEN company = '' THEN %(company)s ELSE company END,
    location_raw = CASE WHEN location_raw = '' THEN %(location)s ELSE location_raw END
WHERE id = %(job_id)s
"""

# The same post, already parsed for someone else (pasted jobs are per user, so two
# people pasting one post make two rows): its parse is reused instead of asked for again.
PARSED_TWIN = """
SELECT t.parsed, t.parsed_model
FROM jobs AS j
JOIN jobs AS t ON t.description_sha256 = j.description_sha256 AND t.id <> j.id
WHERE j.id = %(job_id)s AND t.parsed IS NOT NULL
LIMIT 1
"""

# What the deal-breaker rules and the fit check need from the profile.
# One row even without a profile row (the facts are then null).
PROFILE_FACTS = """
SELECT p.years_experience, p.city, p.degree,
       (SELECT count(*) FROM evidence_items AS e
        WHERE e.user_id = me.id AND e.archived_at IS NULL) AS evidence_count
FROM (SELECT %(user_id)s::uuid AS id) AS me
LEFT JOIN profiles AS p ON p.user_id = me.id
"""

# --- Runs (spec 3.3, 3.6) ---

# The job must be in the user's inbox; staff (ADMIN_EMAILS) are told apart.
RUN_START_CHECK = """
SELECT u.is_staff
FROM user_jobs AS uj
JOIN accounts_user AS u ON u.id = uj.user_id
WHERE uj.user_id = %(user_id)s AND uj.job_id = %(job_id)s
"""

# Who pays (spec 3.12): staff, trials left and the saved Gemini key (still encrypted).
# No row if the job isn't in the user's inbox.
USER_ACCESS = """
SELECT u.is_staff, p.trial_runs_left, k.ciphertext AS key_ciphertext, k.status AS key_status
FROM user_jobs AS uj
JOIN accounts_user AS u ON u.id = uj.user_id
LEFT JOIN profiles AS p ON p.user_id = u.id
LEFT JOIN api_credentials AS k ON k.user_id = u.id AND k.provider = 'gemini'
WHERE uj.user_id = %(user_id)s AND uj.job_id = %(job_id)s
"""

# A run left "running" by a function that was killed would block the user forever
# (one active run per user), so old ones are closed before a new one starts. So is a
# run that waited too long at the deal-breaker question. Either way a reserved trial
# goes back.
# A deal-breaker question left unanswered uses the trial once the fit report is out,
# as answering "no" does (runner.settle_for); a stuck run gives it back.
EXPIRE_STALE_RUNS = """
WITH old AS (
    SELECT run.id, run.status, run.trial_reserved,
           (run.status = 'awaiting_input'
            AND EXISTS (SELECT 1 FROM fit_reports AS f WHERE f.run_id = run.id)) AS reported
    FROM runs AS run
    WHERE run.user_id = %(user_id)s
      AND ((run.status IN ('queued', 'running')
            AND coalesce(run.started_at, run.created_at)
                < now() - make_interval(secs => %(stale_s)s))
        OR (run.status = 'awaiting_input' AND run.trial_reserved
            AND coalesce(run.started_at, run.created_at)
                < now() - make_interval(secs => %(waiting_s)s)))
    FOR UPDATE OF run
), expired AS (
    UPDATE runs AS r
    SET status = CASE WHEN old.status = 'awaiting_input' THEN 'cancelled' ELSE 'failed' END,
        error_code = CASE WHEN old.status = 'awaiting_input' THEN 'unanswered' ELSE 'stale' END,
        error_message = CASE WHEN old.status = 'awaiting_input'
                             THEN %(waited_message)s ELSE %(message)s END,
        finished_at = now(), trial_reserved = false
    FROM old
    WHERE r.id = old.id
    RETURNING old.trial_reserved AND NOT old.reported AS refunded
)
UPDATE profiles
SET trial_runs_left = trial_runs_left + (SELECT count(*) FROM expired WHERE refunded)
WHERE user_id = %(user_id)s AND EXISTS (SELECT 1 FROM expired WHERE refunded)
"""

# The concurrency cap on Shortlist's key (APP_MAX_CONCURRENT_RUNS): one lock for every
# app-key start, held until the transaction ends, so two starts can't both see room.
APP_RUN_LOCK = "SELECT pg_advisory_xact_lock(hashtext('shortlist.app_runs'))"

ACTIVE_APP_RUNS = """
SELECT count(*) AS n
FROM runs
WHERE billing IN ('trial', 'owner') AND status IN ('queued', 'running')
  AND coalesce(started_at, created_at) > now() - make_interval(secs => %(stale_s)s)
"""

# Reserve one trial (spec 3.12). No row: none left.
RESERVE_TRIAL = """
UPDATE profiles
SET trial_runs_left = trial_runs_left - 1
WHERE user_id = %(user_id)s AND trial_runs_left > 0
RETURNING trial_runs_left
"""

# Consume or refund: the reservation ends exactly once. A row: it was still reserved.
# A consumed one marks the run (trial_used), so retrying it takes no other free run.
SETTLE_TRIAL = """
UPDATE runs
SET trial_reserved = false, trial_used = trial_used OR %(used)s
WHERE id = %(run_id)s AND trial_reserved
RETURNING user_id
"""

REFUND_TRIAL = """
UPDATE profiles
SET trial_runs_left = trial_runs_left + 1
WHERE user_id = %(user_id)s
"""

INSERT_RUN = """
INSERT INTO runs (id, user_id, job_id, kind, billing, status, thread_id, trial_reserved,
                  llm_calls, input_tokens, output_tokens, error_code, error_message,
                  started_at, created_at)
VALUES (%(run_id)s, %(user_id)s, %(job_id)s, 'application', %(billing)s, 'running',
        %(thread_id)s, %(trial_reserved)s, 0, 0, 0, '', '', now(), now())
"""

# --- AI usage and the user's own key (spec 3.12) ---

# Requests per Pacific day, key owner ("app" or a user id) and model.
ADD_LLM_USAGE = """
INSERT INTO llm_usage_daily (pacific_date, key_owner, model, requests, input_tokens,
                             output_tokens)
VALUES (%(day)s, %(key_owner)s, %(model)s, %(requests)s, %(input_tokens)s, %(output_tokens)s)
ON CONFLICT (pacific_date, key_owner, model) DO UPDATE
SET requests = llm_usage_daily.requests + EXCLUDED.requests,
    input_tokens = llm_usage_daily.input_tokens + EXCLUDED.input_tokens,
    output_tokens = llm_usage_daily.output_tokens + EXCLUDED.output_tokens
"""

# Shortlist's key today. Embedding models have "embedding" in their name.
APP_USAGE_TODAY = """
SELECT coalesce(sum(requests), 0) AS llm
FROM llm_usage_daily
WHERE pacific_date = %(day)s AND key_owner = 'app' AND strpos(model, 'embedding') = 0
"""

# The user's own Gemini key, for calls that aren't about one job: reading their resume,
# embedding and searching their evidence (delta 2026-12-08).
USER_GEMINI_KEY = """
SELECT ciphertext AS key_ciphertext, status AS key_status
FROM api_credentials
WHERE user_id = %(user_id)s AND provider = 'gemini'
"""

MARK_GEMINI_KEY = """
UPDATE api_credentials
SET status = %(status)s
WHERE user_id = %(user_id)s AND provider = 'gemini'
"""

TOUCH_GEMINI_KEY = """
UPDATE api_credentials
SET last_used_at = now()
WHERE user_id = %(user_id)s AND provider = 'gemini'
"""

RUN_FOR_USER = """
SELECT id, job_id, status, billing
FROM runs
WHERE id = %(run_id)s AND user_id = %(user_id)s
"""

# A retry, under its transaction: was this failed run's free run used already? The row
# lock makes a second retry of the same run wait, then find it moved on. No row: it has.
RETRY_TRIAL_USED = """
SELECT trial_used
FROM runs
WHERE id = %(run_id)s AND user_id = %(user_id)s AND status = %(from_status)s
FOR UPDATE
"""

# Resume (awaiting_input) or retry (failed): back to running, if still in that state.
# A retried trial run holds a trial again if the failure gave its own back. `billing`
# changes when the user saved their own key after the failure.
RESTART_RUN = """
UPDATE runs
SET status = 'running', started_at = now(), finished_at = NULL,
    error_code = '', error_message = '', trial_reserved = trial_reserved OR %(reserve)s,
    billing = %(billing)s
WHERE id = %(run_id)s AND user_id = %(user_id)s AND status = %(from_status)s
RETURNING id
"""

# A background run (EarlyBird auto-prepare) starts once: only a queued run moves on, so
# a second delivery of the same QStash message finds nothing to claim.
CLAIM_QUEUED_RUN = """
UPDATE runs
SET status = 'running', started_at = now()
WHERE id = %(run_id)s AND status = 'queued'
RETURNING id, user_id, job_id, billing
"""

RUN_STATUS = """
SELECT status, error_message FROM runs WHERE id = %(run_id)s
"""

# Whether the run got as far as the fit check (its report is shown either way).
FIT_REPORTED = """
SELECT EXISTS (SELECT 1 FROM fit_reports WHERE run_id = %(run_id)s) AS reported
"""

FINISH_SEGMENT = """
UPDATE runs
SET status = %(status)s, error_code = %(error_code)s, error_message = %(error_message)s,
    finished_at = CASE WHEN %(final)s THEN now() ELSE NULL END,
    llm_calls = llm_calls + %(llm_calls)s,
    input_tokens = input_tokens + %(input_tokens)s,
    output_tokens = output_tokens + %(output_tokens)s
WHERE id = %(run_id)s
"""

LAST_EVENT_SEQ = """
SELECT coalesce(max(seq), 0) AS seq FROM run_events WHERE run_id = %(run_id)s
"""

INSERT_RUN_EVENT = """
INSERT INTO run_events (run_id, seq, type, step, message, data, created_at)
VALUES (%(run_id)s, %(seq)s, %(type)s, %(step)s, %(message)s, %(data)s, now())
"""

UPSERT_FIT_REPORT = """
INSERT INTO fit_reports (run_id, score, requirements, knockouts, recommendation, summary)
VALUES (%(run_id)s, %(score)s, %(requirements)s, %(knockouts)s, %(recommendation)s,
        %(summary)s)
ON CONFLICT (run_id) DO UPDATE
SET score = EXCLUDED.score, requirements = EXCLUDED.requirements,
    knockouts = EXCLUDED.knockouts, recommendation = EXCLUDED.recommendation,
    summary = EXCLUDED.summary
"""

PENDING_INTERRUPT = """
SELECT data->>'kind' AS kind FROM run_events
WHERE run_id = %(run_id)s AND type = 'awaiting_input'
ORDER BY seq DESC LIMIT 1
"""

# --- Tailored resumes (Block 4) ---

RESUME_ENTRIES = """
SELECT id, kind, section, org, title, field, location, start_date, end_date, score, tech,
    url, links
FROM profile_entries
WHERE user_id = %(user_id)s AND archived_at IS NULL
ORDER BY sort_order, created_at, id
"""

RESUME_EVIDENCE = """
SELECT id, entry_id, source, source_ref, text
FROM evidence_items
WHERE user_id = %(user_id)s AND archived_at IS NULL
ORDER BY created_at, id
"""

RESUME_SKILLS = "SELECT skills FROM profiles WHERE user_id = %(user_id)s"

# The upload the profile's lines come from: their [URL_n] tokens are numbered in it.
RESUME_UPLOAD = """
SELECT id FROM resume_uploads
WHERE user_id = %(user_id)s AND confirmed_at IS NOT NULL
ORDER BY confirmed_at DESC LIMIT 1
"""

# Contact details for the PDF header only. They never go to the model. The links come
# from the upload the run was drafted from, even if another was confirmed since; the
# latest one when that isn't known (runs from before 2026-12-25) or is gone.
RESUME_HEADER = """
SELECT p.full_name, p.contact_email, p.phone_enc, p.city, p.links,
       (SELECT u.url_map FROM resume_uploads AS u
        WHERE u.user_id = p.user_id
          AND (u.confirmed_at IS NOT NULL OR u.id = %(upload_id)s::uuid)
        ORDER BY (u.id = %(upload_id)s::uuid) IS TRUE DESC, u.confirmed_at DESC
        LIMIT 1) AS url_map
FROM profiles AS p
WHERE p.user_id = %(user_id)s
"""

UPSERT_RESUME_DRAFT = """
INSERT INTO resume_versions (id, user_id, job_id, run_id, status, content, verification,
                             critic, pdf_path, pdf_sha256, pages, share_token,
                             share_enabled, approved_at, created_at)
VALUES (%(id)s, %(user_id)s, %(job_id)s, %(run_id)s, 'draft', %(content)s,
        %(verification)s, %(critic)s, '', '', NULL, NULL, true, NULL, now())
ON CONFLICT (run_id) DO UPDATE
SET content = EXCLUDED.content, verification = EXCLUDED.verification,
    critic = EXCLUDED.critic
WHERE resume_versions.status = 'draft'
RETURNING id
"""

RESUME_VERSION_FOR_RUN = """
SELECT id, status, share_token FROM resume_versions WHERE run_id = %(run_id)s
"""

APPROVE_RESUME_VERSION = """
UPDATE resume_versions
SET status = 'approved', content = %(content)s, pdf_path = %(pdf_path)s,
    pdf_sha256 = %(pdf_sha256)s, pages = %(pages)s,
    share_token = COALESCE(share_token, %(share_token)s), approved_at = now()
WHERE run_id = %(run_id)s
RETURNING id, share_token
"""

MARK_JOB_PREPARED = """
UPDATE user_jobs SET status = 'prepared'
WHERE user_id = %(user_id)s AND job_id = %(job_id)s AND status IN ('new', 'preparing')
"""

# --- Outreach (Block 5) ---

# What the messages need from the sender's profile, and the job's link. The model
# never sees any of it: templates are filled in code.
OUTREACH_SENDER = """
SELECT p.full_name, p.links, p.brief_line, p.linkedin_premium, p.templates,
       (SELECT j.url FROM jobs AS j WHERE j.id = %(job_id)s) AS job_url
FROM profiles AS p
WHERE p.user_id = %(user_id)s
"""

# A run's drafts are replaced as a whole, so a retried finalize writes them once.
DELETE_RUN_DRAFTS = """
DELETE FROM outreach_drafts
WHERE run_id = %(run_id)s AND kind IN ('connection_note', 'referral_request', 'cold_email')
"""

# The share link of the latest approved resume for a job, for per-person notes. No
# link when it was turned off.
LATEST_SHARE_LINK = """
SELECT share_token, share_enabled
FROM resume_versions
WHERE user_id = %(user_id)s AND job_id = %(job_id)s AND status = 'approved'
ORDER BY approved_at DESC NULLS LAST, created_at DESC
LIMIT 1
"""

# The "why me" line of the latest approved resume's cold email, so an email to a named
# person reuses it instead of asking the model again (spec 3.10). Drafts written before
# Block 7 don't have it stored.
LATEST_WHY_ME = """
SELECT d.meta ->> 'why_me_line' AS why_me_line
FROM resume_versions v
JOIN outreach_drafts d
  ON d.run_id = v.run_id AND d.user_id = v.user_id AND d.kind = 'cold_email'
 AND d.candidate_id IS NULL
WHERE v.user_id = %(user_id)s AND v.job_id = %(job_id)s AND v.status = 'approved'
ORDER BY v.approved_at DESC NULLS LAST, v.created_at DESC
LIMIT 1
"""

INSERT_OUTREACH_DRAFT = """
INSERT INTO outreach_drafts (id, user_id, job_id, run_id, kind, candidate_id, subject, body,
                             char_count, meta, created_at, updated_at)
VALUES (%(id)s, %(user_id)s, %(job_id)s, %(run_id)s, %(kind)s, NULL, %(subject)s, %(body)s,
        %(char_count)s, %(meta)s, now(), now())
"""

ALL_STATEMENTS = {
    "EVIDENCE_TO_EMBED": EVIDENCE_TO_EMBED,
    "SET_EMBEDDINGS": SET_EMBEDDINGS,
    "ITERATIVE_SCAN": ITERATIVE_SCAN,
    "HYBRID_CANDIDATES": HYBRID_CANDIDATES,
    "WORD_CANDIDATES": WORD_CANDIDATES,
    "JOB_FOR_USER": JOB_FOR_USER,
    "CLAIM_QUEUED_RUN": CLAIM_QUEUED_RUN,
    "RUN_STATUS": RUN_STATUS,
    "SAVE_PARSED_JOB": SAVE_PARSED_JOB,
    "PARSED_TWIN": PARSED_TWIN,
    "PROFILE_FACTS": PROFILE_FACTS,
    "RUN_START_CHECK": RUN_START_CHECK,
    "USER_ACCESS": USER_ACCESS,
    "EXPIRE_STALE_RUNS": EXPIRE_STALE_RUNS,
    "APP_RUN_LOCK": APP_RUN_LOCK,
    "ACTIVE_APP_RUNS": ACTIVE_APP_RUNS,
    "RESERVE_TRIAL": RESERVE_TRIAL,
    "SETTLE_TRIAL": SETTLE_TRIAL,
    "REFUND_TRIAL": REFUND_TRIAL,
    "FIT_REPORTED": FIT_REPORTED,
    "INSERT_RUN": INSERT_RUN,
    "ADD_LLM_USAGE": ADD_LLM_USAGE,
    "APP_USAGE_TODAY": APP_USAGE_TODAY,
    "USER_GEMINI_KEY": USER_GEMINI_KEY,
    "MARK_GEMINI_KEY": MARK_GEMINI_KEY,
    "TOUCH_GEMINI_KEY": TOUCH_GEMINI_KEY,
    "RUN_FOR_USER": RUN_FOR_USER,
    "RETRY_TRIAL_USED": RETRY_TRIAL_USED,
    "RESTART_RUN": RESTART_RUN,
    "FINISH_SEGMENT": FINISH_SEGMENT,
    "LAST_EVENT_SEQ": LAST_EVENT_SEQ,
    "INSERT_RUN_EVENT": INSERT_RUN_EVENT,
    "UPSERT_FIT_REPORT": UPSERT_FIT_REPORT,
    "PENDING_INTERRUPT": PENDING_INTERRUPT,
    "RESUME_ENTRIES": RESUME_ENTRIES,
    "RESUME_EVIDENCE": RESUME_EVIDENCE,
    "RESUME_SKILLS": RESUME_SKILLS,
    "RESUME_UPLOAD": RESUME_UPLOAD,
    "RESUME_HEADER": RESUME_HEADER,
    "UPSERT_RESUME_DRAFT": UPSERT_RESUME_DRAFT,
    "RESUME_VERSION_FOR_RUN": RESUME_VERSION_FOR_RUN,
    "APPROVE_RESUME_VERSION": APPROVE_RESUME_VERSION,
    "MARK_JOB_PREPARED": MARK_JOB_PREPARED,
    "OUTREACH_SENDER": OUTREACH_SENDER,
    "DELETE_RUN_DRAFTS": DELETE_RUN_DRAFTS,
    "INSERT_OUTREACH_DRAFT": INSERT_OUTREACH_DRAFT,
    "LATEST_SHARE_LINK": LATEST_SHARE_LINK,
    "LATEST_WHY_ME": LATEST_WHY_ME,
}
