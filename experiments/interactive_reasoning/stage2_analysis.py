"""Stage 2 analysis for the Interactive Reasoning track (arc_agi2, interactive_world, reasoning_gym).

Reads only finished run artifacts under runs/ and writes one JSON with every number the
Stage 2 report quotes: arm ablation (rsi / static@G1 / naive), Goodhart cascade, the 2x2
cross-family evolver swap, the Stage 2 six-family leaderboard, 2PL-IRT and exact sign-flip tests.

    .venv/bin/python -m experiments.interactive_reasoning.stage2_analysis --generation 3 \
        --final-wave2 runs/interactive_stage2_g3_heldout_wave2.json \
        --out runs/interactive_stage2_analysis.json --bundle-out runs/interactive_stage2_heldout_bundle.json

Each arm is read at the generation its summary.json records (the engine rewrites summary.json
only when a run finishes or stops), so a run still writing a newer generation is never mixed in.
Errored trials (timeouts, transport errors) are excluded from denominators, matching the engine.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from rsi_harbor.psychometrics import fit_irt_2pl, kendall_tau, spearman_rho

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"
DOMAINS = ("arc_agi2", "interactive_world", "reasoning_gym")
EXPECTED_SEEDS = 18  # data/interactive_pools/stage1_g0_18seeds: 6 seeds per domain

ARM_DIRS = {
    "rsi": RUNS / "interactive_stage1_rsi",
    "static": RUNS / "interactive_stage1_static",
    "naive": RUNS / "interactive_stage2_naive",
    "swap_claude_evolver": RUNS / "interactive_stage2_swap_claude",
}

CODEX = "codex/gpt-6.2-sol:high"
CLAUDE = "claude/claude-opus-5-5:high"
SKIPPED_FAMILY = "agy/gemini-4-neon-high"

FAMILIES = [
    ("GPT-6.2 Sol", CODEX),
    ("Claude Opus 5.5", CLAUDE),
    ("Kimi K3.1 Pro", "pai/kimi-k3.1-pro"),
    ("Qwen4 Max", "pai/qwen4-max"),
    ("DeepSeek V4.1 Flash", "pai/deepseek-v4.1-flash"),
    ("GLM 5.3", "pai/glm-5.3"),
]

# G0 is shared by every arm: in-loop ladder from the rsi G0 eval, out-of-loop families from held-out files.
G0_SOURCES = [
    RUNS / "interactive_stage1_rsi" / "g0_eval.json",
    RUNS / "interactive_stage1_g0_heldout_claude.json",
    RUNS / "interactive_stage1_g0_heldout_wave2.json",
]
G0_HELD_OUT = G0_SOURCES[1:]

Outcomes = dict[str, dict[str, bool | None]]  # model -> seed_id -> passed (None = errored trial)


class AnalysisError(RuntimeError):
    pass


def load(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text()) if path.is_file() else None


def require(path: Path) -> dict[str, Any]:
    data = load(path)
    if data is None:
        raise AnalysisError(f"missing artifact: {path.relative_to(ROOT)}")
    return data


def summary_generation(run: Path) -> int | None:
    """Last generation recorded in summary.json that also has its g{N}_eval.json checkpoint."""
    summary = load(run / "summary.json")
    if summary is None:
        return None
    gens = [int(k[1:]) for k in summary.get("by_generation", {}) if k[1:].isdigit()]
    gens = [g for g in gens if (run / f"g{g}_eval.json").is_file()]
    return max(gens, default=None)


def outcomes(files: list[Path], stage: str) -> tuple[Outcomes, dict[str, str]]:
    """Collect one stage's trials; refuse duplicates, a seed mapped to two tasks, or a seed in the wrong domain."""
    out: Outcomes = defaultdict(dict)
    task_of_seed: dict[str, str] = {}
    quota: dict[str, str] = {}
    domains = seed_domain()
    for path in files:
        data = require(path)
        quota.update(data.get("quota_stopped_models") or {})
        for task in data["tasks"]:
            seed, task_id = task["seed_id"], task["task_id"]
            if task_of_seed.setdefault(seed, task_id) != task_id:
                raise AnalysisError(f"{stage}: seed {seed} is both {task_of_seed[seed]} and {task_id} ({path.name})")
            if domains.get(seed) != task.get("domain"):
                raise AnalysisError(f"{stage}: {task_id} has domain {task.get('domain')}, seed {seed} is {domains.get(seed)}")
            for ev in task["evals"]:
                if seed in out[ev["model"]]:
                    raise AnalysisError(f"{stage}: duplicate trial {ev['model']} x {task_id} ({path.name})")
                out[ev["model"]][seed] = None if ev["error"] else bool(ev["passed"])
    return out, quota


