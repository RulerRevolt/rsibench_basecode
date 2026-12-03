import { useLang } from "../i18n";
import { computeKpis, runById, signed, fixed, pct } from "../lib/data";
import { ArrowRight, BookIcon } from "./Icons";
import { Rich } from "./Rich";
import { BLOG_URL } from "./Header";

const STATUS_COLOR = { verified: "var(--emerald)", pilot_ready: "var(--indigo)", queued: "var(--d-base)" } as const;

export function Hero() {
  const { t, lang } = useLang();
  const k = computeKpis();
  const v1 = runById("exp_v1");
  const count = (s: "verified" | "pilot_ready" | "queued") => k.byStatus.find((b) => b.status === s)?.n ?? 0;
  const zero = k.zeroSeamRun;
  const blogHref = `${BLOG_URL}?lang=${lang}`;

  return (
    <section className="hero" id="top">
      <div className="wrap">
        <p className="eyebrow">{t("hero.eyebrow")}</p>
        <h1>
          {t("hero.title.a")} <em>{t("hero.title.b")}</em>
        </h1>
        <p className="dek">{t("hero.dek")}</p>
        <div className="cta-row">
          <a className="btn primary" href="#tracker">
            {t("hero.cta.tracker")} <ArrowRight width={15} height={15} />
          </a>
          <a className="btn ghost" href={blogHref} target="_blank" rel="noreferrer">
            <BookIcon width={15} height={15} /> {t("hero.cta.blog")}
          </a>
        </div>
        <p className="honesty">{t("hero.honesty")}</p>

        <div className="kpis" role="list">
          <div className="kpi" role="listitem">
            <span className="label">
              <i style={{ background: "var(--emerald)" }} />
              {t("kpi.completed")}
            </span>
            <span className="value">{k.completedSuites}</span>
            <span className="sub">{t("kpi.completed.sub", { runs: k.runsCount })}</span>
          </div>

          <div className="kpi" role="listitem">
            <span className="label">
              <i style={{ background: "var(--indigo)" }} />
              {t("kpi.tracked")}
            </span>
            <span className="value">{k.tracked}</span>
            <div
              className="status-mix"
              role="img"
              aria-label={`${count("verified")} verified, ${count("pilot_ready")} pilot ready, ${count("queued")} queued`}
            >
              {k.byStatus.map((s) => (
                <span key={s.status} style={{ flex: s.n, background: STATUS_COLOR[s.status] }} title={`${s.status}: ${s.n}`} />
              ))}
            </div>
            <span className="sub">
              {t("kpi.tracked.sub", { domains: k.domains, verified: count("verified"), pilot: count("pilot_ready"), queued: count("queued") })}
            </span>
          </div>

          <div className="kpi" role="listitem">
            <span className="label">
              <i style={{ background: "var(--d-rsi)" }} />
              {t("kpi.slope")}
            </span>
            <span className="value">{k.bestClean ? signed(k.bestClean.slope_final_clean) : "—"}</span>
            <span className="sub">
              {k.bestClean &&
                t("kpi.slope.sub", {
                  run: k.bestClean.id,
                  g0: fixed(k.bestClean.slope_g0),
                  final: signed(k.bestClean.slope_final_clean),
                  v1: signed(v1?.slope_final_clean),
                })}
            </span>
          </div>

          <div className="kpi" role="listitem">
            <span className="label">
              <i style={{ background: "var(--d-fixed)" }} />
              {t("kpi.seam")}
            </span>
            <span className="value">
              {zero ? `${zero.gate.passes}/${zero.gate.candidates}` : "—"}
              {zero && <small>{pct(zero.gate.passes / zero.gate.candidates)}</small>}
            </span>
            <span className="sub">
              {zero && k.peakSeam && (
                <Rich
                  text={t("kpi.seam.sub", {
                    run: zero.id,
                    peak: `${k.peakSeam.tagged}/${k.peakSeam.of}`,
                    peakRun: k.peakSeam.run.id,
                    zero: `${Math.max(...zero.seams!.tagged)}/${zero.seams!.of}`,
                  })}
                />
              )}
            </span>
          </div>
        </div>
      </div>
    </section>
  );
}
