import { useLang } from "../i18n";
import { computeImpact, fixed, pct, ratio, secs, shortModel, signed } from "../lib/data";
import { href } from "../lib/router";

/** Four monumental numbers, each recomputed from experiments.json on every build. */
export function ImpactStrip({ linked = true }: { linked?: boolean }) {
  const { t } = useLang();
  const im = computeImpact();
  const items = [
    im.saturation && {
      key: "sat",
      value: pct(im.saturation.final),
      label: t("impact.sat"),
      sub: t("impact.sat.sub", { run: im.saturation.run.id, g0: pct(im.saturation.g0) }),
    },
    im.slope && {
      key: "slope",
      value: signed(im.slope.slope_final_clean),
      label: t("impact.slope"),
      sub: t("impact.slope.sub", { run: im.slope.id, g0: fixed(im.slope.slope_g0) }),
    },
    im.gate && {
      key: "gate",
      value: `${im.gate.run.gate.passes}/${im.gate.run.gate.candidates}`,
      label: t("impact.gate"),
      sub: t("impact.gate.sub", { run: im.gate.run.id, seam: im.gate.seam }),
    },
    im.stress && {
      key: "stress",
      value: ratio(im.stress.g0_s, im.stress.final_s),
      label: t("impact.stress"),
      sub: t("impact.stress.sub", {
        run: im.stress.run,
        model: shortModel(im.stress.model),
        g0: secs(im.stress.g0_s),
        final: secs(im.stress.final_s),
      }),
    },
  ].filter((x): x is NonNullable<typeof x> => !!x);

  return (
    <ul className="impact">
      {items.map((it, i) => {
        const body = (
          <>
            <span className="impact-value">{it.value}</span>
            <span className="impact-label">{it.label}</span>
            <span className="impact-sub">{it.sub}</span>
          </>
        );
        return (
          <li key={it.key} data-reveal style={{ transitionDelay: `${i * 70}ms` }}>
            {linked ? (
              <a className="impact-item" href={href.evidence}>
                {body}
              </a>
            ) : (
              <div className="impact-item">{body}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
