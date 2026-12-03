import { useLang } from "../i18n";
import { CodeBlock } from "./CodeBlock";
import { StatusPill } from "./StatusPill";

const STEP1 = `# 1. Run the rsi arm (repeat for static / naive / perturbation / best_of_n)
.venv/bin/python -m rsi_harbor run \\
  --dataset runs/bird_sql/seeds_g0 \\
  --outdir  runs/bird_sql/exp_rsi_s42 \\
  --arm rsi --backend harbor-cli --env-type docker --agent codex \\
  --evolver-model <EVOLVER> --meta-model <META> \\
  --weak-models <WEAK_1> <WEAK_2> --strong-models <STRONG_1> <STRONG_2> \\
  --held-out-models <HELD_OUT_1> \\
  --generations 3 --candidates-per-seed 2 --seed 42 --keep-jobs

# 2. Score the double-blind audit (prints JSON)
.venv/bin/python -m rsi_harbor score-audit \\
  --key runs/bird_sql/audit_pack/private/sealed_answer_key.json \\
  --annotator-a runs/bird_sql/audit_pack/annotator_1.json \\
  --annotator-b runs/bird_sql/audit_pack/annotator_2.json \\
  > runs/bird_sql/audit_pack/audit_scores.json`;

const STEP2 = `# Preview, then write website/src/data/benchmarks.json atomically
python3 website/scripts/sync_run.py --id bird-sql \\
  --summary  runs/bird_sql/exp_rsi_s42/summary.json \\
  --held-out runs/bird_sql/exp_rsi_s42/g3_held_out.json \\
  --audit    runs/bird_sql/audit_pack/audit_scores.json \\
  --dry-run          # drop --dry-run to write

# One-file PR
git switch -c results/bird-sql
git add website/src/data/benchmarks.json
git commit -m "results(bird-sql): sync exp_rsi_s42"
gh pr create --fill`;

const SCHEMA = `{
  "id": "bird-sql",
  "status": "verified",              // set by sync_run.py
  "metrics": {                       // headline, recomputed from files
    "run_id": "exp_rsi_s42",
    "saturation_g0": 1.0, "saturation_final": 0.0,
    "slope_g0": 0.0, "slope_final": 0.875, "slope_lift": 0.875,
    "gate_yield": 1.0, "gate_passes": 19, "gate_candidates": 19,
    "latency": { "model": "…", "g0_s": 0, "final_s": 0, "ratio": 0 }
  },
  "runs": [ { "run_id": "exp_rsi_s42", "trajectory": [ … ],
              "ladder_eval": { … }, "held_out": { … }, "audit": { … } } ]
}
// values above illustrate the shape only`;

export function Maintain() {
  const { t } = useLang();
  return (
    <section className="block tight" id="maintain" aria-label={t("maintain.title")}>
      <div className="wrap">
        <div className="steps">
          <div className="card step">
            <div className="step-head">
              <span className="step-num">1</span>
              <h3>{t("maintain.step1")}</h3>
            </div>
            <p>{t("maintain.step1.body")}</p>
            <CodeBlock code={STEP1} label={t("maintain.step1")} />
          </div>
          <div className="card step">
            <div className="step-head">
              <span className="step-num">2</span>
              <h3>{t("maintain.step2")}</h3>
            </div>
            <p>{t("maintain.step2.body")}</p>
            <CodeBlock code={STEP2} label={t("maintain.step2")} />
          </div>
        </div>
        <div className="maintain-foot">
          <div className="card lifecycle">
            <h3>{t("maintain.lifecycle")}</h3>
            <p>{t("maintain.lifecycle.body")}</p>
            <div className="life-track">
              <StatusPill status="queued" />
              <span className="arrow">→</span>
              <StatusPill status="pilot_ready" />
              <span className="arrow">→</span>
              <StatusPill status="verified" />
            </div>
          </div>
          <div className="card schema">
            <h3>{t("maintain.schema")}</h3>
            <CodeBlock code={SCHEMA} label={t("maintain.schema")} />
          </div>
        </div>
      </div>
    </section>
  );
}
