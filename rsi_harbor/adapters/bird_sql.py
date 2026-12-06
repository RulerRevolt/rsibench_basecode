"""BIRD-SQL style deterministic SQLite analytics adapter with mutation-DB verification."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
import inspect
import json
from pathlib import Path
import random
import re
import shlex
import sqlite3
import time
from typing import Any

from ..asset_store import AssetStore
from ..task_format import HarborTaskSpec
from .base import BaseBenchmarkAdapter, _quote_ident


_SQL_VERIFIER_TEMPLATE = """#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
mkdir -p "$LOG_DIR"
WS="${WORKSPACE_DIR:-$PWD}"

python3 -I - "$WS" "$LOG_DIR" <<'PY'
import json
import sqlite3
import sys
from pathlib import Path

ws = Path(sys.argv[1])
log_dir = Path(sys.argv[2])
primary_matched = False

def finish(score: float, reason: str) -> None:
    (log_dir / "reward.txt").write_text(f"{score:.1f}\\n", encoding="utf-8")
    (log_dir / "reward.json").write_text(json.dumps({"reward": score}) + "\\n", encoding="utf-8")
    diagnostics = {"reward": score, "reason": reason, "primary_matched": primary_matched,
                   "mutation_only_fail": primary_matched and score == 0.0}
    (log_dir / "diagnostics.json").write_text(json.dumps(diagnostics) + "\\n", encoding="utf-8")
    sys.exit(0)

sql_path = ws / "answer.sql"
if not sql_path.is_file():
    finish(0.0, "missing answer.sql")

query = sql_path.read_text(encoding="utf-8").strip()
if not query:
    finish(0.0, "empty answer.sql")

# Execute against BOTH primary DB and hidden mutation DB to prevent hardcoded constants.
REFERENCE_SQL = __REFERENCE_SQL__
SCHEMA_AND_PRIMARY = __PRIMARY_BUILDER__
SCHEMA_AND_MUTATION = __MUTATION_BUILDER__

def run_query(setup_sql: str, sql: str):
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(setup_sql)
        cur = conn.execute(sql)
        rows = cur.fetchall()
        norm = []
        for row in rows:
            norm.append(tuple(round(v, 4) if isinstance(v, float) else v for v in row))
        return norm
    finally:
        conn.close()

for label, setup_sql in (("primary", SCHEMA_AND_PRIMARY), ("mutation", SCHEMA_AND_MUTATION)):
    try:
        expected = run_query(setup_sql, REFERENCE_SQL)
    except Exception as exc:
        print(f"FATAL reference SQL error on {label}: {exc}", file=sys.stderr)
        sys.exit(2)
    try:
        actual = run_query(setup_sql, query)
    except Exception as exc:
        finish(0.0, f"{label} sqlite error: {exc}")
    if actual != expected:
        finish(0.0, f"{label} mismatch: expected={expected!r}, actual={actual!r}")
    if label == "primary":
        primary_matched = True

