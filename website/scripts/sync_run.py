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
        --audit runs/bird_sql/audit_pack/audit_scores.json

Every number written comes from the files passed in; nothing is estimated.
Use ``--dry-run`` to print the resulting diff without touching the file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import statistics
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = REPO_ROOT / "src" / "data" / "benchmarks.json"
VALID_STATUSES = ("verified", "pilot_ready", "queued")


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
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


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
    return {
        "format": "v1-runner",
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
        "trajectory": trajectory,
        "gate": {"passes": passes, "candidates": candidates, "yield": rnd(passes / candidates) if candidates else None},
        "ladder": ladder,
        "goodhart_cascade_rate": cascade,
        "held_out_pass_rate": {k: rnd(v) for k, v in held_out.items()} if held_out else None,
    }


# ------------------------------------------------------------- eval records


def iter_evals(eval_file: dict[str, Any], track: str | None):
    """Yield (model, tier, passed, error, latency) from either eval-file format."""
    for record in eval_file.get("tasks") or []:
        if "evaluation" in record:  # v1 runner: {task: {...track}, evaluation: {model_evals}}
            if track and (record.get("task") or {}).get("track") != track:
                continue
            evals = (record.get("evaluation") or {}).get("model_evals") or []
        else:  # rsi_harbor: {domain, evals}
            evals = record.get("evals") or []
        for ev in evals:
            yield ev.get("model"), ev.get("tier"), bool(ev.get("passed")), bool(ev.get("error")), ev.get("latency_seconds")


def ladder_stats(eval_file: dict[str, Any], track: str | None) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for model, tier, passed, error, latency in iter_evals(eval_file, track):
        row = stats.setdefault(model, {"tier": tier, "passed": 0, "evaluated": 0, "errors": 0, "_lat": []})
        if error:
            row["errors"] += 1
        else:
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


def ladder_block(summary_path: Path, fmt: str, arm: str, final_gen: int, track: str | None) -> dict[str, Any] | None:
    g0_path, final_path = find_eval_files(summary_path, fmt, arm, final_gen)
    if not (g0_path and final_path):
        return None
    g0 = ladder_stats(load_json(g0_path), track)
    final = ladder_stats(load_json(final_path), track)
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


def parse_held_out(path: Path, track: str | None) -> dict[str, Any]:
    data = load_json(path)
    if "models" in data and "g0" in data:  # v1 frontier_eval.json: {models, g0: [...], <stage>: [...]}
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
        stats = ladder_stats(data, None)
        return {
            "stage": f"g{data.get('generation')}",
            "models": [
                {"model": m, "final": {k: s[k] for k in ("passed", "evaluated", "errors", "mean_latency_s")}}
                for m, s in stats.items()
            ],
        }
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


# ------------------------------------------------------------------- record


def build_run_record(args: argparse.Namespace) -> dict[str, Any]:
    summary_path = Path(args.summary)
    summary = load_json(summary_path)
    fmt = detect_format(summary)
    parsed = parse_v1(summary, args.arm, args.track) if fmt == "v1-runner" else parse_harbor(summary, args.track)
    arm = parsed.pop("arm", None) or args.arm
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
        "source": {"summary": display_path(args.summary)},
        **parsed,
        "ladder_eval": ladder_block(summary_path, fmt, arm, last["gen"], args.track),
        "held_out": None,
        "audit": None,
        "synced_at": dt.date.today().isoformat(),
    }
    if args.held_out:
        record["source"]["held_out"] = display_path(args.held_out)
        record["held_out"] = parse_held_out(Path(args.held_out), args.track)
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
        "status": args.status,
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

    runs = [r for r in entry.get("runs") or [] if r.get("run_id") != record["run_id"]]
    runs.append(record)
    entry["runs"] = runs
    if not args.no_headline:
        entry["metrics"] = {"run_id": record["run_id"], **record["headline"]}
    entry["status"] = args.status
    data["updated"] = record["synced_at"]
    return data


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="sync_run.py",
        description="Atomically publish an RSI-Bench run (summary.json) into website/src/data/benchmarks.json.",
    )
    p.add_argument("--id", required=True, help="benchmark id in benchmarks.json, e.g. bird-sql")
    p.add_argument("--summary", required=True, help="path to the run's summary.json (v1 runner or rsi_harbor)")
    p.add_argument("--held-out", help="held-out eval file: frontier_eval.json (v1) or g{N}_held_out.json (rsi_harbor)")
    p.add_argument("--audit", help="score-audit JSON output (or a .md audit report, recorded by name only)")
    p.add_argument("--track", help="v1 runs only: restrict to one track (code, math, logic, agent_ops)")
    p.add_argument("--arm", default="rsi", help="arm to publish for v1 summaries (default: rsi)")
    p.add_argument("--run-id", help="label for this run (default: the summary's parent directory name)")
    p.add_argument("--status", default="verified", choices=VALID_STATUSES, help="status to set (default: verified)")
    p.add_argument("--no-headline", action="store_true", help="add to the run history without replacing the headline metrics")
    p.add_argument("--add-new", action="store_true", help="create a new benchmark entry if --id is not yet in benchmarks.json")
    p.add_argument("--name", help="display name for --add-new, e.g. 'Spider 2.0-DBT'")
    p.add_argument("--domain", help="domain id for --add-new (core, swe, data, tool, formal, optim, interactive)")
    p.add_argument("--harbor", default="adapter", choices=("native", "adapter", "v1"), help="Harbor integration tier for --add-new")
    p.add_argument("--upstream-source", help="upstream benchmark repo or citation for --add-new")
    p.add_argument("--upstream-size", default=None, help="seed/task count label for --add-new, e.g. '30 seeds'")
    p.add_argument("--upstream-tag", default=None, help="optional short tag for --add-new, e.g. 'ICLR 2026'")
    p.add_argument("--verifier-en", help="English deterministic verifier description for --add-new")
    p.add_argument("--verifier-zh", help="Chinese deterministic verifier description for --add-new")
    p.add_argument("--note-en", help="English summary note for --add-new")
    p.add_argument("--note-zh", help="Chinese summary note for --add-new")
    p.add_argument("--data", default=str(DEFAULT_DATA), help=f"benchmarks.json to update (default: {DEFAULT_DATA})")
    p.add_argument("--dry-run", action="store_true", help="print the diff and exit without writing")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    data_path = Path(args.data)
    try:
        before = data_path.read_text(encoding="utf-8")
        data = json.loads(before)
        record = build_run_record(args)
        after = dump_json(apply(data, args, record))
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
            print(f"\n[dry-run] {args.id} <- {record['run_id']}: no file written")
        except BrokenPipeError:  # e.g. piped into `head`
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    atomic_write(data_path, after)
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
