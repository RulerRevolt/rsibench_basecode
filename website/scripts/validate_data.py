#!/usr/bin/env python3
"""Strict schema, honesty, and hygiene validator for RSI-Bench website JSON data.

Run automatically on every Pull Request via `.github/workflows/ci.yml` and locally
before submitting a result PR:

    python3 scripts/validate_data.py
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
from typing import Any


WEBSITE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BENCHMARKS = WEBSITE_ROOT / "src" / "data" / "benchmarks.json"
DEFAULT_EXPERIMENTS = WEBSITE_ROOT / "src" / "data" / "experiments.json"

VALID_STATUSES = {"verified", "pilot_ready", "queued"}
VALID_HARBOR = {"native", "adapter", "v1"}
VALID_ANTI_GOODHART = {"zero_seam", "coupled_gate", "planned"}
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")

FORBIDDEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+/"), "local absolute filesystem path"),
    (re.compile(r"[A-Za-z]:\\Users\\"), "Windows absolute filesystem path"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "potential API secret key"),
)


def _check_localized(obj: Any, ctx: str, errors: list[str]) -> None:
    if not isinstance(obj, dict):
        errors.append(f"{ctx}: must be a {{en, zh}} object")
        return
    for lang in ("en", "zh"):
        val = obj.get(lang)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{ctx}.{lang}: must be a non-empty string")


def _check_rate(val: Any, ctx: str, errors: list[str], allow_negative: bool = False) -> None:
    if val is None:
        return
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val):
        errors.append(f"{ctx}: must be a finite number or null, got {val!r}")
        return
    lo = -1.0 if allow_negative else 0.0
    if val < lo - 1e-9 or val > 1.0 + 1e-9:
        errors.append(f"{ctx}: expected value in [{lo}, 1.0], got {val!r}")


def _scan_raw_hygiene(raw: str, label: str, errors: list[str]) -> None:
    for pattern, reason in FORBIDDEN_PATTERNS:
        m = pattern.search(raw)
        if m:
            errors.append(f"{label}: forbidden {reason} detected ({m.group(0)!r})")


def validate_benchmarks(path: Path) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        return [f"missing benchmarks file: {path}"]

    raw = path.read_text(encoding="utf-8")
    _scan_raw_hygiene(raw, path.name, errors)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [f"{path.name}: invalid JSON ({exc})"]

    if data.get("schema_version") != 1:
        errors.append(f"{path.name}: schema_version must be 1")
    if not isinstance(data.get("updated"), str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["updated"]):
        errors.append(f"{path.name}: updated must be YYYY-MM-DD")

    domains = data.get("domains")
    if not isinstance(domains, list) or not domains:
        errors.append(f"{path.name}: domains must be a non-empty list")
        domain_ids: set[str] = set()
    else:
        domain_ids = set()
        for idx, d in enumerate(domains):
            did = d.get("id") if isinstance(d, dict) else None
            if not isinstance(did, str) or not did.strip():
                errors.append(f"domains[{idx}]: missing id")
            elif did in domain_ids:
                errors.append(f"domains[{idx}]: duplicate domain id {did!r}")
            else:
                domain_ids.add(did)
            _check_localized(d.get("label") if isinstance(d, dict) else None, f"domains[{idx}].label", errors)

    benchmarks = data.get("benchmarks")
    if not isinstance(benchmarks, list) or not benchmarks:
        errors.append(f"{path.name}: benchmarks must be a non-empty list")
        return errors

    seen_ids: set[str] = set()
    for idx, b in enumerate(benchmarks):
        ctx = f"benchmarks[{idx}]"
        if not isinstance(b, dict):
            errors.append(f"{ctx}: must be an object")
            continue
        bid = b.get("id")
        if not isinstance(bid, str) or not ID_PATTERN.fullmatch(bid):
            errors.append(f"{ctx}.id: must match [a-z0-9][a-z0-9-]{{1,63}}, got {bid!r}")
        elif bid in seen_ids:
            errors.append(f"{ctx}.id: duplicate benchmark id {bid!r}")
        else:
            seen_ids.add(bid)
            ctx = f"benchmarks[{bid}]"

        if not isinstance(b.get("name"), str) or not b["name"].strip():
            errors.append(f"{ctx}.name: must be a non-empty string")
        if b.get("domain") not in domain_ids:
            errors.append(f"{ctx}.domain: unknown domain {b.get('domain')!r} (valid: {sorted(domain_ids)})")

        status = b.get("status")
        if status not in VALID_STATUSES:
            errors.append(f"{ctx}.status: must be one of {sorted(VALID_STATUSES)}, got {status!r}")
        if b.get("harbor") not in VALID_HARBOR:
            errors.append(f"{ctx}.harbor: must be one of {sorted(VALID_HARBOR)}, got {b.get('harbor')!r}")

        upstream = b.get("upstream")
        if not isinstance(upstream, dict) or not isinstance(upstream.get("source"), str) or not upstream["source"].strip():
            errors.append(f"{ctx}.upstream.source: must be a non-empty string")

        _check_localized(b.get("verifier"), f"{ctx}.verifier", errors)
        _check_localized(b.get("note"), f"{ctx}.note", errors)

        ag = b.get("anti_goodhart")
        if not isinstance(ag, dict) or ag.get("state") not in VALID_ANTI_GOODHART:
            errors.append(f"{ctx}.anti_goodhart.state: must be one of {sorted(VALID_ANTI_GOODHART)}")
        _check_localized(ag, f"{ctx}.anti_goodhart", errors)

        metrics = b.get("metrics")
        runs = b.get("runs")
        if not isinstance(runs, list):
            errors.append(f"{ctx}.runs: must be a list")
            runs = []

        # Empirical honesty invariants:
        # 1. `verified` entries MUST carry real run provenance + non-null metrics.
        # 2. `queued` entries MUST NOT carry fabricated headline metrics.
        if status == "verified":
            if not isinstance(metrics, dict):
                errors.append(f"{ctx}: status='verified' requires non-null metrics object")
            if not runs:
                errors.append(f"{ctx}: status='verified' requires at least 1 entry in runs[] (use sync_run.py)")
        elif status == "queued":
            if metrics is not None:
                errors.append(f"{ctx}: status='queued' must have metrics=null (no fabricated numbers)")

        if isinstance(metrics, dict):
            _check_rate(metrics.get("saturation_g0"), f"{ctx}.metrics.saturation_g0", errors)
            _check_rate(metrics.get("saturation_final"), f"{ctx}.metrics.saturation_final", errors)
            _check_rate(metrics.get("slope_g0"), f"{ctx}.metrics.slope_g0", errors, allow_negative=True)
            _check_rate(metrics.get("slope_final"), f"{ctx}.metrics.slope_final", errors, allow_negative=True)
            _check_rate(metrics.get("gate_yield"), f"{ctx}.metrics.gate_yield", errors)
            gp, gc = metrics.get("gate_passes"), metrics.get("gate_candidates")
            if isinstance(gp, int) and isinstance(gc, int) and gp > gc:
                errors.append(f"{ctx}.metrics: gate_passes ({gp}) > gate_candidates ({gc})")

        seen_runs: set[str] = set()
        for r_idx, run in enumerate(runs):
            rctx = f"{ctx}.runs[{r_idx}]"
            if not isinstance(run, dict):
                errors.append(f"{rctx}: must be an object")
                continue
            rid = run.get("run_id")
            if not isinstance(rid, str) or not rid.strip():
                errors.append(f"{rctx}.run_id: must be non-empty")
            elif rid in seen_runs:
                errors.append(f"{rctx}: duplicate run_id {rid!r}")
            else:
                seen_runs.add(rid)
            if run.get("format") not in ("v1-runner", "harbor"):
                errors.append(f"{rctx}.format: must be 'v1-runner' or 'harbor'")
            src = run.get("source")
            if not isinstance(src, dict) or not isinstance(src.get("summary"), str) or not src["summary"].strip():
                errors.append(f"{rctx}.source.summary: required provenance path")

    return errors


def validate_experiments(path: Path) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        return [f"missing experiments file: {path}"]
    raw = path.read_text(encoding="utf-8")
    _scan_raw_hygiene(raw, path.name, errors)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [f"{path.name}: invalid JSON ({exc})"]
    if data.get("schema_version") != 1:
        errors.append(f"{path.name}: schema_version must be 1")
    if not isinstance(data.get("runs"), list) or not data["runs"]:
        errors.append(f"{path.name}: runs must be a non-empty list")
    if not isinstance(data.get("laws"), list) or not data["laws"]:
        errors.append(f"{path.name}: laws must be a non-empty list")
    return errors


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate RSI-Bench website JSON data files.")
    p.add_argument("--benchmarks", default=str(DEFAULT_BENCHMARKS))
    p.add_argument("--experiments", default=str(DEFAULT_EXPERIMENTS))
    args = p.parse_args(argv)

    errors = validate_benchmarks(Path(args.benchmarks)) + validate_experiments(Path(args.experiments))
    if errors:
        print(f"Data validation FAILED with {len(errors)} error(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    b_data = json.loads(Path(args.benchmarks).read_text(encoding="utf-8"))
    counts = {s: sum(1 for b in b_data["benchmarks"] if b["status"] == s) for s in ("verified", "pilot_ready", "queued")}
    print(
        f"Data validation PASSED: {len(b_data['benchmarks'])} benchmarks across {len(b_data['domains'])} domains "
        f"(verified={counts['verified']}, pilot_ready={counts['pilot_ready']}, queued={counts['queued']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