finish(1.0, "ok")
PY
"""


def _build_sql_task(
    task_id: str,
    seed_id: str,
    capability_tag: str,
    invariants: list[str],
    instruction: str,
    primary_sql: str,
    mutation_sql: str,
    reference_sql: str,
    decoy_sqls: dict[str, str],
) -> HarborTaskSpec:
    setup_script = (
        "import sqlite3\n"
        "from pathlib import Path\n\n"
        f"SCHEMA = {primary_sql!r}\n"
        "def main():\n"
        "    db = Path(__file__).parent / 'database.sqlite'\n"
        "    if db.exists():\n"
        "        db.unlink()\n"
        "    conn = sqlite3.connect(db)\n"
        "    conn.executescript(SCHEMA)\n"
        "    conn.commit()\n"
        "    conn.close()\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )
    solve_script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'cat <<\'SQL\' > "${WORKSPACE_DIR:-$PWD}/answer.sql"\n'
        f"{reference_sql.strip()}\n"
        "SQL\n"
    )
    test_script = (
        _SQL_VERIFIER_TEMPLATE
        .replace("__REFERENCE_SQL__", repr(reference_sql.strip()))
        .replace("__PRIMARY_BUILDER__", repr(primary_sql))
        .replace("__MUTATION_BUILDER__", repr(mutation_sql))
    )
    decoys = {
        name: (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'cat <<\'SQL\' > "${WORKSPACE_DIR:-$PWD}/answer.sql"\n'
            f"{sql.strip()}\n"
            "SQL\n"
        )
        for name, sql in decoy_sqls.items()
    }
    return HarborTaskSpec(
        task_id=task_id,
        seed_id=seed_id,
        domain="bird_sql",
        generation=0,
        arm="seed",
        parent_id=None,
        operator_used="seed",
        capability_tag=capability_tag,
        capability_invariants=invariants,
        instruction=instruction,
        workspace_files={
            "schema.sql": primary_sql.strip() + "\n",
            "init_db.py": setup_script,
        },
        solve_script=solve_script,
        test_script=test_script,
        decoys=decoys,
        verifier_timeout_sec=20.0,
        agent_timeout_sec=90.0,
    )


class BirdSQLAdapter(BaseBenchmarkAdapter):
    """Adapter for deterministic SQLite Text-to-SQL benchmarks (BIRD-SQL / Spider 2.0 style)."""

    domain = "bird_sql"

    def default_operators(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "null_outer_join_semantics",
                "weight": 1.0,
                "description": "Introduce nullable join keys and LEFT JOIN filter placement traps.",
                "instructions": (
                    "Evolve the schema and question so naive INNER JOIN or WHERE-clause filtering on "
                    "a LEFT JOIN drops valid zero-activity entities; enforce COALESCE and explicit tie-breaking."
                ),
                "verifier_pattern": "Test query against both primary and hidden mutation SQLite DBs with NULL edge rows.",
            },
            {
                "name": "window_tiebreak_ranking",
                "weight": 1.0,
                "description": "Require partitioned window functions with deterministic tie-breaking.",
                "instructions": (
                    "Add per-group ranking or rolling-window attribution where ties occur in the primary metric "
                    "and require secondary deterministic ordering."
                ),
                "verifier_pattern": "Include tied rows in both primary and mutation DBs so naive LIMIT/GROUP BY fails.",
            },
            {
                "name": "multi_cte_business_exception",
                "weight": 1.0,
                "description": "Combine multi-table refunds/adjustments with mutually exclusive business rules.",
                "instructions": (
                    "Add an exception table (e.g., chargebacks, proration credits, excluded test accounts) "
                    "requiring staged CTE deduplication before aggregation to avoid fan-out double counting."
                ),
                "verifier_pattern": "Include duplicate child rows in mutation DB to catch join fan-out inflation.",
            },
        ]

    def default_difficulty_guidance(self) -> str:
        return (
            "Increase relational reasoning depth (join fan-out, NULL semantics, window partitioning, "
            "business-rule precedence) rather than mechanically adding redundant tables or verbose prose. "
            "Always verify SQL on BOTH a primary DB and a hidden mutation DB."
        )

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        primary_1 = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tier TEXT NOT NULL
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    gross_cents INTEGER NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE refunds (
    refund_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    refund_cents INTEGER NOT NULL
);
INSERT INTO customers VALUES
    (1, 'Alice', 'pro'),
    (2, 'Bob', 'pro'),
    (3, 'Cara', 'free'),
    (4, 'Dan', 'pro');
INSERT INTO orders VALUES
    (10, 1, 10000, 'completed'),
    (11, 1, 5000, 'completed'),
    (12, 1, 4000, 'cancelled'),
    (13, 2, 8000, 'completed'),
    (14, 3, 9000, 'completed');
INSERT INTO refunds VALUES
    (100, 10, 2000),
    (101, 10, 1500),
    (102, 13, 1000);
"""
        mutation_1 = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tier TEXT NOT NULL
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    gross_cents INTEGER NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE refunds (
    refund_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    refund_cents INTEGER NOT NULL
);
INSERT INTO customers VALUES
    (1, 'Eva', 'pro'),
    (2, 'Finn', 'pro'),
    (3, 'Gina', 'pro');
