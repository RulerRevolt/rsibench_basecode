#!/usr/bin/env python3
"""Publish one RSI-Bench run into the website's single source of truth.

Reads a run's ``summary.json`` (either the v1 ``src.runner`` format or the
``rsi_harbor`` format), optionally a held-out eval file and a scored blind
audit, then atomically upserts the result into ``website/src/data/benchmarks.json``.

Typical use (from the repository root)::

    python3 website/scripts/sync_run.py \\
        --id bird-sql \\
        --summary runs/bird_sql/exp_rsi_s42/summary.json \\
        --held-out runs/bird_sql/exp_rsi_s42/g3_held_out.json \\
        --held-out-g0 runs/bird_sql/exp_rsi_s42/g0_held_out.json \\
        --audit runs/bird_sql/audit_pack/audit_scores.json

``--held-out-g0`` (or a combined ``{"g0": {"tasks": [...]}, "final": {"tasks": [...]}}``
held-out file) adds the held-out G0 baseline and latency ratio. Metadata flags
(``--name``, ``--upstream-*``, ``--verifier-*``, ``--note-*``) update an existing
entry in place, and ``--pilot-json`` writes its ``pilot`` block.

Every number written comes from the files passed in; nothing is estimated.
Use ``--dry-run`` to print the resulting diff without touching the file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import importlib.util
import json
import os
import re
import statistics
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = REPO_ROOT / "src" / "data" / "benchmarks.json"
VALID_STATUSES = ("verified", "pilot_ready", "queued")
NEW_ENTRY_STATUS = "pilot_ready"
BENCHMARK_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
# Fields of the website's `Pilot` type (website/src/data/types.ts) and their JSON types.
PILOT_FIELDS = {"seeds": int, "gate_passed": int, "stages": str, "backend": str, "checked": str}


class SyncError(Exception):
    """A user-facing error: bad input file, unknown id, unsupported option."""


# --------------------------------------------------------------------------- io


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SyncError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SyncError(f"invalid JSON in {path}: {exc}") from exc


def dump_json(data: Any) -> str:
    try:
        return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    except ValueError as exc:
        raise SyncError(f"refusing to publish a non-finite number (NaN/Infinity): {exc}") from exc


def validation_errors(text: str) -> list[str]:
    """Run website/scripts/validate_data.py's benchmark checks on the would-be file contents."""
    spec = importlib.util.spec_from_file_location("rsi_site_validate_data", Path(__file__).with_name("validate_data.py"))
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    with tempfile.TemporaryDirectory(prefix="rsi_sync_validate_") as tmp:
        candidate = Path(tmp) / "benchmarks.json"
        candidate.write_text(text, encoding="utf-8")
        return validator.validate_benchmarks(candidate)


def atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def display_path(raw: str) -> str:
    """Repo-relative path for the public JSON; never leak a local absolute path."""
    path = Path(raw).resolve()
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return "/".join(path.parts[-3:])


def rnd(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(float(value), digits)


# ------------------------------------------------------------------ summaries


def detect_format(summary: dict[str, Any]) -> str:
    if "arms" in summary and "g0" in summary:
        return "v1-runner"
    if "by_generation" in summary:
        return "harbor"
    raise SyncError("unrecognised summary.json: expected v1 runner keys (g0, arms) or rsi_harbor keys (by_generation)")


def gen_point(gen: int, block: dict[str, Any], slope_key: str) -> dict[str, Any]:
    return {
        "gen": gen,
        "saturation": rnd(block.get("saturation_rate")),
        "slope": rnd(block.get(slope_key)),
        "fitness": rnd(block.get("mean_fitness")),
    }


def _lineage(g0: dict[str, Any], final: dict[str, Any]) -> dict[str, int] | None:
    """Seed count and how many seeds' final-generation task is a gate-passing evolved child."""
    seeds, tasks, fallbacks = g0.get("tasks"), final.get("tasks"), final.get("fallbacks")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (seeds, tasks, fallbacks)):
        return None
    return {"seeds": seeds, "evolved_final": max(0, min(seeds, tasks - fallbacks))}


