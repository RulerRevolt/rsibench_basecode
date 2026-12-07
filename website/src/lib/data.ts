import benchmarksJson from "../data/benchmarks.json";
import experimentsJson from "../data/experiments.json";
import type { BenchmarkFile, ExperimentFile, ExperimentRun, Status } from "../data/types";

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

export const shortModel = (m: string): string => m.replace(/^(?:codex|gemini|claude|pai)\//, "");
