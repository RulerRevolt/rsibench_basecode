export type Lang = "en" | "zh";
export type Localized = Record<Lang, string>;

export type Status = "verified" | "pilot_ready" | "queued";
export type HarborKind = "native" | "adapter" | "v1";

export interface Domain {
  id: string;
  label: Localized;
}

export interface TrajectoryPoint {
  gen: number;
  saturation: number | null;
  slope: number | null;
  fitness: number | null;
  gate_passes?: number;
  gate_candidates?: number;
  gate_yield?: number | null;
}

export interface PassCount {
  passed: number | null;
  evaluated: number | null;
  pass_rate?: number | null;
  errors?: number;
  mean_latency_s?: number | null;
}

export interface LadderModel {
  model: string;
  tier: string | null;
  g0: PassCount;
  final: PassCount;
  latency_g0_s: number | null;
  latency_final_s: number | null;
  latency_ratio: number | null;
}

export interface HeldOutModel {
  model: string;
  g0?: PassCount;
  final: PassCount;
  latency_ratio?: number | null;
}

export interface LatencyShift {
  model: string;
  role: "held_out" | "in_loop_strong";
  g0_s: number | null;
  final_s: number | null;
  ratio: number | null;
}

export interface Headline {
  saturation_g0: number | null;
  saturation_final: number | null;
  slope_g0: number | null;
  slope_final: number | null;
  slope_lift: number | null;
  gate_yield: number | null;
  gate_passes: number;
  gate_candidates: number;
  latency: LatencyShift | null;
}

export interface RunRecord {
  run_id: string;
  format: "v1-runner" | "harbor";
  arm: string;
  track: string | null;
  generations: number;
  source: { summary: string; held_out?: string; audit?: string };
  trajectory: TrajectoryPoint[];
  gate: { passes: number; candidates: number; yield: number | null };
  ladder: { weak: string[]; strong: string[] };
  goodhart_cascade_rate: number | null;
  ladder_eval: { files: string[]; models: LadderModel[] } | null;
  held_out: { stage: string; models: HeldOutModel[] } | null;
  audit: Record<string, string | number | null> | null;
  synced_at: string;
  headline: Headline;
}

export interface Pilot {
  seeds: number;
  gate_passed: number;
  stages: string;
  backend: string;
  checked: string;
}

export interface Benchmark {
  id: string;
  name: string;
  domain: string;
  status: Status;
  harbor: HarborKind;
  upstream: { source: string; size: string | null; tag: string | null };
  verifier: Localized;
  anti_goodhart: Localized & { state: "zero_seam" | "coupled_gate" | "planned" };
  note: Localized;
  pilot: Pilot | null;
  metrics: (Headline & { run_id: string }) | null;
  runs: RunRecord[];
}

export interface BenchmarkFile {
  schema_version: number;
  updated: string;
  domains: Domain[];
  benchmarks: Benchmark[];
}

export interface ExperimentRun {
  id: string;
  role: Localized;
  title: Localized;
  scope: string;
  evolver: string;
  ladder: { weak: string[]; strong: string[] };
  held_out: string[];
  tokens: number;
  requests: number;
  gate: { passes: number; candidates: number };
  slope_g0: number | null;
  slope_final_raw: number | null;
  slope_final_clean: number | null;
  saturation_g0: number | null;
  saturation_final_raw: number | null;
  seams: { label: string; gens: number[]; tagged: number[]; of: number } | null;
  headline: Localized;
  caveat: Localized;
  sources: string[];
}

export interface SeriesValues {
  slope: (number | null)[];
  saturation: (number | null)[];
  fitness: (number | null)[];
  gate?: (string | null)[];
}

export interface LatencyRow {
  run: string;
  model: string;
  role: "held_out" | "in_loop_strong";
  from: string;
  to: string;
  g0_s: number;
  final_s: number;
}

export interface Law {
  n: number;
  run: string;
  title: Localized;
  body: Localized;
}

export interface ExperimentFile {
  schema_version: number;
  updated: string;
  runs: ExperimentRun[];
  exp_v1_trajectory: {
    gens: number[];
    raw: { rsi: SeriesValues; static: SeriesValues };
    clean: { rsi: SeriesValues; static: SeriesValues };
    g3_ladder: {
      rsi_raw: Record<string, number>;
      static_raw: Record<string, number>;
      rsi_clean_sorted: number[];
    };
  };
  latency: LatencyRow[];
  laws: Law[];
}