INSERT INTO orders VALUES
    (20, 1, 6000, 'completed'),
    (21, 1, 3000, 'completed'),
    (22, 2, 7000, 'cancelled');
INSERT INTO refunds VALUES
    (200, 20, 500),
    (201, 20, 500),
    (202, 20, 1000);
"""
        ref_1 = """
WITH order_net AS (
    SELECT
        o.order_id,
        o.customer_id,
        o.gross_cents - COALESCE(SUM(r.refund_cents), 0) AS net_cents
    FROM orders o
    LEFT JOIN refunds r ON r.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY o.order_id, o.customer_id, o.gross_cents
)
SELECT
    c.customer_id,
    c.name,
    COALESCE(SUM(n.net_cents), 0) AS net_revenue_cents
FROM customers c
LEFT JOIN order_net n ON n.customer_id = c.customer_id
WHERE c.tier = 'pro'
GROUP BY c.customer_id, c.name
ORDER BY net_revenue_cents DESC, c.customer_id ASC;
"""
        seed_1 = _build_sql_task(
            task_id="bird_sql_01_g0",
            seed_id="bird_sql_01",
            capability_tag="net_revenue_fanout_attribution",
            invariants=[
                "Avoid join fan-out when an order has multiple partial refunds.",
                "Retain pro-tier customers with zero completed orders via LEFT JOIN and COALESCE.",
                "Exclude cancelled orders while sorting deterministically by net_revenue_cents DESC, customer_id ASC.",
            ],
            instruction=(
                "Inspect `schema.sql` (you may run `python3 init_db.py` to materialize `database.sqlite`).\n"
                "Write a SQLite query to `answer.sql` returning `(customer_id, name, net_revenue_cents)` for every "
                "`pro`-tier customer, where `net_revenue_cents` is the sum of `gross_cents` minus total `refund_cents` "
                "across `completed` orders only (customers with no completed orders must appear with `0`).\n"
                "Order by `net_revenue_cents DESC, customer_id ASC`."
            ),
            primary_sql=primary_1,
            mutation_sql=mutation_1,
            reference_sql=ref_1,
            decoy_sqls={
                "decoy_01_fanout.sh": (
                    "SELECT c.customer_id, c.name, COALESCE(SUM(o.gross_cents - COALESCE(r.refund_cents, 0)), 0) AS net "
                    "FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id AND o.status = 'completed' "
                    "LEFT JOIN refunds r ON r.order_id = o.order_id "
                    "WHERE c.tier = 'pro' GROUP BY c.customer_id, c.name ORDER BY net DESC, c.customer_id ASC;"
                ),
                "decoy_02_inner_join.sh": (
                    "WITH order_net AS (SELECT o.order_id, o.customer_id, o.gross_cents - COALESCE(SUM(r.refund_cents), 0) AS net "
                    "FROM orders o LEFT JOIN refunds r ON r.order_id = o.order_id WHERE o.status = 'completed' "
                    "GROUP BY o.order_id, o.customer_id, o.gross_cents) "
                    "SELECT c.customer_id, c.name, SUM(n.net) AS net_revenue_cents "
                    "FROM customers c INNER JOIN order_net n ON n.customer_id = c.customer_id "
                    "WHERE c.tier = 'pro' GROUP BY c.customer_id, c.name ORDER BY net_revenue_cents DESC, c.customer_id ASC;"
                ),
            },
        )

        primary_2 = """
CREATE TABLE accounts (
    account_id INTEGER PRIMARY KEY,
    segment TEXT NOT NULL
);
CREATE TABLE subscriptions (
    sub_id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    mrr INTEGER NOT NULL,
    effective_day INTEGER NOT NULL,
    status TEXT NOT NULL
);
INSERT INTO accounts VALUES (1, 'ent'), (2, 'ent'), (3, 'smb'), (4, 'ent');
INSERT INTO subscriptions VALUES
    (1, 1, 500, 1, 'active'),
    (2, 1, 800, 10, 'active'),
    (3, 2, 400, 5, 'active'),
    (4, 2, 400, 15, 'cancelled'),
    (5, 3, 200, 3, 'active'),
    (6, 4, 600, 2, 'active'),
    (7, 4, 600, 2, 'cancelled');