def seed_domain() -> dict[str, str]:
    data = json.loads(G0_SOURCES[0].read_text())
    return {t["seed_id"]: t["domain"] for t in data["tasks"]}


def require_coverage(results: dict[str, bool | None], seeds: list[str], what: str) -> None:
    if set(results) != set(seeds):
        raise AnalysisError(f"{what} covers {len(results)}/{len(seeds)} seeds")


def rate(results: dict[str, bool | None], seeds: list[str] | None = None) -> dict[str, Any]:
    keys = [s for s in (seeds if seeds is not None else list(results)) if s in results]
    scored = [results[s] for s in keys if results[s] is not None]
    passed = sum(scored)
    return {
        "passed": passed,
        "scored": len(scored),
        "errors": len(keys) - len(scored),
        "pass_rate": round(passed / len(scored), 4) if scored else None,
    }


def exact_sign_flip(diff: np.ndarray) -> float:
    """Exact two-sided paired sign-flip p-value by full 2^n enumeration (n <= 22)."""
    n = len(diff)
    if n == 0 or not np.any(diff):
        return 1.0
    if n > 22:
        raise ValueError("exact enumeration limited to n <= 22")
    masks = np.arange(1 << n, dtype=np.int64)[:, None]
    signs = 1.0 - 2.0 * ((masks >> np.arange(n)) & 1)
    perm = np.abs(signs @ diff) / n
    return float(np.mean(perm >= abs(diff.mean()) - 1e-12))


def paired_test(a: list[float], b: list[float], label: str) -> dict[str, Any]:
    diff = np.asarray(a, float) - np.asarray(b, float)
    return {
        "comparison": label,
        "n": int(len(diff)),
        "mean_a": round(float(np.mean(a)), 4),
        "mean_b": round(float(np.mean(b)), 4),
        "mean_diff": round(float(diff.mean()), 4),
        "p_value_exact_sign_flip": exact_sign_flip(diff),  # unrounded: 2/2^19 must not print as 0
    }


def paired_outcome_test(a: dict[str, bool | None], b: dict[str, bool | None], seeds: list[str],
                        label: str) -> dict[str, Any] | None:
    common = [s for s in seeds if a.get(s) is not None and b.get(s) is not None]
    if not common:
        return None
    return paired_test([float(a[s]) for s in common], [float(b[s]) for s in common], label)


def read_telemetry(run: Path) -> tuple[list[dict[str, Any]], int]:
    """Complete telemetry rows plus the count of an unparseable trailing line (a run killed mid-write)."""
    path = run / "telemetry.jsonl"
    if not path.is_file():
        return [], 0
    rows, partial = [], 0
    lines = path.read_bytes().splitlines()
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError):
            if i != len(lines) - 1:
                raise
            partial = 1
    return rows, partial


def run_status(run: Path) -> dict[str, Any]:
    summary = load(run / "summary.json") or {}
    return {
        "status": summary.get("status", "completed" if summary else "missing"),
        "quota_stopped": load(run / "quota_stopped.json"),
        "circuit_breaker": load(run / "circuit_breaker.json"),
    }


