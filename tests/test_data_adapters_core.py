import datetime
from collections import Counter
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from zipfile import ZipFile

from openpyxl import Workbook
import pytest

from rsi_harbor.adapters.bird_sql import BirdSQLAdapter, _has_top_level_order, _query_result, _sql_matches
from rsi_harbor.adapters.dabstep import DABstepAdapter, _answer_matches
from rsi_harbor.adapters.spreadsheetbench import (
    SpreadsheetBenchAdapter, _answer_ranges, _cell_matches, _matches_after_recalculation,
)
from rsi_harbor.asset_store import AssetStore
from rsi_harbor.gate import run_coupled_gate
from rsi_harbor.runtime import LocalSandboxBackend
from rsi_harbor.sandbox import IsolatedSandboxBackend, resolve_soffice_path
from rsi_harbor.task_format import materialize_task


RAW = Path(__file__).resolve().parents[1] / "data" / "raw"
G0_CHECKS = {"schema_structure", "static_anti_cheat", "oracle_pass", "nop_reject", "decoy_reject",
             "determinism_recheck"}


class CountingAssetStore(AssetStore):
    def __init__(self):
        super().__init__()
        self.puts = Counter()

    def put_file(self, src):
        self.puts[Path(src).name] += 1
        return super().put_file(src)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_ASSET_STORE_DIR", str(tmp_path / "assets"))
    return CountingAssetStore()


@pytest.fixture(scope="module")
def isolated():
    backend = IsolatedSandboxBackend(isolation="auto")
    report = backend.run_isolation_canary()
    assert report["passed"], report
    return backend


def _raw_source(relative):
    source = RAW / relative
    if not source.is_dir():
        pytest.skip(f"Offline benchmark data is absent: {relative}")
    return source


def _check_gate(spec, tasks, backend):
    directory = materialize_task(spec, tasks)
    report = run_coupled_gate(directory, backend)
    assert report.passed, (spec.task_id, backend.name, report.failed_stage, report.details, report.trials)
    assert {key for key, value in report.checks.items() if value is True} == G0_CHECKS
    assert report.trials["oracle_1"]["reward"] == report.trials["oracle_2"]["reward"] == 1.0
    assert report.trials["nop"]["reward"] == 0.0
    assert len(spec.decoys) >= 2
    assert all(report.trials[f"decoy:{name}"]["reward"] == 0.0 for name in spec.decoys)
    return directory


@pytest.mark.parametrize("adapter", [BirdSQLAdapter(), SpreadsheetBenchAdapter(), DABstepAdapter()],
                         ids=lambda adapter: adapter.domain)
def test_data_starters_pass_both_backends(adapter, isolated, tmp_path):
    assert len(adapter.default_operators()) >= 3
    assert adapter.default_difficulty_guidance()
    if adapter.domain == "spreadsheetbench" and resolve_soffice_path() is None:
        pytest.skip("LibreOffice is required for workbook recalculation")
    seeds = adapter.build_starter_seeds()
    assert len(seeds) == 2
    for spec in seeds:
        assert spec.domain == adapter.domain
        _check_gate(spec, tmp_path / "local", LocalSandboxBackend())
        _check_gate(spec, tmp_path / "isolated", isolated)


@pytest.mark.parametrize("adapter", [BirdSQLAdapter(), SpreadsheetBenchAdapter(), DABstepAdapter()],
                         ids=lambda adapter: adapter.domain)
def test_verifier_ignores_workspace_modules(adapter, tmp_path):
    spec = adapter.build_starter_seeds()[0]
    for module in ("sqlite3.py", "json.py", "pathlib.py", "openpyxl/__init__.py"):
        spec.workspace_files[module] = "raise RuntimeError('verifier imported a workspace module')\n"
    task = materialize_task(spec, tmp_path / "tasks")
    logs = tmp_path / "verifier"
    checked = subprocess.run(
        ["bash", str(task / "tests" / "test.sh")], cwd=task / "environment" / "workspace",
        env={"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
             "TESTS_DIR": str(task / "tests"), "VERIFIER_LOG_DIR": str(logs)},
        capture_output=True, text=True, timeout=15,
    )
    assert checked.returncode == 0, checked.stderr
    assert float((logs / "reward.txt").read_text()) == 0.0


