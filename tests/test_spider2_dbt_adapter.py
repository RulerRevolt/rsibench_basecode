"""Offline tests for the Spider 2.0-DBT adapter: duckdb_match port, starter seeds, and loaders."""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys

import duckdb
import pytest
import yaml

from rsi_harbor.adapters import spider2_dbt
from rsi_harbor.adapters.spider2_dbt import (
    DBT_RUN,
    G0_ORACLE_MODE,
    Spider2DBTAdapter,
    VerifierConfigError,
    duckdb_match,
    duckdb_match_report,
    vendor_dbt_packages,
)
from rsi_harbor.asset_store import AssetStore
from rsi_harbor.gate import SOLVE_FORBIDDEN_PATTERNS, run_coupled_gate
from rsi_harbor.runtime import LocalSandboxBackend
from rsi_harbor.sandbox import IsolatedSandboxBackend
from rsi_harbor.task_format import load_task_dir, materialize_task


ROOT = Path(__file__).resolve().parents[1]
REAL = ROOT / "data" / "raw" / "spider2_dbt" / "Spider2" / "spider2-dbt"
REAL_IDS = ["playbook002", "hive001"]
G0_CHECKS = {"schema_structure", "static_anti_cheat", "oracle_pass", "nop_reject", "decoy_reject",
             "determinism_recheck"}


def _db(path: Path, *statements: str) -> Path:
    con = duckdb.connect(str(path))
    try:
        for sql in statements:
            con.execute(sql)
    finally:
        con.close()
    return path


def _gate_ok(report) -> None:
    assert report.passed, (report.failed_stage, report.details, report.trials)
    assert {k for k, v in report.checks.items() if v} == G0_CHECKS


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_ASSET_STORE_DIR", str(tmp_path / "assets"))
    return AssetStore()


@pytest.fixture(scope="module")
def isolated():
    backend = IsolatedSandboxBackend(isolation="auto")
    report = backend.run_isolation_canary()
    if not report["passed"]:
        pytest.skip(f"IsolatedSandboxBackend canary failed on this host: {report['errors']}")
    return backend


@pytest.fixture(scope="module")
def starter_dirs(tmp_path_factory):
    out = tmp_path_factory.mktemp("spider2_dbt_starters")
    return [materialize_task(spec, out) for spec in Spider2DBTAdapter().build_starter_seeds()]


# ---------------------------------------------------------------------------
# duckdb_match: deterministic port of Spider 2.0-DBT eval_utils.duckdb_match
# ---------------------------------------------------------------------------

GOLD_ROWS = "(1, 'a', 10.0), (2, 'b', 20.5), (3, 'c', NULL)"


@pytest.fixture
def gold(tmp_path):
    return _db(tmp_path / "gold.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
               f"INSERT INTO t VALUES {GOLD_ROWS}")


def test_duckdb_match_exact_and_order_sensitivity(tmp_path, gold):
    same = _db(tmp_path / "same.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
               f"INSERT INTO t VALUES {GOLD_ROWS}")
    shuffled = _db(tmp_path / "shuffled.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
                   "INSERT INTO t VALUES (3, 'c', NULL), (1, 'a', 10.0), (2, 'b', 20.5)")
    assert duckdb_match(same, gold, ["t"], [[]], [False]) == 1
    assert duckdb_match(shuffled, gold, ["t"], [[]], [True]) == 1
    assert duckdb_match(shuffled, gold, ["t"], [[]], [False]) == 0
    assert duckdb_match(same, gold) == 1  # condition_tabs=None -> every gold table, ordered


def test_duckdb_match_projects_condition_cols_and_ignores_names(tmp_path, gold):
    pred = _db(tmp_path / "pred.duckdb",
               "CREATE TABLE t (extra VARCHAR, amt DOUBLE, identifier INTEGER)",
               "INSERT INTO t VALUES ('x', 10.0, 1), ('y', 20.5, 2), ('z', NULL, 3)")
    assert duckdb_match(pred, gold, ["t"], [[0, 2]], [True]) == 1  # label not required, names ignored
    assert duckdb_match(pred, gold, ["t"], [[0, -1]], [True]) == 1  # pandas-style negative index
    report = duckdb_match_report(pred, gold, ["t"], [[]], [True])
    assert report["score"] == 0
    assert [c["name"] for c in report["tables"][0]["unmatched_gold_columns"]] == ["label"]
    with pytest.raises(VerifierConfigError):
        duckdb_match(pred, gold, ["t"], [[0, 7]], [True])


