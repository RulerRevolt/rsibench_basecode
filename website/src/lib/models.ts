import type { Benchmark, RunRecord } from "../data/types";
import { registry, tierOf } from "./data";
import type { DomainView } from "./domains";

/**
 * Model-first view of a run: how each tested model scored on the G0 seeds and on the
 * evolved set. Every number is pooled from `runs[].ladder_eval` and `runs[].held_out`
 * of the benchmark's headline run; nothing here is typed by hand.
 */

export type Role = "strong" | "weak" | "held_out";

export interface Score {
  passed: number;
  evaluated: number;
}

export interface ModelShift {
  key: string;
  name: string;
  role: Role;
  g0: Score | null;
  final: Score;
  /** Mean seconds per task, weighted by graded tasks when pooled. */
  g0Lat: number | null;
  finalLat: number | null;
}

/** Display names only; unknown models fall back to their id. */
const NAMES: Record<string, string> = {
  "gpt-6.2-sol": "GPT-6.2 Sol",
  "claude-opus-5-5": "Claude Opus 5.5",
  "kimi-k3.1-pro": "Kimi K3.1 Pro",
  "qwen4-max": "Qwen4 Max",
  "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
  "deepseek-v4-pro": "DeepSeek V4 Pro",
  "glm-5.3": "GLM 5.3",
  "gemini-4-neon": "Gemini 4 Neon",
  "qwen3.8-27b": "Qwen3.8 27B",
};

/** "codex/gpt-6.2-sol:high" → "gpt-6.2-sol": provider prefix and effort suffix dropped. */
export const modelKey = (id: string): string => id.replace(/^[\w.-]+\//, "").replace(/:[a-z]+$/i, "");
export const modelName = (id: string): string => NAMES[modelKey(id)] ?? modelKey(id);

export const rate = (s: Score | null | undefined): number | null => (s && s.evaluated > 0 ? s.passed / s.evaluated : null);

const ROLE_ORDER: Role[] = ["strong", "held_out", "weak"];

/** Strongest first: evolved pass rate, then G0 pass rate, then role, then name. */
export function sortShifts(xs: ModelShift[]): ModelShift[] {
  return [...xs].sort(
    (a, b) =>
      (rate(b.final) ?? -1) - (rate(a.final) ?? -1) ||
      (rate(b.g0) ?? -1) - (rate(a.g0) ?? -1) ||
      ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role) ||
      a.name.localeCompare(b.name),
  );
}

const toScore = (p: { passed: number | null; evaluated: number | null } | null | undefined): Score | null =>
  p && p.passed != null && p.evaluated != null && p.evaluated > 0 ? { passed: p.passed, evaluated: p.evaluated } : null;

export const headlineRun = (b: Benchmark): RunRecord | undefined =>
  b.runs.find((r) => r.run_id === b.metrics?.run_id) ?? b.runs[b.runs.length - 1];

export function runShifts(run: RunRecord | undefined): ModelShift[] {
  if (!run) return [];
  const out: ModelShift[] = [];
  for (const m of run.ladder_eval?.models ?? []) {
    const final = toScore(m.final);
    if (!final) continue;
    out.push({
      key: modelKey(m.model),
      name: modelName(m.model),
      role: m.tier === "strong" ? "strong" : "weak",
      g0: toScore(m.g0),
      final,
      g0Lat: m.latency_g0_s,
      finalLat: m.latency_final_s,
    });
  }
  for (const m of run.held_out?.models ?? []) {
    const final = toScore(m.final);
    if (!final || out.some((x) => x.key === modelKey(m.model))) continue;
    out.push({
      key: modelKey(m.model),
      name: modelName(m.model),
      role: "held_out",
      g0: toScore(m.g0),
      final,
      g0Lat: m.g0?.mean_latency_s ?? null,
      finalLat: m.final.mean_latency_s ?? null,
    });
  }
  return sortShifts(out);
}

export const benchShifts = (b: Benchmark): ModelShift[] => (tierOf(b.status) === "evaluated" ? runShifts(headlineRun(b)) : []);

const sumScores = (xs: Score[]): Score => ({
  passed: xs.reduce((a, s) => a + s.passed, 0),
  evaluated: xs.reduce((a, s) => a + s.evaluated, 0),
});

/** Weighted mean seconds per task; null unless every part reports a latency. */
function poolLatency(parts: { lat: number | null; n: number }[]): number | null {
  if (!parts.length || parts.some((p) => p.lat == null)) return null;
  const n = parts.reduce((a, p) => a + p.n, 0);
  return n ? parts.reduce((a, p) => a + (p.lat as number) * p.n, 0) / n : null;
}

