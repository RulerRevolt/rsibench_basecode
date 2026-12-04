# Unified Model Lineup (`standard_v1`, 7 Models / 7 Families, Thinking = `high`)

To make all benchmark verticals directly comparable in the main paper tables, joint 2PL-IRT calibration, and the living leaderboard, **every collaborator MUST use the exact 7 pinned model IDs and `thinking = high` settings defined in [`MODELS.json`](MODELS.json)**.

> **Do not** invent ad-hoc model subsets, downgrade thinking silently, or log vague aliases (`"qwen"`, `"deepseek"`, `"gpt"`, `"claude"`, `"gemini"`) in `REPORT.md` or `summary.json`.

---

## 1. Canonical 7-Model Matrix (`standard_v1`)

All 7 models come from **7 distinct model families** and run at **thinking / reasoning effort = `high`**:

| # | Role | Canonical Model ID | Family / Route | Thinking / Effort | When Evaluated |
| :-: | :--- | :--- | :--- | :---: | :--- |
| 1 | **In-Loop Weak (Flash)** | `deepseek-v4.1-flash` | DeepSeek (PAI) | Native `high` (ON) | Every generation (`G0 → G3`) |
| 2 | **In-Loop Strong** | `qwen4-max` | Qwen (PAI) | Native `high` (ON) | Every generation (`G0 → G3`) |
| 3 | **In-Loop Strong** | `kimi-k3.1-pro` | Moonshot Kimi (PAI) | Native `high` (ON) | Every generation (`G0 → G3`) |
| 4 | **In-Loop Strong** | `glm-5.3` | Zhipu GLM (PAI) | Native `high` (ON) | Every generation (`G0 → G3`) |
| 5 | **Held-Out Frontier** | `codex/gpt-6.2-sol` | OpenAI / Codex CLI | `high` | Endpoints (`G0` & final `G3`) |
| 6 | **Held-Out Frontier** | `claude/claude-opus-5-5` *(fallback: `agy/claude-opus-5-5-high`)* | Anthropic / Claude CLI | `high` | Endpoints (`G0` & final `G3`) |
| 7 | **Held-Out Frontier** | `gemini/gemini-4-neon` | Google / Gemini (`agy`) | `high` | Endpoints (`G0` & final `G3`) |

### Evolver & Meta-Evolver Roles (`thinking = high`)
- **Primary Evolver & Meta-Evolver:** `codex-evolver/gpt-6.2-sol:high`
- **Cross-Family Swap Evolver (Self-Bias Audit, `rsi` arm):** `claude-evolver/claude-opus-5-5:high` *(fallback: `agy-evolver/claude-opus-5-5-high`)*

### Why This Exact Split?
1. **7 distinct families, zero overlap**: The 4 PAI models (`deepseek-v4.1-flash`, `qwen4-max`, `kimi-k3.1-pro`, `glm-5.3`) drive fast, affordable inner-loop selection, while the 3 frontier families (`codex/gpt-6.2-sol`, `claude/claude-opus-5-5`, `gemini/gemini-4-neon`) remain strictly held out to measure true cross-family transfer.
2. **Unified `thinking = high` ceiling**: Every model is evaluated at its strong reasoning setting so saturation drops reflect genuine task depth rather than artificially handicapped decoding.
3. **Cross-family self-bias control**: Swapping the evolver between `codex-evolver/gpt-6.2-sol:high` and `claude-evolver/claude-opus-5-5:high` verifies that evolved rankings do not favor the generator's own family.

---

## 2. Protocol & Inference Invariants (Pinned)

| Parameter | Canonical Value | Notes |
| :--- | :--- | :--- |
| `thinking_effort` / `frontier_effort` | **`high`** | Native thinking ON for PAI; `--frontier-effort high` / `:high` for Codex, Claude, Gemini |
| `temperature` | `0.0` | Deterministic decoding for all solver evaluations |
| `max_tokens` (PAI HTTP) | `8192` | Matches `EVAL_TOKENS` / `EVOLUTION_TOKENS` in `src/llm_client.py` (auto-retry up to `12288` on empty `length` finish) |
| `generations` | `3` *(pilot: `2`)* | Shared G0 baseline across all 5 arms (`--g0-eval-from`) |
| `candidates_per_seed` | `2` | `max_repairs = 1`; use `--no-adaptive` for strictly matched budgets across arms |
| `seed` | `42` *(full paper: `42, 43, 44`)* | Deterministic operator sampling & audit packet shuffling |

---

## 3. Claude Quota Fallback & Graceful Stop Policy

1. Native `claude` CLI is the primary route for `claude/claude-opus-5-5` (`effort=high`) and `claude-evolver/claude-opus-5-5:high`.
2. If native `claude` CLI hits `ClaudeQuotaExhausted` (HTTP 429 / usage limit / credit exhausted after bounded retries), automatically fall back to `agy` (`agy/claude-opus-5-5-high`) and record `provider_fallback: "agy/claude-opus-5-5-high"` in trial metadata.
3. If **both** native `claude` and `agy` exhaust quota, gracefully stop only the remaining Claude trials/swap arm (mark as `quota_stopped`, preserve checkpoints) without blocking the remaining 6 models.

---

## 4. Quick Copy-Paste CLI Flags

Print the exact unified CLI flags directly from [`MODELS.json`](MODELS.json):

```bash
# Inspect the full canonical 7-model profile
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --format table

# Print copy-paste CLI flags for `python -m rsi_harbor run`
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --format flags

# Print flags with explicit `:high` suffix on held-out frontier specs (for ToolLoop / frontier_eval)
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --with-effort-suffix --format flags

# Print flags for the cross-family evolver swap run
.venv/bin/python -m rsi_harbor.models --profile standard_v1 --swap --format flags
```

Or paste the canonical flags directly:

```bash
  --evolver-model codex-evolver/gpt-6.2-sol:high \
  --meta-model codex-evolver/gpt-6.2-sol:high \
  --weak-models deepseek-v4.1-flash \
  --strong-models qwen4-max kimi-k3.1-pro glm-5.3 \
  --held-out-models codex/gpt-6.2-sol claude/claude-opus-5-5 gemini/gemini-4-neon
```
*(When running `isolated` / `frontier_eval`, also set `--frontier-effort high` / `--effort high`, or pass `--with-effort-suffix` so `:high` is embedded directly in each frontier model spec.)*

### Profiles Available in `MODELS.json`
- **`standard_v1`** *(default)*: All 7 canonical models (`thinking = high`), required for full benchmark runs, paper tables, and `RulerRevolt/website` submissions.
- **`pilot_fast`**: Week-1 pilot / Go-No-Go check using the exact same 4 PAI in-loop models + `codex-evolver/gpt-6.2-sol:high` with only `codex/gpt-6.2-sol` in `--held-out-models` to save quota before scaling.

---

## 5. Reporting Rules for Collaborators Without Shared PAI Access

If you must evaluate through a different endpoint (e.g., official DeepSeek / DashScope / Moonshot / Zhipu / OpenRouter APIs instead of PAI):
1. Keep the **exact same 7 underlying model snapshots** (`deepseek-v4.1-flash`, `qwen4-max`, `kimi-k3.1-pro`, `glm-5.3`, `gpt-6.2-sol`, `claude-opus-5-5`, `gemini-4-neon`) at `thinking = high`.
2. Record the exact served model string and endpoint provider in `REPORT.md` (under **Models / Endpoint Note**) so joint 2PL-IRT analysis can audit endpoint equivalence.
3. Never silently drop a model or swap a weaker/stronger snapshot without marking the run as non-standard in `REPORT.md`.