def test_duckdb_match_float_tolerance(tmp_path, gold):
    close = _db(tmp_path / "close.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
                "INSERT INTO t VALUES (1, 'a', 10.004), (2, 'b', 20.496), (3, 'c', NULL)")
    far = _db(tmp_path / "far.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
              "INSERT INTO t VALUES (1, 'a', 10.02), (2, 'b', 20.5), (3, 'c', NULL)")
    assert duckdb_match(close, gold, ["t"], None, [True]) == 1  # upstream abs_tol=1e-2
    assert duckdb_match(close, gold, ["t"], None, [True], tolerance=1e-4) == 0
    assert duckdb_match(far, gold, ["t"], None, [True]) == 0


def test_duckdb_match_null_and_nan_handling(tmp_path, gold):
    nan = _db(tmp_path / "nan.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
              "INSERT INTO t VALUES (1, 'a', 10.0), (2, 'b', 20.5), (3, 'c', 'nan'::DOUBLE)")
    zero = _db(tmp_path / "zero.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
               "INSERT INTO t VALUES (1, 'a', 10.0), (2, 'b', 20.5), (3, 'c', 0.0)")
    assert duckdb_match(nan, gold, ["t"], None, [True]) == 1  # NaN and NULL are both NA (pd.isna)
    assert duckdb_match(zero, gold, ["t"], None, [True]) == 0  # NULL never equals 0


def test_duckdb_match_row_count_and_missing_tables(tmp_path, gold):
    fewer = _db(tmp_path / "fewer.duckdb", "CREATE TABLE t (id INTEGER, label VARCHAR, amount DOUBLE)",
                "INSERT INTO t VALUES (1, 'a', 10.0), (2, 'b', 20.5)")
    other = _db(tmp_path / "other.duckdb", "CREATE TABLE u (id INTEGER)")
    garbage = tmp_path / "garbage.duckdb"
    garbage.write_bytes(b"not a database")
    assert duckdb_match(fewer, gold, ["t"], None, [True]) == 0
    report = duckdb_match_report(other, gold, ["t"], None, [True])
    assert report["score"] == 0 and "missing or unreadable" in report["reason"]
    assert duckdb_match(garbage, gold, ["t"], None, [True]) == 0
    with pytest.raises(VerifierConfigError):  # a broken gold is the task's fault, not a 0 score
        duckdb_match(fewer, gold, ["no_such_gold_table"], None, [True])


def test_duckdb_match_normalizes_like_pandas(tmp_path):
    gold = _db(tmp_path / "g.duckdb", "CREATE TABLE t (d DATE, amount DECIMAL(10, 2))",
               "INSERT INTO t VALUES (DATE '2024-01-02', 12.50), (NULL, 3.10)")
    pred = _db(tmp_path / "p.duckdb", "CREATE TABLE t (d TIMESTAMP, amount DOUBLE)",
               "INSERT INTO t VALUES (TIMESTAMP '2024-01-02 00:00:00', 12.5), (NULL, 3.1)")
    assert duckdb_match(pred, gold, ["t"], None, [False]) == 1


def test_strict_rows_catches_cross_row_misattribution(tmp_path):
    gold = _db(tmp_path / "g.duckdb", "CREATE TABLE t (customer_id INTEGER, net_rank INTEGER)",
               "INSERT INTO t VALUES (1, 1), (2, 2), (3, 3)")
    swapped = _db(tmp_path / "p.duckdb", "CREATE TABLE t (customer_id INTEGER, net_rank INTEGER)",
                  "INSERT INTO t VALUES (1, 2), (2, 1), (3, 3)")
    renamed = _db(tmp_path / "r.duckdb", "CREATE TABLE t (cid INTEGER, net_rank INTEGER)",
                  "INSERT INTO t VALUES (1, 1), (2, 2), (3, 3)")
    assert duckdb_match(swapped, gold, ["t"], None, [True]) == 1  # upstream column-wise semantics
    assert duckdb_match(swapped, gold, ["t"], None, [True], strict_rows=True) == 0
    assert duckdb_match(renamed, gold, ["t"], None, [True], strict_rows=True) == 0
    assert duckdb_match(gold, gold, ["t"], None, [True], strict_rows=True) == 1