/** Merge the same model across several benchmarks into one pooled row. */
export function poolShifts(lists: ModelShift[][]): ModelShift[] {
  const byKey = new Map<string, ModelShift[]>();
  for (const s of lists.flat()) byKey.set(s.key, [...(byKey.get(s.key) ?? []), s]);
  return sortShifts(
    [...byKey.values()].map((parts) => {
      const allG0 = parts.every((p) => p.g0);
      return {
        key: parts[0].key,
        name: parts[0].name,
        role: parts[0].role,
        g0: allG0 ? sumScores(parts.map((p) => p.g0!)) : null,
        final: sumScores(parts.map((p) => p.final)),
        g0Lat: allG0 ? poolLatency(parts.map((p) => ({ lat: p.g0Lat, n: p.g0!.evaluated }))) : null,
        finalLat: poolLatency(parts.map((p) => ({ lat: p.finalLat, n: p.final.evaluated }))),
      };
    }),
  );
}

export const dropOf = (s: ModelShift): number | null => {
  const a = rate(s.g0);
  const b = rate(s.final);
  return a == null || b == null ? null : a - b;
};

export const latencyRatio = (s: ModelShift | null | undefined): number | null =>
  s && s.g0Lat && s.finalLat != null ? s.finalLat / s.g0Lat : null;

/** The headline story of a set of models: who holds up, who falls furthest, on average. */
export function summarize(shifts: ModelShift[]) {
  const withG0 = shifts.filter((s) => s.g0);
  const strongest = shifts[0] ?? null;
  const largestDrop = withG0.reduce<ModelShift | null>((a, s) => (!a || (dropOf(s) ?? -2) > (dropOf(a) ?? -2) ? s : a), null);
  const tasks = shifts.map((s) => s.final.evaluated);
  return {
    count: shifts.length,
    inLoop: shifts.filter((s) => s.role !== "held_out").length,
    heldOut: shifts.filter((s) => s.role === "held_out").length,
    strongest,
    largestDrop,
    pooled: withG0.length ? { g0: sumScores(withG0.map((s) => s.g0!)), final: sumScores(withG0.map((s) => s.final)) } : null,
    tasksMin: tasks.length ? Math.min(...tasks) : 0,
    tasksMax: tasks.length ? Math.max(...tasks) : 0,
  };
}

/** Site-wide numbers for the impact strip, pooled over every evaluated benchmark. */
export function computeImpact() {
  const evaluated = registry.benchmarks.filter((b) => tierOf(b.status) === "evaluated" && b.metrics);
  const all = evaluated.map(benchShifts);
  const byRole = (role: Role) => all.flat().filter((s) => s.role === role && s.g0);
  const pooledRole = (role: Role) => {
    const xs = byRole(role);
    return xs.length ? { g0: sumScores(xs.map((s) => s.g0!)), final: sumScores(xs.map((s) => s.final)) } : null;
  };
  const weak = pooledRole("weak");
  const strong = pooledRole("strong");
  const strongModels = poolShifts(all.map((xs) => xs.filter((s) => s.role === "strong")));
  const frontier = strongModels.length === 1 ? strongModels[0] : null;
  const gate = evaluated.reduce((a, b) => ({ passes: a.passes + b.metrics!.gate_passes, candidates: a.candidates + b.metrics!.gate_candidates }), {
    passes: 0,
    candidates: 0,
  });
  return {
    benchmarks: evaluated.length,
    weak,
    gap:
      weak && strong
        ? { g0: (rate(strong.g0) ?? 0) - (rate(weak.g0) ?? 0), final: (rate(strong.final) ?? 0) - (rate(weak.final) ?? 0) }
        : null,
    gate: gate.candidates ? gate : null,
    frontier: frontier && latencyRatio(frontier) != null ? frontier : null,
  };
}

/** Signed percentage-point change, e.g. "−78 pp". */
export const ppDelta = (v: number | null): string => {
  if (v == null) return "—";
  const n = Math.round(v * 100);
  return n === 0 ? "±0 pp" : `${n > 0 ? "+" : "−"}${Math.abs(n)} pp`;
};

export const taskLabel = (min: number, max: number): string => (min === max ? String(max) : `${min}–${max}`);

/** A direction's models pooled over its evaluated benchmarks' headline runs. */
export function domainModels(d: DomainView) {
  const benches = d.benches.filter((b) => tierOf(b.status) === "evaluated" && b.metrics);
  const shifts = poolShifts(benches.map(benchShifts));
  const gens = [...new Set(benches.map((b) => headlineRun(b)?.generations).filter((g): g is number => g != null))];
  return {
    shifts,
    runs: [...new Set(benches.map((b) => b.metrics!.run_id))],
    gen: gens.length === 1 ? String(gens[0]) : gens.join("/"),
    tracks: benches.length,
    summary: summarize(shifts),
  };
}
