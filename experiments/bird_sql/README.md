# BIRD-SQL Meta-RSI pilot

This pilot compares adaptive and frozen playbooks over eight BIRD Mini-Dev
SQLite lineages, from G0 through G3. The Harbor evolution engine generates
schema changes and distractors, and a network-disabled Docker verifier grades
each query on the original database and a hidden, answer-changing snapshot.

- [Budget comparison](BUDGET_COMPARISON.md)
- [60k report](results/60k/REPORT.md) · [Adaptive curve](results/60k/exp-v2-saturation-curve.png) · [Frozen curve](results/60k/exp-v2-frozen-curve.png)
- [120k report](results/120k/REPORT.md) · [Adaptive curve](results/120k/exp-v2-saturation-curve.png) · [Frozen curve](results/120k/exp-v2-frozen-curve.png)
- [120k DeepSeek author swap](results/deepseek-swap-120k/REPORT.md) · [Cross-family curve](results/deepseek-swap-120k/author-comparison.png)
- [120k fixed-operator control](results/perturbation-120k/REPORT.md) · [Three-arm comparison curve](results/perturbation-120k/perturbation-comparison.png)
- [DeepSeek with desktop Hy4 and GPT hold-out](results/deepseek-desktop-hy-holdout/REPORT.md) · [Four-model curves](results/deepseek-desktop-hy-holdout/deepseek-readout/bird-meta-rsi-with-deepseek.png)

The 60k pilot reuses a 30k G0 checkpoint. The 120k pilot measures a fresh
G0 at 120k. Both use two candidate slots per seed and generation with the
same early-stopping rule. GPT-6.2-Sol authors tasks, updates the adaptive
playbook and participates in the solver ladder. Each pilot uses one seed
for operator sampling and one trial per model and selected task.

## Seed inputs

Obtain the official SQLite databases from [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev/tree/5b256b5a9c17478f06ed6912612e9a14d17065c8).
Set `BIRD_SQLITE_DBS` to the extracted database directory. The [seed
annotations](seeds.jsonl) include original question 4, with pilot metadata
added, and seven curated questions. The original annotation is attributed
to the BIRD Team under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

## Run the pilot

From the repository root, use Python 3.11 or newer, install the package
with `python -m pip install -e .` and make the Docker image available to
the runner.

```bash
export PYTHONPATH="$PWD"
pilot="$PWD/experiments/bird_sql"
runner="$pilot/runner"
run="$PWD/runs/bird-120k"
image=czwin32768/verl2:v0.2.0-vllm085
mkdir -p "$run"
python -m rsi_harbor import-bird-sql --source "$pilot/seeds.jsonl" \
  --databases "$BIRD_SQLITE_DBS" --out "$run/seeds"
python "$runner/docker_gate_probe.py" --dataset "$run/seeds" \
  --image "$image" --out "$run/g0-gates"
```

Set `BIRD_ENDPOINTS_FILE` to a private JSON file with `qwen` and
`deepseek` arrays. Each deployment specifies `label`, `model` and
`url`. A Qwen deployment can also specify `stream`. Qualify the APIs
against the target output allowance before running. To use the supplied
120k preflight, save the configuration as `$run/endpoint-candidates.json`,
run `runner/qualify_endpoints.py "$run"` with the credential on stdin,
and point `BIRD_ENDPOINTS_FILE` at the resulting `endpoints.json`.

On the machine with an authenticated Codex CLI, start the bridge in a
separate shell with the repository on `PYTHONPATH`. Use the absolute
runner-host path for `--run-dir`.

```bash
python "$runner/codex_exp_v2_bridge.py" --run-dir /path/on/runner/runs/bird-120k \
  --host "$BIRD_RUNNER_HOST" --port "$BIRD_RUNNER_PORT" \
  --identity "$BIRD_RUNNER_SSH_IDENTITY" --workers 12
```

On the runner host, pass the API credential through stdin. The wrapper
writes the exit status so the bridge can close when the run ends.

```bash
(
  trap 'rc=$?; printf "%s\n" "$rc" > "$run/exit-code"' EXIT
  printf '%s\n' "$BIRD_API_KEY" | python "$runner/run_bird_exp_v2.py" \
    --dataset "$run/seeds" --out "$run" --backend docker-sql --image "$image" \
    --generations 3 --output-tokens 120000 --lineage-workers 8 --model-workers 3
)
python "$runner/audit_exp_v2.py" --run "$run"
python "$runner/plot_saturation_curve.py" \
  --results "$run/results.json" --out "$run/adaptive-curve"
python "$runner/plot_saturation_curve.py" \
  --results "$run/results.json" --arm static --out "$run/frozen-curve"
```

For the 60k protocol, first measure G0 with `--generations 0 --output-tokens 30000` in its own directory. Then run G1–G3 in a new
directory with `--output-tokens 60000` and `--reuse-g0-from` pointing
to that checkpoint. Use the same candidate and solver settings.

## Run the 120k cross-family author swap