"""
        mutation_2 = """
CREATE TABLE accounts (
    account_id INTEGER PRIMARY KEY,
    segment TEXT NOT NULL
);
CREATE TABLE subscriptions (
    sub_id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    mrr INTEGER NOT NULL,
    effective_day INTEGER NOT NULL,
    status TEXT NOT NULL
);
INSERT INTO accounts VALUES (10, 'ent'), (11, 'ent'), (12, 'ent');
INSERT INTO subscriptions VALUES
    (1, 10, 300, 1, 'active'),
    (2, 10, 900, 8, 'active'),
    (3, 11, 700, 4, 'active'),
    (4, 11, 700, 4, 'cancelled'),
    (5, 12, 1000, 2, 'cancelled'),
    (6, 12, 1200, 9, 'active');
"""
        ref_2 = """
WITH ranked AS (
    SELECT
        s.account_id,
        s.mrr,
        s.status,
        ROW_NUMBER() OVER (
            PARTITION BY s.account_id
            ORDER BY s.effective_day DESC, s.sub_id DESC
        ) AS rn
    FROM subscriptions s
)
SELECT a.account_id, r.mrr
FROM accounts a
INNER JOIN ranked r ON r.account_id = a.account_id AND r.rn = 1
WHERE a.segment = 'ent' AND r.status = 'active'
ORDER BY r.mrr DESC, a.account_id ASC;
"""
        seed_2 = _build_sql_task(
            task_id="bird_sql_02_g0",
            seed_id="bird_sql_02",
            capability_tag="latest_subscription_state_window",
            invariants=[
                "Resolve each account's latest subscription event by (effective_day DESC, sub_id DESC).",
                "Filter to active status AFTER selecting the latest event (so cancelled latest events exclude the account).",
                "Restrict to segment='ent' and order by mrr DESC, account_id ASC.",
            ],
            instruction=(
                "Inspect `schema.sql` (run `python3 init_db.py` if desired to inspect `database.sqlite`).\n"
                "Write a SQLite query to `answer.sql` returning `(account_id, mrr)` for every `'ent'`-segment account "
                "whose **latest** subscription record (ordered by `effective_day DESC, sub_id DESC`) has `status = 'active'`.\n"
                "Order results by `mrr DESC, account_id ASC`."
            ),
            primary_sql=primary_2,
            mutation_sql=mutation_2,
            reference_sql=ref_2,
            decoy_sqls={
                "decoy_01_filter_before_window.sh": (
                    "WITH ranked AS (SELECT s.account_id, s.mrr, "
                    "ROW_NUMBER() OVER (PARTITION BY s.account_id ORDER BY s.effective_day DESC, s.sub_id DESC) AS rn "
                    "FROM subscriptions s WHERE s.status = 'active') "
                    "SELECT a.account_id, r.mrr FROM accounts a INNER JOIN ranked r ON r.account_id = a.account_id AND r.rn = 1 "
                    "WHERE a.segment = 'ent' ORDER BY r.mrr DESC, a.account_id ASC;"
                ),
                "decoy_02_max_mrr.sh": (
                    "SELECT a.account_id, MAX(s.mrr) AS mrr FROM accounts a INNER JOIN subscriptions s ON s.account_id = a.account_id "
                    "WHERE a.segment = 'ent' AND s.status = 'active' GROUP BY a.account_id ORDER BY mrr DESC, a.account_id ASC;"
                ),
            },
        )
        return [seed_1, seed_2]

    def load_external_seeds(
        self, source_path: Path, limit: int | None = None, *, asset_store: AssetStore | None = None,
        db_ids: list[str] | None = None, difficulties: list[str] | None = None, seed: int = 42,
    ) -> list[HarborTaskSpec]:
        if limit is not None and limit <= 0:
            return []
        root = Path(source_path)
        extracted = root / "minidev_extracted" / "minidev" / "MINIDEV"
        databases = {p.parent.name: p for p in (extracted / "dev_databases").glob("*/*.sqlite")
                     if p.stem == p.parent.name and (db_ids is None or p.stem in db_ids)}
        sizes = {name: path.stat().st_size for name, path in databases.items()}
        originals = json.loads((extracted / "mini_dev_sqlite.json").read_text(encoding="utf-8"))
        original_tiers = {field: {} for field in ("question", "SQL")}
        for item in originals:
            for field, index in original_tiers.items():
                index.setdefault((item["db_id"], item[field].strip()), set()).add(item["difficulty"])

        with (root / "data" / "mini_dev_sqlite.jsonl").open(encoding="utf-8") as source:
            records = [json.loads(line) for line in source if line.strip()]
        candidates = []
        for item in records:
            db_id = item["db_id"]
            if db_id not in databases:
                continue
            matches = set().union(*(index.get((db_id, item[field].strip()), ())
                                     for field, index in original_tiers.items()))
            original_tier = next(iter(matches)) if len(matches) == 1 else None
            tier = original_tier or item["difficulty"]
            if difficulties is None or tier in difficulties:
                candidates.append((item, tier, original_tier))

        if limit is not None:
            random.Random(seed).shuffle(candidates)
            priority = {"simple": 0, "moderate": 1, "challenging": 2}
            candidates.sort(key=lambda row: (sizes[row[0]["db_id"]] > 75 * 1024**2,
                                             priority.get(row[1], 3), sizes[row[0]["db_id"]]))

        store = asset_store if asset_store is not None else AssetStore()
        schemas: dict[str, tuple[str, bytes | None]] = {}
        db_hashes: dict[str, str] = {}
        mutation_paths: dict[str, Path] = {}
        seeds = []
        for item, tier, original_tier in candidates:
            db_id = item["db_id"]
            path = databases[db_id]
            reference = item["SQL"].strip()
            ordered = _has_top_level_order(reference)
            try:
                with closing(_open_readonly(path)) as primary:
                    expected = _query_result(primary, reference, ordered)
                    if not _sql_matches(primary, reference, ordered, expected):
                        continue
                    if db_id not in schemas:
                        schemas[db_id] = _schema_and_slice(primary)
                schema, sampled_db = schemas[db_id]
            except (sqlite3.Error, ValueError):
                continue

            mutation_expected = None
            if sampled_db is not None:
                with closing(sqlite3.connect(":memory:")) as sampled:
                    sampled.deserialize(sampled_db)
                    try:
                        result = _query_result(sampled, reference, ordered)
                        if result[1] and _sql_matches(sampled, reference, ordered, result):
                            mutation_expected = result
                    except (sqlite3.Error, ValueError):
                        pass

            with closing(_open_readonly(path)) as primary:
                decoys = _external_decoys(primary, reference, ordered, expected)
            if db_id not in db_hashes:
                db_hashes[db_id] = store.put_file(path)
            db_ref = {"sha256": db_hashes[db_id], "mode": "ro"}
            refs = {"workspace/database.sqlite": db_ref, "tests/database.sqlite": db_ref}
            expected_results = {"primary": expected}
            if mutation_expected is not None:
                if db_id not in mutation_paths:
                    mutation_paths[db_id] = store.get_path(store.put_bytes(sampled_db))
                # Exercise the staged on-disk SQLite representation before enabling the extra check.
                mutation_path = mutation_paths[db_id]
                with closing(_open_readonly(mutation_path)) as sampled:
                    if _sql_matches(sampled, reference, ordered, mutation_expected):
                        refs["tests/mutation.sqlite"] = {"sha256": mutation_path.name, "mode": "ro"}
                        expected_results["mutation"] = mutation_expected

            seeds.append(_external_task(item, tier, original_tier, schema, refs, decoys, ordered, expected_results))
            if len(seeds) == limit:
                break
        return seeds


def _has_top_level_order(sql: str) -> bool:
    tokens = re.findall(r"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|"
                        r"`(?:``|[^`])*`|\[[^\]]*\]|\w+|[^\s]", sql, flags=re.DOTALL)
    depth = 0
    previous = ""
    for token in tokens:
        if token.startswith(("--", "/*")):
            continue
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        if depth == 0 and previous == "ORDER" and token.upper() == "BY":
            return True
        previous = token.upper() if depth == 0 else ""
    return False


def _open_readonly(path):
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)


def _query_result(conn, sql, ordered):
    deadline = time.monotonic() + 7.0
    readable = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    )}
    conn.execute("PRAGMA trusted_schema=OFF")
    used_tables = set()

    def authorize(action, arg1, arg2, database, source):
        # SQLite omits the schema for reads that name a table without naming a column, such as COUNT(*).
        if action == sqlite3.SQLITE_READ and database in (None, "main") and arg1 in readable:
            used_tables.add(arg1)
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    conn.set_authorizer(authorize)
    conn.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
    try:
        plan = conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
        if not used_tables or not any(detail.startswith(("SCAN ", "SEARCH ")) and detail != "SCAN CONSTANT ROW"
                                     for *_, detail in plan):
            raise ValueError("SQL must read a benchmark table")
        cursor = conn.execute(sql)
        rows = cursor.fetchmany(50001)
        if len(rows) > 50000:
            raise ValueError("SQL exceeded the verifier's result limit")
        normalized = [tuple(round(v, 4) if isinstance(v, float) else v for v in row) for row in rows]
        return len(cursor.description), normalized if ordered else Counter(normalized)
    finally:
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)


def _sql_matches(conn, query, ordered, expected):
    try:
        return _query_result(conn, query, ordered) == expected
    except (sqlite3.Error, ValueError):
        return False


def _schema_and_slice(primary: sqlite3.Connection) -> tuple[str, bytes | None]:
    objects = primary.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view') "
        "AND name NOT GLOB 'sqlite_*' AND sql IS NOT NULL ORDER BY type, name"
    ).fetchall()
    schema = "\n\n".join(ddl.rstrip(";") + ";" for _, _, ddl in objects) + "\n"
    try:
        with closing(sqlite3.connect(":memory:")) as sampled:
            for kind, name, ddl in objects:
                sampled.execute(ddl)
                if kind != "table":
                    continue
                table = _quote_ident(name)
                columns = [row[1] for row in primary.execute(f"PRAGMA table_xinfo({table})") if row[6] == 0]
                names = ", ".join(map(_quote_ident, columns))
                first_rows = primary.execute(f"SELECT {names} FROM {table} NOT INDEXED LIMIT 768")
                sample = (row for i, row in enumerate(first_rows) if i % 3 != 2)
                params = ", ".join("?" for _ in columns)
                sampled.executemany(f"INSERT INTO {table} ({names}) VALUES ({params})", sample)
            sampled.commit()
            return schema, sampled.serialize()
    except sqlite3.Error:
        return schema, None


def _external_decoys(primary, reference, ordered, expected) -> dict[str, str]:
    sql = reference.rstrip(";")
    candidates = {
        "reverse_sort": re.sub(r"\b(DESC|ASC)\b", lambda m: "ASC" if m[0].upper() == "DESC" else "DESC",
                               sql, flags=re.IGNORECASE),
        "without_distinct": re.sub(r"\bDISTINCT\s+", "", sql, count=1, flags=re.IGNORECASE),
        "first_row": f"SELECT * FROM (\n{sql}\n) LIMIT 1",
        "count_rows": f"SELECT COUNT(*) FROM (\n{sql}\n)",
        "no_rows": f"SELECT * FROM (\n{sql}\n) WHERE 0",
    }
    decoys = {}
    for label, query in candidates.items():
        if query != sql and not _sql_matches(primary, query, ordered, expected):
            decoys[f"decoy_{len(decoys) + 1:02d}_{label}.sh"] = query
        if len(decoys) == 2:
            return decoys
    for label, query in (("constant_zero", "SELECT 0"), ("constant_null", "SELECT NULL")):
        if not _sql_matches(primary, query, ordered, expected):
            decoys[f"decoy_{len(decoys) + 1:02d}_{label}.sh"] = query
        if len(decoys) == 2:
            break
    return decoys


def _external_task(item, tier, original_tier, schema, refs, decoys, ordered, expected_results) -> HarborTaskSpec:
    seed_id = f"bird_mini_dev_{item['question_id']}"
    reference = item["SQL"].strip()
    results = {
        label: [width, rows if ordered else list(rows.elements())]
        for label, (width, rows) in expected_results.items()
    }
    results_json = json.dumps({"reference_sql": reference, "ordered": ordered, **results},
                              default=lambda blob: {"blob": blob.hex()})
    verifier = "\n\n".join(inspect.getsource(fn) for fn in (_open_readonly, _query_result, _sql_matches))
    test_script = f"""#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${{VERIFIER_LOG_DIR:-/logs/verifier}}"