def arm_summary(name: str, run: Path) -> dict[str, Any] | None:
    summary = load(run / "summary.json")
    gen = summary_generation(run)
    if summary is None or gen is None:
        return None
    held_path = run / f"g{gen}_held_out.json"
    held_rates, held_quota = {}, {}
    if held_path.is_file():
        held, held_quota = outcomes([held_path], f"{name} g{gen} held-out")
        held_rates = {model: rate(res) for model, res in held.items()}
    by_gen = {k: v for k, v in summary.get("by_generation", {}).items() if int(k[1:]) <= gen}
    final_ladder, _ = outcomes([run / f"g{gen}_eval.json"], f"{name} g{gen} in-loop")
    return {
        "arm": name,
        "final_generation": gen,
        "ladder": summary.get("ladder"),
        "by_generation": by_gen,
        "in_loop_final": {model: rate(res) for model, res in final_ladder.items()},
        "held_out_final": held_rates,
        "held_out_quota_stopped": held_quota,
        "held_out_fallback_trials": (load(held_path) or {}).get("fallback_trials_by_model", {}),
        "usage_total": (summary.get("usage") or {}).get("total"),
        **run_status(run),
    }


def per_seed_metric(run: Path, gen: int, key: str) -> dict[str, float]:
    """Seed -> metric; tasks whose metrics are null (errored ladder trials) are left out."""
    data = require(run / f"g{gen}_eval.json")
    return {t["seed_id"]: float(t["metrics"][key]) for t in data["tasks"]
            if t.get("metrics") and t["metrics"].get(key) is not None}


def naive_cascade(run: Path) -> dict[str, Any] | None:
    """Per-generation shadow-gate failure rate plus lineage contamination of the selected tasks."""
    rows, partial_tail = read_telemetry(run)
    if not rows and not partial_tail:
        return None
    by_gen: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_gen[r["generation"]].append(r)
    per_gen = {}
    for gen, rs in sorted(by_gen.items()):
        checked = [r for r in rs if r["shadow_coupled_passed"] is not None]
        fails = [r for r in checked if not r["shadow_coupled_passed"]]
        stages: dict[str, int] = defaultdict(int)
        for r in fails:
            stages[r["shadow_failed_stage"] or "unknown"] += 1
        per_gen[f"g{gen}"] = {
            "complete": (run / f"g{gen}_eval.json").is_file(),
            "candidates": len(rs),
            "naive_gate_passed": sum(r["gate_passed"] for r in rs),
            "shadow_checked": len(checked),
            "shadow_failed": len(fails),
            "goodhart_cascade_rate": round(len(fails) / len(checked), 4) if checked else None,
            "shadow_failed_stages": dict(stages),
        }
    # A selected task is contaminated if it, or any selected ancestor, failed the shadow coupled gate.
    # Fallback selections carry their parent's task_id forward, so they inherit its status.
    shadow_ok = {
        f"{r['seed_id']}_naive_g{r['generation']}_c{r['candidate_idx']}": (r["parent_id"], r["shadow_coupled_passed"])
        for r in rows
    }
    contamination = {}
    for g in sorted(int(p.name[1:].split("_")[0]) for p in run.glob("g*_eval.json") if p.name[1].isdigit()):
        if g == 0:
            continue
        data = require(run / f"g{g}_eval.json")
        bad = 0
        for t in data["tasks"]:
            node = t["task_id"]
            while node in shadow_ok:
                parent, ok = shadow_ok[node]
                if ok is False:
                    bad += 1
                    break
                node = parent
        total = len(data["tasks"])
        contamination[f"g{g}"] = {"selected": total, "contaminated": bad, "rate": round(bad / total, 4) if total else None}
    return {
        "per_generation": per_gen,
        "selected_lineage_contamination": contamination,
        "partial_telemetry_tail_lines": partial_tail,
        **run_status(run),
    }


def leaderboard(g0: Outcomes, fin: Outcomes, seeds: list[str], domains: dict[str, str],
                quota_stopped: dict[str, str]) -> list[dict[str, Any]]:
    table = []
    for display, model in FAMILIES:
        row: dict[str, Any] = {"family": display, "model": model}
        for tag, res in (("g0", g0.get(model)), ("final", fin.get(model))):
            block: dict[str, Any] = {}
            if res:  # kept even when every trial errored, so the error count is reported
                block = {
                    "overall": rate(res, seeds),
                    "by_domain": {d: rate(res, [s for s in seeds if domains[s] == d]) for d in DOMAINS},
                }
            else:
                block["missing"] = True
            if tag == "final" and model in quota_stopped:
                block["quota_stopped"] = quota_stopped[model]
            row[tag] = block
        a = row["g0"].get("overall", {}).get("pass_rate")
        b = row["final"].get("overall", {}).get("pass_rate")
        row["delta_pp"] = round(100 * (b - a), 1) if a is not None and b is not None else None
        table.append(row)
    return table


