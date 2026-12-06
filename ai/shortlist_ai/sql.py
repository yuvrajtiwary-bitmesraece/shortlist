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

ALL_STATEMENTS = {
    "EVIDENCE_TO_EMBED": EVIDENCE_TO_EMBED,
    "SET_EMBEDDINGS": SET_EMBEDDINGS,
    "ITERATIVE_SCAN": ITERATIVE_SCAN,
    "HYBRID_CANDIDATES": HYBRID_CANDIDATES,
}
