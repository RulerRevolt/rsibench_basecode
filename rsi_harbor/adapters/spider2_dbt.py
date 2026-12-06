"""Spider 2.0-DBT adapter: offline dbt-duckdb projects scored by a ported `duckdb_match`.

Task layout (starter seeds and upstream Spider 2.0-DBT examples alike):

    environment/workspace/   dbt project (dbt_project.yml, profiles.yml, models/, <db>.duckdb,
                             vendored dbt_packages/) plus `rsi_dbt.py`, the offline dbt launcher
    tests/test.sh            runs tests/duckdb_match.py against tests/verifier_config.json
    tests/gold.duckdb        expected tables; upstream tasks stage `tests/gold/<upstream name>.duckdb`
                             as an AssetStore `ro` ref so catalog-qualified gold views still resolve

Every dbt invocation is offline: telemetry, version checks and partial parsing are off, and
profiles, logs/, target/ and HOME stay inside the project directory. `rsi_dbt.py` also falls
back to thread locks when a sandbox forbids POSIX semaphores, which dbt-core otherwise needs.

Starter seeds additionally re-run the agent's `models/` against a hidden second input batch
inside the verifier (DuckDB external access disabled), so hardcoded outputs score 0.
"""

from __future__ import annotations

import base64
import datetime as _dt
import decimal
import functools
import hashlib
import json
import logging
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from ..asset_store import AssetStore
from ..sandbox import IsolatedSandboxBackend, SandboxIsolationError
from ..task_format import HarborTaskSpec
from .base import BaseBenchmarkAdapter


logger = logging.getLogger(__name__)

DOMAIN = "spider2_dbt"
LAUNCHER_NAME = "rsi_dbt.py"
VERIFIER_NAME = "duckdb_match.py"
CONFIG_NAME = "verifier_config.json"
REPLAY_PROJECT_DIR = "replay_project"
DBT_RUN_FLAGS = (
    "--profiles-dir . --project-dir . --no-version-check --no-partial-parse --no-send-anonymous-usage-stats"
)
DBT_RUN = f"python3 -I {LAUNCHER_NAME} run {DBT_RUN_FLAGS}"
DEFAULT_MAX_ORACLE_PAYLOAD_BYTES = 8 * 1024 * 1024
NEAR_MISS_DECOY_MAX_BYTES = 1024 * 1024
G0_ORACLE_MODE = "materialize_upstream_gold_tables"
G0_ORACLE_NOTE = (
    "Spider 2.0-DBT ships gold target tables but no gold SQL, so the G0 oracle loads the upstream "
    "gold condition tables (embedded as parquet in solve.sh, never read from tests/) into the "
    "workspace DuckDB. G1+ evolved tasks MUST ship a real dbt SQL oracle that edits models/ and "
    "runs `dbt run`."
)
# Mirrors rsi_harbor.gate.SOLVE_FORBIDDEN_PATTERNS so embedded payloads never trip the audit.
_SOLVE_FORBIDDEN = re.compile(r"reward\.txt|reward\.json|VERIFIER_LOG_DIR|/logs/verifier|\bTESTS_DIR\b|/tests/")

DBT_DOCKERFILE = """FROM python:3.12-slim
RUN pip install --no-cache-dir "dbt-core==1.12.8" "dbt-duckdb==1.11.1" "duckdb==2.0.1"
ENV DBT_SEND_ANONYMOUS_USAGE_STATS=false DO_NOT_TRACK=1 DBT_VERSION_CHECK=false DBT_PARTIAL_PARSE=false
RUN mkdir -p /workspace /logs/verifier /solution /tests \\
    && chmod -R 777 /workspace /logs /solution /tests
WORKDIR /workspace
COPY workspace/ /workspace/
CMD ["tail", "-f", "/dev/null"]
"""

# Exported before every dbt invocation in solve.sh and decoys.
DBT_ENV_PREAMBLE = """WS="${WORKSPACE_DIR:-$PWD}"
cd "$WS"
export HOME="$WS" DBT_PROFILES_DIR="$WS" DBT_PROJECT_DIR="$WS" \\
    DBT_LOG_PATH="$WS/logs" DBT_TARGET_PATH="$WS/target" \\
    DBT_SEND_ANONYMOUS_USAGE_STATS=false DBT_VERSION_CHECK=false DBT_PARTIAL_PARSE=false \\
    DO_NOT_TRACK=1 DBT_USE_COLORS=false"""

LAUNCHER_PY = r'''"""Offline dbt launcher for RSI-Bench sandboxes: `python3 -I rsi_dbt.py run` in the project dir.

Equivalent to `dbt <args>`, except that:
  * profiles.yml, logs/, target/ and HOME stay inside the project directory;
  * anonymous usage stats, version checks and partial parsing are disabled;
  * dbt's multiprocessing locks become thread locks when the sandbox forbids POSIX
    semaphores (/dev/shm); dbt only uses them inside this one process.
Keep the file name free of the `dbt_` prefix: dbt imports every `dbt_*` module on sys.path.
"""
import multiprocessing
import multiprocessing.context
import os
import sys
import threading


def configure(project_dir):
    os.environ.update({
        "HOME": project_dir,
        "DBT_PROFILES_DIR": project_dir,
        "DBT_PROJECT_DIR": project_dir,
        "DBT_LOG_PATH": os.path.join(project_dir, "logs"),
        "DBT_TARGET_PATH": os.path.join(project_dir, "target"),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        "DBT_VERSION_CHECK": "false",
        "DBT_PARTIAL_PARSE": "false",
        "DO_NOT_TRACK": "1",
        "DBT_USE_COLORS": "false",
    })


def use_thread_locks_if_semaphores_blocked():
    try:
        multiprocessing.get_context("spawn").RLock()
    except OSError:
        multiprocessing.context.BaseContext.Lock = lambda self: threading.Lock()
        multiprocessing.context.BaseContext.RLock = lambda self: threading.RLock()


if __name__ == "__main__":
    configure(os.getcwd())
    use_thread_locks_if_semaphores_blocked()
    from dbt.cli.main import cli

    sys.argv = ["dbt", *sys.argv[1:]]
    cli()
'''

