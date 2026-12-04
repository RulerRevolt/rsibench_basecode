# Per-Benchmark Experiment Runbook & Report Template

Every collaborator owning a benchmark vertical (e.g., `bird_sql`, `ops_terminal`, `tool_policy`, `terminal_bench`) follows this exact 4-step workflow and fills out the lightweight report template below so all verticals merge cleanly into the main paper tables and figures.

---

## Part 1: How to Run Your Benchmark Vertical

### Step 0 — Prepare & Validate G0 Seeds (Target: 5–8 for Week-1 Pilot, 30–40 for Full Run)
```bash
# Option A: From a built-in / custom Python adapter
.venv/bin/python -m rsi_harbor init-seeds --domains <your_domain> --out runs/<bench>/seeds_g0

# Option B: Import an existing external Harbor dataset (e.g. Terminal-Bench 2.0)
.venv/bin/python -m rsi_harbor import-harbor \
  --source /path/to/upstream_tasks \
  --out runs/<bench>/seeds_g0 \
  --domain <your_domain> \
  --limit 30

# Verify 100% of G0 seeds pass the 7-stage coupled gate
.venv/bin/python -m rsi_harbor validate \
  --dataset runs/<bench>/seeds_g0 \
  --backend harbor-cli \
  --env-type docker
# (Add --allow-verifier-network if upstream TB2 tests install uv/pytest in test.sh)
```

### Step 1 — Run the 5 Experimental Arms (Unified `standard_v1` Models, Identical Seeds & Random Seed)
All verticals **MUST** use the canonical model lineup from **[MODELS.md](MODELS.md)** / **[MODELS.json](MODELS.json)** (run `.venv/bin/python -m rsi_harbor.models --profile standard_v1 --format flags` to verify). Run the exact same command for `ARM` in `rsi`, `static`, `naive`, `perturbation`, `best_of_n` (use `--no-adaptive` when you want strictly matched candidate budgets across all 5 arms):
```bash
for ARM in rsi static naive perturbation best_of_n; do
  .venv/bin/python -m rsi_harbor run \
    --dataset runs/<bench>/seeds_g0 \
    --outdir runs/<bench>/exp_${ARM}_s42 \
    --arm "${ARM}" \
    --backend harbor-cli \
    --env-type docker \
    --agent codex \
    --evolver-model codex-evolver/gpt-6.2-sol:high \
    --meta-model codex-evolver/gpt-6.2-sol:high \
    --weak-models deepseek-v4.1-flash \
    --strong-models qwen4-max kimi-k3.1-pro glm-5.3 \
    --held-out-models codex/gpt-6.2-sol claude/claude-opus-5-5 gemini/gemini-4-neon \
    --generations 3 \
    --candidates-per-seed 2 \
    --seed 42 \
    --keep-jobs
done
```
*(If a run is interrupted, rerun the exact same command with `--resume`. All 7 models run with thinking effort = `high`. For Week-1 quick pilots, you may use `pilot_fast` from `MODELS.json` with only `codex/gpt-6.2-sol` in `--held-out-models`.)*

### Step 2 — Cross-Family Evolver Swap (Self-Bias Check, `rsi` Arm Only)
Swap `--evolver-model` / `--meta-model` to the canonical second family **`claude-evolver/claude-opus-5-5:high`** (print flags with `.venv/bin/python -m rsi_harbor.models --swap --format flags`) on the same G0 seeds (`--outdir runs/<bench>/exp_rsi_swap_s42`) to verify model rankings remain consistent across evolver families. *(If native `claude` CLI quota is exhausted, record `provider_fallback: agy/claude-opus-5-5-high` per `MODELS.md`.)*

### Step 3 — Export & Cross-Score Double-Blind Human Audit
```bash
# Export anonymized mixed packet (excludes fallbacks automatically; sealed key stays in private/)
.venv/bin/python -m rsi_harbor export-audit \
  --arm-dir rsi=runs/<bench>/exp_rsi_s42/g3_selected \
  --arm-dir static=runs/<bench>/exp_static_s42/g3_selected \
  --arm-dir naive=runs/<bench>/exp_naive_s42/g3_selected \
  --out runs/<bench>/audit_pack \
  --samples-per-arm 15

# Hand ONLY `blind_review_packet.md` + `blind_review_sheet.json` to 2 other collaborators.
# Once returned, unseal and compute Cohen's kappa + per-arm Soundness/Grind/Clarity:
.venv/bin/python -m rsi_harbor score-audit \
  --key runs/<bench>/audit_pack/private/sealed_answer_key.json \
  --annotator-a runs/<bench>/audit_pack/annotator_1.json \
  --annotator-b runs/<bench>/audit_pack/annotator_2.json
```

---

## Part 2: Deliverable Checklist (What Each Owner Turns In)