def test_bird_mini_dev_real_slice(tmp_path, store, isolated):
    source = _raw_source("bird_mini_dev")
    adapter = BirdSQLAdapter()
    seeds = adapter.load_external_seeds(source, limit=4, asset_store=store)
    assert len(seeds) == 4
    assert len({spec.seed_id for spec in seeds}) == 4
    assert any("tests/mutation.sqlite" in spec.asset_refs for spec in seeds)
    for spec in seeds:
        ref = spec.asset_refs["workspace/database.sqlite"]
        assert ref == spec.asset_refs["tests/database.sqlite"]
        assert ref["mode"] == "ro"
        assert "CREATE TABLE" in spec.workspace_files["schema.sql"].upper()
        assert spec.extra_metadata["difficulty"] in {"simple", "moderate", "challenging"}
        assert (spec.verifier_timeout_sec, spec.agent_timeout_sec) == (45.0, 90.0)
        if mutation := spec.asset_refs.get("tests/mutation.sqlite"):
            assert mutation["mode"] == "ro"
            assert store.get_path(mutation["sha256"]).stat().st_size < store.get_path(ref["sha256"]).stat().st_size
        _check_gate(spec, tmp_path / "real", isolated)

    store.puts.clear()
    same_db = adapter.load_external_seeds(source, limit=3, asset_store=store, db_ids=["superhero"],
                                          difficulties=["moderate", "challenging"])
    assert len(same_db) == 3
    assert {spec.extra_metadata["db_id"] for spec in same_db} == {"superhero"}
    assert {spec.extra_metadata["difficulty"] for spec in same_db} <= {"moderate", "challenging"}
    assert len({spec.asset_refs["workspace/database.sqlite"]["sha256"] for spec in same_db}) == 1
    assert store.puts == {"superhero.sqlite": 1}


def test_bird_sql_results_respect_order_duplicates_and_table_reads():
    assert _has_top_level_order("WITH x AS (SELECT a FROM t ORDER BY a) SELECT * FROM x ORDER /* hi */ BY a")
    assert not _has_top_level_order("SELECT 'ORDER BY' FROM (SELECT a FROM t ORDER BY a) -- ORDER BY a")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("CREATE TABLE t(a REAL); INSERT INTO t VALUES (7.123456), (8), (7.123456);")
        ascending = "SELECT round(a, 4) FROM t ORDER BY a"
        descending = "SELECT a FROM t ORDER BY a DESC"
        unordered = _query_result(conn, ascending, False)
        assert _sql_matches(conn, descending, False, unordered)
        assert not _sql_matches(conn, descending, True, _query_result(conn, ascending, True))
        assert not _sql_matches(conn, "SELECT DISTINCT a FROM t", False, unordered)
        assert not _sql_matches(conn, "SELECT 7.1235", False, _query_result(conn, "SELECT min(a) FROM t", False))
        assert not _sql_matches(conn, "DELETE FROM t RETURNING a", False, unordered)
        assert _sql_matches(conn, ascending, False, unordered)


def test_bird_mutation_rejects_hardcoded_sql_that_reads_a_real_table(tmp_path, store, isolated):
    raw = tmp_path / "bird"
    extracted = raw / "minidev_extracted" / "minidev" / "MINIDEV"
    database = extracted / "dev_databases" / "example" / "example.sqlite"
    database.parent.mkdir(parents=True)
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY); INSERT INTO t VALUES (1), (2), (3);")
    gold = "SELECT COUNT(*) FROM t"
    item = {"question_id": 0, "db_id": "example", "question": "How many rows are in t?",
            "SQL": gold, "difficulty": "simple"}
    (extracted / "mini_dev_sqlite.json").write_text(json.dumps([item]), encoding="utf-8")
    (raw / "data").mkdir()
    (raw / "data" / "mini_dev_sqlite.jsonl").write_text(json.dumps(item) + "\n", encoding="utf-8")
    spec, = BirdSQLAdapter().load_external_seeds(raw, limit=1, asset_store=store)
    assert "tests/mutation.sqlite" in spec.asset_refs
    assert "python3 -I -" in spec.test_script
    expected = json.loads(spec.extra_test_bytes["expected_results.json"])
    assert expected == {
        "reference_sql": gold, "ordered": False, "primary": [1, [[3]]], "mutation": [1, [[2]]],
    }
    shortcut = "SELECT 3 FROM t LIMIT 1"
    with closing(sqlite3.connect(database)) as conn:
        assert _sql_matches(conn, shortcut, False, _query_result(conn, gold, False))
    candidate = tmp_path / "candidate.sh"
    candidate.write_text(f'printf "%s\\n" "{shortcut}" > "$WORKSPACE_DIR/answer.sql"\n', encoding="utf-8")
    task = materialize_task(spec, tmp_path / "tasks")
    trial = isolated.run_trial(task, agent=f"script:{candidate}")
    assert not trial.error and trial.reward == 0.0
    assert trial.metadata["diagnostics"] == {"primary_matched": True, "mutation_only_fail": True}

    verifier = task / "tests" / "test.sh"
    verifier.write_text(verifier.read_text().replace(f"REFERENCE = {gold!r}", "REFERENCE = 'invalid SQL'"))
    results = task / "tests" / "expected_results.json"
    expected["reference_sql"] = "invalid SQL"
    results.write_text(json.dumps(expected), encoding="utf-8")
    trial = isolated.run_trial(task, agent="oracle")
    assert not trial.error and trial.reward == 1.0
    assert trial.metadata["diagnostics"] == {"primary_matched": True, "mutation_only_fail": False}
    results.unlink()
    trial = isolated.run_trial(task, agent="oracle")
    assert trial.error and trial.exit_code == 2