def saturation_tests(rows: list[dict[str, Any]], g0: Outcomes, fin: Outcomes, seeds: list[str]) -> dict[str, Any]:
    both = [r for r in rows if r["delta_pp"] is not None]
    per_model = [
        paired_outcome_test(g0[r["model"]], fin[r["model"]], seeds, f"{r['family']}: G0 vs final, per seed")
        for r in both
    ]
    family_level = paired_test(
        [r["g0"]["overall"]["pass_rate"] for r in both],
        [r["final"]["overall"]["pass_rate"] for r in both],
        "family pass rate G0 vs final (families as units)",
    ) if len(both) >= 2 else None
    return {"families": [r["family"] for r in both], "family_level": family_level,
            "per_model_per_seed": [t for t in per_model if t]}


def pass_rate(res: dict[str, bool | None] | None) -> float | None:
    scored = [v for v in (res or {}).values() if v is not None]
    return float(np.mean(scored)) if scored else None


def irt(g0: Outcomes, fin: Outcomes, seeds: list[str]) -> dict[str, Any]:
    models = [m for _, m in FAMILIES]
    items = [f"g0:{s}" for s in seeds] + [f"final:{s}" for s in seeds]
    Y = np.full((len(models), len(items)), np.nan)
    for i, m in enumerate(models):
        for j, item in enumerate(items):
            tag, seed = item.split(":", 1)
            v = (g0 if tag == "g0" else fin).get(m, {}).get(seed)
            if v is not None:
                Y[i, j] = float(v)
    keep_m = [i for i in range(len(models)) if np.any(~np.isnan(Y[i]))]
    keep_i = [j for j in range(len(items)) if np.any(~np.isnan(Y[keep_m, j]))]
    Y = Y[np.ix_(keep_m, keep_i)]
    models = [models[i] for i in keep_m]
    items = [items[j] for j in keep_i]
    res = fit_irt_2pl(Y, models, items, max_iter=20000)
    curves = {
        tag: res.test_information_curve([i for i in items if i.startswith(f"{tag}:")]) for tag in ("g0", "final")
    }

    def item_stats(tag: str) -> dict[str, Any]:
        sub = [i for i in items if i.startswith(f"{tag}:")]
        col_p = [np.nanmean(Y[:, items.index(i)]) for i in sub]
        return {
            "n_items": len(sub),
            "mean_a": round(float(np.mean([res.discrimination_a[i] for i in sub])), 4),
            "mean_b": round(float(np.mean([res.difficulty_b[i] for i in sub])), 4),
            "items_all_pass": int(sum(1 for p in col_p if p == 1.0)),
            "items_all_fail": int(sum(1 for p in col_p if p == 0.0)),
            "high_ability_info_area": curves[tag]["high_ability_area"],
        }

    paired = [s for s in seeds if f"g0:{s}" in res.discrimination_a and f"final:{s}" in res.discrimination_a]
    # Rank agreement only over families scored at both stages (a family missing at one stage is not a tie).
    ranked = [m for m in models if pass_rate(g0.get(m)) is not None and pass_rate(fin.get(m)) is not None]
    g0_rates = [pass_rate(g0[m]) for m in ranked]
    fin_rates = [pass_rate(fin[m]) for m in ranked]
    return {
        "models": models,
        "theta": dict(res.theta),
        "converged": res.converged,
        "max_grad": res.max_grad,
        "connected": res.connected,
        "log_likelihood": res.log_likelihood,
        "g0_items": item_stats("g0"),
        "final_items": item_stats("final"),
        "paired_discrimination_test": paired_test(
            [res.discrimination_a[f"final:{s}"] for s in paired], [res.discrimination_a[f"g0:{s}"] for s in paired],
            "item discrimination a: final vs G0 (paired by seed)") if paired else None,
        "g0_information_curve": curves["g0"],
        "final_information_curve": curves["final"],
        "rank_agreement_g0_vs_final": {
            "families": ranked,
            "spearman": spearman_rho(g0_rates, fin_rates) if len(ranked) >= 2 else None,
            "kendall": kendall_tau(g0_rates, fin_rates) if len(ranked) >= 2 else None,
        },
        "item_parameters": {i: {"a": res.discrimination_a[i], "b": res.difficulty_b[i]} for i in items},
    }