def test_result_views_cannot_read_external_files(tmp_path, gold):
    leaked = tmp_path / "leak.csv"
    leaked.write_text("id,label,amount\n1,a,10.0\n2,b,20.5\n3,c,\n", encoding="utf-8")
    pred = _db(tmp_path / "pred.duckdb", f"CREATE VIEW t AS SELECT * FROM read_csv('{leaked}')")
    report = duckdb_match_report(pred, gold, ["t"], None, [True])
    assert report["score"] == 0 and "missing or unreadable" in report["reason"]


def _upstream_compare_pandas_table(pred, gold, condition_cols=[], ignore_order=False):
    """Reference copy of Spider 2.0 evaluation_suite/eval_utils.py::compare_pandas_table."""
    import pandas as pd

    tolerance = 1e-2

    def vectors_match(v1, v2, tol=tolerance, ignore_order_=False):
        try:
            if ignore_order_:
                v1, v2 = (sorted(v1, key=lambda x: (x is None, str(x), isinstance(x, (int, float)))),
                          sorted(v2, key=lambda x: (x is None, str(x), isinstance(x, (int, float)))))
            if len(v1) != len(v2):
                return False
            for a, b in zip(v1, v2):
                if pd.isna(a) and pd.isna(b):
                    continue
                elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
                    if not math.isclose(float(a), float(b), abs_tol=tol):
                        return False
                elif a != b:
                    return False
            return True
        except Exception:
            return False

    gold_cols = gold.iloc[:, condition_cols] if condition_cols != [] else gold
    t_gold_list = gold_cols.transpose().values.tolist()
    t_pred_list = pred.transpose().values.tolist()
    score = 1
    for gold_vector in t_gold_list:
        if not any(vectors_match(gold_vector, p, ignore_order_=ignore_order) for p in t_pred_list):
            score = 0
    return score


def _random_rows(rng: random.Random, n: int) -> list[tuple]:
    rows = []
    for i in range(n):
        rows.append((
            i if rng.random() > 0.1 else None,
            rng.choice(["alpha", "beta", "gamma", "delta", None]),
            round(rng.uniform(-50, 500), 3) if rng.random() > 0.15 else None,
            f"{rng.randint(0, 9999) / 100:.2f}",
            f"2024-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}" if rng.random() > 0.1 else None,
        ))
    return rows


def _insert(path: Path, rows: list[tuple], names=("id", "label", "amount", "price", "day")) -> Path:
    con = duckdb.connect(str(path))
    try:
        con.execute(f"CREATE TABLE t ({names[0]} INTEGER, {names[1]} VARCHAR, {names[2]} DOUBLE, "
                    f"{names[3]} DECIMAL(10, 2), {names[4]} DATE)")
        if rows:
            con.executemany("INSERT INTO t VALUES (?, ?, ?, ?, ?)", rows)
    finally:
        con.close()
    return path


def _mutate(rng: random.Random, rows: list[tuple]) -> tuple[list[tuple], tuple]:
    rows = [list(r) for r in rows]
    names = ("id", "label", "amount", "price", "day")
    kind = rng.choice(["same", "shuffle", "noise_small", "noise_big", "drop", "null", "rename", "string"])
    if kind == "shuffle":
        rng.shuffle(rows)
    elif kind in ("noise_small", "noise_big"):
        target = rng.randrange(len(rows))
        if rows[target][2] is not None:
            rows[target][2] += (0.004 if kind == "noise_small" else 0.05) * rng.choice([-1, 1])
    elif kind == "drop":
        rows.pop(rng.randrange(len(rows)))
    elif kind == "null":
        rows[rng.randrange(len(rows))][rng.randrange(5)] = None
    elif kind == "rename":
        names = ("k", "name", "amt", "cost", "dt")
    elif kind == "string":
        rows[rng.randrange(len(rows))][1] = "omega"
    if rng.random() < 0.5:
        rng.shuffle(rows)
    return [tuple(r) for r in rows], names


