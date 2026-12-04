## PR Type
- [ ] New Benchmark Vertical Adapter (`rsi_harbor/adapters/<domain>.py`)
- [ ] Core Engine / Gate / Psychometrics / Audit Improvement (`rsi_harbor/` or `src/`)
- [ ] Bug Fix / Tests / Documentation

---

## Summary
- **Domain / Component:** `<e.g., adapters/de_bench.py or gate.py>`
- **Upstream Benchmark (if adding an adapter):** `<repo/paper URL>`
- **What changed & why:** `<1–3 concise bullet points>`

---

## Verification Output
Paste the output of local gate / test validation:
```text
# pytest -v tests/
# python -m rsi_harbor validate --dataset ...
```

---

## Required Checklist
- [ ] `pytest -v tests/` passes with 0 failures (and new tests cover added adapter/behavior)
- [ ] `python -m rsi_harbor validate` passes the 7-stage coupled gate on all starter seeds
- [ ] **Zero LLM-as-a-Judge:** Verifier (`tests/test.sh`) emits numeric-only `reward.json` (`{"reward": 0.0|1.0}`) and scalar `reward.txt` deterministically
- [ ] **No Harness Seams:** `solve.sh` never touches `reward.txt`/`TESTS_DIR`; decoys cleanly score `0.0`
- [ ] **Unified Models:** Any experiment results/reports use the canonical `standard_v1` model IDs from `MODELS.json` / `MODELS.md` (with any `provider_fallback` transparently logged)
- [ ] No `.env`, API keys, large raw `runs/` logs, or local absolute paths committed