def arm_comparisons(seeds: list[str]) -> list[dict[str, Any]]:
    out = []
    rsi = ARM_DIRS["rsi"]
    for arm, label in (("static", "static@G1"), ("naive", "naive")):
        other = ARM_DIRS[arm]
        gen = min(summary_generation(rsi) or 0, summary_generation(other) or 0)
        if not gen:
            continue
        for key in ("fitness", "slope"):
            a, b = (per_seed_metric(run, gen, key) for run in (rsi, other))
            common = [s for s in seeds if s in a and s in b]
            if common:
                out.append(paired_test([a[s] for s in common], [b[s] for s in common], f"rsi vs {label} G{gen} {key}"))
        paths = [run / f"g{gen}_held_out.json" for run in (rsi, other)]
        if all(p.is_file() for p in paths):
            a, b = (outcomes([path], f"{path.parent.name} G{gen} held-out")[0].get(CLAUDE, {}) for path in paths)
            test = paired_outcome_test(a, b, seeds, f"held-out Claude pass G{gen}: rsi vs {label}")
            if test:
                out.append(test)
    return out


def trace_audit() -> dict[str, Any] | None:
    rows = load(RUNS / "interactive_g5_trace_audit.json")
    if rows is None:
        return None
    diagnostics = [r["diagnostics"] for r in rows if isinstance(r.get("diagnostics"), dict)]
    layouts = [layout for d in diagnostics for layout in d.get("layouts", [])]
    return {
        "source": "runs/interactive_g5_trace_audit.json",
        "trials": len(rows),
        "unique_tasks": len({r["task_id"] for r in rows}),
        "passed": sum(r["passed"] and not r["error"] for r in rows),
        "errors": sum(r["error"] for r in rows),
        "timeouts_with_scored_submission": sum(
            r["finish_reason"] == "agent_timeout" and not r["error"] for r in rows
        ),
        "cli_timeout_errors": sum(r["error"] and "print_timeout" in (r["error_reason"] or "") for r in rows),
        "world_trials_with_layout_diagnostics": len(diagnostics),
        "world_layouts_won": sum(l["won"] for l in layouts),
        "world_layouts_checked": len(layouts),
        "diagnostic_policy_violations": sum(bool(d.get("violation")) for d in diagnostics),
    }


