# Unified Model Lineup (`standard_v1`)

To make all benchmark verticals directly comparable in the main paper tables, joint 2PL-IRT calibration, and the living leaderboard, **every collaborator MUST use the exact pinned model IDs and inference settings defined in [`MODELS.json`](MODELS.json)**.

> **Do not** invent ad-hoc model subsets, strip `:nothink` / `:budget=<N>` suffixes, or log vague aliases (`"qwen"`, `"deepseek"`, `"gpt"`, `"claude"`) in `REPORT.md` or `summary.json`.

---

## 1. Canonical Model Matrix (`standard_v1`)

| Role | Model ID(s) | Family / Route | When Evaluated |
| :--- | :--- | :--- | :--- |
| **In-Loop Weak Tier** | `deepseek-v4.1-flash`, `qwen3.8-27b` | DeepSeek + Qwen (PAI) | Every generation (`G0 → G3`) |
| **In-Loop Strong Tier** | `deepseek-v4-pro`, `qwen4-max` | DeepSeek + Qwen (PAI) | Every generation (`G0 → G3`) |
| **Primary Evolver & Meta-Evolver** | `codex-evolver/gpt-6.2-sol:medium` | OpenAI / Codex CLI (sandboxed) | `G1 → G3` evolution & playbook rewrite |
| **Cross-Family Swap Evolver** | `claude-evolver/claude-opus-5-5:medium` *(fallback: `agy-evolver/claude-opus-5-5-high`)* | Anthropic / Claude CLI | `rsi` arm self-bias swap check |
| **Held-Out Frontier (Core Required)** | `codex/gpt-6.2-sol`, `claude/claude-opus-5-5` *(fallback: `agy/claude-opus-5-5-high`)* | OpenAI + Anthropic | Endpoints only (`G0` and final `G3`) |
| **Held-Out Extended (Optional Wave-2)** | `gemini/gemini-4-neon`, `kimi-k3.1-pro`, `glm-5.3` | Google + Moonshot + Zhipu | Optional; report separately from Core avg |

### Why This Exact Split?
1. **Dual-family in-loop ladder (DeepSeek + Qwen)**: Prevents single-family overfitting during selection while keeping inner-loop API cost low on PAI.
2. **Strict disjointness**: Held-out frontier models (`codex/gpt-6.2-sol`, `claude/claude-opus-5-5`) never appear inside `--weak-models` or `--strong-models`.
3. **Cross-family self-bias control**: Swapping the evolver from `codex-evolver/gpt-6.2-sol:medium` to `claude-evolver/claude-opus-5-5:medium` tests whether evolved tasks favor the generator's own model family.

---

## 2. Protocol & Inference Invariants (Pinned)

| Parameter | Canonical Value | Notes |
| :--- | :--- | :--- |
| `temperature` | `0.0` | Deterministic decoding for all solver evaluations |
| `max_tokens` (PAI HTTP) | `8192` | Matches `EVAL_TOKENS` / `EVOLUTION_TOKENS` in `src/llm_client.py` (auto-retry up to `12288` on empty `length` finish) |
| `thinking_mode` | Default **ON** | Never mix `:nothink` runs under a bare model ID; if running an explicit `:nothink` ablation, keep the `:nothink` suffix |
| `frontier_effort` | `medium` | Matches `--frontier-effort medium` |
| `generations` | `3` *(pilot: `2`)* | Shared G0 baseline across all 5 arms (`--g0-eval-from`) |
| `candidates_per_seed` | `2` | `max_repairs = 1`; use `--no-adaptive` for strictly matched budgets across arms |
| `seed` | `42` *(full paper: `42, 43, 44`)* | Deterministic operator sampling & audit packet shuffling |

---

## 3. Claude Quota Fallback & Graceful Stop Policy

1. Native `claude` CLI is the primary route for `claude/claude-opus-5-5` and `claude-evolver/claude-opus-5-5:medium`.
2. If native `claude` CLI hits `ClaudeQuotaExhausted` (HTTP 429 / usage limit / credit exhausted after bounded retries), automatically fall back to `agy` (`agy/claude-opus-5-5-high`) and record `provider_fallback: "agy/claude-opus-5-5-high"` in trial metadata.
3. If **both** native `claude` and `agy` exhaust quota, gracefully stop only the remaining Claude trials/swap arm (mark as `quota_stopped`, preserve checkpoints) without blocking the Codex + DeepSeek + Qwen main line.

---

## 4. Quick Copy-Paste CLI Flags

Print the exact unified CLI flags directly from [`MODELS.json`](MODELS.json):

```bash
# Inspect the full canonical profile
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --format table

# Print copy-paste CLI flags for `python -m rsi_harbor run`
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --format flags

# Print flags for the cross-family evolver swap run
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --swap --format flags
```

Or paste the canonical flags directly:

```bash
  --evolver-model codex-evolver/gpt-6.2-sol:medium \
  --meta-model codex-evolver/gpt-6.2-sol:medium \
  --weak-models deepseek-v4.1-flash qwen3.8-27b \
  --strong-models deepseek-v4-pro qwen4-max \
  --held-out-models codex/gpt-6.2-sol claude/claude-opus-5-5
```

### Profiles Available in `MODELS.json`
- **`standard_v1`** *(default)*: Required for all full benchmark runs, paper tables, and `RulerRevolt/website` submissions.
- **`pilot_fast`**: Week-1 pilot / Go-No-Go check using the exact same model IDs with only `codex/gpt-6.2-sol` in `--held-out-models` to save quota before scaling.

---

## 5. Reporting Rules for Collaborators Without Shared PAI Access

If you must evaluate through a different endpoint (e.g., official DeepSeek/DashScope/OpenRouter APIs instead of PAI):
1. Keep the **exact same underlying model snapshots** (`deepseek-v4.1-flash`, `qwen3.8-27b`, `deepseek-v4-pro`, `qwen4-max`, `gpt-6.2-sol`, `claude-opus-5-5`).
2. Record the exact served model string and endpoint provider in `REPORT.md` (under **Models / Endpoint Note**) so joint 2PL-IRT analysis can audit endpoint equivalence.
3. Never silently drop a tier or swap a weaker/stronger model without marking the run as non-standard in `REPORT.md`.