def parse_v1(summary: dict[str, Any], arm: str, track: str | None) -> dict[str, Any]:
    arms = summary["arms"]
    if arm not in arms:
        raise SyncError(f"arm '{arm}' not in summary (available: {', '.join(arms)})")

    def pick(block: dict[str, Any]) -> dict[str, Any]:
        if track is None:
            return block
        by_track = block.get("by_track") or {}
        if track not in by_track:
            raise SyncError(f"track '{track}' not in summary (available: {', '.join(by_track)})")
        return by_track[track]

    trajectory = [gen_point(0, pick(summary["g0"]), "mean_discrimination_slope")]
    passes = candidates = 0
    for gen in arms[arm]["generations"]:
        point = gen_point(gen["generation"], pick(gen), "mean_discrimination_slope")
        per_track = gen.get("per_track") or {}
        rows = [per_track[track]] if track else list(per_track.values())
        g_cand = sum(int(r.get("candidates") or 0) for r in rows)
        g_pass = sum(round((r.get("candidates") or 0) * (r.get("gate_pass_rate") or 0)) for r in rows)
        point["gate_passes"], point["gate_candidates"] = g_pass, g_cand
        point["gate_yield"] = rnd(g_pass / g_cand) if g_cand else None
        trajectory.append(point)
        passes += g_pass
        candidates += g_cand

    ladder = summary.get("ladder") or {}
    final_gen = (arms[arm]["generations"] or [{}])[-1]
    return {
        "format": "v1-runner",
        "lineage": None if track else _lineage(summary["g0"], final_gen),
        "trajectory": trajectory,
        "gate": {"passes": passes, "candidates": candidates, "yield": rnd(passes / candidates) if candidates else None},
        "ladder": {"weak": list(ladder.get("weak") or []), "strong": list(ladder.get("strong") or [])},
        "goodhart_cascade_rate": None,
    }


def parse_harbor(summary: dict[str, Any], track: str | None) -> dict[str, Any]:
    if track is not None:
        raise SyncError("rsi_harbor summaries are per-dataset; omit --track")
    by_gen = summary["by_generation"]
    keys = sorted(by_gen, key=lambda k: int(k.lstrip("g")))
    trajectory = []
    passes = candidates = 0
    cascade = None
    for key in keys:
        block = by_gen[key]
        point = gen_point(int(key.lstrip("g")), block, "mean_slope")
        if point["gen"] > 0:
            g_cand = int(block.get("candidates_evaluated") or 0)
            g_pass = round(g_cand * (block.get("gate_yield") or 0))
            point["gate_passes"], point["gate_candidates"] = g_pass, g_cand
            point["gate_yield"] = rnd(block.get("gate_yield"))
            passes += g_pass
            candidates += g_cand
            if block.get("goodhart_cascade_rate") is not None:
                cascade = rnd(block["goodhart_cascade_rate"])
        trajectory.append(point)

    ladder: dict[str, list[str]] = {"weak": [], "strong": []}
    for rung in summary.get("ladder") or []:
        tier = rung.get("tier")
        if tier in ladder:
            ladder[tier].append(rung.get("model_id") or rung.get("model"))
    held_out = summary.get("held_out_final_pass_rate")
    return {
        "format": "harbor",
        "arm": summary.get("arm"),
        "lineage": _lineage(by_gen.get("g0") or {}, by_gen[keys[-1]]),
        "trajectory": trajectory,
        "gate": {"passes": passes, "candidates": candidates, "yield": rnd(passes / candidates) if candidates else None},
        "ladder": ladder,
        "goodhart_cascade_rate": cascade,
        "held_out_pass_rate": {k: rnd(v) for k, v in held_out.items()} if held_out else None,
    }


# ------------------------------------------------------------- eval records


def iter_evals(eval_file: dict[str, Any], track: str | None, domain: str | None = None):
    """Yield (model, tier, passed, error, latency) from either eval-file format.

    `domain` keeps only rsi_harbor task records whose `domain` matches.
    """
    for record in eval_file.get("tasks") or []:
        if "evaluation" in record:  # v1 runner: {task: {...track}, evaluation: {model_evals}}
            if track and (record.get("task") or {}).get("track") != track:
                continue
            evals = (record.get("evaluation") or {}).get("model_evals") or []
        else:  # rsi_harbor: {domain, evals}
            if domain is not None and record.get("domain") != domain:
                continue
            evals = record.get("evals") or []
        for ev in evals:
            yield ev.get("model"), ev.get("tier"), bool(ev.get("passed")), bool(ev.get("error")), ev.get("latency_seconds")


def eval_domains(eval_file: Any) -> set[str]:
    """Adapter domains named by an rsi_harbor eval file's task records."""
    if not isinstance(eval_file, dict):
        return set()
    return {
        record["domain"] for record in eval_file.get("tasks") or []
        if isinstance(record, dict) and "evaluation" not in record and isinstance(record.get("domain"), str)
    }