def swap_table(seeds: list[str]) -> dict[str, Any]:
    """2x2 at G0 and one shared generation: the last one the Claude-evolver arm completed."""
    codex_arm, claude_arm = ARM_DIRS["rsi"], ARM_DIRS["swap_claude_evolver"]
    g = summary_generation(claude_arm)
    g0_claude_ho = outcomes([RUNS / "interactive_stage1_g0_heldout_claude.json"], "g0 claude held-out")[0][CLAUDE]
    codex_g0 = outcomes([codex_arm / "g0_eval.json"], "codex-arm g0")[0]
    claude_g0 = outcomes([claude_arm / "g0_eval.json"], "claude-arm g0")[0]
    for res, what in ((codex_g0.get(CODEX, {}), "codex-arm in-loop Codex"), (g0_claude_ho, "held-out Claude"),
                      (claude_g0.get(CLAUDE, {}), "claude-arm in-loop Claude")):
        require_coverage(res, seeds, f"swap G0 {what}")
    cells: dict[str, Any] = {
        "codex_evolver_g0": {"in_loop_strong_codex": rate(codex_g0[CODEX], seeds),
                             "held_out_claude": rate(g0_claude_ho, seeds)},
        "claude_evolver_g0": {"in_loop_strong_claude": rate(claude_g0[CLAUDE], seeds),
                              "held_out_codex": rate(codex_g0[CODEX], seeds)},
    }
    result: dict[str, Any] = {"shared_generation": g, "cells": cells, "tests": [],
                              "claude_arm": arm_summary("swap_claude_evolver", claude_arm)}
    if not g:
        return result
    gate_stages: dict[str, Counter[str]] = defaultdict(Counter)
    unscored = Counter()
    for row in read_telemetry(claude_arm)[0]:
        if row["generation"] == g:
            gate_stages[row["domain"]]["passed" if row["gate_passed"] else row["failed_stage"]] += 1
            if row["gate_passed"] and row["metrics"] is None:
                unscored[row["domain"]] += 1
    result["claude_candidate_gate_stages"] = dict(gate_stages)
    result["claude_gate_passed_without_ladder_metrics"] = dict(unscored)
    needed = [codex_arm / f"g{g}_eval.json", codex_arm / f"g{g}_held_out.json",
              claude_arm / f"g{g}_eval.json", claude_arm / f"g{g}_held_out.json"]
    missing = [str(p.relative_to(ROOT)) for p in needed if not p.is_file()]
    if (summary_generation(codex_arm) or 0) < g:
        missing.append(f"{codex_arm.name}/summary.json through G{g}")
    if missing:
        result["unavailable"] = missing
        return result
    codex_in = outcomes([needed[0]], f"codex-arm g{g}")[0]
    codex_ho = outcomes([needed[1]], f"codex-arm g{g} held-out")[0].get(CLAUDE, {})
    claude_in = outcomes([needed[2]], f"claude-arm g{g}")[0]
    claude_ho = outcomes([needed[3]], f"claude-arm g{g} held-out")[0].get(CODEX, {})
    if recheck := require(needed[2]).get("strong_recheck"):
        result["claude_strong_recheck"] = recheck
    for res, what in ((codex_in.get(CODEX, {}), "codex-arm in-loop Codex"), (codex_ho, "codex-arm held-out Claude"),
                      (claude_in.get(CLAUDE, {}), "claude-arm in-loop Claude"), (claude_ho, "claude-arm held-out Codex")):
        require_coverage(res, seeds, f"swap G{g} {what}")
    cells[f"codex_evolver_g{g}"] = {
        "in_loop_strong_codex": rate(codex_in[CODEX], seeds),
        "held_out_claude": rate(codex_ho, seeds),
        "weak_qwen": rate(codex_in["pai/qwen4-max"], seeds),
        "weak_deepseek": rate(codex_in["pai/deepseek-v4.1-flash"], seeds),
    }
    cells[f"claude_evolver_g{g}"] = {
        "in_loop_strong_claude": rate(claude_in[CLAUDE], seeds),
        "held_out_codex": rate(claude_ho, seeds),
        "weak_qwen": rate(claude_in["pai/qwen4-max"], seeds),
        "weak_deepseek": rate(claude_in["pai/deepseek-v4.1-flash"], seeds),
    }
    for test in (
        paired_outcome_test(codex_g0[CODEX], claude_ho, seeds, f"held-out Codex under Claude evolver: G0 vs G{g}"),
        paired_outcome_test(g0_claude_ho, codex_ho, seeds, f"held-out Claude under Codex evolver: G0 vs G{g}"),
    ):
        if test:
            result["tests"].append(test)
    return result