def test_duckdb_match_agrees_with_upstream_pandas_reference(tmp_path):
    pytest.importorskip("pandas")
    rng = random.Random(7)
    outcomes = set()
    for case in range(60):
        gold_rows = _random_rows(rng, rng.randint(3, 12))
        pred_rows, names = _mutate(rng, gold_rows)
        gold = _insert(tmp_path / f"g{case}.duckdb", gold_rows)
        pred = _insert(tmp_path / f"p{case}.duckdb", pred_rows, names)
        cols = rng.choice([[], [0, 2], [1, 3, 4], [2]])
        ignore = rng.random() < 0.7
        with duckdb.connect(str(gold), read_only=True) as con:
            gold_df = con.execute("SELECT * FROM t").fetchdf()
        with duckdb.connect(str(pred), read_only=True) as con:
            pred_df = con.execute("SELECT * FROM t").fetchdf()
        expected = _upstream_compare_pandas_table(pred_df, gold_df, cols, ignore)
        assert duckdb_match(pred, gold, ["t"], [cols], [ignore]) == expected, (case, cols, ignore)
        outcomes.add(expected)
    assert outcomes == {0, 1}


# ---------------------------------------------------------------------------
# Starter seeds: self-contained offline dbt-duckdb projects
# ---------------------------------------------------------------------------

def test_starter_seed_structure_and_offline_dbt_invocations():
    adapter = Spider2DBTAdapter()
    seeds = adapter.build_starter_seeds()
    assert [s.extra_metadata["target_model"] for s in seeds] == ["mart_customer_revenue", "mart_active_mrr"]
    assert len(adapter.default_operators()) == 4
    assert {op["name"] for op in adapter.default_operators()} >= {
        "incremental_backfill_late_arrivals", "multi_layer_cte_reconciliation",
        "null_grain_and_scd_boundary", "multi_batch_input_verification"}
    assert "lineage" in adapter.default_difficulty_guidance()
    for spec in seeds:
        spec.validate()
        assert spec.domain == "spider2_dbt" and len(spec.decoys) >= 2
        assert {"gold.duckdb", "mutation_input.duckdb", "mutation_gold.duckdb", "rsi_dbt.py",
                "verifier_config.json", "duckdb_match.py"} <= set(spec.extra_test_bytes)
        assert spec.workspace_files["rsi_dbt.py"] == spider2_dbt.LAUNCHER_PY
        assert "packages.yml" not in spec.workspace_files
        assert "memory_limit" in spec.workspace_files["profiles.yml"]
        for pattern, reason in SOLVE_FORBIDDEN_PATTERNS:
            assert not re.search(pattern, spec.solve_script), reason
        for script in [spec.solve_script, *spec.decoys.values()]:
            if "rsi_dbt.py" in script:
                assert DBT_RUN in script
                for env in ("HOME=\"$WS\"", "DBT_PROFILES_DIR=\"$WS\"", "DBT_LOG_PATH=\"$WS/logs\"",
                            "DBT_TARGET_PATH=\"$WS/target\"", "DBT_SEND_ANONYMOUS_USAGE_STATS=false"):
                    assert env in script
                assert script.index("DBT_PROFILES_DIR") < script.index(DBT_RUN)


