import { useLang } from "../i18n";
import { pct, secs } from "../lib/data";
import { computeImpact, latencyRatio, rate } from "../lib/models";
import { href } from "../lib/router";

const pp = (v: number) => `${Math.round(v * 100)} pp`;

/** Four plain-language numbers, pooled over every evaluated benchmark in benchmarks.json. */
export function ImpactStrip({ linked = true }: { linked?: boolean }) {
  const { t } = useLang();
  const im = computeImpact();
  const items = [
    im.weak && {
      key: "weak",
      value: pct(rate(im.weak.final)),
      label: t("impact.weak"),
      sub: t("impact.weak.sub", { g0: pct(rate(im.weak.g0)), n: im.benchmarks }),
    },
    im.gap && {
      key: "gap",
      value: pp(im.gap.final),
      label: t("impact.gap"),
      sub: t("impact.gap.sub", { g0: pp(im.gap.g0) }),
    },
    im.gate && {
      key: "gate",
      value: `${im.gate.passes}/${im.gate.candidates}`,
      label: t("impact.gate"),
      sub: t("impact.gate.sub", { pct: pct(im.gate.passes / im.gate.candidates) }),
    },
    im.frontier && {
      key: "time",
      value: `${latencyRatio(im.frontier)!.toFixed(1)}×`,
      label: t("impact.time"),
      sub: t("impact.time.sub", { model: im.frontier.name, g0: secs(im.frontier.g0Lat), final: secs(im.frontier.finalLat) }),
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
              <a className="impact-item" href={href.leaderboard}>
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