def test_spreadsheetbench_verified_real_slice(tmp_path, store, isolated):
    source = _raw_source("spreadsheetbench/extracted/spreadsheetbench_verified_400")
    if resolve_soffice_path() is None:
        pytest.skip("LibreOffice is required for workbook recalculation")
    seeds = SpreadsheetBenchAdapter().load_external_seeds(source, limit=4, asset_store=store)
    assert len(seeds) == 4
    assert len({spec.seed_id for spec in seeds}) == 4
    for spec in seeds:
        assert spec.asset_refs["workspace/input.xlsx"]["mode"] == "copy"
        assert spec.asset_refs["tests/golden.xlsx"]["mode"] == "ro"
        assert (spec.verifier_timeout_sec, spec.agent_timeout_sec) == (60.0, 120.0)
        assert "_apply_edits" in spec.solve_script
        assert "golden.xlsx" not in spec.solve_script
        assert f"Target Sheet: `{spec.extra_metadata['answer_sheet']}`" in spec.instruction
        assert f"Answer Position: `{spec.extra_metadata['answer_position']}`" in spec.instruction
        assert f"Instruction Type: {spec.extra_metadata['instruction_type']}" in spec.instruction
        directory = _check_gate(spec, tmp_path / "real", isolated)
        assert not (directory / "environment" / "workspace" / "golden.xlsx").exists()


def test_spreadsheet_answer_ranges_and_normalization():
    workbook = Workbook()
    workbook.active.title = "Sheet 1"
    workbook.create_sheet("Europe, O'Brien")
    assert _answer_ranges(workbook, "B5, 'Europe, O''Brien'!$A$1:$B$5, D1:D5", "sheet 1") == [
        ("Sheet 1", 2, 5, 2, 5), ("Europe, O'Brien", 1, 1, 2, 5), ("Sheet 1", 4, 1, 4, 5),
    ]
    assert _answer_ranges(workbook, "A:G", None) == [("Sheet 1", 1, None, 7, None)]
    assert _answer_ranges(workbook, "$2:$4", None) == [("Sheet 1", None, 2, None, 4)]
    with pytest.raises(ValueError):
        _answer_ranges(workbook, "A1, invalid", None)
    assert _cell_matches(None, "")
    assert _cell_matches(" padded ", "padded")
    assert _cell_matches(0.10005, 0.1)
    assert not _cell_matches(0.106, 0.1)
    assert _cell_matches("40", 40)
    assert _cell_matches(-3.14, "-3.1401")
    assert not _cell_matches(True, 1)
    assert not _cell_matches(True, "1")
    assert _cell_matches(datetime.datetime(2025, 1, 2, 12, 30), datetime.date(2025, 1, 2))