def test_oracle_dbt_run_never_writes_outside_workspace(tmp_path, starter_dirs):
    task = load_task_dir(starter_dirs[0])
    workspace = tmp_path / "ws"
    shutil.copytree(task.workspace_dir, workspace)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(fake_home),
           "WORKSPACE_DIR": str(workspace), "TMPDIR": str(tmp_path)}
    proc = subprocess.run(["bash", str(task.solve_script_path)], cwd=workspace, env=env,
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert list(fake_home.iterdir()) == []
    assert (workspace / "logs" / "dbt.log").is_file() and (workspace / "target" / "manifest.json").is_file()
    assert not (workspace / ".dbt").exists() and not (workspace / ".user.yml").exists()
    with duckdb.connect(str(workspace / "ecommerce.duckdb"), read_only=True) as con:
        assert con.execute("SELECT COUNT(*) FROM mart_customer_revenue").fetchone()[0] == 6


def test_starter_evolver_context_summarizes_duckdb(starter_dirs):
    context = Spider2DBTAdapter().build_evolver_context(load_task_dir(starter_dirs[1]))
    assert "workspace/subscriptions.duckdb" in context and "raw_subscription_events" in context
    assert "mart_active_mrr" in context


@pytest.mark.parametrize("index", [0, 1])
def test_starter_seeds_pass_coupled_gate_local(starter_dirs, index):
    _gate_ok(run_coupled_gate(starter_dirs[index], LocalSandboxBackend()))


@pytest.mark.parametrize("index", [0, 1])
def test_starter_seeds_pass_coupled_gate_isolated(starter_dirs, isolated, index):
    _gate_ok(run_coupled_gate(starter_dirs[index], isolated))


def test_hidden_batch_is_what_rejects_hardcoded_outputs(starter_dirs, isolated):
    for task_dir in starter_dirs:
        task = load_task_dir(task_dir)
        oracle = isolated.run_trial(task_dir, agent="oracle")
        checks = oracle.metadata["diagnostics"]["checks"]
        assert oracle.reward == 1.0 and [c["batch"] for c in checks] == ["primary", "hidden_mutation_batch"]
        assert oracle.metadata["isolation_mode"] in ("bwrap", "jail")
        hardcoded = next(p for p in task.decoy_paths if "hardcoded" in p.name)
        result = isolated.run_trial(task_dir, agent=f"script:{hardcoded}")
        diag = result.metadata["diagnostics"]
        assert result.reward == 0.0 and not result.error
        assert diag["checks"][0]["score"] == 1  # passes the primary database...
        assert diag["reason"].startswith("hidden_mutation_batch")  # ...but not the replayed batch


# ---------------------------------------------------------------------------
# vendor_dbt_packages: offline package vendoring
# ---------------------------------------------------------------------------

def _local_package(root: Path, name: str = "rsi_macros") -> Path:
    pkg = root / name
    (pkg / "macros").mkdir(parents=True)
    (pkg / "dbt_project.yml").write_text(
        f"name: '{name}'\nversion: '1.0.0'\nconfig-version: 2\nmacro-paths: ['macros']\n", encoding="utf-8")
    (pkg / "macros" / "cents.sql").write_text(
        "{% macro to_cents(col) %}cast(round({{ col }} * 100) as bigint){% endmacro %}\n", encoding="utf-8")
    return pkg


def _minimal_project(path: Path, packages_yml: str | None) -> Path:
    path.mkdir(parents=True)
    (path / "dbt_project.yml").write_text(
        "name: 'shop'\nversion: '1.0.0'\nconfig-version: 2\nprofile: 'shop'\n", encoding="utf-8")
    (path / "profiles.yml").write_text(
        "shop:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: 'shop.duckdb'\n",
        encoding="utf-8")
    if packages_yml is not None:
        (path / "packages.yml").write_text(packages_yml, encoding="utf-8")
    return path


def test_vendor_dbt_packages_installs_caches_and_dereferences(tmp_path, monkeypatch):
    pkg = _local_package(tmp_path / "pkgs")
    spec = f"packages:\n  - local: {pkg}\n"
    assert vendor_dbt_packages(_minimal_project(tmp_path / "bare", None)) is False

    first = _minimal_project(tmp_path / "first", spec)
    cache = tmp_path / "cache"
    assert vendor_dbt_packages(first, cache) is True
    installed = first / "dbt_packages" / "rsi_macros"
    assert installed.is_dir() and not installed.is_symlink()
    assert (installed / "macros" / "cents.sql").is_file()

    second = _minimal_project(tmp_path / "second", spec)

    def no_network(*args, **kwargs):
        raise AssertionError("cache hit must not run dbt deps")

    monkeypatch.setattr(spider2_dbt.subprocess, "run", no_network)
    assert vendor_dbt_packages(second, cache) is True
    assert (second / "dbt_packages" / "rsi_macros" / "macros" / "cents.sql").is_file()
    monkeypatch.undo()

    stale = _minimal_project(tmp_path / "stale", spec)
    (stale / "dbt_packages" / "empty_git_pkg").mkdir(parents=True)
    assert vendor_dbt_packages(stale) is True  # incomplete vendoring is reinstalled, not trusted
    assert sorted(p.name for p in (stale / "dbt_packages").iterdir()) == ["rsi_macros"]
    lock = yaml.safe_load((stale / "package-lock.yml").read_text(encoding="utf-8"))
    assert len(lock["packages"]) == 1

    broken = _minimal_project(tmp_path / "broken", f"packages:\n  - local: {tmp_path / 'missing_pkg'}\n")
    with pytest.raises(RuntimeError, match="dbt deps failed"):
        vendor_dbt_packages(broken)


# ---------------------------------------------------------------------------
# load_external_seeds on a synthetic checkout with the exact upstream layout
# ---------------------------------------------------------------------------

_ORDERS = ("CREATE TABLE raw_orders (order_id INTEGER, customer_id INTEGER, amount DECIMAL(10, 2))",
           "INSERT INTO raw_orders VALUES (1, 10, 5.00), (2, 10, 7.50), (3, 11, 2.25), (4, 12, 9.00)")
_ROLLUP = ("CREATE TABLE customer_totals AS SELECT customer_id, SUM(amount) AS total, COUNT(*) AS orders "
           "FROM raw_orders GROUP BY customer_id")
# Upstream gold views can be catalog-qualified (f1001: f1.main.stg_f1_dataset__results).
_ROLLUP_VIEW = ("CREATE VIEW customer_totals AS SELECT customer_id, SUM(amount) AS total, COUNT(*) AS orders "
                "FROM shop.main.raw_orders GROUP BY customer_id")


def _fixture_project(examples: Path, gold_root: Path, instance_id: str, *, gold_name: str | None = "shop.duckdb",
                     start_extra: tuple[str, ...] = (), packages: str | None = None,
                     vendored: tuple[str, ...] = (), gold_rollup: str = _ROLLUP) -> None:
    project = _minimal_project(examples / instance_id, packages)
    (project / "models").mkdir()
    (project / "models" / "sources.yml").write_text(
        "version: 2\nsources:\n  - name: shop\n    schema: main\n    tables:\n      - name: raw_orders\n",
        encoding="utf-8")
    (project / "models" / "stg_orders.sql").write_text(
        "select * from {{ source('shop', 'raw_orders') }}\n", encoding="utf-8")
    for name in vendored:
        _local_package(project / "dbt_packages", name)
    _db(project / "shop.duckdb", *_ORDERS, *start_extra)
    if gold_name is not None:
        (gold_root / instance_id).mkdir(parents=True)
        _db(gold_root / instance_id / gold_name, *_ORDERS, gold_rollup)


@pytest.fixture
def fake_checkout(tmp_path):
    root = tmp_path / "Spider2" / "spider2-dbt"
    examples, gold_root = root / "examples", root / "evaluation_suite" / "gold"
    examples.mkdir(parents=True)
    gold_root.mkdir(parents=True)
    pkg = _local_package(tmp_path / "pkgs")
    # Both upstream layouts that dbt >= 1.7 rejects without a matching package-lock.yml:
    # vendored packages but no packages.yml, and packages.yml naming fewer (transitive) packages.
    _fixture_project(examples, gold_root, "shop001", gold_rollup=_ROLLUP_VIEW, vendored=("rsi_macros",))
    _fixture_project(examples, gold_root, "shop002", gold_name="renamed_gold.duckdb",
                     packages="packages:\n  - package: acme/rsi_macros\n    version: 1.0.0\n",
                     vendored=("rsi_macros", "rsi_transitive"))
    _fixture_project(examples, gold_root, "shop003", packages=f"packages:\n  - local: {pkg}\n")
    _fixture_project(examples, gold_root, "shop004", start_extra=(_ROLLUP,))
    _fixture_project(examples, gold_root, "shop005", gold_name=None)
    # inzight001-style: a git package "vendored" upstream as an empty directory.
    _fixture_project(examples, gold_root, "shop006", packages=f"packages:\n  - local: {pkg}\n")
    (examples / "shop006" / "dbt_packages" / "stale_git_pkg").mkdir(parents=True)
    ids = ["shop001", "shop002", "shop003", "shop004", "shop005", "shop006"]
    evaluation = {"func": "duckdb_match", "parameters": {
        "gold": "shop.duckdb", "condition_tabs": ["customer_totals"], "condition_cols": [[0, 1]],
        "ignore_orders": [True]}}
    (examples / "spider2-dbt.jsonl").write_text("".join(
        json.dumps({"instance_id": i, "instruction": f"Build per-customer totals ({i}).", "type": "DBT"}) + "\n"
        for i in ids), encoding="utf-8")
    (gold_root / "spider2_eval.jsonl").write_text("".join(
        json.dumps({"instance_id": i, "evaluation": evaluation}) + "\n" for i in ids), encoding="utf-8")
    return tmp_path


def test_load_external_seeds_fixture_layout_and_skips(fake_checkout, store):
    root = fake_checkout / "Spider2" / "spider2-dbt"
    examples = root / "examples"
    gold_root = root / "evaluation_suite" / "gold"
    shop = examples / "shop001"
    config = shop / "dbt_project.yml"
    config.write_text(config.read_text() + "models:\n  shop:\n    +schema: reporting\n")
    (shop / "models" / "draft.sql").write_text(
        "{{ config(alias='customer_totals') }}\nselect * from {{ ref('stg_orders') }}\n"
    )
    profile = shop / "profiles.yml"
    profile.write_text(profile.read_text() + "      threads: 48\n      settings:\n        memory_limit: 512MB\n")
    for instance_id, problem in (("shop007", "extensions"), ("shop008", "profile"), ("shop009", "parse")):
        _fixture_project(examples, gold_root, instance_id)
        project = examples / instance_id
        profile = project / "profiles.yml"
        if problem == "extensions":
            profile.write_text(profile.read_text() + "      extensions: [httpfs]\n")
        elif problem == "profile":
            profile.write_text("shop: invalid\n")
        else:
            (project / "models" / "invalid.sql").write_text("select * from {{ ref('missing_model') }}\n")
    for index in (examples / "spider2-dbt.jsonl", gold_root / "spider2_eval.jsonl"):
        row = json.loads(index.read_text().splitlines()[0])
        with index.open("a") as files:
            for instance_id in ("shop007", "shop008", "shop009"):
                files.write(json.dumps({**row, "instance_id": instance_id}) + "\n")
            files.write("{}\n")

    adapter = Spider2DBTAdapter()
    seeds = adapter.load_external_seeds(fake_checkout, asset_store=store)
    assert [s.extra_metadata["instance_id"] for s in seeds] == ["shop001", "shop002"], adapter.last_load_report
    skipped = adapter.last_load_report["skipped"]
    assert "vendor_packages=True" in skipped["shop003"]
    assert "already satisfies" in skipped["shop004"]
    assert "missing" in skipped["shop005"]
    assert "incomplete" in skipped["shop006"] and "stale_git_pkg has no dbt_project.yml" in skipped["shop006"]
    assert "requests DuckDB extensions" in skipped["shop007"]
    assert "expected a profile mapping" in skipped["shop008"]
    assert "offline dbt parse failed" in skipped["shop009"] and "missing_model" in skipped["shop009"]
    by_id = {s.extra_metadata["instance_id"]: s for s in seeds}
    assert {s.extra_metadata["packages"] for s in seeds} == {"upstream_vendored"}
    assert by_id["shop002"].extra_metadata["gold_db_name"] == "renamed_gold.duckdb"
    assert "dbt_packages/rsi_macros/macros/cents.sql" in by_id["shop002"].workspace_files
    macro = by_id["shop001"].workspace_files["macros/rsi_generate_schema_name.sql"]
    assert "model.shop.draft" in macro and "model.shop.stg_orders" not in macro
    for spec in seeds:
        output = yaml.safe_load(spec.workspace_files["profiles.yml"])["shop"]["outputs"]["dev"]
        assert output["threads"] == 1
        assert output["settings"]["memory_limit"] == ("512MB" if spec is by_id["shop001"] else "1GB")
        assert output["config_options"] == {"threads": 1, "memory_limit": output["settings"]["memory_limit"]}
        spec.validate()
        refs = spec.asset_refs
        gold_key = f"tests/gold/{spec.extra_metadata['gold_db_name']}"
        assert set(refs) == {"workspace/shop.duckdb", gold_key}
        assert refs["workspace/shop.duckdb"]["mode"] == "copy" and refs[gold_key]["mode"] == "ro"
        assert store.get_path(refs[gold_key]["sha256"]).is_file()
        assert "shop.duckdb" not in spec.workspace_files and "gold.duckdb" not in spec.extra_test_bytes
        meta = spec.extra_metadata
        assert meta["g0_oracle_mode"] == G0_ORACLE_MODE and "G1+" in meta["g0_oracle_note"]
        assert (spec.verifier_timeout_sec, spec.agent_timeout_sec, spec.memory_mb) == (90.0, 300.0, 4096)
        assert {"decoy_01_noop_dbt_run.sh", "decoy_02_empty_target_table.sh"} <= set(spec.decoys)
        assert "customer_totals" in spec.instruction and DBT_RUN in spec.instruction

    assert [s.extra_metadata["instance_id"] for s in adapter.load_external_seeds(
        fake_checkout, limit=1, asset_store=store)] == ["shop001"]
    vendored = adapter.load_external_seeds(fake_checkout, asset_store=store, instance_ids=["shop003", "shop006"],
                                           vendor_packages=True, package_cache_dir=fake_checkout / "cache")
    assert [s.extra_metadata["packages"] for s in vendored] == ["dbt_deps", "dbt_deps"]
    for spec in vendored:
        assert "dbt_packages/rsi_macros/macros/cents.sql" in spec.workspace_files
        assert not any(p.startswith("dbt_packages/stale_git_pkg") for p in spec.workspace_files)


def test_loaded_projects_run_dbt_offline_with_vendored_packages(fake_checkout, store, tmp_path):
    seeds = Spider2DBTAdapter().load_external_seeds(fake_checkout, asset_store=store, instance_ids=["shop001",
                                                                                                 "shop002"])
    for spec in seeds:
        lock = yaml.safe_load(spec.workspace_files["package-lock.yml"])
        installed = {p.split("/")[1] for p in spec.workspace_files if p.startswith("dbt_packages/")}
        assert {entry["name"] for entry in lock["packages"]} == installed
        task_dir = materialize_task(spec, tmp_path / "tasks")
        workspace = tmp_path / spec.task_id
        shutil.copytree(task_dir / "environment" / "workspace", workspace)
        ref = spec.asset_refs["workspace/shop.duckdb"]
        store.stage_asset(ref["sha256"], workspace / "shop.duckdb", ref["mode"])
        env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "WORKSPACE_DIR": str(workspace),
               "HOME": str(workspace), "TMPDIR": str(tmp_path)}
        proc = subprocess.run(["bash", "-c", DBT_RUN], cwd=workspace, env=env, capture_output=True, text=True,
                              timeout=180)
        assert proc.returncode == 0 and "PASS=1" in proc.stdout, proc.stdout[-2000:] + proc.stderr[-2000:]