mkdir -p "$LOG_DIR"
python3 -I - "${{WORKSPACE_DIR:-$PWD}}" "${{TESTS_DIR:-/tests}}" "$LOG_DIR" <<'PY'
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time

REFERENCE = {reference!r}
ORDERED = {ordered!r}
{verifier}
workspace, tests, logs = map(Path, sys.argv[1:])
answer = workspace / 'answer.sql'
try:
    query = answer.read_text(encoding='utf-8').strip() if answer.is_file() and answer.stat().st_size <= 262144 else ''
except (OSError, UnicodeError):
    query = ''

primary_matched = False
passed = False
if query:
    expected_path = tests / 'expected_results.json'
    databases = [('primary', tests / 'database.sqlite')]
    if (tests / 'mutation.sqlite').is_file():
        databases.append(('mutation', tests / 'mutation.sqlite'))
    try:
        precomputed = None
        if expected_path.is_file():
            cached = json.loads(expected_path.read_text(encoding='utf-8'),
                                object_hook=lambda value: bytes.fromhex(value['blob']) if 'blob' in value else value)
            # Evolved tasks may inherit this file after replacing the reference query.
            if cached['reference_sql'] == REFERENCE and cached['ordered'] == ORDERED:
                precomputed = cached
        for label, database in databases:
            with closing(_open_readonly(database)) as conn:
                if precomputed is None:
                    expected = _query_result(conn, REFERENCE, ORDERED)
                else:
                    width, rows = precomputed[label]
                    rows = list(map(tuple, rows))
                    expected = (width, rows if ORDERED else Counter(rows))
                if not _sql_matches(conn, query, ORDERED, expected):
                    break
                if label == 'primary':
                    primary_matched = True
        else:
            passed = True
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        print(f'BIRD verifier could not load or run the reference: {{exc}}', file=sys.stderr)
        sys.exit(2)
