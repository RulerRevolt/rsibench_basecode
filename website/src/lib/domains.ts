import { metaFor, type DomainMeta } from "../data/domains";
import type { Benchmark, Localized } from "../data/types";
import { registry, STATUS_ORDER, tierOf, type Tier } from "./data";

export interface DomainView {
  id: string;
  index: number;
  label: Localized;
  meta: DomainMeta;
  benches: Benchmark[];
  tier: Tier;
  counts: Record<Tier, number>;
}

const benchOrder = (a: Benchmark, b: Benchmark) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status);

/** A direction counts as evaluated once any of its benchmarks is. */
export const DOMAINS: DomainView[] = registry.domains.map((d, index) => {
  const benches = registry.benchmarks.filter((b) => b.domain === d.id).sort(benchOrder);
  const counts = { evaluated: 0, unrun: 0 } as Record<Tier, number>;
  benches.forEach((b) => (counts[tierOf(b.status)] += 1));
  const tier: Tier = counts.evaluated > 0 ? "evaluated" : "unrun";
  return { id: d.id, index, label: d.label, meta: metaFor(d.id, d.label), benches, tier, counts };
});

export const domainById = (id: string) => DOMAINS.find((d) => d.id === id);
export const domainBySlug = (slug: string) => DOMAINS.find((d) => d.meta.slug === slug || d.id === slug);

const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);

/** Headline numbers for one direction, computed only from rows that have them. */
export function domainStats(d: DomainView) {
  const withMetrics = d.benches.filter((b) => b.status === "verified" && b.metrics);
  const m = withMetrics.map((b) => b.metrics!);
  const sat0 = m.map((x) => x.saturation_g0).filter((v): v is number => v != null);
  const satF = m.map((x) => x.saturation_final).filter((v): v is number => v != null);
  const lifts = m.map((x) => x.slope_lift).filter((v): v is number => v != null);
  const lat = m.map((x) => x.latency).filter((l): l is NonNullable<typeof l> => !!l && l.ratio != null);
  const peakLat = lat.reduce<(typeof lat)[number] | null>((a, l) => (!a || l.ratio! > a.ratio! ? l : a), null);

  return {
    verified: withMetrics.length,
    runIds: [...new Set(m.map((x) => x.run_id))],
    satG0: mean(sat0),
    satFinalMax: satF.length ? Math.max(...satF) : null,
    slopeMean: mean(lifts),
    gatePasses: m.reduce((a, x) => a + x.gate_passes, 0),
    gateCandidates: m.reduce((a, x) => a + x.gate_candidates, 0),
    peakLatency: peakLat,
  };
}

export const harborMix = (d: DomainView) => {
  const mix = { native: 0, adapter: 0, v1: 0 };
  d.benches.forEach((b) => (mix[b.harbor] += 1));
  return mix;
};