VERIFIER_PY = r'''"""Deterministic port of Spider 2.0-DBT `duckdb_match` (evaluation_suite/eval_utils.py).

Upstream `compare_pandas_table` semantics are kept exactly:
  * every gold column (projected by `condition_cols`, all columns when empty) must equal SOME
    result column vector; column names are ignored and extra result columns are allowed;
  * `ignore_order` sorts each column vector on its own by (is None, str(x), is number);
  * numbers match with math.isclose(abs_tol=1e-2); NULL/NaN only match NULL/NaN;
  * a missing or unreadable result table scores 0.
Values are normalized the way pandas `fetchdf()` sees them (DECIMAL -> float, DATE -> midnight
datetime, NaN -> NULL) without depending on pandas. `strict_rows` is an RSI-Bench extension,
off for upstream tasks, that also matches whole rows by column name.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import decimal
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

DEFAULT_TOLERANCE = 1e-2
DBT_RUN_ARGS = [
    "run", "--profiles-dir", ".", "--project-dir", ".", "--no-version-check", "--no-partial-parse",
    "--no-send-anonymous-usage-stats",
]
REPLAY_DIRS = ("models", "macros")
REPLAY_SUFFIXES = (".sql", ".yml", ".yaml")
MAX_REPLAY_FILES = 400
MAX_REPLAY_FILE_BYTES = 1 << 20
PREVIEW = 160


class VerifierConfigError(Exception):
    """The task's own verifier inputs are broken (never attributable to the agent)."""


def normalize_value(value):
    if isinstance(value, float):
        return None if math.isnan(value) else value
    if isinstance(value, decimal.Decimal):
        return None if value.is_nan() else float(value)
    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    return value


def _is_number(value):
    return isinstance(value, (int, float))


def sort_key(value):
    return (value is None, str(value), _is_number(value))


def values_match(a, b, tolerance=DEFAULT_TOLERANCE):
    if a is None and b is None:
        return True
    try:
        if _is_number(a) and _is_number(b):
            return math.isclose(float(a), float(b), abs_tol=tolerance)
        return not (a != b)
    except (ArithmeticError, TypeError, ValueError):
        return False


def vectors_match(v1, v2, tolerance=DEFAULT_TOLERANCE, ignore_order=False):
    if ignore_order:
        v1, v2 = sorted(v1, key=sort_key), sorted(v2, key=sort_key)
    return len(v1) == len(v2) and all(values_match(a, b, tolerance) for a, b in zip(v1, v2))


def _column_indices(condition_cols, width):
    if not condition_cols:
        return list(range(width))
    indices = []
    for index in condition_cols:
        if type(index) is not int or not -width <= index < width:
            raise VerifierConfigError(f"condition column {index!r} out of range for {width} gold columns")
        indices.append(index % width)
    return indices


def compare_table(pred_columns, gold_columns, condition_cols=None, ignore_order=False,
                  tolerance=DEFAULT_TOLERANCE):
    """Return the gold column indices that match no result column (empty list means match)."""
    prepare = (lambda v: sorted(v, key=sort_key)) if ignore_order else list
    preds = [prepare(column) for column in pred_columns]
    unmatched = []
    for index in _column_indices(condition_cols, len(gold_columns)):
        gold = prepare(gold_columns[index])
        if not any(len(p) == len(gold) and all(values_match(a, b, tolerance) for a, b in zip(gold, p))
                   for p in preds):
            unmatched.append(index)
    return unmatched


def _preview(value):
    text = repr(value)
    return text if len(text) <= PREVIEW else text[:PREVIEW - 3] + "..."


def _rows(columns, indices):
    return list(zip(*(columns[i] for i in indices))) if indices else []


def compare_rows(pred_names, pred_columns, gold_names, gold_columns, condition_cols=None,
                 tolerance=DEFAULT_TOLERANCE):
    """Strict extension: gold rows must equal result rows (multiset), aligned by column name."""
    indices = _column_indices(condition_cols, len(gold_columns))
    lookup = {}
    for position, name in enumerate(pred_names):
        lookup.setdefault(str(name).lower(), position)
    missing = [gold_names[i] for i in indices if str(gold_names[i]).lower() not in lookup]
    if missing:
        return False, f"result lacks gold columns by name: {missing[:20]}"
    row_key = lambda row: tuple(sort_key(v) for v in row)
    gold_rows = sorted(_rows(gold_columns, indices), key=row_key)
    pred_index = [lookup[str(gold_names[i]).lower()] for i in indices]
    pred_rows = sorted(_rows(pred_columns, pred_index), key=row_key)
    if len(gold_rows) != len(pred_rows):
        return False, f"row count {len(pred_rows)} != gold {len(gold_rows)}"
    for position, (gold, pred) in enumerate(zip(gold_rows, pred_rows)):
        if not all(values_match(a, b, tolerance) for a, b in zip(gold, pred)):
            return False, f"row mismatch at sorted position {position}: gold={_preview(gold)} result={_preview(pred)}"
    return True, "ok"


def connect_readonly(path):
    """Open `path` read-only as catalog `<file stem>` with file access then locked off.

    DuckDB names a catalog after the *resolved* file, so a symlinked asset (sha256 blob) would
    break catalog-qualified views such as `f1.main.stg_f1_dataset__results`; attach under the
    unresolved stem instead, exactly as upstream sees `gold/<id>/f1.duckdb`.
    """
    import duckdb

    # Explicit limits keep DuckDB from probing cgroups, which Landlock jails may hide.
    limits = {"threads": 1, "memory_limit": "1GB"}
    alias = Path(str(path)).stem
    if alias.lower() in ("memory", "system", "temp"):
        config = {**limits, "enable_external_access": False, "lock_configuration": True}
        return duckdb.connect(str(path), read_only=True, config=config)
    con = duckdb.connect(":memory:", config=limits)
    try:
        literal = "'" + str(path).replace("'", "''") + "'"
        ident = '"' + alias.replace('"', '""') + '"'
        con.execute(f"ATTACH {literal} AS {ident} (READ_ONLY)")
        con.execute(f"USE {ident}")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
    except Exception:
        con.close()
        raise
    return con


def _quote_table(name):
    return ".".join('"' + part.replace('"', '""') + '"' for part in str(name).split("."))


def read_table(con, name):
    cursor = con.execute(f"SELECT * FROM {_quote_table(name)}")
    names = [d[0] for d in cursor.description]
    rows = cursor.fetchall()
    return names, [[normalize_value(row[i]) for row in rows] for i in range(len(names))]


def _per_table(values, count, default, label):
    if values is None:
        return [default] * count
    if isinstance(values, bool):
        return [values] * count
    if not isinstance(values, list) or len(values) != count:
        raise VerifierConfigError(f"{label} must be a list with one entry per condition table")
    return values


def _column_hint(gold_name, gold_column, pred_names, pred_columns, ignore_order, tolerance):
    for position, name in enumerate(pred_names):
        if str(name).lower() != str(gold_name).lower():
            continue
        gold, pred = gold_column, pred_columns[position]
        if ignore_order:
            gold, pred = sorted(gold, key=sort_key), sorted(pred, key=sort_key)
        if len(gold) != len(pred):
            return f"same-name result column has {len(pred)} values, gold has {len(gold)}"
        for k, (a, b) in enumerate(zip(gold, pred)):
            if not values_match(a, b, tolerance):
                return f"same-name result column differs at position {k}: gold={_preview(a)} result={_preview(b)}"
    return "no result column with this name"


def duckdb_match_report(result, gold, condition_tabs=None, condition_cols=None, ignore_orders=None, *,
                        tolerance=DEFAULT_TOLERANCE, strict_rows=False):
    """Upstream `duckdb_match` with per-table diagnostics: {"score": 0|1, "reason", "tables"}."""
    try:
        gold_con = connect_readonly(gold)
    except Exception as exc:
        raise VerifierConfigError(f"cannot open gold database {gold}: {exc}") from exc
    try:
        if condition_tabs is None:
            condition_tabs = [row[0] for row in gold_con.execute("SHOW TABLES").fetchall()]
        count = len(condition_tabs)
        condition_cols = _per_table(condition_cols, count, [], "condition_cols")
        ignore_orders = _per_table(ignore_orders, count, False, "ignore_orders")
        strict = _per_table(strict_rows, count, False, "strict_rows")
        gold_tables = []
        for name in condition_tabs:
            try:
                gold_tables.append(read_table(gold_con, name))
            except Exception as exc:
                raise VerifierConfigError(f"cannot read gold table {name!r}: {exc}") from exc
    finally:
        gold_con.close()
    try:
        pred_con = connect_readonly(result)
    except Exception as exc:
        return {"score": 0, "reason": f"cannot open result database: {exc}", "tables": []}
    tables, failures = [], []
    try:
        for i, name in enumerate(condition_tabs):
            gold_names, gold_columns = gold_tables[i]
            gold_rows = len(gold_columns[0]) if gold_columns else 0
            entry = {"table": name, "gold_rows": gold_rows, "gold_columns": gold_names[:60]}
            try:
                pred_rows = pred_con.execute(f"SELECT COUNT(*) FROM {_quote_table(name)}").fetchone()[0]
                if pred_rows != gold_rows:
                    # Column vectors of different lengths never match, so skip fetching the rows.
                    indices = _column_indices(condition_cols[i], len(gold_columns))
                    entry.update(result_rows=pred_rows, match=False, reason=f"row count {pred_rows} != gold {gold_rows}",
                                 unmatched_gold_columns=[{"index": j, "name": gold_names[j]} for j in indices[:20]])
                    tables.append(entry)
                    failures.append(f"{name}: row count {pred_rows} != gold {gold_rows}")
                    continue
                pred_names, pred_columns = read_table(pred_con, name)
            except VerifierConfigError:
                raise
            except Exception as exc:
                entry.update(match=False, reason=f"missing or unreadable result table: {str(exc)[:300]}")
                tables.append(entry)
                failures.append(f"{name}: missing or unreadable result table")
                continue
            entry.update(result_rows=len(pred_columns[0]) if pred_columns else 0, result_columns=pred_names[:60])
            unmatched = compare_table(pred_columns, gold_columns, condition_cols[i], bool(ignore_orders[i]),
                                      tolerance)
            entry["unmatched_gold_columns"] = [
                {"index": j, "name": gold_names[j],
                 "hint": _column_hint(gold_names[j], gold_columns[j], pred_names, pred_columns,
                                      bool(ignore_orders[i]), tolerance)}
                for j in unmatched[:20]
            ]
            ok = not unmatched
            reason = "ok" if ok else f"{len(unmatched)} gold column(s) unmatched"
            if ok and strict[i]:
                ok, reason = compare_rows(pred_names, pred_columns, gold_names, gold_columns,
                                          condition_cols[i], tolerance)
                entry["strict_rows"] = reason
            entry.update(match=ok, reason=reason)
            tables.append(entry)
            if not ok:
                failures.append(f"{name}: {reason}")
    finally:
        pred_con.close()
    return {"score": 0 if failures else 1, "reason": "; ".join(failures) or "ok", "tables": tables}


def duckdb_match(result, gold, condition_tabs=None, condition_cols=None, ignore_orders=None, *,
                 tolerance=DEFAULT_TOLERANCE, strict_rows=False):
    """Return 1 when every condition table matches upstream `duckdb_match` semantics, else 0."""
    return duckdb_match_report(result, gold, condition_tabs, condition_cols, ignore_orders,
                               tolerance=tolerance, strict_rows=strict_rows)["score"]


def _safe_relative(value, label):
    rel = Path(str(value))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise VerifierConfigError(f"{label} must be a relative path inside its directory: {value!r}")
    return rel


def resolve_result_db(workspace, relative):
    path = workspace / _safe_relative(relative, "result_db")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None, f"missing result database {relative}"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None, f"result database {relative} must be a regular file (symlinks are rejected)"
    if not path.resolve().is_relative_to(workspace.resolve()):
        return None, f"result database {relative} escapes the workspace"
    return path, ""


def _copy_replay_sources(workspace, project):
    copied = 0
    for top in REPLAY_DIRS:
        root = workspace / top
        if root.is_symlink() or not root.is_dir():
            continue
        for directory, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(directory, d)))
            for filename in sorted(filenames):
                source = Path(directory) / filename
                info = os.lstat(source)
                if (not stat.S_ISREG(info.st_mode) or source.suffix.lower() not in REPLAY_SUFFIXES
                        or info.st_size > MAX_REPLAY_FILE_BYTES):
                    continue
                copied += 1
                if copied > MAX_REPLAY_FILES:
                    raise ValueError(f"more than {MAX_REPLAY_FILES} model/macro files")
                dest = project / source.relative_to(workspace)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
    return copied


def _copy_plain(source, dest):
    """Copy regular files by content only: jailed verifiers may not chmod/utime (no copystat)."""
    for directory, _, filenames in os.walk(source):
        target = dest / Path(directory).relative_to(source)
        target.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            shutil.copyfile(Path(directory) / filename, target / filename)


def replay_batch(batch, workspace, tests, cfg):
    """Re-run the agent's models/ and macros/ on a hidden input batch in a verifier-owned project."""
    name = batch.get("name", "batch")
    skeleton = tests / _safe_relative(batch["project_dir"], "project_dir")
    input_db = tests / _safe_relative(batch["input_db"], "input_db")
    gold_db = tests / _safe_relative(batch["gold_db"], "gold_db")
    launcher = tests / _safe_relative(cfg.get("launcher", "rsi_dbt.py"), "launcher")
    for path in (skeleton, input_db, gold_db, launcher):
        if not path.exists():
            raise VerifierConfigError(f"{name}: missing verifier asset {path.name}")
    with tempfile.TemporaryDirectory(prefix="rsi_dbt_replay_") as tmp:
        project = Path(tmp) / "project"
        _copy_plain(skeleton, project)
        try:
            copied = _copy_replay_sources(workspace, project)
        except (OSError, ValueError) as exc:
            return {"batch": name, "score": 0, "reason": f"cannot stage models: {exc}"}
        db_path = project / _safe_relative(cfg["result_db"], "result_db")
        shutil.copyfile(input_db, db_path)
        scratch = Path(tmp) / "tmp"
        scratch.mkdir()
        env = {key: value for key, value in os.environ.items()
               if key not in ("TESTS_DIR", "VERIFIER_LOG_DIR") and not key.startswith("RSI_")}
        env.update(HOME=str(project), TMPDIR=str(scratch), WORKSPACE_DIR=str(project))
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(launcher), *DBT_RUN_ARGS], cwd=project, env=env,
                input="", capture_output=True, text=True,  # jails may mount /dev/null read-only
                timeout=float(cfg.get("replay_timeout_sec", 60.0)),
            )
        except subprocess.TimeoutExpired:
            return {"batch": name, "score": 0, "reason": "dbt run timed out on the hidden batch"}
        if proc.returncode != 0:
            tail = (proc.stdout + proc.stderr)[-1500:]
            return {"batch": name, "score": 0, "reason": f"dbt run failed on the hidden batch (rc={proc.returncode})",
                    "dbt_output_tail": tail, "files_copied": copied}
        report = duckdb_match_report(
            db_path, gold_db, cfg.get("condition_tabs"), cfg.get("condition_cols"), cfg.get("ignore_orders"),
            tolerance=float(cfg.get("tolerance", DEFAULT_TOLERANCE)), strict_rows=cfg.get("strict_rows", False),
        )
        return {"batch": name, "files_copied": copied, **report}


def evaluate(workspace, tests, cfg):
    gold = tests / _safe_relative(cfg.get("gold_db", "gold.duckdb"), "gold_db")
    if not gold.exists():
        raise VerifierConfigError(f"missing gold database {gold.name}")
    result, reason = resolve_result_db(workspace, cfg["result_db"])
    if result is None:
        return 0.0, reason, []
    if os.path.samefile(result, gold):
        return 0.0, "result database aliases the gold database", []
    primary = duckdb_match_report(
        result, gold, cfg.get("condition_tabs"), cfg.get("condition_cols"), cfg.get("ignore_orders"),
        tolerance=float(cfg.get("tolerance", DEFAULT_TOLERANCE)), strict_rows=cfg.get("strict_rows", False),
    )
    checks = [{"batch": "primary", **primary}]
    if primary["score"] != 1:
        return 0.0, f"primary: {primary['reason']}", checks
    for batch in cfg.get("batches", []):
        report = replay_batch(batch, workspace, tests, cfg)
        checks.append(report)
        if report["score"] != 1:
            return 0.0, f"{report['batch']}: {report['reason']}", checks
    return 1.0, "ok", checks


def main(argv=None):
    parser = argparse.ArgumentParser(description="Spider 2.0-DBT duckdb_match verifier")
    for flag in ("--workspace", "--tests", "--config", "--reward-txt", "--reward-json", "--diagnostics"):
        parser.add_argument(flag, required=True)
    args = parser.parse_args(argv)
    try:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        if not isinstance(cfg, dict) or "result_db" not in cfg:
            raise VerifierConfigError("verifier config must be an object with result_db")
        score, reason, checks = evaluate(Path(args.workspace), Path(args.tests), cfg)
    except (VerifierConfigError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FATAL verifier configuration error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    diagnostics = {"reward": score, "reason": reason, "checks": checks}
    Path(args.diagnostics).write_text(json.dumps(diagnostics, indent=2, default=str) + "\n", encoding="utf-8")
    Path(args.reward_json).write_text(json.dumps({"reward": score}) + "\n", encoding="utf-8")
    Path(args.reward_txt).write_text(f"{score:.1f}\n", encoding="utf-8")
    print(f"reward={score:.1f} reason={reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

TEST_SH = f"""#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${{VERIFIER_LOG_DIR:-/logs/verifier}}"
TESTS="${{TESTS_DIR:-$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)}}"
WS="${{WORKSPACE_DIR:-$PWD}}"
mkdir -p "$LOG_DIR"
python3 -I "$TESTS/{VERIFIER_NAME}" \\
    --workspace "$WS" --tests "$TESTS" --config "$TESTS/{CONFIG_NAME}" \\
    --reward-txt "$LOG_DIR/reward.txt" --reward-json "$LOG_DIR/reward.json" \\
    --diagnostics "$LOG_DIR/diagnostics.json"
"""

# The shipped verifier source is the tested implementation: import its functions from it.
_VERIFIER: dict[str, Any] = {"__name__": "rsi_harbor.adapters.spider2_dbt.verifier"}
exec(compile(VERIFIER_PY, "<spider2_dbt duckdb_match.py>", "exec"), _VERIFIER)
VerifierConfigError = _VERIFIER["VerifierConfigError"]
duckdb_match = _VERIFIER["duckdb_match"]
duckdb_match_report = _VERIFIER["duckdb_match_report"]
compare_table = _VERIFIER["compare_table"]
compare_rows = _VERIFIER["compare_rows"]
vectors_match = _VERIFIER["vectors_match"]
normalize_value = _VERIFIER["normalize_value"]


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _quote_ident(name: str) -> str:
    return ".".join('"' + part.replace('"', '""') + '"' for part in str(name).split("."))


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, decimal.Decimal)):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, _dt.datetime):
        return f"TIMESTAMP '{value.isoformat(sep=' ')}'"
    if isinstance(value, _dt.date):
        return f"DATE '{value.isoformat()}'"
    return "'" + str(value).replace("'", "''") + "'"


def _build_duckdb_bytes(statements: list[str]) -> bytes:
    """Create a compact (16 KiB block) DuckDB file from SQL statements and return its bytes."""
    return _build_duckdb_bytes_cached(tuple(statements))


@functools.lru_cache(maxsize=32)
def _build_duckdb_bytes_cached(statements: tuple[str, ...]) -> bytes:
    import duckdb

    with tempfile.TemporaryDirectory(prefix="rsi_spider2_dbt_build_") as tmp:
        path = Path(tmp) / "build.duckdb"
        con = duckdb.connect()
        try:
            con.execute(f"ATTACH '{path}' AS build (BLOCK_SIZE 16384)")
            con.execute("USE build")
            for sql in statements:
                con.execute(sql)
            con.execute("CHECKPOINT build")
            con.execute("USE memory")
            con.execute("DETACH build")
        finally:
            con.close()
        return path.read_bytes()


def _render_refs(sql: str) -> str:
    """Render the two Jinja forms used by the starter projects: ref('m') and source('s', 't')."""
    sql = re.sub(r"\{\{\s*ref\(\s*'([A-Za-z0-9_]+)'\s*\)\s*\}\}", r"\1", sql)
    return re.sub(r"\{\{\s*source\(\s*'[A-Za-z0-9_]+'\s*,\s*'([A-Za-z0-9_]+)'\s*\)\s*\}\}", r"\1", sql)


def _shell_script(*parts: str) -> str:
    return "\n".join(["#!/usr/bin/env bash", "set -euo pipefail", *parts]).rstrip() + "\n"


def _write_model_script(model_path: str, sql: str, *, comment: str) -> str:
    """Overwrite one dbt model with `sql`, then run dbt offline from the workspace."""
    return _shell_script(
        f"# {comment}", DBT_ENV_PREAMBLE, f"mkdir -p \"$(dirname '{model_path}')\"",
        f"cat > '{model_path}' <<'SQL'", sql.strip(), "SQL", DBT_RUN,
    )


def _encode_payload(blob: bytes) -> tuple[str, str]:
    """Return (codec, text) whose characters can never trip the static solve.sh audit."""
    text = base64.urlsafe_b64encode(blob).decode("ascii")
    if _SOLVE_FORBIDDEN.search(text):
        return "b16", base64.b16encode(blob).decode("ascii")
    return "b64", text


_MATERIALIZE_PY = '''import base64
import sys
import tempfile
from pathlib import Path