@pytest.mark.parametrize("file_kind", ["external_link", "corrupt", "valid"])
def test_spreadsheet_checks_output_before_conversion(tmp_path, monkeypatch, file_kind):
    spec = SpreadsheetBenchAdapter().build_starter_seeds()[0]
    output = BytesIO(spec.extra_environment_bytes["workspace/input.xlsx"])
    if file_kind == "external_link":
        with ZipFile(output, "a") as archive:
            archive.writestr("xl/externalLinks/externalLink1.xml", "<externalLink/>")
    spec.extra_environment_bytes["workspace/output.xlsx"] = (
        b"not a zip" if file_kind == "corrupt" else output.getvalue()
    )
    soffice = tmp_path / "soffice"
    soffice.write_text("#!/bin/sh\nexit 7\n")
    soffice.chmod(0o755)
    monkeypatch.setenv("RSI_SOFFICE_BIN", str(soffice))
    trial = LocalSandboxBackend().run_trial(materialize_task(spec, tmp_path / "tasks"), agent="nop")
    assert trial.reward == 0.0
    assert trial.error is (file_kind == "valid")
    assert trial.exit_code == (2 if file_kind == "valid" else 0)


@pytest.mark.parametrize("position", ["B:B", "5:5"])
def test_spreadsheet_scores_ranges_without_dimensions(tmp_path, monkeypatch, position):
    workbook = Workbook()
    workbook.active["B5"] = 42
    ranges = _answer_ranges(workbook, position, None)
    golden = tmp_path / "golden.xlsx"
    workbook.save(golden)
    workbook.active["B5"] = 40
    unstripped = BytesIO()
    workbook.save(unstripped)
    output = tmp_path / "output.xlsx"
    with ZipFile(unstripped) as original, ZipFile(output, "w") as unsized:
        for name in original.namelist():
            content = original.read(name)
            if name == "xl/worksheets/sheet1.xml":
                content = re.sub(rb"<dimension [^>]+/>", b"", content)
            unsized.writestr(name, content)

    def convert(command, **kwargs):
        shutil.copyfile(output, Path(command[-2]) / output.name)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", convert)
    assert not _matches_after_recalculation(output, golden, ranges, "soffice")


def test_dabstep_only_loads_public_dev_and_shares_assets(tmp_path, store, isolated, monkeypatch):
    source = _raw_source("dabstep").resolve()
    opened = []
    original_open = Path.open

    def track_open(path, *args, **kwargs):
        if path.is_relative_to(source):
            rel = path.relative_to(source)
            assert rel == Path("data/tasks/dev.jsonl") or rel.parent == Path("data/context")
            opened.append(rel)
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", track_open)
        seeds = DABstepAdapter().load_external_seeds(source, limit=10, asset_store=store)
    assert len(seeds) == 10
    assert {spec.extra_metadata["source_task_id"] for spec in seeds} == {
        "5", "49", "70", "1273", "1305", "1464", "1681", "1753", "1871", "2697",
    }
    assert opened.count(Path("data/tasks/dev.jsonl")) == 1
    assert len(opened) == 8
    assert len(store.puts) == 7 and set(store.puts.values()) == {1}
    assert store.puts["payments.csv"] == 1
    for spec in seeds:
        assert spec.asset_refs == seeds[0].asset_refs
        assert len(spec.asset_refs) == 7
        assert {ref["mode"] for ref in spec.asset_refs.values()} == {"ro"}
        assert (spec.verifier_timeout_sec, spec.agent_timeout_sec) == (30.0, 180.0)
        assert "`workspace/answer.txt`" in spec.instruction
        _check_gate(spec, tmp_path / "real", isolated)


@pytest.mark.parametrize(("prediction", "gold", "matches"), [
    (" $1,000.02 ", "1000", True), ("0.12325", "0.123217", True), ("0.1235", "0.123217", False),
    ("50%", "50", True), ("50%", "0.50", False), ("NaN", "0", False),
    ("9, 2, 9.0", "2,9,9", True), ("2, 9", "2,9,9", False), ("29", "2,9", False),
    ("B; 9.0; A", "a;b;9", True), ("a;b", "a;b;b", False), ("E:9; West", "west; e:9", True),
    (" e : 13.5701 ", "E:13.57", True), ("C:13.57", "E:13.57", False), ("E:13.58", "E:13.57", False),
    ("e:1250", "E:1,250", True),
    (" not applicable\n", "Not Applicable", True), ("", "", True), ("BE", "B. BE", False),
    ("b. be", "B. BE", True), ("The answer is NL", "NL", False),
])
def test_dabstep_deterministic_scorer(prediction, gold, matches):
    assert _answer_matches(prediction, gold) is matches
