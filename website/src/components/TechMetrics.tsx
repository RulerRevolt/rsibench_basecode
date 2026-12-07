import { useLang } from "../i18n";
import type { Benchmark } from "../data/types";
import { fixed, pct, secs, shortModel, signed } from "../lib/data";
import { domainStats, type DomainView } from "../lib/domains";

interface TechItem {
  key: string;
  label: string;
  value: string;
  sub?: string;
  explain: string;
}

/** The evolution metrics, each with one plain-language line on what it means. */
function TechGrid({ items }: { items: TechItem[] }) {
  return (
    <dl className={`tech-grid n${items.length}`}>
      {items.map((it) => (
        <div className="tech-cell" key={it.key}>
          <dt>{it.label}</dt>
          <dd className="tech-value">{it.value}</dd>
          {it.sub && <dd className="tech-sub">{it.sub}</dd>}
          <dd className="tech-explain">{it.explain}</dd>
        </div>
      ))}
    </dl>
  );
}

export function BenchTech({ b }: { b: Benchmark }) {
  const { t } = useLang();
  const m = b.metrics;
  if (!m) return null;
  const gen = b.runs.find((r) => r.run_id === m.run_id)?.generations ?? "?";
  const items: TechItem[] = [
    {
      key: "sat",
      label: `${t("tech.sat")} · G0 → G${gen}`,
      value: `${pct(m.saturation_g0)} → ${pct(m.saturation_final)}`,
      explain: t("tech.sat.explain"),
    },
    {
      key: "slope",
      label: t("tech.slope"),
      value: signed(m.slope_lift),
      sub: `${fixed(m.slope_g0)} → ${fixed(m.slope_final)}`,
      explain: t("tech.slope.explain"),
    },
    {
      key: "gate",
      label: t("tech.gate"),
      value: `${m.gate_passes}/${m.gate_candidates}`,
      sub: pct(m.gate_yield),
      explain: t("tech.gate.explain"),
    },
  ];
  if (m.latency)
    items.push({
      key: "lat",
      label: t("tech.lat"),
      value: m.latency.ratio != null ? `${m.latency.ratio.toFixed(1)}×` : "—",
      sub: `${secs(m.latency.g0_s)} → ${secs(m.latency.final_s)}`,
      explain: t("tech.lat.explain", { model: shortModel(m.latency.model), role: t(`detail.latencyRole.${m.latency.role}`) }),
    });
  return <TechGrid items={items} />;
}

export function DomainTech({ d }: { d: DomainView }) {
  const { t } = useLang();
  const s = domainStats(d);
  if (!s.verified) return null;
  return (
    <TechGrid
      items={[
        {
          key: "sat",
          label: t("tech.sat"),
          value: `${pct(s.satG0)} → ${pct(s.satFinalMax)}`,
          sub: t("tech.sat.domain"),
          explain: t("tech.sat.explain"),
        },
        {
          key: "slope",
          label: t("tech.slope"),
          value: signed(s.slopeMean),
          sub: t("tech.slope.domain"),
          explain: t("tech.slope.explain"),
        },
        {
          key: "gate",
          label: t("tech.gate"),
          value: `${s.gatePasses}/${s.gateCandidates}`,
          sub: s.gateCandidates ? pct(s.gatePasses / s.gateCandidates) : undefined,
          explain: t("tech.gate.explain"),
        },
      ]}
    />
  );
}