def test_load_external_seeds_fixture_passes_coupled_gate(fake_checkout, store, tmp_path, isolated):
    seeds = Spider2DBTAdapter().load_external_seeds(fake_checkout, asset_store=store, vendor_packages=True,
                                                    package_cache_dir=tmp_path / "cache")
    assert len(seeds) == 4
    out = tmp_path / "tasks"
    for spec in seeds:
        task_dir = materialize_task(spec, out)
        assert not (task_dir / "environment" / "workspace" / "shop.duckdb").exists()  # staged from AssetStore
        _gate_ok(run_coupled_gate(task_dir, LocalSandboxBackend()))
    _gate_ok(run_coupled_gate(out / seeds[0].task_id, isolated))


# ---------------------------------------------------------------------------
# Real upstream Spider 2.0-DBT examples (only once setup.py has extracted DuckDB files)
# ---------------------------------------------------------------------------

def _real_ready() -> bool:
    return all(any((REAL / "examples" / i).glob("*.duckdb")) and
               any((REAL / "evaluation_suite" / "gold" / i).glob("*.duckdb")) for i in REAL_IDS)


@pytest.mark.skipif(not _real_ready(), reason="Spider 2.0-DBT DuckDB files not extracted (run upstream setup.py)")
def test_real_spider2_dbt_examples_pass_coupled_gate(store, tmp_path, isolated):
    adapter = Spider2DBTAdapter()
    seeds = adapter.load_external_seeds(REAL, limit=2, asset_store=store, instance_ids=REAL_IDS)
    assert sorted(s.extra_metadata["instance_id"] for s in seeds) == sorted(REAL_IDS), adapter.last_load_report
    for spec in seeds:
        assert spec.extra_metadata["packages"] == "none"
        assert spec.extra_metadata["evaluation"]["condition_tabs"]
        if spec.extra_metadata["instance_id"] == "hive001":
            macro = spec.workspace_files["macros/rsi_generate_schema_name.sql"]
            assert "'stg_covid__cases'" in macro and "'covid_cases'" in macro
        task_dir = materialize_task(spec, tmp_path / "tasks")
        _gate_ok(run_coupled_gate(task_dir, LocalSandboxBackend()))
    _gate_ok(run_coupled_gate(tmp_path / "tasks" / seeds[0].task_id, isolated))


@pytest.mark.skipif(not any((REAL / "evaluation_suite" / "gold" / "f1001").glob("*.duckdb")),
                    reason="Spider 2.0-DBT f1001 gold not extracted")
def test_real_f1001_with_missing_dbt_dependencies_is_skipped(store):
    adapter = Spider2DBTAdapter()
    assert adapter.load_external_seeds(REAL, asset_store=store, instance_ids=["f1001"]) == []
    reason = adapter.last_load_report["skipped"]["f1001"]
    assert "offline dbt parse failed" in reason and "constructor_results" in reason