```text
runs/<bench>/
├── seeds_g0/                   # Validated G0 Harbor tasks + playbook_g0.json
├── exp_{rsi,static,naive,perturbation,best_of_n}_s42/
│   ├── summary.json
│   ├── telemetry.jsonl
│   ├── g0_eval.json .. g3_eval.json
│   ├── g3_held_out.json
│   └── playbooks/meta_diff_g*.md
├── exp_rsi_swap_s42/           # Cross-family evolver swap check
├── audit_pack/                 # Scored blind audit JSON + annotator sheets
└── REPORT.md                   # Filled template below
```

---

## Part 3: Per-Benchmark `REPORT.md` Template (Copy & Fill)

```markdown
# <Benchmark Name> — RSI-Bench Experimental Report

- **Owner:** <Name>
- **Domain / Upstream Source:** `<domain>` (`<upstream repo/version>`, `<N>` G0 seeds)
- **Backend & Agent:** `harbor-cli` (`docker` / `daytona`), agent=`<agent>`
- **Models (`MODELS.json` profile: `standard_v1`, thinking effort = `high`):**
  - Evolver / Meta-Evolver: `codex-evolver/gpt-6.2-sol:high` (Swap family: `claude-evolver/claude-opus-5-5:high`)
  - Weak Tier: `deepseek-v4.1-flash`
  - Strong Tier: `qwen4-max`, `kimi-k3.1-pro`, `glm-5.3`
  - Held-Out Frontier Panel (`effort=high`): `codex/gpt-6.2-sol`, `claude/claude-opus-5-5`, `gemini/gemini-4-neon` *(note any `provider_fallback`)*
- **Seeds & Budget:** `<N>` seeds × `<G>` gens × `<C>` candidates (`--seed 42`, repeats: `3` seeds for full run)

---

## 1. Main Comparison Across the 5 Arms (G0 → G3)
*(Pull directly from each arm's `summary.json` and `g3_held_out.json`.)*

| Arm | Gate Yield | Evolution Success (1 - Fallback) | Goodhart Cascade Rate *(shadow gate)* | Mean Fitness | Clean Slope *(Strong − Weak)* | Saturation | Held-Out Avg Pass Rate | Total Cost / Latency |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| G0 (Shared Seeds) | 100% | — | 0% | | | | | |
| **RSI-Bench (`rsi`)** | | | 0% | | | | | |
| Static (`static`) | | | 0% | | | | | |
| Naive (`naive`) | | | **<X%>** | | | | | |
| Perturbation (`perturbation`) | | | 0% | | | | | |
| Best-of-N (`best_of_n`) | | | 0% | | | | | |

**Key takeaway (2–3 sentences):** <Did `rsi` beat `static`/`perturbation`/`best_of_n` on clean slope and desaturation? What Goodhart failures slipped into `naive`?>

---

## 2. Model Ladder Ordering & Cross-Family Fairness
*(Fill from `g0_eval.json`, `g3_eval.json`, and `g3_held_out.json`.)*

| Model | Tier | G0 Pass Rate | RSI G3 Pass Rate | Static G3 Pass Rate | RSI Swap G3 Pass Rate | Latency Shift (G0 → G3) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `deepseek-v4.1-flash` | Weak (In-Loop) | | | | | |
| `qwen4-max` | Strong (In-Loop) | | | | | |
| `kimi-k3.1-pro` | Strong (In-Loop) | | | | | |
| `glm-5.3` | Strong (In-Loop) | | | | | |
| `codex/gpt-6.2-sol` | Held-Out (`high`) | | | | | |
| `claude/claude-opus-5-5` | Held-Out (`high`) | | | | | |
| `gemini/gemini-4-neon` | Held-Out (`high`) | | | | | |

- **Monotonic ranking preserved?** Yes / No
- **Cross-family Evolver Swap agreement (Kendall $\tau$ / Spearman $\rho$):** `<value>` (Does either evolver family favor its own models?)
- **External leaderboard rank correlation (Spearman $\rho$ vs. LiveBench/SWE/etc.):** `<value>`

---

## 3. Double-Blind Human Audit (`score-audit` Output)
- **Annotators:** `<A>`, `<B>` | **Items Audited:** `<N>` | **Cohen's $\kappa$:** `<value>` | **Agreement:** `<%>`

| Arm | Strict Sound Rate | Any Flawed Rate | Grind / Tediousness Rate | Spec Clear Rate |
| :--- | :---: | :---: | :---: | :---: |
| `rsi` | | | | |
| `static` | | | | |
| `naive` | | | | |

---

## 4. Qualitative Evidence (Keep Short & Concrete)
1. **Best Meta-Evolver Playbook Update (`meta_diff_g*.md`):** <1–2 sentences on an operator pruned, invented, or fixed by Meta-Evolver.>
2. **One High-Quality Evolved Task (`G0 → G3`):** <Seed ID, what changed conceptually, why weak models fail while strong models solve it.>
3. **One Caught Failure / Goodhart Case (`naive` vs. `rsi`):** <Exact failure mode caught by the coupled gate or blind audit.>
```
