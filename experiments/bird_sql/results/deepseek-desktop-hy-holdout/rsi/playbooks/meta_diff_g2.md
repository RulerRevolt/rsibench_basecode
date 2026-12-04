# Playbook Diff: v1 -> v2

**Changelog:** v2: Reweighted null_outer_join_semantics to 1.3 (highest fitness, non-saturated) and window_tiebreak_ranking to 1.1; reduced feed_consistency_guard to 0.7 (often saturated or low fitness). Rewrote operator instructions and verifier_patterns to address recurring evolver_schema failures: policy_rows redefinition, empty feed source queries, non-impactful omitted conditions, and degenerate reference answers. Added global_guardrails for source-query non-emptiness, informative reference answers, and explicit policy_rows grep check.

## Domain `bird_sql`
- **UPDATED** `feed_consistency_guard`: weight 0.80 -> 0.70
- **UPDATED** `multi_cte_business_exception`: weight 1.00 -> 1.00
- **UPDATED** `null_outer_join_semantics`: weight 1.20 -> 1.30
- **UPDATED** `window_tiebreak_ranking`: weight 1.00 -> 1.10

## New Global Guardrails
- Do NOT redefine runner-supplied variables such as policy_rows; reference them only. Before finalizing, grep the entire task for any assignment to policy_rows and remove it.
- Both primary and mutation SQLite feeds MUST contain at least one record each. After building each feed, run a SELECT COUNT(*) on every table and fail if any count is zero.
- Primary and mutation feeds MUST share identical column names and declared SQLite types; CAST all derived fields consistently. Run PRAGMA table_info on every table in both feeds and diff the results.
- Every independent data mutation MUST change the authoritative result; verify by running the reference solution against both feeds and asserting the outputs differ.
- Every omitted condition in the reference solution MUST affect the result; test by toggling the condition and confirming output changes. If toggling does not change the output, add a row that makes the condition decisive.
- When constructing feeds, every SQL query used to populate a table MUST return a non-empty result set and MUST NOT exceed the row limit; wrap inserts in a check that aborts if the source query returns zero rows.
- The reference solution MUST produce an informative answer (non-empty, non-NULL, and not a trivial constant) on every snapshot; add a guard that fails if any snapshot yields an empty or degenerate result.