Keep the audited 120k Codex pilot at `$run`. On the same filesystem, start
the Codex bridge for a fresh `--run-dir` pointing to `$swap`. Use the same
qualified solver endpoints and pass the credential through stdin.

```bash
swap="$PWD/runs/bird-deepseek-swap-120k"
mkdir -p "$swap"
(
  trap 'rc=$?; printf "%s\n" "$rc" > "$swap/exit-code"' EXIT
  printf '%s\n' "$BIRD_API_KEY" | python "$runner/run_bird_deepseek_swap.py" \
    --dataset "$run/seeds" --reference "$run" --out "$swap" --meta-reasoning none
)
python "$runner/report_bird_deepseek_swap.py" --run "$swap" --reference "$run"
```

This reproduces the completed playbook protocol. The published run records
two high-reasoning attempts that exhausted the output cap before returning
the first playbook update.

## Run the 120k fixed-operator control

Use the completed 120k pilot at `$run` and qualified solver endpoints.
Start the Codex bridge for the new `$perturb` directory on the same
filesystem as the reference checkpoint.

```bash
perturb="$PWD/runs/bird-perturbation-120k"
mkdir -p "$perturb"
(
  trap 'rc=$?; printf "%s\n" "$rc" > "$perturb/exit-code"' EXIT
  printf '%s\n' "$BIRD_API_KEY" | python "$runner/run_bird_perturbation.py" \
    --dataset "$run/seeds" --reference "$run" --out "$perturb"
)
python "$runner/report_bird_perturbation.py" --run "$perturb" --reference "$run"
```

The reports record selected outcomes, gate replay, token-limit stops and
G3 recovery. The full upstream template also calls for
the `naive` and `best_of_n` arms, and scored independent human review.

## Run the DeepSeek pilot with desktop Hy4 and GPT hold-out

Use the same eight imported seeds and completed 120k baseline. DeepSeek V4.1
Flash generates the business-source variants and updates the adaptive playbook.
The candidate ladder uses Qwen and Hy4. GPT evaluates G0 and G3 after the
runner completes the final Docker replay and locks both arms.

On a machine with WorkBuddy desktop and an authenticated Codex CLI, start
`runner/desktop_gpt_bridge.py` using the SSH flags documented above for the
Codex bridge. Add `--desktop-spool /path/to/local/spool`. For each request JSON
under `desktop-spool/requests`, submit its `prompt` in a new WorkBuddy task
with Hy4 Flash selected. Ask for one SQLite query inline and give the desktop
task only the provided text. Copy the original reply to preserve SQL
punctuation. Write a receipt with the same filename under
`desktop-spool/responses`.

```json
{"id": "<request id>", "model": "hy4-flash", "credits": 0, "content": "<original reply>", "session": "<task label>"}
```

Use the model and charge shown in the desktop receipt. The bridge verifies
that the receipt matches the request and records zero credits.

On the runner host, set `BIRD_ENDPOINTS_FILE` to the qualified Qwen and
DeepSeek fleet. Set `desktop="$PWD/runs/bird-deepseek-desktop"` before starting.
To enable the 200k author retry, verify that every configured DeepSeek route
accepts 200,000 output tokens, then save `$desktop/author-200k-preflight.json`
using the [published receipt format](results/deepseek-desktop-hy-holdout/author-200k-preflight.json).

```bash
mkdir -p "$desktop"
(
  trap 'rc=$?; printf "%s\n" "$rc" > "$desktop/exit-code"' EXIT
  printf '%s\n' "$BIRD_API_KEY" | python "$runner/run_bird_desktop_holdout.py" \
    --dataset "$run/seeds" --reference "$run" --out "$desktop"
)
```

The [published evidence](results/deepseek-desktop-hy-holdout/) includes per-task
scores, candidate telemetry, playbook diffs, the final Docker replay, the
pre-hold-out manifest and GPT's endpoint scores. Regenerate the published
chart and report with
`python "$runner/report_bird_hy_holdout.py" "$pilot/results/deepseek-desktop-hy-holdout"`.

### Measure the DeepSeek author on the locked suites

The [four-model curve](results/deepseek-desktop-hy-holdout/deepseek-readout/bird-meta-rsi-with-deepseek.png)
adds the task author's score on the original selected tasks. Qwen and Hy4
remain the feedback models, and GPT remains the independent hold-out. This
readout runs after selection and checks the task and verifier hashes before
and after scoring.

```bash
readout="$desktop/deepseek-author-readout"
printf '%s\n' "$BIRD_API_KEY" | python "$runner/run_deepseek_author_readout.py" \
  --source "$desktop" --out "$readout" --g0-reference "$run"
```

Set `BIRD_ENDPOINTS_FILE` as above. The optional `--g0-reference` argument
reuses DeepSeek answers for exactly matching 120k G0 requests. DeepSeek
uses high reasoning for the readout. This is separate from the direct-output
configuration used by the Meta-Evolver.

Regenerate the figure and report from the published scores.

```bash
published="$pilot/results/deepseek-desktop-hy-holdout"
python "$runner/plot_deepseek_author_readout.py" \
  --original "$published" --supplement "$published/deepseek-readout"
```
