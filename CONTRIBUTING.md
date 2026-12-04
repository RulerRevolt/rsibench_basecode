# Contributing to RSI-Bench

Welcome! RSI-Bench is organized into **two clean repositories** so collaborators and community authors can contribute code and benchmark results with zero merge friction:

1. **Code & Adapters Repo** (`RulerRevolt/rsibench_basecode` / `spyzss/rsi-bench` — *this repo*):
   - Core dual-loop engine (`rsi_harbor/`, `src/`)
   - Benchmark adapters (`rsi_harbor/adapters/`)
   - Unit tests & runbooks (`tests/`, `HARBOR_GUIDE.md`, `BENCHMARK_REPORT_TEMPLATE.md`)
2. **Living Website & Leaderboard Repo** (`RulerRevolt/website` → live at **https://rsi-bench-website.pages.dev/**):
   - Verified benchmark results (`src/data/benchmarks.json`), auto-synced via `scripts/sync_run.py`
   - Merging a PR to `RulerRevolt/website` automatically deploys the updated live leaderboard in ~30s.

---

## Workflow 1: Contributing a New Benchmark Adapter (Code PR)

1. **Fork & Branch:** Create a feature branch (e.g., `adapter/de-bench`).
2. **Implement Adapter:** Follow [HARBOR_GUIDE.md](HARBOR_GUIDE.md):
   - Subclass `BaseBenchmarkAdapter` in `rsi_harbor/adapters/<domain>.py` (with ≥2 starter seeds and 3–5 structural operators), OR verify direct import via `python -m rsi_harbor import-harbor`.
   - Register in `rsi_harbor/adapters/__init__.py`.
   - Ensure `tests/test.sh` writes **numeric-only** `reward.json` (`{"reward": 0.0|1.0}`) + scalar `reward.txt` (Harbor v0.27.0 contract).
3. **Run Local Checks:**
   ```bash
   .venv/bin/pytest -v tests/
   .venv/bin/python -m rsi_harbor init-seeds --domains <your_domain> --out /tmp/check_g0
   .venv/bin/python -m rsi_harbor validate --dataset /tmp/check_g0 --backend local
   ```
4. **Open a PR** to `main` using the PR template. GitHub Actions CI automatically runs the full `pytest` suite and 7-stage coupled gate checks.

---

## Workflow 2: Submitting New Benchmark Results (Website PR)

1. Run your experiment following [BENCHMARK_REPORT_TEMPLATE.md](BENCHMARK_REPORT_TEMPLATE.md) (all 5 arms + held-out + double-blind `score-audit`).
2. Clone `RulerRevolt/website` and sync your `summary.json` into `src/data/benchmarks.json`:
   ```bash
   python3 scripts/sync_run.py \
     --id <bench-id> \
     --summary /path/to/runs/<bench>/exp_rsi_s42/summary.json \
     --held-out /path/to/runs/<bench>/exp_rsi_s42/g3_held_out.json \
     --audit /path/to/runs/<bench>/audit_pack/audit_scores.json
   # (Add --add-new --name "..." --domain <domain> if registering a brand-new benchmark!)

   python3 scripts/validate_data.py
   npm ci && npm run build
   ```
3. Open a PR to `RulerRevolt/website`. Once CI passes and the PR is merged, **https://rsi-bench-website.pages.dev/** updates automatically.

---

## Non-Negotiable Fairness & Hygiene Standards
- **Unified Model Lineup:** All runs submitted to the paper or leaderboard must use the pinned `standard_v1` model IDs and inference settings in [MODELS.md](MODELS.md) / [MODELS.json](MODELS.json) (`python -m rsi_harbor.models --format flags`). Never log vague aliases or silently swap models.
- **Zero LLM-as-a-Judge:** All benchmark verifiers must be deterministic executable programs/kernels/assertions.
- **Zero Harness Seams:** Every candidate must pass the 7-stage End-to-End Harness-Coupled Gate.
- **Zero Fabricated Metrics:** Never hand-edit `benchmarks.json` numbers—always generate them with `sync_run.py`.
- **Zero Secrets:** Never commit `.env`, API keys, or local `/home/...` paths.
