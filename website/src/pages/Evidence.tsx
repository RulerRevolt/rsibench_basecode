import { useLang } from "../i18n";
import { GoodhartChart } from "../components/GoodhartChart";
import { ImpactStrip } from "../components/Impact";
import { Method } from "../components/Method";
import { Rich } from "../components/Rich";
import { PageHead } from "../components/Section";
import { TrajectoryChart } from "../components/TrajectoryChart";
import { experiments } from "../lib/data";

export function EvidencePage() {
  const { t, l } = useLang();
  return (
    <>
      <PageHead kicker={t("ev.kicker")} title={t("ev.title")} dek={t("ev.dek")} />
      <section className="block tight first" aria-label={t("ev.title")}>
        <div className="wrap">
          <ImpactStrip linked={false} />
          <div className="charts">
            <TrajectoryChart />
            <GoodhartChart />
          </div>
          <div className="laws" data-reveal>
            <p className="kicker">{t("laws.kicker")}</p>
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
      <Method />
    </>
  );
}
