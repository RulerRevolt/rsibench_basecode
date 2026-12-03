import { useState } from "react";
import { useLang } from "../i18n";
import { StatusGlyph } from "./Icons";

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

function Code({ code, label }: { code: string; label: string }) {
  const { t } = useLang();
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  };
  const lines = code.split("\n");
  return (
    <div className="code-block">
      <button type="button" className="copy-btn" onClick={copy} aria-label={`${t("maintain.copy")}: ${label}`}>
        {copied ? t("maintain.copied") : t("maintain.copy")}
      </button>
      <pre>
        <code>
          {lines.map((line, i) => {
            const hash = line.indexOf("#");
            const slash = line.indexOf("//");
            const cut = hash === 0 || (hash > 0 && line[hash - 1] === " ") ? hash : slash >= 0 ? slash : -1;
            return (
              <span key={i}>
                {cut >= 0 ? (
                  <>
                    {line.slice(0, cut)}
                    <span className="cm">{line.slice(cut)}</span>
                  </>
                ) : (
                  line
                )}
                {i < lines.length - 1 ? "\n" : ""}
              </span>
            );
          })}
        </code>
      </pre>
    </div>
  );
}

export function Maintain() {
  const { t } = useLang();
  return (
    <section className="block" id="maintain" aria-labelledby="maintain-title">
      <div className="wrap">
        <div className="section-head">
          <p className="kicker">{t("maintain.kicker")}</p>
          <h2 id="maintain-title">{t("maintain.title")}</h2>
          <p className="dek">{t("maintain.dek")}</p>
        </div>
        <div className="steps">
          <div className="card step">
            <div className="step-head">
              <span className="step-num">1</span>
              <h3>{t("maintain.step1")}</h3>
            </div>
            <p>{t("maintain.step1.body")}</p>
            <Code code={STEP1} label={t("maintain.step1")} />
          </div>
          <div className="card step">
            <div className="step-head">
              <span className="step-num">2</span>
              <h3>{t("maintain.step2")}</h3>
            </div>
            <p>{t("maintain.step2.body")}</p>
            <Code code={STEP2} label={t("maintain.step2")} />
          </div>
        </div>
        <div className="maintain-foot">
          <div className="card lifecycle">
            <h3>{t("maintain.lifecycle")}</h3>
            <p>{t("maintain.lifecycle.body")}</p>
            <div className="life-track">
              <span className="status queued">
                <StatusGlyph status="queued" /> {t("status.queued")}
              </span>
              <span className="arrow">→</span>
              <span className="status pilot_ready">
                <StatusGlyph status="pilot_ready" /> {t("status.pilot_ready")}
              </span>
              <span className="arrow">→</span>
              <span className="status verified">
                <StatusGlyph status="verified" /> {t("status.verified")}
              </span>
            </div>
          </div>
          <div className="card schema">
            <h3>{t("maintain.schema")}</h3>
            <Code code={SCHEMA} label={t("maintain.schema")} />
          </div>
        </div>
      </div>
    </section>
  );
}