def resolve_domain(domains: set[str], requested: str | None, where: str) -> str | None:
    """Refuse to publish a pooled multi-domain run; validate an explicit --filter-domain."""
    if requested is None:
        if len(domains) > 1:
            raise SyncError(
                f"{where} mixes {len(domains)} domains ({', '.join(sorted(domains))}); a benchmark entry "
                "must hold one domain, so pass --filter-domain <domain> (one sync per benchmark id)"
            )
        return None
    if requested not in domains:
        raise SyncError(f"--filter-domain '{requested}' not found in {where} (domains: {', '.join(sorted(domains)) or 'none recorded'})")
    return requested


def ladder_stats(eval_file: dict[str, Any], track: str | None, domain: str | None = None) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for model, tier, passed, error, latency in iter_evals(eval_file, track, domain):
        row = stats.setdefault(model, {"tier": tier, "passed": 0, "evaluated": 0, "errors": 0, "_lat": []})
        if error:
            row["errors"] += 1
            continue  # timed-out/errored trials would skew latency means
        row["evaluated"] += 1
        row["passed"] += int(passed)
        if latency is not None:
            row["_lat"].append(float(latency))
    for row in stats.values():
        lat = row.pop("_lat")
        row["pass_rate"] = rnd(row["passed"] / row["evaluated"]) if row["evaluated"] else None
        row["mean_latency_s"] = rnd(statistics.mean(lat), 2) if lat else None
    return stats


def find_eval_files(summary_path: Path, fmt: str, arm: str, final_gen: int) -> tuple[Path | None, Path | None]:
    run_dir = summary_path.parent
    g0 = run_dir / "g0_eval.json"
    final = run_dir / (f"{arm}_g{final_gen}_selected.json" if fmt == "v1-runner" else f"g{final_gen}_eval.json")
    return (g0 if g0.is_file() else None, final if final.is_file() else None)


def ladder_block(summary_path: Path, fmt: str, arm: str, final_gen: int, track: str | None,
                 domain: str | None = None) -> dict[str, Any] | None:
    g0_path, final_path = find_eval_files(summary_path, fmt, arm, final_gen)
    if not (g0_path and final_path):
        return None
    g0 = ladder_stats(load_json(g0_path), track, domain)
    final = ladder_stats(load_json(final_path), track, domain)
    models = list(dict.fromkeys([*g0, *final]))
    rows = []
    for model in models:
        a, b = g0.get(model, {}), final.get(model, {})
        lat0, lat1 = a.get("mean_latency_s"), b.get("mean_latency_s")
        rows.append({
            "model": model,
            "tier": a.get("tier") or b.get("tier"),
            "g0": {k: a.get(k) for k in ("passed", "evaluated", "pass_rate")},
            "final": {k: b.get(k) for k in ("passed", "evaluated", "pass_rate")},
            "latency_g0_s": lat0,
            "latency_final_s": lat1,
            "latency_ratio": rnd(lat1 / lat0, 2) if lat0 and lat1 else None,
        })
    return {"files": [g0_path.name, final_path.name], "models": rows}


def _is_harbor_eval(block: Any) -> bool:
    return isinstance(block, dict) and isinstance(block.get("tasks"), list)


def _harbor_counts(stats: dict[str, Any] | None) -> dict[str, Any]:
    if not stats:
        return {"passed": 0, "evaluated": 0, "errors": 0, "mean_latency_s": None}
    return {k: stats[k] for k in ("passed", "evaluated", "errors", "mean_latency_s")}


def _stage(generation: Any, fallback: str = "final") -> str:
    return f"g{generation}" if isinstance(generation, int) and not isinstance(generation, bool) else fallback


def harbor_held_out(final: dict[str, Any], g0: dict[str, Any] | None, stage: str,
                    domain: str | None = None) -> dict[str, Any]:
    """Per-model held-out stats; with a G0 baseline, also `g0` and `latency_ratio`."""
    final_stats = ladder_stats(final, None, domain)
    g0_stats = ladder_stats(g0, None, domain) if g0 is not None else None
    rows = []
    for model in dict.fromkeys([*final_stats, *(g0_stats or {})]):
        row: dict[str, Any] = {"model": model}
        if g0_stats is not None:
            row["g0"] = _harbor_counts(g0_stats.get(model))
        row["final"] = _harbor_counts(final_stats.get(model))
        if g0_stats is not None:
            a, b = row["g0"]["mean_latency_s"], row["final"]["mean_latency_s"]
            row["latency_ratio"] = rnd(b / a, 2) if a and b else None
        rows.append(row)
    return {"stage": stage, "models": rows}


