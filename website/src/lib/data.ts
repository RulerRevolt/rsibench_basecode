import benchmarksJson from "../data/benchmarks.json";
import experimentsJson from "../data/experiments.json";
import type { Benchmark, BenchmarkFile, ExperimentFile, ExperimentRun, Status } from "../data/types";

export const registry = benchmarksJson as unknown as BenchmarkFile;
export const experiments = experimentsJson as unknown as ExperimentFile;

export const STATUS_ORDER: Status[] = ["verified", "pilot_ready", "queued"];

/**
 * The site shows two tiers only. JSON keeps its three statuses for sync_run.py and
 * validate_data.py, but a row is "evaluated" only once a real run is published.
 */
export type Tier = "evaluated" | "unrun";
export const TIERS: Tier[] = ["evaluated", "unrun"];
export const tierOf = (s: Status): Tier => (s === "verified" ? "evaluated" : "unrun");

export const runById = (id: string): ExperimentRun | undefined => experiments.runs.find((r) => r.id === id);

// ---------------------------------------------------------------- formatting

export const pct = (v: number | null | undefined, digits = 0): string =>
  v == null ? "—" : `${(v * 100).toFixed(digits).replace(/\.0+$/, "")}%`;

export const signed = (v: number | null | undefined, digits = 3): string =>
  v == null ? "—" : `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(digits)}`;

export const fixed = (v: number | null | undefined, digits = 3): string => (v == null ? "—" : v.toFixed(digits));

export const secs = (v: number | null | undefined): string => (v == null ? "—" : `${v.toFixed(1)}s`);

export const ratio = (a: number | null | undefined, b: number | null | undefined): string =>
  a == null || b == null || a === 0 ? "—" : `${(b / a).toFixed(1)}×`;

export const compact = (n: number): string =>
  n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 1 : 2).replace(/0$/, "")}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : `${n}`;

export const shortModel = (m: string): string => m.replace(/^(?:codex|gemini|claude|pai)\//, "");

// ------------------------------------------------------------ derived values

export const saturationDrop = (b: Benchmark): number | null => {
  const m = b.metrics;
  return m && m.saturation_g0 != null && m.saturation_final != null ? m.saturation_g0 - m.saturation_final : null;
};

export const slopeLift = (b: Benchmark): number | null => b.metrics?.slope_lift ?? null;
export const gateYield = (b: Benchmark): number | null => b.metrics?.gate_yield ?? null;

/** Every KPI is computed from the two JSON files, so it moves when a run is synced. */
export function computeKpis() {
  const benches = registry.benchmarks;
  const verified = benches.filter((b) => b.status === "verified");
  const domainsInUse = new Set(benches.map((b) => b.domain));

  const cleanRuns = experiments.runs.filter((r) => r.slope_final_clean != null && r.slope_g0 != null);
  const bestClean = cleanRuns.reduce<ExperimentRun | null>(
    (best, r) => (!best || (r.slope_final_clean as number) > (best.slope_final_clean as number) ? r : best),
    null,
  );

  const seamRuns = experiments.runs.filter((r) => r.seams);
  const peakSeam = seamRuns.reduce<{ run: ExperimentRun; tagged: number; of: number } | null>((acc, r) => {
    const s = r.seams!;
    const top = Math.max(...s.tagged);
    return !acc || top / s.of > acc.tagged / acc.of ? { run: r, tagged: top, of: s.of } : acc;
  }, null);
  const zeroSeamRun = [...seamRuns].reverse().find((r) => r.seams!.tagged.every((t) => t === 0));

  return {
    completedSuites: verified.length,
    runsCount: experiments.runs.length,
    tracked: benches.length,
    domains: domainsInUse.size,
    byTier: TIERS.map((tier) => ({ tier, n: benches.filter((b) => tierOf(b.status) === tier).length })),
    bestClean,
    peakSeam,
    zeroSeamRun,
  };
}

/** The four monumental numbers on the home page and evidence page. */
export function computeImpact() {
  const k = computeKpis();
  const zero = k.zeroSeamRun;
  const heldOut = experiments.latency.filter((r) => r.role === "held_out" && r.g0_s > 0);
  const stress = heldOut.reduce<(typeof heldOut)[number] | null>(
    (a, r) => (!a || r.final_s / r.g0_s > a.final_s / a.g0_s ? r : a),
    null,
  );
  return {
    saturation: zero && zero.saturation_final_raw != null ? { run: zero, g0: zero.saturation_g0, final: zero.saturation_final_raw } : null,
    slope: k.bestClean,
    gate: zero ? { run: zero, seam: zero.seams ? `${Math.max(...zero.seams.tagged)}/${zero.seams.of}` : "—" } : null,
    stress,
    peakSeam: k.peakSeam,
  };
}
