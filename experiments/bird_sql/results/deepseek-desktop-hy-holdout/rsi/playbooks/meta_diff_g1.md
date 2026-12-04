# Playbook Diff: v0 -> v1

**Changelog:** v1: Reweighted null_outer_join_semantics to 1.2 based on successful gate passes; added feed_consistency_guard operator to enforce schema parity and non-empty feeds; expanded global_guardrails to address recurring evolver_schema failures (runner variable redefinition, empty feeds, schema mismatches, non-impactful mutations/omitted conditions).

## Domain `bird_sql`
- **ADDED** `feed_consistency_guard` (weight=0.80): Enforce identical schema and non-empty feeds across primary and mutation DBs.
- **UPDATED** `multi_cte_business_exception`: weight 1.00 -> 1.00
- **UPDATED** `null_outer_join_semantics`: weight 1.00 -> 1.20
- **UPDATED** `window_tiebreak_ranking`: weight 1.00 -> 1.00

## New Global Guardrails
- Do NOT redefine runner-supplied variables such as policy_rows; reference them only.
- Both primary and mutation SQLite feeds MUST contain at least one record each.
- Primary and mutation feeds MUST share identical column names and declared SQLite types; CAST all derived fields consistently.
- Every independent data mutation MUST change the authoritative result; verify by running the reference solution against both feeds.
- Every omitted condition in the reference solution MUST affect the result; test by toggling the condition and confirming output changes.
- Changing the approved feed alone MUST change the answer; include a snapshot that isolates this dependency.