def parse_held_out(path: Path, track: str | None, g0_path: Path | None = None,
                   domain: str | None = None) -> dict[str, Any]:
    data = load_json(path)
    if not isinstance(data, dict):
        raise SyncError(f"{path}: unrecognised held-out format")
    if _is_harbor_eval(data.get("g0")):  # combined rsi_harbor {g0: {tasks}, final|g{N}: {tasks}}
        if track:
            raise SyncError("rsi_harbor held-out files are per-dataset; omit --track")
        if g0_path is not None:
            raise SyncError(f"{path} already contains a g0 block; drop --held-out-g0")
        finals = [k for k in data if k != "g0" and _is_harbor_eval(data[k])]
        if len(finals) != 1:
            raise SyncError(f"{path}: expected exactly one final block besides g0, found {finals}")
        key = finals[0]
        domain = resolve_domain(eval_domains(data["g0"]) | eval_domains(data[key]), domain, path.name)
        stage = key if key != "final" else _stage(data[key].get("generation"))
        return harbor_held_out(data[key], data["g0"], stage, domain)
    if g0_path is not None and not _is_harbor_eval(data):
        raise SyncError("--held-out-g0 only applies to an rsi_harbor g{N}_held_out.json --held-out file")
    if "models" in data and "g0" in data:  # v1 frontier_eval.json: {models, g0: [...], <stage>: [...]}
        if domain is not None:
            raise SyncError(f"{path}: v1 frontier_eval files have no domains; drop --filter-domain")
        stages = [k for k in data if k not in ("models", "g0") and isinstance(data[k], list)]
        if len(stages) != 1:
            raise SyncError(f"{path}: expected exactly one evolved stage besides g0, found {stages}")
        stage = stages[0]
        out = {"stage": stage, "models": []}
        for model in data["models"]:
            row: dict[str, Any] = {"model": model}
            for label, key in (("g0", "g0"), ("final", stage)):
                recs = [r for r in data[key] if r.get("model") == model and (not track or r.get("track") == track)]
                ok = [r for r in recs if not r.get("error")]
                lat = [float(r["latency_seconds"]) for r in recs if r.get("latency_seconds") is not None]
                row[label] = {
                    "passed": sum(bool(r.get("passed")) for r in ok),
                    "evaluated": len(ok),
                    "errors": len(recs) - len(ok),
                    "mean_latency_s": rnd(statistics.mean(lat), 2) if lat else None,
                }
            a, b = row["g0"]["mean_latency_s"], row["final"]["mean_latency_s"]
            row["latency_ratio"] = rnd(b / a, 2) if a and b else None
            out["models"].append(row)
        return out
    if "tasks" in data:  # rsi_harbor g{N}_held_out.json
        if track:
            raise SyncError("rsi_harbor held-out files are per-dataset; omit --track")
        g0 = None
        if g0_path is not None:
            g0 = load_json(g0_path)
            if not _is_harbor_eval(g0):
                raise SyncError(f"{g0_path}: expected an rsi_harbor held-out file with a tasks list")
        domain = resolve_domain(eval_domains(data) | eval_domains(g0), domain, path.name)
        return harbor_held_out(data, g0, _stage(data.get("generation")), domain)
    raise SyncError(f"{path}: unrecognised held-out format")


def parse_audit(path: Path, arm: str) -> dict[str, Any]:
    if path.suffix.lower() != ".json":
        return {"report": path.name}
    data = load_json(path)
    if "by_arm" not in data:
        raise SyncError(f"{path}: expected `python -m rsi_harbor score-audit` output (missing by_arm)")
    arm_rates = data["by_arm"].get(arm) or {}
    return {
        "report": path.name,
        "n_items": data.get("n_items"),
        "cohens_kappa": rnd(data.get("cohens_kappa")),
        "agreement_rate": rnd(data.get("agreement_rate")),
        "strict_sound_rate": rnd(arm_rates.get("strict_sound_rate")),
        "any_flawed_rate": rnd(arm_rates.get("any_flawed_rate")),
        "grind_rate": rnd(arm_rates.get("grind_rate")),
        "spec_clear_rate": rnd(arm_rates.get("spec_clear_rate")),
    }


# ----------------------------------------------------------- domain filter


def harbor_run_domains(summary: dict[str, Any], run_dir: Path) -> set[str]:
    """Adapter domains of an rsi_harbor run: summary `domains` plus every g{N}_eval.json."""
    domains = {d for d in summary.get("domains") or [] if isinstance(d, str)}
    for path in sorted(run_dir.glob("g*_eval.json")):
        domains |= eval_domains(load_json(path))
    return domains


