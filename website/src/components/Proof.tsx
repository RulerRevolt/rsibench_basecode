import { useLang } from "../i18n";
import { experiments } from "../lib/data";
import { GoodhartChart } from "./GoodhartChart";
import { Rich } from "./Rich";
import { TrajectoryChart } from "./TrajectoryChart";

export function Proof() {
  const { t, l } = useLang();
  return (
    <section className="block" id="proof" aria-labelledby="proof-title">
      <div className="wrap">
        <div className="section-head">
          <p className="kicker">{t("proof.kicker")}</p>
          <h2 id="proof-title">{t("proof.title")}</h2>
          <p className="dek">{t("proof.dek")}</p>
        </div>
        <div className="charts">
          <TrajectoryChart />
          <GoodhartChart />
        </div>
        <div className="laws">
          <p className="kicker" style={{ marginBottom: 14 }}>
            {t("laws.kicker")}
          </p>
          <div className="laws-grid">
            {experiments.laws.map((law) => (
              <div className="law" key={law.n}>
                <div className="n">{law.n}</div>
                <h4>{l(law.title)}</h4>
                <p>
                  <Rich text={l(law.body)} />
                </p>
                <span className="run-tag">{law.run}</span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}