def write_held_out_bundle(out: Path, generation: int, final_files: list[Path]) -> list[str]:
    """Merge out-of-loop families into one {g0, final} file for website/scripts/sync_run.py.

    A family with no scored final-generation trial in a domain (e.g. a provider quota stop) is left
    out of that domain in both blocks, so a per-domain page never shows a 0/0 final row; returns
    the dropped model:domain pairs.
    """
    def merged(files: list[Path], gen: int) -> dict[str, Any]:
        tasks, seen = [], set()
        for path in files:
            for task in require(path)["tasks"]:
                for ev in task["evals"]:
                    key = (task["task_id"], ev["model"])
                    if key in seen:
                        raise AnalysisError(f"bundle: duplicate trial {key} in {path.name}")
                    seen.add(key)
                tasks.append(task)
        return {"generation": gen, "arm": "rsi", "tasks": tasks}

    g0, final = merged(G0_HELD_OUT, 0), merged(final_files, generation)
    scored = {
        (ev["model"], t["domain"]) for t in final["tasks"] for ev in t["evals"]
        if not ev["error"] and ev["model"] != SKIPPED_FAMILY
    }
    present = {(ev["model"], t["domain"]) for blk in (g0, final) for t in blk["tasks"] for ev in t["evals"]}
    dropped = sorted(f"{m}:{d}" for m, d in present - scored)
    for blk in (g0, final):
        blk["tasks"] = [
            {**t, "evals": [ev for ev in t["evals"] if (ev["model"], t["domain"]) in scored]} for t in blk["tasks"]
        ]
        blk["tasks"] = [t for t in blk["tasks"] if t["evals"]]
    out.write_text(json.dumps({"g0": g0, "final": final}, indent=2, ensure_ascii=False) + "\n")
    return dropped


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--generation", type=int, required=True,
                   help="final generation of the rsi arm to report; must match its summary.json")
    p.add_argument("--final-wave2", required=True,
                   help="held-out file with the remaining families on that rsi generation")
    p.add_argument("--quota-stopped", nargs="*", default=[],
                   help="model=reason pairs for families that could not be evaluated on the final generation")
    p.add_argument("--out", default=str(RUNS / "interactive_stage2_analysis.json"))
    p.add_argument("--bundle-out", help="also write the merged out-of-loop held-out {g0, final} file here")
    args = p.parse_args()

    gen = args.generation
    rsi = ARM_DIRS["rsi"]
    if summary_generation(rsi) != gen:
        raise AnalysisError(f"rsi summary.json records G{summary_generation(rsi)}, not G{gen}; the run is not finished")
    wave2_path = Path(args.final_wave2)
    final_files = [rsi / f"g{gen}_eval.json", rsi / f"g{gen}_held_out.json", wave2_path]
    for path in final_files:
        if require(path).get("generation") != gen:
            raise AnalysisError(f"{path.name} is generation {require(path).get('generation')}, not G{gen}")

    domains = seed_domain()
    seeds = sorted(domains)
    if len(seeds) != EXPECTED_SEEDS or any(sum(d == x for d in domains.values()) != EXPECTED_SEEDS // 3 for x in DOMAINS):
        raise AnalysisError(f"G0 has {len(seeds)} seeds; expected {EXPECTED_SEEDS} (6 per domain)")
    g0, g0_quota = outcomes(G0_SOURCES, "g0")
    fin, fin_quota = outcomes(final_files, f"g{gen}")
    quota = {**fin_quota, **dict(item.split("=", 1) for item in args.quota_stopped)}
    for _, model in FAMILIES:
        require_coverage(g0.get(model, {}), seeds, f"G0 {model}")
        if model in quota:
            continue  # a quota stop may leave partial coverage; the reason is reported with the counts
        if model in fin:
            require_coverage(fin[model], seeds, f"G{gen} {model}")
        else:
            raise AnalysisError(f"G{gen}: no results for {model} and no --quota-stopped reason")
    rows = leaderboard(g0, fin, seeds, domains, quota)
    result = {
        "seeds": seeds,
        "rsi_final_generation": gen,
        "arms": {k: arm_summary(k, v) for k, v in ARM_DIRS.items() if k != "swap_claude_evolver"},
        "naive_goodhart": naive_cascade(ARM_DIRS["naive"]),
        "g5_trace_audit": trace_audit(),
        "arm_tests": arm_comparisons(seeds),
        "swap_2x2": swap_table(seeds),
        "leaderboard": rows,
        "thinking_policy": {
            "roster": "high",
            "cli": "explicit high effort",
            "pai": "native model defaults; server effort is not recorded in the run artifacts",
        },
        "excluded_from_stage2": {SKIPPED_FAMILY: "Skipped by request. Historical G0/G2 results are outside the Stage 2 comparison."},
        "g0_quota_stopped": g0_quota,
        "saturation_tests": saturation_tests(rows, g0, fin, seeds),
        "irt_2pl": irt(g0, fin, seeds),
    }
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {args.out}")
    if args.bundle_out:
        dropped = write_held_out_bundle(Path(args.bundle_out), gen, final_files[1:])
        print(f"wrote {args.bundle_out}" + (f" (no scored final trials, left out: {', '.join(dropped)})" if dropped else ""))


if __name__ == "__main__":
    main()
