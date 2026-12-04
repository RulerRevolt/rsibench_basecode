# Playbook Diff: v2 -> v3

**Changelog:** v3: Reweighted multi_cte_business_exception to 1.4 (highest fitness, non-saturated, strong discrimination) and null_outer_join_semantics to 1.0 (frequent evolver_schema failures); reduced feed_consistency_guard to 0.6 (often saturated). Added new operator feed_mutation_differential to enforce that mutation feed changes the answer. Added global_guardrails for question text not using implementation names and for differential feed verification. Updated operator instructions and verifier_patterns to include grep checks for implementation-specific tokens and explicit differential output assertions.

## Domain `bird_sql`
- **UPDATED** `feed_consistency_guard`: weight 0.70 -> 0.60
- **ADDED** `feed_mutation_differential` (weight=1.20): Guarantee that the mutation feed produces a different authoritative answer than the primary feed.
- **UPDATED** `multi_cte_business_exception`: weight 1.00 -> 1.40
- **UPDATED** `null_outer_join_semantics`: weight 1.30 -> 1.00
- **UPDATED** `window_tiebreak_ranking`: weight 1.10 -> 1.00

## New Global Guardrails
- Primary and mutation feeds MUST share identical column names and declared SQLite types; CAST all derived fields consistently. Run PRAGMA table_info on every table in both feeds and diff the results. If any mismatch is found, abort and fix the schema before proceeding.
- The question text MUST describe business rules in domain terms only; do NOT use internal routing implementation names, variable names, or code identifiers. Use a grep check to reject any question containing implementation-specific tokens.
- Before finalizing, run the reference solution against the primary feed and the mutation feed; assert that the outputs differ. If they are identical, the mutation is not semantically meaningful—revise the mutation data until the outputs differ.
