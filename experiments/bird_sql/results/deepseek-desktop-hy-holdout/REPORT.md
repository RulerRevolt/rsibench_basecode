# BIRD-SQL Meta-RSI with a DeepSeek author and GPT hold-out

- **Owner** Xiao Cui
- **Source** BIRD Mini-Dev SQLite
- **Backend** Network-disabled Docker verifier
- **Budget** 8 seeds, three evolution rounds, two candidate slots per lineage and round (operator seed 42, one trial per model and selected task)

Both arms started from the same 8 BIRD Mini-Dev lineages and ran G0–G3. DeepSeek V4.1 Flash proposed tasks and updated the adaptive playbook. The control kept the G0 playbook fixed. Qwen3.8-Flash-Next and Hy4 Flash provided candidate-selection feedback with Qwen in the strong tier and Hy in the weak tier. GPT-6.2-Sol scored the locked G0 and G3 suites after evolution in both arms finished.

Qwen and DeepSeek used 120,000 requested output tokens. The author could retry a length stop at 200,000 on qualified deployments. WorkBuddy desktop and Codex CLI used provider-set limits. Hy answered each question in a fresh desktop task, with an explicit instruction to return SQL inline. The bridge checked zero credits and the Hy4 Flash model label on every desktop response. The Qwen G0 responses were reused for exactly matched prompts. Each G0 model response was shared across the arms.

Evolved tasks introduce alternative feeds with the same schema and use a business rule to identify the approved feed. The verifier checks source-swapped, policy-flipped and data-mutated snapshots. Docker gold and decoy replay passed for every G3 task.

| Playbook | Generation | Qwen | Hy4 Flash | GPT hold-out | Hy only | Qwen only | Fallbacks |
|---|---:|---:|---:|---:|---:|---:|---:|
| Adaptive playbook | G0 | 8/8 | 7/8 | 8/8 | 0 | 1 | 0 |
| Adaptive playbook | G1 | 5/8 | 5/8 | — | 1 | 1 | 5 |
| Adaptive playbook | G2 | 5/8 | 6/8 | — | 2 | 1 | 2 |
| Adaptive playbook | G3 | 6/8 | 4/8 | 5/8 | 1 | 3 | 2 |
| Frozen playbook | G0 | 8/8 | 7/8 | 8/8 | 0 | 1 | 0 |
| Frozen playbook | G1 | 5/8 | 5/8 | — | 1 | 1 | 5 |
| Frozen playbook | G2 | 5/8 | 7/8 | — | 3 | 1 | 4 |
| Frozen playbook | G3 | 7/8 | 6/8 | 7/8 | 0 | 1 | 3 |

“Hy only” and “Qwen only” count tasks solved by exactly that model. These are descriptive comparisons on one cohort and one operator seed. The in-loop scores informed task selection. GPT is the independent solver.

## G3 comparison

The Qwen–Hy gap at G3 was 25 percentage points with the adaptive playbook and 12.5 with the frozen playbook. GPT solved 5/8 adaptive tasks and 7/8 frozen tasks. Qwen, Hy4 and GPT each passed fewer adaptive tasks at G3. The single-cohort result leaves open whether adaptation consistently improves separation while preserving strong-solver success.

| G3 | Candidate gate passes | Evolved lineages | Mean fitness | Mean slope | Saturation |
|---|---:|---:|---:|---:|---:|
| Adaptive playbook | 9/16 | 6/8 | 0.4127 | +0.250 | 37.5% |
| Frozen playbook | 7/16 | 5/8 | 0.2794 | +0.125 | 75.0% |

The [DeepSeek author readout](deepseek-readout/DEEPSEEK_READOUT.md) adds its answers on the locked G0–G3 suites. The [four-model figure](deepseek-readout/bird-meta-rsi-with-deepseek.png) plots these scores alongside the original ladder and hold-out scores.

The desktop recorded 40 unique Hy completions and 0 total WorkBuddy credits. GPT produced 20 unique prompt completions for the 32 scored endpoint rows, with exact prompt reuse across matching tasks. The audit rechecked all frozen artifact hashes after the run.