def _gen_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Mirror of rsi_harbor.engine._summarize_gen_records over one domain's task records."""
    scored = [r["metrics"] for r in records if isinstance(r.get("metrics"), dict)]
    out: dict[str, Any] = {
        "tasks": len(records),
        "scored": len(scored),
        "fallbacks": sum(1 for r in records if r.get("fallback")),
        "mean_fitness": None,
        "mean_slope": None,
        "saturation_rate": None,
    }
    if scored:
        out["mean_fitness"] = statistics.mean(m["fitness"] for m in scored)
        out["mean_slope"] = statistics.mean(m["slope"] for m in scored)
        out["saturation_rate"] = statistics.mean(1.0 if m["saturated"] else 0.0 for m in scored)
    return out


def _read_telemetry(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise SyncError(f"--filter-domain needs {path.name} to recompute per-domain gate stats")
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SyncError(f"invalid JSON in {path.name} line {number}: {exc}") from exc
    return rows


def domain_summary(summary: dict[str, Any], run_dir: Path, domain: str) -> dict[str, Any]:
    """Recompute a pooled multi-domain rsi_harbor summary for one domain from its run files."""
    telemetry = None
    by_gen = {}
    for key in summary["by_generation"]:
        gen = int(key.lstrip("g"))
        eval_path = run_dir / f"g{gen}_eval.json"
        if not eval_path.is_file():
            raise SyncError(f"--filter-domain needs {eval_path.name} to recompute per-domain stats")
        records = [r for r in load_json(eval_path).get("tasks") or [] if r.get("domain") == domain]
        block = _gen_stats(records)
        if gen > 0:
            if telemetry is None:
                telemetry = _read_telemetry(run_dir / "telemetry.jsonl")
            rows = [r for r in telemetry if r.get("generation") == gen and r.get("domain") == domain]
            block["candidates_evaluated"] = len(rows)
            block["gate_yield"] = statistics.mean(1.0 if r.get("gate_passed") else 0.0 for r in rows) if rows else 0.0
            shadow = [r for r in rows if r.get("shadow_coupled_passed") is not None]
            if shadow:
                block["goodhart_cascade_rate"] = statistics.mean(0.0 if r["shadow_coupled_passed"] else 1.0 for r in shadow)
        by_gen[key] = block
    filtered = {**summary, "by_generation": by_gen, "domains": [domain], "held_out_final_pass_rate": None}
    final_gen = max(int(k.lstrip("g")) for k in by_gen)
    held_out_path = run_dir / f"g{final_gen}_held_out.json"
    if summary.get("held_out_final_pass_rate") and held_out_path.is_file():
        stats = ladder_stats(load_json(held_out_path), None, domain)
        filtered["held_out_final_pass_rate"] = {model: row["pass_rate"] for model, row in stats.items()}
    return filtered


# ------------------------------------------------------------------- record


def build_run_record(args: argparse.Namespace) -> dict[str, Any]:
    summary_path = Path(args.summary)
    summary = load_json(summary_path)
    fmt = detect_format(summary)
    domain = None
    if fmt == "harbor":
        domains = harbor_run_domains(summary, summary_path.parent)
        domain = resolve_domain(domains, args.filter_domain, f"run '{summary_path.parent.name}'")
        if domain is not None and len(domains) > 1:
            summary = domain_summary(summary, summary_path.parent, domain)
    elif args.filter_domain is not None:
        raise SyncError("--filter-domain applies to rsi_harbor runs; use --track for v1 runner summaries")
    parsed = parse_v1(summary, args.arm, args.track) if fmt == "v1-runner" else parse_harbor(summary, args.track)
    arm = parsed.pop("arm", None) or args.arm
    lineage = parsed.pop("lineage", None)
    trajectory = parsed["trajectory"]
    if len(trajectory) < 2:
        raise SyncError("summary has no evolved generation yet (only G0)")
    first, last = trajectory[0], trajectory[-1]

    record: dict[str, Any] = {
        "run_id": args.run_id or summary_path.parent.name,
        "format": fmt,
        "arm": arm,
        "track": args.track,
        "generations": last["gen"],
        "filter_domain": domain,
        "source": {"summary": display_path(args.summary)},
        **parsed,
        "ladder_eval": ladder_block(summary_path, fmt, arm, last["gen"], args.track, domain),
        "held_out": None,
        "audit": None,
        # The engine writes circuit_breaker.json when it aborts a run early; flag it publicly.
        "circuit_breaker_triggered": (summary_path.parent / "circuit_breaker.json").is_file(),
        "synced_at": dt.date.today().isoformat(),
    }
    if args.held_out_g0 and not args.held_out:
        raise SyncError("--held-out-g0 requires --held-out (the final-generation held-out file)")
    if args.held_out:
        record["source"]["held_out"] = display_path(args.held_out)
        g0_path = Path(args.held_out_g0) if args.held_out_g0 else None
        if g0_path is not None:
            record["source"]["held_out_g0"] = display_path(args.held_out_g0)
        record["held_out"] = parse_held_out(Path(args.held_out), args.track, g0_path, domain)
    if args.audit:
        record["source"]["audit"] = display_path(args.audit)
        record["audit"] = parse_audit(Path(args.audit), arm)

    record["headline"] = {
        "saturation_g0": first["saturation"],
        "saturation_final": last["saturation"],
        "slope_g0": first["slope"],
        "slope_final": last["slope"],
        "slope_lift": rnd(last["slope"] - first["slope"]) if None not in (first["slope"], last["slope"]) else None,
        "gate_yield": parsed["gate"]["yield"],
        "gate_passes": parsed["gate"]["passes"],
        "gate_candidates": parsed["gate"]["candidates"],
        "latency": headline_latency(record),
    }
    # Pilot-block inputs: consumed (popped) by apply(), never published in runs[].
    record["_pilot_hints"] = {"lineage": lineage, "backend": summary.get("backend") or summary.get("isolation_mode")}
    return record


def headline_latency(record: dict[str, Any]) -> dict[str, Any] | None:
    """Strongest available latency shift: held-out G0→final, else in-loop strong tier."""
    for row in (record.get("held_out") or {}).get("models") or []:
        if row.get("latency_ratio") is not None:
            return {
                "model": row["model"], "role": "held_out",
                "g0_s": row["g0"]["mean_latency_s"], "final_s": row["final"]["mean_latency_s"], "ratio": row["latency_ratio"],
            }
    for row in (record.get("ladder_eval") or {}).get("models") or []:
        if row.get("tier") == "strong" and row.get("latency_ratio") is not None:
            return {
                "model": row["model"], "role": "in_loop_strong",
                "g0_s": row["latency_g0_s"], "final_s": row["latency_final_s"], "ratio": row["latency_ratio"],
            }
    return None


def _build_new_entry(data: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    domain_ids = {d["id"] for d in data.get("domains") or [] if isinstance(d, dict) and "id" in d}
    if not BENCHMARK_ID.fullmatch(args.id):
        raise SyncError(f"--id '{args.id}' must match {BENCHMARK_ID.pattern} (lowercase letters, digits, hyphens)")
    if not args.name or not args.domain:
        raise SyncError("--add-new requires --name and --domain")
    if args.domain not in domain_ids:
        raise SyncError(f"unknown --domain '{args.domain}'. Valid domains: {', '.join(sorted(domain_ids))}")
    verifier_en = args.verifier_en or "Deterministic executable verifier (zero LLM-as-a-Judge)."
    verifier_zh = args.verifier_zh or verifier_en
    note_en = args.note_en or "Community-contributed RSI-Bench run synced via scripts/sync_run.py."
    note_zh = args.note_zh or note_en
    return {
        "id": args.id,
        "name": args.name,
        "domain": args.domain,
        "status": args.status or NEW_ENTRY_STATUS,
        "harbor": args.harbor,
        "upstream": {
            "source": args.upstream_source or args.name,
            "size": args.upstream_size,
            "tag": args.upstream_tag,
        },
        "verifier": {"en": verifier_en, "zh": verifier_zh},
        "anti_goodhart": {
            "state": "coupled_gate",
            "en": "Validated with the 7-stage End-to-End Harness-Coupled Gate.",
            "zh": "通过 7 阶段端到端耦合门控校验。",
        },
        "note": {"en": note_en, "zh": note_zh},
        "pilot": None,
        "metrics": None,
        "runs": [],
    }


def apply(data: dict[str, Any], args: argparse.Namespace, record: dict[str, Any]) -> dict[str, Any]:
    entries = data.get("benchmarks")
    if not isinstance(entries, list):
        raise SyncError("benchmarks.json has no `benchmarks` list")
    entry = next((b for b in entries if b.get("id") == args.id), None)
    if entry is None:
        if not args.add_new:
            known = ", ".join(b.get("id", "?") for b in entries)
            raise SyncError(
                f"unknown benchmark id '{args.id}'. Pass --add-new (with --name and --domain) to register "
                f"a new benchmark, or choose an existing id: {known}"
            )
        entry = _build_new_entry(data, args)
        entries.append(entry)
    else:
        update_metadata(entry, args)

    record = dict(record)
    hints = record.pop("_pilot_hints", None) or {}
    runs = [r for r in entry.get("runs") or [] if r.get("run_id") != record["run_id"]]
    runs.append(record)
    entry["runs"] = runs
    if not args.no_headline:
        entry["metrics"] = {"run_id": record["run_id"], **record["headline"]}
    if args.status is not None:
        entry["status"] = args.status
    if args.pilot_json is not None:
        entry["pilot"] = load_pilot(args.pilot_json)
    elif entry.get("status") == "pilot_ready" and entry.get("pilot") is None:
        entry["pilot"] = auto_pilot(record, hints.get("lineage"), hints.get("backend"))
    data["updated"] = record["synced_at"]
    return data


def _nonblank(value: str, flag: str) -> str:
    if not value.strip():
        raise SyncError(f"{flag} must be a non-empty string")
    return value


def update_metadata(entry: dict[str, Any], args: argparse.Namespace) -> None:
    """Overwrite only the metadata fields whose flags were passed, for an existing entry."""
    if args.name is not None:
        entry["name"] = _nonblank(args.name, "--name")
    upstream = entry.setdefault("upstream", {})
    if args.upstream_source is not None:
        upstream["source"] = _nonblank(args.upstream_source, "--upstream-source")
    if args.upstream_size is not None:
        upstream["size"] = args.upstream_size.strip() or None
    if args.upstream_tag is not None:
        upstream["tag"] = args.upstream_tag.strip() or None
    for field, lang, value in (("verifier", "en", args.verifier_en), ("verifier", "zh", args.verifier_zh),
                               ("note", "en", args.note_en), ("note", "zh", args.note_zh)):
        if value is not None:
            entry.setdefault(field, {})[lang] = _nonblank(value, f"--{field}-{lang}")


def load_pilot(raw: str) -> dict[str, Any] | None:
    """Parse `--pilot-json` (inline JSON or a file path) and check the website's Pilot shape."""
    text = raw.strip()
    if text[:1] in ("{", "[") or text == "null":
        try:
            pilot = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SyncError(f"--pilot-json: invalid inline JSON: {exc}") from exc
    else:
        pilot = load_json(Path(raw))
    if pilot is None:
        return None
    if not isinstance(pilot, dict):
        raise SyncError("--pilot-json must be a JSON object (or null to clear)")
    for key, typ in PILOT_FIELDS.items():
        val = pilot.get(key)
        if not isinstance(val, typ) or isinstance(val, bool) or (typ is str and not val.strip()):
            raise SyncError(f"--pilot-json: `{key}` must be a {'non-empty string' if typ is str else 'integer'}")
    if pilot["seeds"] < 0 or not 0 <= pilot["gate_passed"] <= pilot["seeds"]:
        raise SyncError("--pilot-json: need 0 <= gate_passed <= seeds")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pilot["checked"]):
        raise SyncError("--pilot-json: `checked` must be YYYY-MM-DD")
    return pilot


def auto_pilot(record: dict[str, Any], lineage: dict[str, int] | None,
               backend: str | None = None) -> dict[str, Any] | None:
    """Pilot block derived from the synced run (None when the seed count is unknown).

    `gate_passed`/`seeds` are seed-level (seeds whose final-generation task is an evolved,
    gate-passing child) to match the website's "Gate {passed}/{seeds} seeds" chip;
    `gate_passes`/`gate_candidates`/`gate_yield` are candidate-level gate totals.
    """
    if lineage is None:
        print("note: seed count unavailable for this run; pilot block left empty", file=sys.stderr)
        return None
    gate = record["gate"]
    return {
        "seeds": lineage["seeds"],
        "gate_passed": lineage["evolved_final"],
        "gate_passes": gate["passes"],
        "gate_candidates": gate["candidates"],
        "gate_yield": gate["yield"],
        "stages": f"G0→G{record['generations']} {record['format']} run; "
                  f"gate {gate['passes']} of {gate['candidates']} candidates",
        "backend": backend or "unrecorded",
        "run_id": record["run_id"],
        "checked": record["synced_at"],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="sync_run.py",
        description="Atomically publish an RSI-Bench run (summary.json) into website/src/data/benchmarks.json.",
    )
    p.add_argument("--id", required=True, help="benchmark id in benchmarks.json, e.g. bird-sql")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--summary", help="path to the run's summary.json (v1 runner or rsi_harbor)")
    source.add_argument("--metadata-only", action="store_true", help="update metadata on an existing benchmark")
    p.add_argument("--held-out", help="held-out eval file: frontier_eval.json (v1), g{N}_held_out.json (rsi_harbor), "
                   "or a combined rsi_harbor {g0: {tasks}, final: {tasks}} file")
    p.add_argument("--held-out-g0", help="rsi_harbor only: G0 held-out file, adding g0 stats + latency_ratio per model")
    p.add_argument("--audit", help="score-audit JSON output (or a .md audit report, recorded by name only)")
    p.add_argument("--track", help="v1 runs only: restrict to one track (code, math, logic, agent_ops)")
    p.add_argument("--filter-domain", help="rsi_harbor runs only: publish just this adapter domain (e.g. bird_sql); "
                   "required when the run mixes several domains")
    p.add_argument("--arm", default="rsi", help="arm to publish for v1 summaries (default: rsi)")
    p.add_argument("--run-id", help="label for this run (default: the summary's parent directory name)")
    p.add_argument("--status", choices=VALID_STATUSES,
                   help=f"status to set (default: keep the entry's current status; {NEW_ENTRY_STATUS} for --add-new). "
                        "Promotion to verified is always explicit")
    p.add_argument("--no-headline", action="store_true", help="add to the run history without replacing the headline metrics")
    p.add_argument("--add-new", action="store_true", help="create a new benchmark entry if --id is not yet in benchmarks.json")
    p.add_argument("--name", help="display name for --add-new (or to rename an existing entry), e.g. 'Spider 2.0-DBT'")
    p.add_argument("--domain", help="domain id for --add-new (core, swe, data, tool, formal, optim, interactive)")
    p.add_argument("--harbor", default="adapter", choices=("native", "adapter", "v1"), help="Harbor integration tier for --add-new")
    # Metadata flags seed a --add-new entry, or overwrite just those fields on an existing one.
    p.add_argument("--upstream-source", help="upstream benchmark repo or citation")
    p.add_argument("--upstream-size", default=None, help="seed/task count label, e.g. '30 seeds' ('' clears)")
    p.add_argument("--upstream-tag", default=None, help="optional short tag, e.g. 'ICLR 2026' ('' clears)")
    p.add_argument("--verifier-en", help="English deterministic verifier description")
    p.add_argument("--verifier-zh", help="Chinese deterministic verifier description")
    p.add_argument("--note-en", help="English summary note")
    p.add_argument("--note-zh", help="Chinese summary note")
    p.add_argument("--pilot-json", help="pilot block as inline JSON or a file path ('null' clears); with "
                   "--status pilot_ready and no pilot yet, one is derived from the run")
    p.add_argument("--data", default=str(DEFAULT_DATA), help=f"benchmarks.json to update (default: {DEFAULT_DATA})")
    p.add_argument("--dry-run", action="store_true", help="print the diff and exit without writing")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    data_path = Path(args.data)
    try:
        before = data_path.read_text(encoding="utf-8")
        data = json.loads(before)
        record = None
        if args.metadata_only:
            entry = next((b for b in data["benchmarks"] if b["id"] == args.id), None)
            if entry is None:
                raise SyncError(f"unknown benchmark id '{args.id}'")
            update_metadata(entry, args)
        else:
            record = build_run_record(args)
            apply(data, args, record)
        after = dump_json(data)
        errors = validation_errors(after) if after != before else []
        if errors:
            raise SyncError(
                "result fails website/scripts/validate_data.py; nothing written:\n  - " + "\n  - ".join(errors)
            )
    except FileNotFoundError:
        print(f"error: data file not found: {data_path}", file=sys.stderr)
        return 2
    except (SyncError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if after == before:
        print(f"{args.id}: already up to date")
        return 0
    if args.dry_run:
        try:
            sys.stdout.writelines(difflib.unified_diff(
                before.splitlines(keepends=True), after.splitlines(keepends=True),
                fromfile=f"{data_path} (current)", tofile=f"{data_path} (after sync)",
            ))
            print(f"\n[dry-run] {args.id} <- {record['run_id'] if record else 'metadata'}: no file written")
        except BrokenPipeError:  # e.g. piped into `head`
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    atomic_write(data_path, after)
    if record is None:
        print(f"{args.id}: updated metadata in {data_path}")
        return 0
    h = record["headline"]
    print(
        f"{args.id} <- {record['run_id']} ({record['format']}): "
        f"saturation {h['saturation_g0']} -> {h['saturation_final']}, "
        f"slope {h['slope_g0']} -> {h['slope_final']}, "
        f"gate {h['gate_passes']}/{h['gate_candidates']}; wrote {data_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