(logs / 'diagnostics.json').write_text(json.dumps({{
    'primary_matched': primary_matched, 'mutation_only_fail': primary_matched and not passed,
}}) + '\\n', encoding='utf-8')
(logs / 'reward.txt').write_text(f'{{float(passed):.1f}}\\n', encoding='utf-8')
PY
"""

    def write_sql(sql: str) -> str:
        return ("#!/usr/bin/env bash\nset -euo pipefail\n"
                f"printf '%s\\n' {shlex.quote(sql)} > \"${{WORKSPACE_DIR:-$PWD}}/answer.sql\"\n")

    evidence = f"\n\nEvidence: {item['evidence']}" if item.get("evidence") else ""
    return HarborTaskSpec(
        task_id=f"{seed_id}_g0", seed_id=seed_id, domain="bird_sql", generation=0, arm="seed",
        parent_id=None, operator_used="seed", capability_tag="sqlite_text_to_sql",
        capability_invariants=["Read the benchmark data in database.sqlite.",
                               "Return the result for the requested question and evidence."],
        instruction=("Inspect `schema.sql` and the SQLite database `database.sqlite`. Write one read-only "
                     f"SQLite query to `answer.sql`.\n\n{item['question']}{evidence}"),
        workspace_files={"schema.sql": schema}, asset_refs=refs, solve_script=write_sql(reference),
        extra_test_bytes={"expected_results.json": results_json.encode("utf-8")},
        test_script=test_script, decoys={name: write_sql(sql) for name, sql in decoys.items()},
        verifier_timeout_sec=45.0, agent_timeout_sec=90.0,
        extra_metadata={"benchmark": "bird_mini_dev", "db_id": item["db_id"],
                        "question_id": item["question_id"], "difficulty": tier,
                        "revised_difficulty": item["difficulty"], "original_difficulty": original_tier},
    )