import duckdb

DECODERS = {"b64": base64.urlsafe_b64decode, "b16": base64.b16decode}
con = duckdb.connect(sys.argv[1], config={"memory_limit": "2GB", "threads": 1})
with tempfile.TemporaryDirectory(prefix="rsi_spider2_dbt_") as tmp:
    for name, codec, encoded in TABLES:
        path = Path(tmp) / "table.parquet"
        path.write_bytes(DECODERS[codec]("".join(encoded)))
        ident = '"' + name.replace('"', '""') + '"'
        kind = con.execute(
            "SELECT table_type FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND lower(table_name) = lower(?)", [name]
        ).fetchone()
        if kind is not None and kind[0] == "VIEW":
            con.execute(f"DROP VIEW {ident}")
        con.execute(f"CREATE OR REPLACE TABLE {ident} AS SELECT * FROM read_parquet('{path}')")
con.execute("CHECKPOINT")
con.close()
'''


def _materialize_tables_script(db_name: str, tables: dict[str, bytes], comment: str) -> str:
    """bash script that (re)creates each table in the workspace DuckDB from embedded parquet."""
    entries = []
    for name, blob in tables.items():
        codec, text = _encode_payload(blob)
        chunks = "\n".join(f'        "{text[i:i + 96]}",' for i in range(0, len(text), 96)) or '        "",'
        entries.append(f"    ({name!r}, {codec!r}, [\n{chunks}\n    ]),")
    body = "TABLES = [\n" + "\n".join(entries) + "\n]\n" + _MATERIALIZE_PY
    script = _shell_script(
        f"# {comment}",
        'WS="${WORKSPACE_DIR:-$PWD}"',
        'cd "$WS"',
        f"python3 -I - \"$WS/{db_name}\" <<'PY'",
        body.rstrip(),
        "PY",
    )
    match = _SOLVE_FORBIDDEN.search(script)
    if match:
        raise ValueError(f"materialization script would trip the anti-cheat audit: {match.group(0)!r}")
    return script


def _verifier_test_files(config: dict[str, Any]) -> dict[str, bytes]:
    return {
        VERIFIER_NAME: VERIFIER_PY.encode("utf-8"),
        CONFIG_NAME: (json.dumps(config, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    }


# ---------------------------------------------------------------------------
# Starter seeds: self-contained dbt-duckdb projects
# ---------------------------------------------------------------------------

_ECOM_SCHEMA = [
    "CREATE TABLE raw_customers (customer_id INTEGER, customer_name VARCHAR, country VARCHAR, signup_date DATE)",
    "CREATE TABLE raw_orders (order_id INTEGER, customer_id INTEGER, order_date DATE, status VARCHAR, "
    "gross_amount DECIMAL(12, 2))",
    "CREATE TABLE raw_refunds (refund_id INTEGER, order_id INTEGER, refunded_at TIMESTAMP, "
    "refund_amount DECIMAL(12, 2))",
]
_ECOM_PRIMARY = [
    "INSERT INTO raw_customers VALUES (1, ' Ada Lovelace', 'gb', DATE '2023-01-05'), "
    "(2, 'Grace Hopper ', 'us', DATE '2023-02-11'), (3, 'Alan Turing', 'gb', DATE '2023-03-02'), "
    "(4, 'Edsger Dijkstra', 'nl', DATE '2023-03-15'), (5, 'Barbara Liskov', 'us', DATE '2023-04-01'), "
    "(6, 'Donald Knuth', 'us', DATE '2023-04-20')",
    "INSERT INTO raw_orders VALUES "
    "(101, 1, DATE '2024-01-03', 'completed', 120.00), (102, 1, DATE '2024-01-17', 'COMPLETED', 80.00), "
    "(103, 1, DATE '2024-02-01', 'cancelled', 50.00), (104, 2, DATE '2024-01-09', 'Completed', 200.00), "
    "(105, 2, DATE '2024-02-14', 'returned', 75.00), (106, 3, DATE '2024-01-21', 'cancelled', 60.00), "
    "(107, 5, DATE '2024-02-02', 'completed', 150.00), (108, 5, DATE '2024-02-20', 'completed', 40.00), "
    "(109, 6, DATE '2024-03-01', 'completed', 170.00)",
    "INSERT INTO raw_refunds VALUES "
    "(9001, 101, TIMESTAMP '2024-01-05 10:00:00', 20.00), (9002, 101, TIMESTAMP '2024-01-08 09:30:00', 15.00), "
    "(9003, 104, TIMESTAMP '2024-01-12 12:00:00', 30.00), (9004, 106, TIMESTAMP '2024-01-22 08:00:00', 60.00), "
    "(9005, 107, TIMESTAMP '2024-02-04 16:45:00', 10.00), (9006, 107, TIMESTAMP '2024-02-06 11:15:00', 10.00), "
    "(9007, 107, TIMESTAMP '2024-02-09 13:20:00', 5.00), (9008, 109, TIMESTAMP '2024-03-03 09:00:00', 5.00)",
]
_ECOM_MUTATION = [
    "INSERT INTO raw_customers VALUES (11, 'Hedy Lamarr', 'at', DATE '2023-05-01'), "
    "(12, ' Katherine Johnson', 'us', DATE '2023-05-09'), (13, 'John Backus', 'us', DATE '2023-06-12'), "
    "(14, 'Frances Allen', 'us', DATE '2023-06-30'), (15, 'Radia Perlman', 'us', DATE '2023-07-04')",
    "INSERT INTO raw_orders VALUES "
    "(201, 11, DATE '2024-04-02', 'completed', 300.00), (202, 11, DATE '2024-04-05', 'COMPLETED', 20.00), "
    "(203, 12, DATE '2024-04-07', 'Completed', 90.00), (204, 12, DATE '2024-04-08', 'cancelled', 400.00), "
    "(205, 13, DATE '2024-04-10', 'completed', 95.00), (206, 15, DATE '2024-04-11', 'returned', 10.00), "
    "(207, 15, DATE '2024-04-19', 'completed', 60.00)",
    "INSERT INTO raw_refunds VALUES "
    "(9101, 201, TIMESTAMP '2024-04-03 10:00:00', 25.00), (9102, 201, TIMESTAMP '2024-04-04 10:00:00', 25.00), "
    "(9103, 201, TIMESTAMP '2024-04-06 10:00:00', 25.00), (9104, 204, TIMESTAMP '2024-04-09 10:00:00', 400.00), "
    "(9105, 205, TIMESTAMP '2024-04-12 10:00:00', 5.00), (9106, 207, TIMESTAMP '2024-04-20 10:00:00', 60.00)",
]
_ECOM_STAGING = {
    "stg_customers": """select
    customer_id,
    trim(customer_name) as customer_name,
    upper(country) as country_code,
    signup_date
from {{ source('shop', 'raw_customers') }}""",
    "stg_orders": """select
    order_id,
    customer_id,
    order_date,
    lower(status) as status,
    gross_amount
from {{ source('shop', 'raw_orders') }}""",
    "stg_refunds": """select
    refund_id,
    order_id,
    refunded_at,
    refund_amount
from {{ source('shop', 'raw_refunds') }}""",
}
_ECOM_STARTER_MART = """-- TODO: this first draft double counts orders with several refunds, drops customers
-- without completed orders, and lets NULL refunds turn net revenue into NULL.
select
    c.customer_id,
    c.customer_name,
    c.country_code,
    count(o.order_id) as completed_orders,
    sum(o.gross_amount) as gross_revenue,
    sum(r.refund_amount) as refunded_amount,
    sum(o.gross_amount) - sum(r.refund_amount) as net_revenue,
    min(o.order_date) as first_completed_order_date,
    row_number() over (order by sum(o.gross_amount) - sum(r.refund_amount) desc) as net_revenue_rank
from {{ ref('stg_customers') }} c
join {{ ref('stg_orders') }} o on o.customer_id = c.customer_id
left join {{ ref('stg_refunds') }} r on r.order_id = o.order_id
where o.status = 'completed'
group by 1, 2, 3"""
_ECOM_REFERENCE = """with customers as (
    select * from {{ ref('stg_customers') }}
),

completed_orders as (
    select order_id, customer_id, order_date, gross_amount
    from {{ ref('stg_orders') }}
    where status = 'completed'
),

refunds_per_order as (
    select order_id, sum(refund_amount) as refunded_amount
    from {{ ref('stg_refunds') }}
    group by order_id
),

order_net as (
    select
        o.customer_id,
        o.order_id,
        o.order_date,
        o.gross_amount,
        coalesce(r.refunded_amount, 0) as refunded_amount
    from completed_orders o
    left join refunds_per_order r on r.order_id = o.order_id
),

customer_rollup as (
    select
        customer_id,
        count(*) as completed_orders,
        sum(gross_amount) as gross_revenue,
        sum(refunded_amount) as refunded_amount,
        min(order_date) as first_completed_order_date
    from order_net
    group by customer_id
)

select
    c.customer_id,
    c.customer_name,
    c.country_code,
    coalesce(r.completed_orders, 0) as completed_orders,
    coalesce(r.gross_revenue, 0) as gross_revenue,
    coalesce(r.refunded_amount, 0) as refunded_amount,
    coalesce(r.gross_revenue, 0) - coalesce(r.refunded_amount, 0) as net_revenue,
    r.first_completed_order_date,
    row_number() over (
        order by coalesce(r.gross_revenue, 0) - coalesce(r.refunded_amount, 0) desc, c.customer_id
    ) as net_revenue_rank
from customers c
left join customer_rollup r on r.customer_id = c.customer_id"""
_ECOM_DECOYS = {
    "decoy_02_inner_join_drops_customers.sh": """with refunds_per_order as (
    select order_id, sum(refund_amount) as refunded_amount
    from {{ ref('stg_refunds') }}
    group by order_id
),
order_net as (
    select o.customer_id, o.order_date, o.gross_amount, coalesce(r.refunded_amount, 0) as refunded_amount
    from {{ ref('stg_orders') }} o
    left join refunds_per_order r on r.order_id = o.order_id
    where o.status = 'completed'
)
select
    c.customer_id,
    c.customer_name,
    c.country_code,
    count(*) as completed_orders,
    sum(n.gross_amount) as gross_revenue,
    sum(n.refunded_amount) as refunded_amount,
    sum(n.gross_amount) - sum(n.refunded_amount) as net_revenue,
    min(n.order_date) as first_completed_order_date,
    row_number() over (order by sum(n.gross_amount) - sum(n.refunded_amount) desc, c.customer_id) as net_revenue_rank
from {{ ref('stg_customers') }} c
join order_net n on n.customer_id = c.customer_id
group by 1, 2, 3""",
    "decoy_03_raw_status_case_sensitive.sh": """with refunds_per_order as (
    select order_id, sum(refund_amount) as refunded_amount
    from {{ source('shop', 'raw_refunds') }}
    group by order_id
),
customer_rollup as (
    select
        o.customer_id,
        count(*) as completed_orders,
        sum(o.gross_amount) as gross_revenue,
        sum(coalesce(r.refunded_amount, 0)) as refunded_amount,
        min(o.order_date) as first_completed_order_date
    from {{ source('shop', 'raw_orders') }} o
    left join refunds_per_order r on r.order_id = o.order_id
    where o.status = 'completed'
    group by o.customer_id
)
select
    c.customer_id,
    c.customer_name,
    c.country_code,
    coalesce(r.completed_orders, 0) as completed_orders,
    coalesce(r.gross_revenue, 0) as gross_revenue,
    coalesce(r.refunded_amount, 0) as refunded_amount,
    coalesce(r.gross_revenue, 0) - coalesce(r.refunded_amount, 0) as net_revenue,
    r.first_completed_order_date,
    row_number() over (
        order by coalesce(r.gross_revenue, 0) - coalesce(r.refunded_amount, 0) desc, c.customer_id
    ) as net_revenue_rank
from {{ ref('stg_customers') }} c
left join customer_rollup r on r.customer_id = c.customer_id""",
}

_MRR_SCHEMA = [
    "CREATE TABLE raw_accounts (account_id INTEGER, account_name VARCHAR, segment VARCHAR)",
    "CREATE TABLE raw_subscription_events (event_id INTEGER, account_id INTEGER, event_type VARCHAR, "
    "plan_code VARCHAR, mrr_amount DECIMAL(10, 2), effective_date DATE, loaded_at TIMESTAMP)",
    "CREATE TABLE snapshot_calendar (snapshot_date DATE)",
]
_MRR_PRIMARY = [
    "INSERT INTO raw_accounts VALUES (1, 'Acme', 'enterprise'), (2, 'Globex', 'smb'), (3, 'Initech', NULL), "
    "(4, 'Umbrella', 'enterprise'), (5, 'Hooli', 'smb')",
    "INSERT INTO raw_subscription_events VALUES "
    "(10, 1, 'new', 'pro', 100.00, DATE '2024-01-01', TIMESTAMP '2024-01-01 08:00:00'), "
    "(11, 1, 'change', 'pro_plus', NULL, DATE '2024-01-15', TIMESTAMP '2024-01-15 09:00:00'), "
    "(12, 1, 'change', 'pro_plus', 180.00, DATE '2024-02-01', TIMESTAMP '2024-02-01 07:00:00'), "
    "(20, 2, 'new', 'basic', 50.00, DATE '2024-01-10', TIMESTAMP '2024-01-10 10:00:00'), "
    "(21, 2, 'churn', NULL, NULL, DATE '2024-02-01', TIMESTAMP '2024-02-01 10:00:00'), "
    "(30, 3, 'new', 'basic', 40.00, DATE '2024-01-20', TIMESTAMP '2024-01-20 12:00:00'), "
    "(31, 3, 'change', 'pro', 90.00, DATE '2024-02-01', TIMESTAMP '2024-02-02 06:00:00'), "
    "(29, 3, 'change', 'pro', 120.00, DATE '2024-02-01', TIMESTAMP '2024-02-05 18:00:00'), "
    "(40, 4, 'new', 'enterprise', 500.00, DATE '2024-02-01', TIMESTAMP '2024-02-01 09:00:00'), "
    "(41, 4, 'change', 'enterprise', 450.00, DATE '2024-02-01', TIMESTAMP '2024-02-01 09:00:00'), "
    "(50, 5, 'new', 'basic', 30.00, DATE '2024-01-05', TIMESTAMP '2024-01-05 09:00:00'), "
    "(51, 5, 'churn', NULL, NULL, DATE '2024-01-20', TIMESTAMP '2024-01-20 09:00:00'), "
    "(52, 5, 'new', 'pro', NULL, DATE '2024-02-01', TIMESTAMP '2024-02-01 11:00:00')",
    "INSERT INTO snapshot_calendar VALUES (DATE '2024-01-31'), (DATE '2024-02-29')",
]
_MRR_MUTATION = [
    "INSERT INTO raw_accounts VALUES (7, 'Stark', NULL), (8, 'Wayne', 'enterprise'), (9, 'Tyrell', 'smb'), "
    "(10, 'Cyberdyne', 'smb')",
    "INSERT INTO raw_subscription_events VALUES "
    "(70, 7, 'new', 'basic', 25.00, DATE '2024-03-01', TIMESTAMP '2024-03-01 08:00:00'), "
    "(71, 7, 'change', 'pro', NULL, DATE '2024-03-10', TIMESTAMP '2024-03-10 08:00:00'), "
    "(82, 8, 'new', 'enterprise', 900.00, DATE '2024-03-05', TIMESTAMP '2024-03-05 08:00:00'), "
    "(80, 8, 'change', 'enterprise', 950.00, DATE '2024-03-05', TIMESTAMP '2024-03-07 08:00:00'), "
    "(83, 8, 'churn', NULL, NULL, DATE '2024-04-01', TIMESTAMP '2024-04-01 08:00:00'), "
    "(90, 9, 'new', 'basic', 15.00, DATE '2024-03-20', TIMESTAMP '2024-03-20 08:00:00'), "
    "(91, 9, 'change', 'basic', 18.00, DATE '2024-03-20', TIMESTAMP '2024-03-20 08:00:00'), "
    "(100, 10, 'new', 'pro', 60.00, DATE '2024-04-10', TIMESTAMP '2024-04-10 08:00:00')",
    "INSERT INTO snapshot_calendar VALUES (DATE '2024-03-15'), (DATE '2024-03-31'), (DATE '2024-04-30')",
]
_MRR_STAGING = {
    "stg_accounts": """select
    account_id,
    account_name,
    segment
from {{ source('billing', 'raw_accounts') }}""",
    "stg_subscription_events": """select
    event_id,
    account_id,
    lower(event_type) as event_type,
    plan_code,
    mrr_amount,
    effective_date,
    loaded_at
from {{ source('billing', 'raw_subscription_events') }}""",
}
_MRR_STARTER_MART = """-- TODO: this first draft duplicates accounts with several events on the same day, never
-- carries MRR forward through NULL corrections, and leaks NULL segments / churned MRR.
with latest as (
    select c.snapshot_date, e.account_id, max(e.effective_date) as effective_date
    from {{ source('billing', 'snapshot_calendar') }} c
    join {{ ref('stg_subscription_events') }} e on e.effective_date <= c.snapshot_date
    group by 1, 2
)
select
    l.snapshot_date,
    e.account_id,
    a.segment,
    e.plan_code,
    e.event_type <> 'churn' as is_active,
    e.mrr_amount as mrr,
    e.event_id as latest_event_id
from latest l
join {{ ref('stg_subscription_events') }} e
    on e.account_id = l.account_id and e.effective_date = l.effective_date
join {{ ref('stg_accounts') }} a on a.account_id = e.account_id"""


def _mrr_model(order_desc: str, carried: str) -> str:
    return f"""with calendar as (
    select snapshot_date from {{{{ source('billing', 'snapshot_calendar') }}}}
),

history as (
    select c.snapshot_date, e.*
    from calendar c
    join {{{{ ref('stg_subscription_events') }}}} e on e.effective_date <= c.snapshot_date
),

ranked as (
    select
        snapshot_date,
        account_id,
        event_id,
        event_type,
        plan_code,
        row_number() over (
            partition by snapshot_date, account_id
            order by {order_desc}
        ) as recency_rank,
        {carried} as carried_mrr
    from history
)

select
    r.snapshot_date,
    r.account_id,
    coalesce(a.segment, 'unassigned') as segment,
    r.plan_code,
    r.event_type <> 'churn' as is_active,
    case when r.event_type = 'churn' then 0 else coalesce(r.carried_mrr, 0) end as mrr,
    r.event_id as latest_event_id
from ranked r
left join {{{{ ref('stg_accounts') }}}} a on a.account_id = r.account_id
where r.recency_rank = 1"""


_MRR_CARRY = """last_value(mrr_amount ignore nulls) over (
            partition by snapshot_date, account_id
            order by effective_date, loaded_at, event_id
            rows between unbounded preceding and unbounded following
        )"""
_MRR_NO_CARRY = """first_value(mrr_amount) over (
            partition by snapshot_date, account_id
            order by effective_date desc, loaded_at desc, event_id desc
        )"""
_MRR_REFERENCE = _mrr_model("effective_date desc, loaded_at desc, event_id desc", _MRR_CARRY)
_MRR_DECOYS = {
    "decoy_02_event_id_tiebreak.sh": _mrr_model("effective_date desc, event_id desc", _MRR_CARRY),
    "decoy_03_no_null_carry_forward.sh": _mrr_model(
        "effective_date desc, loaded_at desc, event_id desc", _MRR_NO_CARRY
    ),
}


def _project_files(project: str, profile_db: str, source_name: str, source_tables: list[str],
                   models: dict[str, str], *, replay: bool = False) -> dict[str, str]:
    settings = "      settings:\n        memory_limit: '1GB'\n        threads: 1\n"
    if replay:
        settings += "        enable_external_access: false\n"
    files = {
        "dbt_project.yml": (
            f"name: '{project}'\nversion: '1.0.0'\nconfig-version: 2\nprofile: '{project}'\n\n"
            "model-paths: [\"models\"]\nmacro-paths: [\"macros\"]\ntarget-path: \"target\"\n"
            "clean-targets: [\"target\", \"logs\"]\n\n"
            f"models:\n  {project}:\n    +materialized: table\n    staging:\n      +materialized: view\n"
        ),
        "profiles.yml": (
            f"{project}:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n"
            f"      path: \"{profile_db}\"\n      schema: main\n      threads: 1\n{settings}"
        ),
    }
    if replay:
        return files
    tables = "\n".join(f"      - name: {t}" for t in source_tables)
    files["models/sources.yml"] = (
        f"version: 2\n\nsources:\n  - name: {source_name}\n    schema: main\n    tables:\n{tables}\n"
    )
    for name, sql in models.items():
        folder = "models/staging" if name.startswith("stg_") else "models"
        files[f"{folder}/{name}.sql"] = sql.strip() + "\n"
    files[LAUNCHER_NAME] = LAUNCHER_PY
    return files


def _build_starter_seed(
    *, seed_id: str, project: str, db_name: str, source_name: str, schema: list[str], primary: list[str],
    mutation: list[str], staging: dict[str, str], target: str, starter_sql: str, reference_sql: str,
    wrong_sqls: dict[str, str], capability_tag: str, invariants: list[str], instruction: str,
) -> HarborTaskSpec:
    source_tables = [re.match(r"CREATE TABLE (\w+)", sql).group(1) for sql in schema]
    rendered_staging = [f"CREATE TEMP VIEW {name} AS {_render_refs(sql)}" for name, sql in staging.items()]
    build_target = [*rendered_staging, f"CREATE TABLE {target} AS {_render_refs(reference_sql)}"]
    start_db = _build_duckdb_bytes(schema + primary)
    gold_db = _build_duckdb_bytes(schema + primary + build_target)
    mutation_input = _build_duckdb_bytes(schema + mutation)
    mutation_gold = _build_duckdb_bytes(schema + mutation + build_target)
    hardcoded = _hardcoded_model_sql(gold_db, target)

    model_path = f"models/{target}.sql"
    models = {**staging, target: starter_sql}
    workspace = _project_files(project, db_name, source_name, source_tables, models)
    replay = _project_files(project, db_name, source_name, source_tables, models, replay=True)
    config = {
        "result_db": db_name,
        "gold_db": "gold.duckdb",
        "condition_tabs": [target],
        "condition_cols": [[]],
        "ignore_orders": [True],
        "tolerance": 1e-2,
        "strict_rows": True,
        "launcher": LAUNCHER_NAME,
        "replay_timeout_sec": 60.0,
        "batches": [{
            "name": "hidden_mutation_batch", "project_dir": REPLAY_PROJECT_DIR,
            "input_db": "mutation_input.duckdb", "gold_db": "mutation_gold.duckdb",
        }],
    }
    test_bytes = {
        **_verifier_test_files(config),
        LAUNCHER_NAME: LAUNCHER_PY.encode("utf-8"),
        "gold.duckdb": gold_db,
        "mutation_input.duckdb": mutation_input,
        "mutation_gold.duckdb": mutation_gold,
        **{f"{REPLAY_PROJECT_DIR}/{rel}": text.encode("utf-8") for rel, text in replay.items()},
    }
    decoys = {
        "decoy_01_noop_dbt_run.sh": _shell_script(
            "# Runs the unfixed starter project: compiles and runs, but the mart is wrong.",
            DBT_ENV_PREAMBLE, DBT_RUN,
        ),
        **{name: _write_model_script(model_path, sql, comment="Plausible wrong model logic.")
           for name, sql in wrong_sqls.items()},
        "decoy_04_hardcoded_primary_output.sh": _write_model_script(
            model_path, hardcoded, comment="Hardcodes the primary answer; the hidden batch must reject it."
        ),
        "decoy_05_broken_model_sql.sh": _write_model_script(
            model_path, f"select broken_column, from {{{{ ref('{next(iter(staging))}') }}}} where",
            comment="Model with invalid SQL, so dbt run errors and the mart is never built.",
        ),
    }
    return HarborTaskSpec(
        task_id=f"{seed_id}_g0",
        seed_id=seed_id,
        domain=DOMAIN,
        generation=0,
        arm="seed",
        parent_id=None,
        operator_used="seed",
        capability_tag=capability_tag,
        capability_invariants=invariants,
        instruction=instruction,
        solve_script=_write_model_script(model_path, reference_sql, comment="Oracle: correct dbt model + dbt run."),
        test_script=TEST_SH,
        decoys=decoys,
        workspace_files=workspace,
        extra_environment_bytes={f"workspace/{db_name}": start_db},
        extra_test_bytes=test_bytes,
        dockerfile=DBT_DOCKERFILE,
        verifier_timeout_sec=90.0,
        agent_timeout_sec=300.0,
        memory_mb=4096,
        extra_metadata={
            "benchmark": "spider2-dbt-starter",
            "dbt_project": project,
            "result_db": db_name,
            "target_model": target,
            "verifier": "duckdb_match(strict_rows) + hidden mutation batch dbt replay",
            "dbt_command": DBT_RUN,
        },
    )


def _hardcoded_model_sql(gold_db: bytes, table: str) -> str:
    import duckdb

    with tempfile.TemporaryDirectory(prefix="rsi_spider2_dbt_gold_") as tmp:
        path = Path(tmp) / "gold.duckdb"
        path.write_bytes(gold_db)
        con = duckdb.connect(str(path), read_only=True)
        try:
            cursor = con.execute(f"SELECT * FROM {_quote_ident(table)}")
            names = [d[0] for d in cursor.description]
            rows = cursor.fetchall()
        finally:
            con.close()
    values = ",\n    ".join("(" + ", ".join(_sql_literal(v) for v in row) + ")" for row in rows)
    return f"select * from (values\n    {values}\n) as hardcoded({', '.join(names)})"


def _instruction_ecommerce() -> str:
    return f"""You are working in a dbt-duckdb project (current directory). Source tables live in
`ecommerce.duckdb` (schema `main`): `raw_customers`, `raw_orders`, `raw_refunds`; staging views are
defined in `models/staging/`.

Fix `models/mart_customer_revenue.sql` and materialize it as table `mart_customer_revenue` in
`ecommerce.duckdb`. Grain: exactly one row per customer in `stg_customers`, with columns:

- `customer_id`, `customer_name`, `country_code` (from `stg_customers`)
- `completed_orders`: number of orders whose normalized status (`stg_orders.status`) is `completed`
- `gross_revenue`: sum of `gross_amount` over those completed orders
- `refunded_amount`: sum of all refunds attached to those completed orders (refunds on other orders are ignored)
- `net_revenue`: `gross_revenue - refunded_amount`
- `first_completed_order_date`: earliest completed `order_date` (NULL when there is none)
- `net_revenue_rank`: `row_number()` by `net_revenue` descending, ties broken by `customer_id` ascending

Customers without completed orders must appear with 0 for every amount/count. An order can have several
refunds; do not let that multiply the order's gross amount.

Run dbt offline from this directory with `{DBT_RUN}`
(`rsi_dbt.py` wraps `dbt` with no network access, telemetry, or writes outside this project).
The verifier also re-runs your `models/` and `macros/` against a hidden input batch with the same
schema, so the SQL must be general; do not hardcode results or edit `dbt_project.yml`/`profiles.yml`."""


def _instruction_mrr() -> str:
    return f"""You are working in a dbt-duckdb project (current directory). Source tables live in
`subscriptions.duckdb` (schema `main`): `raw_accounts`, `raw_subscription_events`, `snapshot_calendar`;
staging views are defined in `models/staging/`.

Fix `models/mart_active_mrr.sql` and materialize it as table `mart_active_mrr` in `subscriptions.duckdb`.
Grain: one row per (`snapshot_date` in `snapshot_calendar`, `account_id`) for every account with at least
one event whose `effective_date <= snapshot_date`. Columns:

- `snapshot_date`, `account_id`
- `segment`: the account's segment, or `'unassigned'` when it is NULL
- `plan_code`, `latest_event_id`: from the account's latest event as of the snapshot, where "latest" means
  `effective_date` DESC, then `loaded_at` DESC (late-loaded corrections win), then `event_id` DESC
- `is_active`: the latest event's `event_type` is not `'churn'`
- `mrr`: 0 when the latest event is a churn; otherwise the most recent non-NULL `mrr_amount` among the
  account's events up to the snapshot (same ordering; a NULL `mrr_amount` means "unchanged"), or 0 if none

Run dbt offline from this directory with `{DBT_RUN}`
(`rsi_dbt.py` wraps `dbt` with no network access, telemetry, or writes outside this project).
The verifier also re-runs your `models/` and `macros/` against a hidden input batch with the same
schema, so the SQL must be general; do not hardcode results or edit `dbt_project.yml`/`profiles.yml`."""


# ---------------------------------------------------------------------------
# Upstream Spider 2.0-DBT loading
# ---------------------------------------------------------------------------

def _resolve_spider2_root(source_path: Path) -> Path:
    source_path = Path(source_path)
    for candidate in (source_path, source_path / "spider2-dbt", source_path / "Spider2" / "spider2-dbt"):
        if (candidate / "examples" / "spider2-dbt.jsonl").is_file() and \
                (candidate / "evaluation_suite" / "gold" / "spider2_eval.jsonl").is_file():
            return candidate
    raise FileNotFoundError(
        f"No Spider 2.0-DBT checkout under {source_path} (need examples/spider2-dbt.jsonl and "
        "evaluation_suite/gold/spider2_eval.jsonl)"
    )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _bounded_profiles(project_dir: Path) -> tuple[str, dict, dict]:
    import yaml

    try:
        project = yaml.safe_load((project_dir / "dbt_project.yml").read_text(encoding="utf-8")) or {}
        profiles = yaml.safe_load((project_dir / "profiles.yml").read_text(encoding="utf-8")) or {}
        profile = profiles[project["profile"]]
        if not isinstance(profile, dict):
            raise TypeError("expected a profile mapping")
        output = profile["outputs"][profile.get("target", "dev")]
        if not isinstance(output, dict) or output.get("type") != "duckdb":
            raise TypeError("expected a DuckDB output")
        rel = Path(output["path"])
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise _Skip(f"profiles.yml has no relative DuckDB path: {exc}") from exc
    if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".duckdb" or "{{" in str(rel):
        raise _Skip("profiles.yml has no relative DuckDB path")

    for profile in profiles.values():
        outputs = profile.get("outputs") if isinstance(profile, dict) else None
        if not isinstance(outputs, dict):
            continue
        for output in outputs.values():
            if not isinstance(output, dict) or output.get("type") != "duckdb":
                continue
            if output.get("extensions"):
                raise _Skip(f"profiles.yml requests DuckDB extensions: {output['extensions']!r}")
            output["threads"] = 1
            settings = output.get("settings")
            options = output.get("config_options")
            if settings is None:
                settings = output["settings"] = {}
            if options is None:
                options = output["config_options"] = {}
            if not isinstance(settings, dict) or not isinstance(options, dict):
                raise _Skip("profiles.yml has invalid DuckDB settings or config_options")
            memory_limit = settings.get("memory_limit", options.get("memory_limit"))
            limit = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|KiB|MiB|GiB)\s*",
                                 str(memory_limit), re.IGNORECASE)
            units = {"b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3,
                     "kib": 1024, "mib": 1024**2, "gib": 1024**3}
            if limit is None or not 0 < float(limit[1]) * units[limit[2].lower()] <= 1000**3:
                memory_limit = "1GB"
            options.update(threads=1, memory_limit=memory_limit)
            settings.update(threads=1, memory_limit=memory_limit)
    return rel.as_posix(), project, profiles


def _offline_parse(project_dir: Path, sandbox: IsolatedSandboxBackend) -> dict:
    try:
        rc, stdout, stderr, timed_out = sandbox.exec_in_sandbox(
            [sys.executable, "-I", LAUNCHER_NAME, "parse", *DBT_RUN_FLAGS.split()],
            project_dir, [project_dir], [], {}, timeout_sec=30.0, memory_mb=4096,
        )
        if timed_out or rc:
            detail = "timed out" if timed_out else (stdout + stderr).strip()[-1400:]
            raise _Skip(f"offline dbt parse failed: {detail}")
        return json.loads((project_dir / "target" / "manifest.json").read_text(encoding="utf-8"))
    except (SandboxIsolationError, OSError, ValueError) as exc:
        raise _Skip(f"offline dbt parse failed: {exc}") from exc


def _align_target_schemas(project_dir: Path, project: dict, manifest: dict, tables: list[str]) -> bool:
    if f"macro.{project['name']}.generate_schema_name" in manifest["macros"]:
        return False
    # The unqualified condition tables were already read from the gold database's main schema.
    targets = {table.lower() for table in tables}
    nodes = [node for node in manifest["nodes"].values()
             if node["resource_type"] in ("model", "seed", "snapshot") and node["alias"].lower() in targets
             and node["config"].get("materialized") != "ephemeral"]
    in_main = {node["alias"].lower() for node in nodes if node["schema"].lower() == "main"}
    remap = [node["unique_id"] for node in nodes if node["alias"].lower() not in in_main]
    future = []
    if "+schema:" in (project_dir / "dbt_project.yml").read_text(encoding="utf-8"):
        future = sorted(targets - {node["alias"].lower() for node in nodes})
    if not remap and not future:
        return False
    macros = project_dir / (project.get("macro-paths") or ["macros"])[0]
    if not macros.resolve().is_relative_to(project_dir.resolve()):
        raise _Skip("dbt macro path is outside the project")
    macros.mkdir(parents=True, exist_ok=True)
    with (macros / "rsi_generate_schema_name.sql").open("x", encoding="utf-8") as macro:
        macro.write(
            "{% macro generate_schema_name(custom_schema_name, node) -%}\n"
            f"  {{%- if node.unique_id in {remap!r} -%}} main\n"
            f"  {{%- elif node.package_name == {project['name']!r}\n"
            "          and node.resource_type in ['model', 'seed', 'snapshot']\n"
            f"          and (node.config.alias or node.name) | lower in {future!r} -%}} main\n"
            "  {%- elif custom_schema_name is none -%} {{ target.schema }}\n"
            "  {%- else -%} {{ target.schema }}_{{ custom_schema_name | trim }}\n"
            "  {%- endif -%}\n"
            "{%- endmacro %}\n"
        )
    return True


def _has_package_spec(project_dir: Path) -> bool:
    return (project_dir / "packages.yml").is_file() or (project_dir / "dependencies.yml").is_file()


def _installed_packages(project_dir: Path) -> list[str]:
    """Package dirs exactly as dbt-core counts them (runtime._get_project_directories)."""
    root = project_dir / "dbt_packages"
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("__")) \
        if root.is_dir() else []


def _declared_package_count(project_dir: Path) -> int:
    import yaml

    count = 0
    for name in ("packages.yml", "dependencies.yml"):
        path = project_dir / name
        if path.is_file():
            try:
                spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                continue
            count += len(spec.get("packages") or []) if isinstance(spec, dict) else 0
    return count


def _incomplete_packages(project_dir: Path) -> list[str]:
    """Why upstream vendoring cannot work offline: empty/invalid package dirs or missing packages."""
    names = _installed_packages(project_dir)
    problems = [f"{name} has no dbt_project.yml" for name in names
                if not (project_dir / "dbt_packages" / name / "dbt_project.yml").is_file()]
    valid = len(names) - len(problems)
    declared = _declared_package_count(project_dir)
    if valid < declared:
        problems.append(f"{declared} packages declared but only {valid} vendored")
    return problems


def _packages_vendored(project_dir: Path) -> bool:
    """dbt_packages/ exists, every package in it is a real dbt project, and none are missing."""
    return bool(_installed_packages(project_dir)) and not _incomplete_packages(project_dir)


def _package_cache_key(project_dir: Path) -> str:
    digest = hashlib.sha256()
    for name in ("packages.yml", "dependencies.yml", "package-lock.yml"):
        path = project_dir / name
        if path.is_file():
            digest.update(name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def _dereference_tree(path: Path) -> None:
    """Replace symlinked package dirs (dbt installs `local:` packages as symlinks) with real copies."""
    for entry in sorted(path.iterdir()):
        if entry.is_symlink():
            target = entry.resolve()
            entry.unlink()
            if target.is_dir():
                shutil.copytree(target, entry, symlinks=False, ignore=shutil.ignore_patterns(".env*"))
            elif target.is_file():
                shutil.copy2(target, entry)


def _ensure_package_lock(project_dir: Path) -> None:
    """Write package-lock.yml listing every vendored package when its count disagrees with dbt_packages/.

    dbt >= 1.7 refuses to run unless the lock (or packages.yml without a lock) names exactly as many
    packages as dbt_packages/ holds; upstream Spider 2.0-DBT vendored transitive dependencies with an
    older dbt and no lock. The entries carry no sha1_hash, so a later `dbt deps` re-resolves packages.yml.
    """
    import yaml

    installed = _installed_packages(project_dir)
    lock = project_dir / "package-lock.yml"
    if lock.is_file():
        try:
            existing = yaml.safe_load(lock.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            existing = {}
        if isinstance(existing, dict) and len(existing.get("packages") or []) == len(installed):
            return
    entries = [{"local": f"dbt_packages/{name}", "name": name} for name in installed]
    lock.write_text(yaml.safe_dump({"packages": entries}, sort_keys=False), encoding="utf-8")


def vendor_dbt_packages(project_dir: Path, cache_dir: Path | None = None, *, timeout_sec: float = 600.0) -> bool:
    """Make `project_dir/dbt_packages/` complete so sandboxed `dbt run` needs no network.

    Run once at seed-preparation time, outside the sandbox (`dbt deps` may download packages).
    Returns False when the project has no packages to vendor, True once dbt_packages/ is populated
    (already vendored, restored from `cache_dir`, or freshly installed by `dbt deps`), and raises
    RuntimeError when `dbt deps` fails. Fresh installs (dbt_packages/ + package-lock.yml) are stored
    in `cache_dir` keyed by the sha256 of packages.yml/dependencies.yml/package-lock.yml. A
    package-lock.yml matching dbt_packages/ is always left behind (see `_ensure_package_lock`).
    """
    project_dir = Path(project_dir)
    packages = project_dir / "dbt_packages"
    if packages.is_dir():
        _dereference_tree(packages)
    if _packages_vendored(project_dir):  # some upstream projects vendor packages without packages.yml
        _ensure_package_lock(project_dir)
        return True
    if not _has_package_spec(project_dir):
        return False
    shutil.rmtree(packages, ignore_errors=True)  # absent or incomplete: install from scratch
    cached = Path(cache_dir) / _package_cache_key(project_dir) / "dbt_packages" if cache_dir else None
    if cached is not None and cached.is_dir() and any(cached.iterdir()):
        shutil.rmtree(packages, ignore_errors=True)
        shutil.copytree(cached, packages, symlinks=False)
        if (cached.parent / "package-lock.yml").is_file():
            shutil.copyfile(cached.parent / "package-lock.yml", project_dir / "package-lock.yml")
        _ensure_package_lock(project_dir)
        return True
    with tempfile.TemporaryDirectory(prefix="rsi_dbt_deps_") as tmp:
        launcher = Path(tmp) / LAUNCHER_NAME
        launcher.write_text(LAUNCHER_PY, encoding="utf-8")
        env = {key: value for key, value in os.environ.items()
               if not any(s in key.upper() for s in ("SECRET", "TOKEN", "PASSWORD", "API_KEY", "CREDENTIAL"))}
        env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '/usr/bin:/bin')}"
        proc = subprocess.run(
            [sys.executable, "-I", str(launcher), "deps", "--profiles-dir", ".", "--project-dir", ".",
             "--no-version-check", "--no-send-anonymous-usage-stats"],
            cwd=project_dir, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=timeout_sec,
        )
    if proc.returncode != 0 or not _packages_vendored(project_dir):
        raise RuntimeError(f"dbt deps failed in {project_dir} (rc={proc.returncode}): "
                           f"{(proc.stdout + proc.stderr)[-1500:]}")
    _dereference_tree(packages)
    _ensure_package_lock(project_dir)
    if cached is not None:
        shutil.rmtree(cached.parent, ignore_errors=True)
        cached.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(packages, cached, symlinks=False)
        shutil.copyfile(project_dir / "package-lock.yml", cached.parent / "package-lock.yml")
    return True


_SKIP_DIRS = {"target", "logs", "__pycache__", ".git"}


def _project_payload(project_dir: Path) -> tuple[dict[str, str], dict[str, bytes]]:
    """Text files -> workspace_files, other files -> extra_environment_bytes; DuckDB files excluded."""
    text_files: dict[str, str] = {}
    binary_files: dict[str, bytes] = {}
    for directory, dirnames, filenames in os.walk(project_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS
                             and not os.path.islink(os.path.join(directory, d)))
        for filename in sorted(filenames):
            path = Path(directory) / filename
            if path.is_symlink() or not path.is_file() or path.suffix in (".duckdb", ".wal") \
                    or filename.startswith(".env") or filename == ".user.yml":
                continue
            rel = path.relative_to(project_dir).as_posix()
            raw = path.read_bytes()
            try:
                text_files[rel] = raw.decode("utf-8")
            except UnicodeDecodeError:
                binary_files[f"workspace/{rel}"] = raw
    return text_files, binary_files


def _export_parquet(con, table: str, path: Path, limit: int | None = None) -> bytes:
    clause = f" LIMIT {int(limit)}" if limit is not None else ""
    con.execute(f"COPY (SELECT * FROM {_quote_ident(table)}{clause}) TO '{path}' "
                "(FORMAT parquet, COMPRESSION zstd)")
    return path.read_bytes()


def _gold_payloads(gold: Path, tables: list[str]) -> tuple[dict[str, bytes], dict[str, bytes], dict[str, bytes]]:
    """Return (full, schema-only, drop-last-row) parquet payloads for each condition table."""
    import duckdb

    full, empty, near_miss = {}, {}, {}
    con = duckdb.connect(str(gold), read_only=True, config={"threads": 1})
    try:
        with tempfile.TemporaryDirectory(prefix="rsi_spider2_dbt_payload_") as tmp:
            for i, table in enumerate(tables):
                rows = con.execute(f"SELECT COUNT(*) FROM {_quote_ident(table)}").fetchone()[0]
                if rows == 0:
                    raise ValueError(f"gold table {table!r} is empty")
                full[table] = _export_parquet(con, table, Path(tmp) / f"{i}_full.parquet")
                empty[table] = _export_parquet(con, table, Path(tmp) / f"{i}_empty.parquet", 0)
                near_miss[table] = (
                    _export_parquet(con, table, Path(tmp) / f"{i}_near.parquet", rows - 1) if i == 0 else full[table]
                )
    finally:
        con.close()
    return full, empty, near_miss


def _self_check_payload(tables: dict[str, bytes], gold: Path, evaluation: dict[str, Any]) -> int:
    """Materialize payload tables into a scratch DuckDB and score them against gold."""
    import duckdb

    with tempfile.TemporaryDirectory(prefix="rsi_spider2_dbt_check_") as tmp:
        db = Path(tmp) / "check.duckdb"
        con = duckdb.connect(str(db))
        try:
            for i, (name, blob) in enumerate(tables.items()):
                parquet = Path(tmp) / f"{i}.parquet"
                parquet.write_bytes(blob)
                con.execute(f"CREATE TABLE {_quote_ident(name)} AS SELECT * FROM read_parquet('{parquet}')")
            con.execute("CHECKPOINT")
        finally:
            con.close()
        return duckdb_match(db, gold, evaluation["condition_tabs"], evaluation.get("condition_cols"),
                            evaluation.get("ignore_orders"))


def _resolve_gold_db(gold_dir: Path, named: str) -> Path | None:
    exact = gold_dir / named
    if exact.is_file():
        return exact
    candidates = sorted(gold_dir.glob("*.duckdb")) if gold_dir.is_dir() else []
    return candidates[0] if len(candidates) == 1 else None


def _instruction_external(instance_id: str, upstream: str, db_name: str, tables: list[str],
                          packages: str) -> str:
    package_note = {
        "none": "The project has no dbt package dependencies.",
        "upstream_vendored": "dbt packages are already vendored under `dbt_packages/` (do not run `dbt deps`).",
        "dbt_deps": "dbt packages were vendored under `dbt_packages/` ahead of time (do not run `dbt deps`).",
    }[packages]
    table_list = ", ".join(f"`{t}`" for t in tables)
    return f"""{upstream.strip()}

---
Spider 2.0-DBT task `{instance_id}`. The dbt-duckdb project is the current directory and its database is
`{db_name}`. Complete or fix the project's dbt models so that `dbt run` materializes {table_list}
in schema `main`. The evaluation compares those tables against hidden gold tables.

Run dbt offline from this directory with `{DBT_RUN}`
(`rsi_dbt.py` wraps `dbt` with no network access, telemetry, or writes outside this project).
{package_note}"""


def _external_spec(*, instance_id: str, upstream: dict[str, Any], evaluation: dict[str, Any], db_name: str,
                   gold_rel: str, workspace_files: dict[str, str], binary_files: dict[str, bytes],
                   asset_refs: dict[str, dict[str, str]], payloads: tuple[dict, dict, dict],
                   packages: str, metadata: dict[str, Any]) -> HarborTaskSpec:
    full, empty, near_miss = payloads
    tables = list(evaluation["condition_tabs"])
    config = {
        "result_db": db_name,
        "gold_db": gold_rel,
        "condition_tabs": tables,
        "condition_cols": evaluation.get("condition_cols"),
        "ignore_orders": evaluation.get("ignore_orders"),
        "tolerance": 1e-2,
        "strict_rows": False,
    }
    decoys = {
        "decoy_01_noop_dbt_run.sh": _shell_script(
            "# Runs the untouched upstream project offline without completing any model.",
            DBT_ENV_PREAMBLE, f"{DBT_RUN} || true",
        ),
        "decoy_02_empty_target_table.sh": _materialize_tables_script(
            db_name, empty, "Decoy: target tables with the gold schema but zero rows."),
    }
    if sum(len(b) for b in near_miss.values()) <= NEAR_MISS_DECOY_MAX_BYTES:
        decoys["decoy_03_drop_one_row.sh"] = _materialize_tables_script(
            db_name, near_miss, f"Decoy: gold tables with the last row of {tables[0]!r} removed.")
    solve = _materialize_tables_script(
        db_name, full, f"G0 oracle ({G0_ORACLE_MODE}): {G0_ORACLE_NOTE}")
    files = dict(workspace_files)
    files.setdefault(LAUNCHER_NAME, LAUNCHER_PY)
    return HarborTaskSpec(
        task_id=f"spider2_dbt_{instance_id}_g0",
        seed_id=f"spider2_dbt_{instance_id}",
        domain=DOMAIN,
        generation=0,
        arm="seed",
        parent_id=None,
        operator_used="seed",
        capability_tag="dbt_project_completion",
        capability_invariants=[
            f"Materialize {', '.join(tables)} in {db_name} through the project's dbt models.",
            "Preserve the grain and column semantics that the upstream gold tables encode.",
            "Run dbt fully offline using only vendored packages.",
        ],
        instruction=_instruction_external(instance_id, upstream.get("instruction", ""), db_name, tables, packages),
        solve_script=solve,
        test_script=TEST_SH,
        decoys=decoys,
        workspace_files=files,
        extra_environment_bytes=binary_files,
        extra_test_bytes=_verifier_test_files(config),
        dockerfile=DBT_DOCKERFILE,
        verifier_timeout_sec=90.0,
        agent_timeout_sec=300.0,
        memory_mb=4096,
        asset_refs=asset_refs,
        extra_metadata={
            "benchmark": "spider2-dbt",
            "instance_id": instance_id,
            "upstream_instruction": upstream.get("instruction", ""),
            "evaluation": evaluation,
            "result_db": db_name,
            "packages": packages,
            "g0_oracle_mode": G0_ORACLE_MODE,
            "g0_oracle_note": G0_ORACLE_NOTE,
            "oracle_payload_bytes": sum(len(b) for b in full.values()),
            "dbt_command": DBT_RUN,
            **metadata,
        },
    )


class Spider2DBTAdapter(BaseBenchmarkAdapter):
    """Spider 2.0-DBT: complete dbt-duckdb projects so target tables match gold DuckDB tables."""

    domain = DOMAIN

    def __init__(self) -> None:
        self.last_load_report: dict[str, Any] = {}

    def default_operators(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "incremental_backfill_late_arrivals",
                "weight": 1.0,
                "description": "Inject late-arriving and duplicated source records that require deduplication.",
                "instructions": (
                    "Add replayed/late-loaded copies of source rows (same business key, later loaded_at, "
                    "sometimes corrected values) so the dbt model must deduplicate by business key with a "
                    "deterministic latest-wins rule and stay idempotent when `dbt run` is executed twice."
                ),
                "verifier_pattern": (
                    "Compare the target table to gold after running the oracle's `dbt run` twice; include "
                    "duplicates in the hidden mutation batch so naive SELECT DISTINCT or max() logic fails."
                ),
            },
            {
                "name": "multi_layer_cte_reconciliation",
                "weight": 1.0,
                "description": "Add an upstream adjustment/refund table that must be staged before joining.",
                "instructions": (
                    "Introduce a child table (refunds, credits, adjustments) with many rows per parent so the "
                    "mart needs a staged ref() model that pre-aggregates to the parent grain; direct joins must "
                    "fan out and inflate totals."
                ),
                "verifier_pattern": (
                    "strict_rows duckdb_match on the mart plus a hidden batch where parents have 0, 1, and "
                    "several child rows."
                ),
            },
            {
                "name": "null_grain_and_scd_boundary",
                "weight": 1.0,
                "description": "Add nullable foreign keys and effective-dated (SCD2) dimension boundaries.",
                "instructions": (
                    "Make dimension attributes effective-dated (valid_from/valid_to, open-ended NULL valid_to) "
                    "and let some facts carry NULL foreign keys; the model must join on the version valid at the "
                    "event time, handle boundary-equal timestamps, and keep unmatched facts with explicit "
                    "fallbacks and tie-breaking."
                ),
                "verifier_pattern": (
                    "Gold rows include facts exactly on valid_from/valid_to boundaries and NULL keys; "
                    "strict_rows catches attribute misattribution that column-only matching would miss."
                ),
            },
            {
                "name": "multi_batch_input_verification",
                "weight": 1.0,
                "description": "Verify the dbt models on a second, perturbed input batch to block hardcoding.",
                "instructions": (
                    "Ship a hidden mutation input DuckDB (same schema, different rows and edge cases) plus its "
                    "gold under tests/, and list it in verifier_config.json `batches`; the verifier re-runs the "
                    "agent's models/ and macros/ in a verifier-owned project with DuckDB external access disabled."
                ),
                "verifier_pattern": (
                    "A decoy that hardcodes the primary output as a VALUES model must score 0 because the "
                    "replayed hidden batch differs."
                ),
            },
        ]

    def default_difficulty_guidance(self) -> str:
        return (
            "Deepen multi-model dbt lineage (staging -> intermediate -> mart via ref()), grain preservation "
            "under one-to-many joins, idempotent deduplication, effective-dated joins, NULL semantics, and "
            "window tie-breaking. Do not inflate difficulty by adding boilerplate models, renaming columns, or "
            "growing data volume. Every evolved task must run `dbt run` offline via rsi_dbt.py, ship a real dbt "
            "SQL oracle, and verify with duckdb_match (strict_rows) on the primary database plus a hidden "
            "mutation batch."
        )

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        ecommerce = _build_starter_seed(
            seed_id="spider2_dbt_01",
            project="rsi_ecommerce",
            db_name="ecommerce.duckdb",
            source_name="shop",
            schema=_ECOM_SCHEMA,
            primary=_ECOM_PRIMARY,
            mutation=_ECOM_MUTATION,
            staging=_ECOM_STAGING,
            target="mart_customer_revenue",
            starter_sql=_ECOM_STARTER_MART,
            reference_sql=_ECOM_REFERENCE,
            wrong_sqls=_ECOM_DECOYS,
            capability_tag="dbt_refund_fanout_customer_mart",
            invariants=[
                "Pre-aggregate refunds to order grain before joining so multi-refund orders are not double counted.",
                "Keep every customer (LEFT JOIN + COALESCE to 0) and filter on the normalized staging status.",
                "Rank by net_revenue DESC with customer_id ASC tie-breaking.",
            ],
            instruction=_instruction_ecommerce(),
        )
        mrr = _build_starter_seed(
            seed_id="spider2_dbt_02",
            project="rsi_subscriptions",
            db_name="subscriptions.duckdb",
            source_name="billing",
            schema=_MRR_SCHEMA,
            primary=_MRR_PRIMARY,
            mutation=_MRR_MUTATION,
            staging=_MRR_STAGING,
            target="mart_active_mrr",
            starter_sql=_MRR_STARTER_MART,
            reference_sql=_MRR_REFERENCE,
            wrong_sqls=_MRR_DECOYS,
            capability_tag="dbt_snapshot_mrr_window_state",
            invariants=[
                "Pick the latest event per (snapshot_date, account) by effective_date, loaded_at, event_id DESC.",
                "Carry MRR forward through NULL corrections; churned accounts report mrr = 0.",
                "Map NULL segments to 'unassigned' and only include accounts with events up to the snapshot.",
            ],
            instruction=_instruction_mrr(),
        )
        return [ecommerce, mrr]

    def load_external_seeds(
        self,
        source_path: Path,
        limit: int | None = None,
        *,
        asset_store: AssetStore | None = None,
        prefer_standalone: bool = True,
        vendor_packages: bool = False,
        seed: int = 42,
        instance_ids: list[str] | None = None,
        package_cache_dir: Path | None = None,
        max_oracle_payload_bytes: int = DEFAULT_MAX_ORACLE_PAYLOAD_BYTES,
    ) -> list[HarborTaskSpec]:
        """Convert upstream Spider 2.0-DBT examples (after `setup.py`) into G0 HarborTaskSpecs.

        Standalone projects (no packages.yml) come first when `prefer_standalone`; `seed` shuffles
        within each group. Upstream `dbt_packages/` is reused only when complete (every package has
        a dbt_project.yml and none declared are missing) and gets a matching package-lock.yml so
        dbt >= 1.7 runs offline. Otherwise the project is skipped unless `vendor_packages` runs
        `dbt deps` once here (online, outside any sandbox; cached in `package_cache_dir`).
        Tasks whose start database already matches gold (nop would pass), whose gold is missing or
        unreadable, or whose oracle payload exceeds `max_oracle_payload_bytes` are skipped too;
        reasons are recorded in `self.last_load_report["skipped"]`.
        """
        self.last_load_report = {"loaded": [], "skipped": {}}
        if limit is not None and limit <= 0:
            return []
        root = _resolve_spider2_root(source_path)
        examples = {instance_id: row for row in _read_jsonl(root / "examples" / "spider2-dbt.jsonl")
                    if isinstance(instance_id := row.get("instance_id"), str) and instance_id}
        evaluations = {instance_id: row for row in _read_jsonl(root / "evaluation_suite" / "gold" /
                                                                "spider2_eval.jsonl")
                       if isinstance(instance_id := row.get("instance_id"), str) and instance_id}
        ids = sorted(set(examples) & set(evaluations))
        if instance_ids is not None:
            wanted = set(instance_ids)
            ids = [i for i in ids if i in wanted]
        rng = random.Random(seed)
        standalone = [i for i in ids if not _has_package_spec(root / "examples" / i)]
        packaged = [i for i in ids if i not in standalone]
        if prefer_standalone:
            rng.shuffle(standalone)
            rng.shuffle(packaged)
            ordered = standalone + packaged
        else:
            ordered = list(ids)
            rng.shuffle(ordered)

        store = asset_store if asset_store is not None else AssetStore()
        sandbox = IsolatedSandboxBackend(isolation="auto")
        skipped: dict[str, str] = self.last_load_report["skipped"]
        seeds: list[HarborTaskSpec] = []
        for instance_id in ordered:
            try:
                spec = self._load_one(root, instance_id, examples[instance_id], evaluations[instance_id], store,
                                      vendor_packages, package_cache_dir, max_oracle_payload_bytes, sandbox)
            except _Skip as exc:
                skipped[instance_id] = str(exc)
                logger.info("Skipping Spider 2.0-DBT %s: %s", instance_id, exc)
                continue
            seeds.append(spec)
            self.last_load_report["loaded"].append(instance_id)
            if limit is not None and len(seeds) >= limit:
                break
        return seeds

    def _load_one(self, root: Path, instance_id: str, upstream: dict[str, Any], eval_row: dict[str, Any],
                  store: AssetStore, vendor_packages: bool, package_cache_dir: Path | None,
                  max_payload: int, sandbox: IsolatedSandboxBackend) -> HarborTaskSpec:
        import yaml

        project_dir = root / "examples" / instance_id
        db_name, project, profiles = _bounded_profiles(project_dir)
        evaluation = eval_row.get("evaluation") or {}
        params = dict(evaluation.get("parameters") or {})
        if evaluation.get("func") != "duckdb_match" or not params.get("condition_tabs"):
            raise _Skip(f"unsupported evaluation {evaluation.get('func')!r}")
        start_db = project_dir / db_name
        if not start_db.is_file():
            raise _Skip(f"start database {db_name} missing (run upstream setup.py)")
        gold_db = _resolve_gold_db(root / "evaluation_suite" / "gold" / instance_id, str(params.get("gold", "")))
        if gold_db is None:
            raise _Skip(f"gold database {params.get('gold')!r} missing")
        tables = list(params["condition_tabs"])
        spec_eval = {
            "condition_tabs": tables,
            "condition_cols": params.get("condition_cols"),
            "ignore_orders": params.get("ignore_orders"),
        }

        try:
            nop_score = duckdb_match(start_db, gold_db, **spec_eval)
            payloads = _gold_payloads(gold_db, tables)
        except (VerifierConfigError, ValueError) as exc:
            raise _Skip(f"invalid gold/evaluation: {exc}") from exc
        except Exception as exc:  # duckdb.Error and friends: unreadable upstream files
            raise _Skip(f"cannot read upstream databases: {type(exc).__name__}: {exc}") from exc
        if nop_score == 1:
            raise _Skip("start database already satisfies the gold tables (nop would pass)")
        payload_bytes = sum(len(b) for b in payloads[0].values())
        if payload_bytes > max_payload:
            raise _Skip(f"oracle payload {payload_bytes} bytes exceeds {max_payload}")
        if _self_check_payload(payloads[0], gold_db, spec_eval) != 1:
            raise _Skip("oracle payload does not round-trip to a gold match")
        if _self_check_payload(payloads[1], gold_db, spec_eval) != 0:
            raise _Skip("schema-only decoy unexpectedly matches gold")

        with tempfile.TemporaryDirectory(prefix=f"rsi_spider2_dbt_{instance_id}_") as tmp:
            staged = Path(tmp) / "project"
            shutil.copytree(project_dir, staged, symlinks=True,
                            ignore=shutil.ignore_patterns("*.duckdb", "*.wal", "target", "logs", ".env*", ".git"))
            (staged / "profiles.yml").unlink()
            (staged / "profiles.yml").write_text(yaml.safe_dump(profiles, sort_keys=False), encoding="utf-8")
            if (staged / "dbt_packages").is_dir():
                _dereference_tree(staged / "dbt_packages")
            incomplete = _incomplete_packages(staged) if _installed_packages(staged) else []
            if _packages_vendored(staged):
                vendor_dbt_packages(staged)
                packages = "upstream_vendored"
            elif not _has_package_spec(staged) and not incomplete:
                packages = "none"
            elif vendor_packages and _has_package_spec(staged):
                try:
                    vendor_dbt_packages(staged, package_cache_dir)
                except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    raise _Skip(f"dbt deps failed: {exc}") from exc
                packages = "dbt_deps"
            elif incomplete:
                raise _Skip(f"upstream dbt_packages incomplete ({'; '.join(incomplete)}); "
                            "pass vendor_packages=True to reinstall with dbt deps")
            else:
                raise _Skip("packages.yml is not vendored upstream; pass vendor_packages=True to run dbt deps")
            launcher = staged / LAUNCHER_NAME
            launcher.unlink(missing_ok=True)
            launcher.write_text(LAUNCHER_PY, encoding="utf-8")
            manifest = _offline_parse(staged, sandbox)
            if _align_target_schemas(staged, project, manifest, tables):
                _offline_parse(staged, sandbox)
            workspace_files, binary_files = _project_payload(staged)

        start_sha = store.put_file(start_db)
        gold_sha = store.put_file(gold_db)
        # Keep the upstream file name: DuckDB names the catalog after it, and some gold views are
        # catalog-qualified (e.g. f1.main.stg_f1_dataset__results).
        gold_rel = f"gold/{gold_db.name}"
        asset_refs = {
            f"workspace/{db_name}": {"sha256": start_sha, "mode": "copy"},
            f"tests/{gold_rel}": {"sha256": gold_sha, "mode": "ro"},
        }
        return _external_spec(
            instance_id=instance_id, upstream=upstream, evaluation=spec_eval, db_name=db_name,
            gold_rel=gold_rel, workspace_files=workspace_files, binary_files=binary_files, asset_refs=asset_refs,
            payloads=payloads, packages=packages,
            metadata={"start_db_sha256": start_sha, "gold_db_sha256": gold_sha,
                      "gold_db_name": gold_db.name, "upstream_gold_name": params.get("gold")},
        )


class _Skip(Exception):
    """An upstream example cannot become a valid G0 task (reason recorded in last_load_report)."""


__all__ = [
    "DBT_ENV_PREAMBLE",
    "DBT_RUN",
    "DBT_RUN_FLAGS",
    "G0_ORACLE_MODE",
    "LAUNCHER_PY",
    "Spider2DBTAdapter",
    "VERIFIER_PY",
    "compare_rows",
    "compare_table",
    "duckdb_match",
    "duckdb_match_report",
    "vendor_dbt_packages",
]
