import { useLang, type StringKey } from "../i18n";
import { ArrowRight, LoopIcon, ShieldIcon } from "./Icons";

const ARMS: { arm: string; en: string; zh: string }[] = [
  { arm: "rsi", en: "Weighted playbook + outer-loop Meta-Evolver, coupled gate. The full system.", zh: "加权 playbook + 外环 Meta-Evolver，耦合门控。完整系统。" },
  { arm: "static", en: "Frozen G0 playbook. Ablates the outer loop.", zh: "冻结 G0 playbook。消融外环。" },
  { arm: "naive", en: "Uncoupled gate plus a shadow coupled gate. Measures the Goodhart cascade rate.", zh: "非耦合门控 + 影子耦合门控。测量 Goodhart 级联率。" },
  { arm: "perturbation", en: "One fixed operator. Ablates operator choice.", zh: "固定单一算子。消融算子选择。" },
  { arm: "best_of_n", en: "Uniform random operators, full budget. Ablates selection vs. brute sampling.", zh: "均匀随机算子、满预算。消融选择与暴力采样。" },
];

export function Method() {
  const { t, lang } = useLang();
  const list = (prefix: string, n: number, keyIndex?: number) =>
    Array.from({ length: n }, (_, i) => (
      <li key={i} className={keyIndex === i ? "key" : undefined}>
        {t(`${prefix}.${i + 1}` as StringKey)}
      </li>
    ));

  return (
    <section className="block" id="method" aria-labelledby="method-title">
      <div className="wrap">
        <div className="section-head">
          <p className="kicker">{t("method.kicker")}</p>
          <h2 id="method-title">{t("method.title")}</h2>
          <p className="dek">{t("method.dek")}</p>
        </div>

        <div className="card">
          <div className="engine">
            <div className="stage inner">
              <h3>
                <LoopIcon className="loop-icon" style={{ color: "var(--d-rsi)" }} />
                {t("method.inner")}
              </h3>
              <ol>{list("method.inner", 4)}</ol>
              <div className="formula">S = p_strong − p_weak · fitness halved when S &lt; −0.25</div>
            </div>
            <div className="stage gate">
              <span className="flow-arrow" aria-hidden="true">
                <ArrowRight />
              </span>
              <h3>
                <ShieldIcon className="loop-icon" style={{ color: "var(--indigo)" }} />
                {t("method.gate")}
              </h3>
              <ol>{list("method.gate", 7, 2)}</ol>
            </div>
            <div className="stage outer">
              <span className="flow-arrow" aria-hidden="true">
                <ArrowRight />
              </span>
              <h3>
                <LoopIcon className="loop-icon" style={{ color: "var(--vermilion)" }} />
                {t("method.outer")}
              </h3>
              <ol>{list("method.outer", 3)}</ol>
            </div>
          </div>
          <div className="engine-foot">
            <ArrowRight width={14} height={14} />
            {t("method.heldout")}
          </div>
        </div>

        <div className="method-grid">
          <div className="card harbor-card">
            <h3>{t("method.harbor.title")}</h3>
            <p>{t("method.harbor.body")}</p>
            <pre className="tree">
              {"<task_id>/\n"}
              {"├── task.toml           "}
              <span className="cm"># schema_version = "1.4"</span>
              {"\n├── instruction.md\n├── environment/        "}
              <span className="cm"># Dockerfile + workspace/</span>
              {"\n├── solution/solve.sh   "}
              <span className="cm"># oracle</span>
              {"\n├── "}
              <span className="hl">tests/test.sh</span>
              {"       "}
              <span className="cm"># the only scorer → reward.json</span>
              {"\n├── decoys/decoy_0{1,2}.sh  "}
              <span className="cm"># must score 0.0</span>
              {"\n└── rsi_meta.json       "}
              <span className="cm"># lineage</span>
            </pre>
            <p style={{ marginTop: 12, marginBottom: 0, fontSize: 13 }}>{t("method.harbor.contract")}</p>
          </div>
          <div className="card arms-card">
            <h3>{t("method.arms")}</h3>
            <ul className="arm-list">
              {ARMS.map((a) => (
                <li key={a.arm}>
                  <code>{a.arm}</code>
                  <span>{lang === "zh" ? a.zh : a.en}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}
