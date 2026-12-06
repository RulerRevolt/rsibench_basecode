"""Offline tests for Stage 0 E2 (evolver plumbing, Claude CLI, binary summarizer) and E5 (website sync).

No test launches a real CLI or makes a network call: `subprocess.run` and `requests.post`
are monkeypatched, and every fixture file is a real temp sqlite/duckdb/xlsx/csv.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

import pytest
import requests

from rsi_harbor.adapters.base import BaseBenchmarkAdapter, summarize_workspace_file
from rsi_harbor.asset_store import AssetStore
from rsi_harbor.task_format import HarborTaskSpec, load_task_dir, materialize_task
from src import frontier_eval, llm_client
from src.llm_client import Completion, LLMClient, LLMError
from src.schema import Task

ROOT = Path(__file__).resolve().parents[1]
WEBSITE_SCRIPTS = ROOT / "website" / "scripts"
REAL_BENCHMARKS = ROOT / "website" / "src" / "data" / "benchmarks.json"
REAL_EXPERIMENTS = ROOT / "website" / "src" / "data" / "experiments.json"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"rsi_site_{name}", WEBSITE_SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sync_run = _load_script("sync_run")
validate_data = _load_script("validate_data")


# ----------------------------------------------------------------- fixtures


@pytest.fixture
def asset_store(tmp_path, monkeypatch):
    root = tmp_path / "asset_root"
    monkeypatch.setenv("RSI_ASSET_STORE_DIR", str(root))
    return AssetStore()


def _sqlite_bytes(tmp_path: Path, name: str = "src.sqlite", tables: int = 1) -> bytes:
    path = tmp_path / name
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer TEXT, amount REAL, payload BLOB)")
    con.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?)",
        [(i, f"cust_{i}", i * 1.5, bytes([0, 1, 2, i])) for i in range(1, 6)],
    )
    for t in range(1, tables):
        con.execute(f"CREATE TABLE extra_table_{t:03d} (k INTEGER, v TEXT)")
        con.execute(f"INSERT INTO extra_table_{t:03d} VALUES (1, 'x')")
    con.execute("CREATE VIEW big_orders AS SELECT * FROM orders WHERE amount > 3")
    con.commit()
    con.close()
    return path.read_bytes()


def _duckdb_bytes(tmp_path: Path, name: str = "src.duckdb") -> bytes:
    duckdb = pytest.importorskip("duckdb")
    path = tmp_path / name
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (region VARCHAR, units INTEGER)")
    con.execute("INSERT INTO sales VALUES ('east', 10), ('west', 20), ('north', 30), ('south', 40)")
    con.close()
    return path.read_bytes()


def _xlsx_bytes(tmp_path: Path) -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws.append(["item", "cost"])
    ws.append(["rent", 1200])
    ws.append(["food", 300])
    ws.append(["total", "=SUM(B2:B3)"])
    notes = wb.create_sheet("Notes")
    notes.append(["checked by", "auditor"])
    path = tmp_path / "book.xlsx"
    wb.save(path)
    return path.read_bytes()


def _task_spec(**overrides) -> HarborTaskSpec:
    base = dict(
        task_id="seed_a", seed_id="seed_a", domain="data", generation=0, arm="seed",
        parent_id=None, operator_used="seed", capability_tag="sql_aggregation",
        capability_invariants=["aggregate exactly"], instruction="Compute the total.",
        solve_script="#!/bin/bash\necho solve\n", test_script="#!/bin/bash\necho test\n",
        decoys={"d1": "#!/bin/bash\necho 1\n", "d2": "#!/bin/bash\necho 2\n"},
    )
    base.update(overrides)
    return HarborTaskSpec(**base)


def _add_asset_refs(task_dir: Path, refs: dict) -> None:
    meta_path = task_dir / "rsi_meta.json"
    meta = json.loads(meta_path.read_text())
    meta["asset_refs"] = refs
    meta_path.write_text(json.dumps(meta))


class DemoAdapter(BaseBenchmarkAdapter):
    domain = "data"

    def build_starter_seeds(self):
        return []

    def default_operators(self):
        return []

    def default_difficulty_guidance(self):
        return ""


def _completed(cmd, stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)


# ------------------------------------------------------ frontier_eval: Claude CLI


def test_call_claude_builds_text_only_command_and_uses_stdin(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        seen["semaphore_held"] = frontier_eval._CLAUDE_SEMAPHORE._value == frontier_eval.CLAUDE_CONCURRENCY - 1
        assert Path(kwargs["cwd"]).name.startswith("rsi-claude-")
        assert Path(kwargs["cwd"]).is_dir() and not any(Path(kwargs["cwd"]).iterdir())
        return _completed(cmd, stdout="  <answer>7</answer>\n")

    monkeypatch.setattr(frontier_eval.subprocess, "run", fake_run)
    prompt = "What is 6 + 1?"
    assert frontier_eval._call_claude(prompt, "claude-opus-5-5", "high", 42.0) == ("<answer>7</answer>", "")
    assert seen["cmd"] == [
        "claude", "-p", "--model", "claude-opus-5-5", "--effort", "high", "--tools", "",
        "--safe-mode", "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config",
        "--output-format", "text",
    ]
    assert seen["kwargs"]["input"] == frontier_eval.NO_TOOL_PREFIX + prompt
    assert seen["kwargs"]["timeout"] == 42.0
    assert all(prompt not in arg for arg in seen["cmd"])
    assert seen["semaphore_held"]
    assert frontier_eval._CLAUDE_SEMAPHORE._value == frontier_eval.CLAUDE_CONCURRENCY


def test_call_claude_handles_timeout_and_nonzero_exit(monkeypatch, tmp_path):
    def timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(frontier_eval.subprocess, "run", timeout_run)
    assert frontier_eval._call_claude("q", "m", timeout=5) == ("", "claude timed out after 5s")
    assert frontier_eval._CLAUDE_SEMAPHORE._value == frontier_eval.CLAUDE_CONCURRENCY

    sleeps = []
    monkeypatch.setattr(frontier_eval, "sleep", sleeps.append)
    monkeypatch.setattr(frontier_eval, "_CLAUDE_DIAG_LOG", tmp_path / "errors.jsonl")
    monkeypatch.setattr(frontier_eval.subprocess, "run",
                        lambda cmd, **kw: _completed(cmd, stderr="warn\nauth failed\n", returncode=1))
    assert frontier_eval._call_claude("q", "m") == (
        "", "claude exit 1: auth failed; then claude fallback (agy/claude-opus-5-5-high) exit 1: auth failed",
    )
    assert sleeps == list(frontier_eval._CLAUDE_TRANSIENT_BACKOFFS)


@pytest.mark.parametrize("size,via_stdin", [(100, False), (frontier_eval._ARGV_PROMPT_LIMIT + 1, True)])
def test_codex_long_prompts_go_through_stdin(monkeypatch, size, via_stdin):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        out = Path(cmd[cmd.index("-o") + 1])
        out.write_text("final")
        return _completed(cmd)

    monkeypatch.setattr(frontier_eval.subprocess, "run", fake_run)
    prompt = "x" * size
    assert frontier_eval._call_codex(prompt, "gpt-6.2-sol", "medium", 10) == ("final", "")
    assert {"--ignore-user-config", "--ignore-rules"} <= set(seen["cmd"])
    assert seen["cmd"][seen["cmd"].index("-s") + 1] == "read-only"
    assert seen["cmd"][seen["cmd"].index("--disable") + 1] == "shell_tool"
    if via_stdin:
        assert seen["cmd"][-1] == "-" and seen["kwargs"]["input"] == frontier_eval.NO_TOOL_PREFIX + prompt
    else:
        assert seen["cmd"][-1] == frontier_eval.NO_TOOL_PREFIX + prompt
        assert seen["kwargs"]["input"] is None and seen["kwargs"]["stdin"] is subprocess.DEVNULL


def test_call_gemini_uses_sandbox_and_guards_oversized_prompts(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        return _completed(cmd, stdout=" <answer>7</answer>\n")

    monkeypatch.setattr(frontier_eval.subprocess, "run", fake_run)
    assert frontier_eval._call_gemini("q", "gemini-4-neon", "high", 30) == ("<answer>7</answer>", "")
    cmd = seen["cmd"]
    assert cmd[0] == "agy" and "--sandbox" in cmd and "--disable-slash-commands" in cmd
    assert cmd[cmd.index("-p") + 1] == frontier_eval.NO_TOOL_PREFIX + "q"
    assert seen["kwargs"]["timeout"] == 45

    seen.clear()
    reply, err = frontier_eval._call_gemini("x" * frontier_eval._ARGV_PROMPT_LIMIT, "gemini-4-neon", "high", 30)
    assert reply == "" and "agy prompt too large for argv" in err
    assert seen == {}  # never launched: argv would fail with E2BIG
    assert frontier_eval._GEMINI_SEMAPHORE._value == frontier_eval.GEMINI_CONCURRENCY


# ---------------------------------------------------- frontier_eval: scratch seeding


@pytest.fixture
def seeded_task(tmp_path, asset_store):
    ws_db = _sqlite_bytes(tmp_path)
    task_dir = materialize_task(_task_spec(
        workspace_files={"data/orders.csv": "id,amount\n1,2\n"},
        extra_environment_bytes={"workspace/raw.db": ws_db},
        extra_test_bytes={"expected.json": b'{"total": 7}'},
    ), tmp_path / "tasks")
    # Planted after materialization: materialize_task itself rejects secret-looking content.
    (task_dir / "environment" / "workspace" / ".env").write_text("PAI_API_KEY=leak\n")
    big = asset_store.put_bytes(b"BIG" * 1000)
    small = asset_store.put_bytes(b"small asset\n")
    hidden = asset_store.put_bytes(b"hidden answer\n")
    _add_asset_refs(task_dir, {
        "workspace/assets/big.bin": {"sha256": big, "mode": "ro"},
        "workspace/assets/small.txt": {"sha256": small, "mode": "copy"},
        "tests/hidden.txt": {"sha256": hidden, "mode": "copy"},
        "workspace/assets/missing.bin": {"sha256": "f" * 64, "mode": "copy"},
    })
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("do not stage")
    (task_dir / "environment" / "workspace" / "escape.txt").symlink_to(outside)
    (task_dir / "environment" / "workspace" / ".env.local").write_text("SECRET=1\n")
    return task_dir


def test_seed_evolver_scratch_stages_parent_and_assets(tmp_path, seeded_task, monkeypatch):
    monkeypatch.setattr(frontier_eval, "_SCRATCH_LINK_BYTES", 1024)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    frontier_eval._seed_evolver_scratch(scratch, seeded_task)

    ws = scratch / "workspace"
    assert (ws / "data" / "orders.csv").read_text() == "id,amount\n1,2\n"
    assert (ws / "raw.db").read_bytes().startswith(b"SQLite format 3\x00")
    assert (ws / "assets" / "small.txt").read_text() == "small asset\n"
    assert not (ws / "assets" / "small.txt").is_symlink()
    big = ws / "assets" / "big.bin"
    assert big.is_symlink() and big.read_bytes() == b"BIG" * 1000  # >limit, read-only blob
    assert not (ws / "assets" / "missing.bin").exists()
    assert not (ws / "escape.txt").exists()
    assert not any(p.name.startswith(".env") for p in scratch.rglob("*"))
    assert (scratch / "parent_solve.sh").read_text() == "#!/bin/bash\necho solve\n"
    assert (scratch / "parent_test.sh").read_text() == "#!/bin/bash\necho test\n"
    assert os.access(scratch / "parent_solve.sh", os.X_OK)
    assert (scratch / "parent_tests" / "expected.json").read_text() == '{"total": 7}'
    assert (scratch / "parent_tests" / "hidden.txt").read_text() == "hidden answer\n"


def test_seed_evolver_scratch_copies_large_writable_files(tmp_path, monkeypatch):
    monkeypatch.setattr(frontier_eval, "_SCRATCH_LINK_BYTES", 10)
    task_dir = materialize_task(_task_spec(workspace_files={"big.txt": "y" * 100}), tmp_path / "t")
    scratch = tmp_path / "scratch"
    frontier_eval._seed_evolver_scratch(scratch, task_dir)
    staged = scratch / "workspace" / "big.txt"
    assert not staged.is_symlink() and staged.read_text() == "y" * 100
    staged.write_text("mutated")  # writes never reach the parent task
    assert (task_dir / "environment" / "workspace" / "big.txt").read_text() == "y" * 100


def test_seed_evolver_scratch_plain_dir_and_none(tmp_path):
    plain = tmp_path / "plain"
    (plain / "sub").mkdir(parents=True)
    (plain / "sub" / "a.csv").write_text("a\n1\n")
    (plain / ".env").write_text("SECRET=1")
    (plain / ".git").mkdir()
    (plain / ".git" / "config").write_text("x")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    frontier_eval._seed_evolver_scratch(scratch, None)
    assert list(scratch.iterdir()) == []
    frontier_eval._seed_evolver_scratch(scratch, plain)
    assert (scratch / "workspace" / "sub" / "a.csv").read_text() == "a\n1\n"
    assert sorted(p.name for p in (scratch / "workspace").iterdir()) == ["sub"]
    assert not (scratch / "parent_solve.sh").exists()


def test_call_claude_evolver_runs_in_seeded_scratch(seeded_task, monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        seen["cmd"], seen["input"] = cmd, kwargs["input"]
        seen["cwd_name"] = cwd.name
        seen["files"] = sorted(p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if p.is_file())
        return _completed(cmd, stdout='{"task": "ok"}\n')

    monkeypatch.setattr(frontier_eval.subprocess, "run", fake_run)
    out = frontier_eval._call_claude_evolver("EVOLVE", "claude-opus-5-5", seed_dir=seeded_task)
    assert out == ('{"task": "ok"}', "")
    assert seen["cmd"] == [
        "claude", "-p", "--model", "claude-opus-5-5", "--effort", "high",
        "--tools", "Bash,Read,Edit,Write", "--permission-mode", "bypassPermissions",
        "--safe-mode", "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config",
        "--output-format", "text",
    ]
    assert seen["input"] == "EVOLVE" and seen["cwd_name"].startswith("rsi-claude-evolver-")
    assert {"parent_solve.sh", "parent_test.sh", "workspace/raw.db", "workspace/data/orders.csv",
            "workspace/assets/small.txt"} <= set(seen["files"])
    assert not any(".env" in f for f in seen["files"])

    monkeypatch.setattr(frontier_eval.subprocess, "run",
                        lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 1)))
    assert frontier_eval._call_claude_evolver("p", "m", timeout=3) == ("", "claude-evolver timed out after 3s")


# ------------------------------------------------- frontier_eval: codex evolver events


CODEX_EVENTS = [
    {"type": "thread.started", "thread_id": "t1"},
    {"type": "turn.started"},
    {"type": "item.started", "item": {"id": "item_1", "type": "command_execution",
                                      "command": "bash -lc 'python3 solve.py'", "status": "in_progress"}},
    {"type": "item.completed", "item": {"id": "item_1", "type": "command_execution",
                                        "command": "bash -lc 'python3 solve.py'", "exit_code": 0}},
    {"type": "item.completed", "item": {"id": "item_2", "type": "command_execution",
                                        "command": "bash -lc ls", "exit_code": 0}},
    {"type": "item.completed", "item": {"id": "item_3", "type": "file_change", "changes": []}},
    {"type": "item.completed", "item": {"id": "item_4", "type": "agent_message", "text": '{"final": 1}'}},
    {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
]


def _jsonl(events):
    return "\n".join(json.dumps(e) for e in events) + "\nnot json\n"


@pytest.mark.parametrize("write_out", [True, False])
def test_codex_evolver_capture_events(seeded_task, monkeypatch, write_out):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["staged"] = (Path(kwargs["cwd"]) / "parent_test.sh").is_file()
        seen["semaphore_held"] = frontier_eval._CODEX_SEMAPHORE._value == frontier_eval.CODEX_CONCURRENCY - 1
        if write_out:
            Path(cmd[cmd.index("-o") + 1]).write_text("FROM -o\n")
        return _completed(cmd, stdout=_jsonl(CODEX_EVENTS))

    monkeypatch.setattr(frontier_eval.subprocess, "run", fake_run)
    text, err = frontier_eval._call_codex_evolver("p", "gpt-6.2-sol", seed_dir=seeded_task,
                                                  capture_events=True)
    assert err == "" and text == ("FROM -o" if write_out else '{"final": 1}')
    assert "--json" in seen["cmd"] and "-o" in seen["cmd"]
    assert {"--ignore-user-config", "--ignore-rules"} <= set(seen["cmd"])
    assert seen["cmd"][seen["cmd"].index("-s") + 1] == "workspace-write"
    assert seen["staged"] and seen["semaphore_held"]
    events = frontier_eval.get_last_evolver_events()
    assert events == CODEX_EVENTS
    summary = frontier_eval.summarize_evolver_events(events)
    assert summary["command_executions"] == 2 and summary["python_executions"] == 1
    assert summary["file_changes"] == 1
    assert summary["usage"] == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}

    # Default call: no --json, events reset, legacy 4-positional signature still works.
    monkeypatch.setattr(frontier_eval.subprocess, "run",
                        lambda cmd, **kw: seen.update(cmd=cmd) or _completed(cmd, stdout="plain"))
    assert frontier_eval._call_codex_evolver("p", "gpt-6.2-sol", "low", 60.0) == ("plain", "")
    assert "--json" not in seen["cmd"] and frontier_eval.get_last_evolver_events() == []


def test_codex_evolver_events_are_thread_local_and_survive_timeout(monkeypatch):
    def timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=_jsonl(CODEX_EVENTS[:3]).encode())

    monkeypatch.setattr(frontier_eval.subprocess, "run", timeout_run)
    assert frontier_eval._call_codex_evolver("p", "m", timeout=7, capture_events=True) == (
        "", "codex-evolver timed out after 7s")
    assert frontier_eval.get_last_evolver_events() == CODEX_EVENTS[:3]
    other: list = []
    worker = threading.Thread(target=lambda: other.extend(frontier_eval.get_last_evolver_events()))
    worker.start()
    worker.join()
    assert other == []


def test_summarize_legacy_codex_events():
    legacy = [
        {"id": "0", "msg": {"type": "exec_command_begin", "command": ["python3", "-c", "print(1)"]}},
        {"id": "1", "msg": {"type": "agent_message", "message": "done"}},
    ]
    summary = frontier_eval.summarize_evolver_events(legacy)
    assert summary["command_executions"] == 1 and summary["python_executions"] == 1
    assert summary["final_message"] == "done"
    assert summary["usage"] is None


def test_summarize_codex_usage_sums_turns_and_legacy_token_counts():
    turns = [
        {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 40,
                                             "output_tokens": 20, "reasoning_output_tokens": 8}},
        {"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 5, "bogus": "x"}},
        {"type": "turn.completed"},
    ]
    assert frontier_eval.summarize_evolver_events(turns)["usage"] == {
        "input_tokens": 150, "cached_input_tokens": 40, "output_tokens": 25,
        "reasoning_output_tokens": 8, "total_tokens": 175,
    }
    legacy = [
        {"id": "1", "msg": {"type": "token_count", "info": {"total_token_usage": {
            "input_tokens": 7, "output_tokens": 3, "total_tokens": 10}}}},
        {"id": "2", "msg": {"type": "token_count", "info": {"total_token_usage": {
            "input_tokens": 9, "output_tokens": 4, "total_tokens": 13}}}},
    ]
    assert frontier_eval.summarize_evolver_events(legacy)["usage"] == {
        "input_tokens": 9, "output_tokens": 4, "total_tokens": 13}  # cumulative: last wins


# ------------------------------------------------- frontier_eval: unified text caller


@pytest.mark.parametrize("spec,target,model,effort", [
    ("codex/gpt-6.2-sol", "_call_codex", "gpt-6.2-sol", "medium"),
    ("codex/gpt-6.2-sol:xhigh", "_call_codex", "gpt-6.2-sol", "xhigh"),
    ("claude/claude-opus-5-5:high", "_call_claude", "claude-opus-5-5", "high"),
    ("gemini/gemini-4-neon", "_call_gemini", "gemini-4-neon", "medium"),
    ("agy/gemini-4-neon:low", "_call_gemini", "gemini-4-neon", "low"),
])
def test_call_frontier_text_routes(monkeypatch, spec, target, model, effort):
    calls = []
    for name in ("_call_codex", "_call_claude", "_call_gemini"):
        monkeypatch.setattr(frontier_eval, name,
                            lambda p, m, *, effort, timeout, no_tool_prefix, _n=name:
                            calls.append((_n, p, m, effort, timeout, no_tool_prefix)) or ("reply", ""))
    assert frontier_eval.call_frontier_text(spec, "PROMPT", timeout=33.0) == ("reply", "")
    assert frontier_eval.call_frontier_text(spec, "PROMPT", timeout=33.0, no_tool_prefix=False) == ("reply", "")
    assert calls == [(target, "PROMPT", model, effort, 33.0, True), (target, "PROMPT", model, effort, 33.0, False)]


@pytest.mark.parametrize("spec", ["openai/gpt-5", "codex", "claude/", "claude/:high", "pai-model"])
def test_call_frontier_text_rejects_bad_specs(spec):
    with pytest.raises(ValueError):
        frontier_eval.call_frontier_text(spec, "p")


def test_frontier_eval_cli_accepts_claude_provider(tmp_path, monkeypatch):
    task = Task(
        task_id="math_01_g0", seed_id="math_01", track="math", generation=0, arm="seed",
        parent_id=None, operator_used="seed", capability_tag="exact_addition",
        capability_invariants=["Add exactly"], prompt="What is 6 + 1?", response_format="json_answer",
        reference_solution="7", reference_solver_code="print(6 + 1)",
        verifier_code='def verify(c):\n    return (c.strip() == "7", "ok")\n', decoy_wrong_answers=["6", "8"],
    )
    tasks_path = tmp_path / "tasks.json"
    tasks_path.write_text(json.dumps([task.to_dict()]))
    calls = []
    monkeypatch.setattr(frontier_eval, "_call_claude",
                        lambda p, m, e, t: calls.append((m, e)) or ("<answer>7</answer>", ""))
    out = tmp_path / "frontier.json"
    assert frontier_eval.main(["--stage", "g0", "--tasks", str(tasks_path), "--out", str(out),
                               "--providers", "claude", "--claude-model", "claude-opus-5-5"]) == 0
    store = json.loads(out.read_text())
    assert store["models"] == ["claude/claude-opus-5-5"] and calls == [("claude-opus-5-5", "medium")]
    assert store["g0"][0]["passed"] is True


# ------------------------------------------------------------- llm_client routing


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("PAI_API_KEY", "test-only")
    monkeypatch.setattr(llm_client, "sleep", lambda s: None)
    return LLMClient(tmp_path / "missing.env", max_retries=1)


MESSAGES = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "EVOLVE THIS"}]


@pytest.mark.parametrize("spec,caller,submodel,effort,timeout", [
    ("claude-evolver/claude-opus-5-5:high", "_call_claude_evolver", "claude-opus-5-5", "high", 300.0),
    ("claude-evolver/claude-opus-5-5", "_call_claude_evolver", "claude-opus-5-5", "medium", 300.0),
    ("codex-evolver/gpt-6.2-sol:xhigh", "_call_codex_evolver", "gpt-6.2-sol", "xhigh", 300.0),
])
def test_complete_routes_cli_evolvers_with_seed_dir(client, monkeypatch, tmp_path,
                                                    spec, caller, submodel, effort, timeout):
    seen = {}

    def fake(prompt, model, *, effort, timeout, seed_dir, **kwargs):
        seen.update(prompt=prompt, model=model, effort=effort, timeout=timeout, seed_dir=seed_dir, kwargs=kwargs)
        frontier_eval._EVOLVER_EVENTS.events = []  # the real caller resets per call
        return '{"ok": true}', ""

    monkeypatch.setattr(frontier_eval, caller, fake)
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("evolver must not hit PAI"))
    reply = client.complete(spec, MESSAGES, scratch_seed_dir=tmp_path)
    assert reply == Completion('{"ok": true}', "", "stop")
    assert (seen["model"], seen["effort"], seen["timeout"], seen["seed_dir"]) == (submodel, effort, timeout, tmp_path)
    assert seen["kwargs"] == ({"capture_events": True} if caller == "_call_codex_evolver" else {})
    assert seen["prompt"].startswith("[SYSTEM]\nSYS\n\n[USER]\nEVOLVE THIS\n\n[SANDBOX TIP]")
    for hint in ("workspace/", "parent_solve.sh", "parent_test.sh"):
        assert hint in seen["prompt"]
    assert client.usage_stats["by_model"][spec]["requests"] == 1
    assert client.model_error_rate(spec) == (1, 0, 0.0)

    client.complete(spec, MESSAGES)  # no seed dir: generic tip only
    assert seen["seed_dir"] is None and "parent_solve.sh" not in seen["prompt"]
    assert "[SANDBOX TIP]" in seen["prompt"]


def test_codex_evolver_token_usage_is_recorded(client, monkeypatch):
    def fake(prompt, model, *, effort, timeout, seed_dir, capture_events=False):
        assert capture_events is True
        frontier_eval._EVOLVER_EVENTS.events = list(CODEX_EVENTS) + [
            {"type": "turn.completed", "usage": {"input_tokens": 90, "output_tokens": 15,
                                                 "reasoning_output_tokens": 6}}]
        return '{"ok": true}', ""

    monkeypatch.setattr(frontier_eval, "_call_codex_evolver", fake)
    client.complete("codex-evolver/gpt-6.2-sol:high", MESSAGES)
    usage = client.usage_stats["by_model"]["codex-evolver/gpt-6.2-sol:high"]
    assert (usage["requests"], usage["responses"]) == (1, 1)
    assert (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]) == (100, 20, 120)
    assert usage["reasoning_tokens"] == 6
    assert client.get_total_tokens() == 120

    # No usage events (e.g. old CLI) records the call with zero tokens instead of failing.
    def bare(prompt, model, *, effort, timeout, seed_dir, capture_events=False):
        frontier_eval._EVOLVER_EVENTS.events = []
        return '{"ok": true}', ""

    monkeypatch.setattr(frontier_eval, "_call_codex_evolver", bare)
    client.complete("codex-evolver/gpt-6.2-sol:high", MESSAGES)
    assert client.get_total_tokens() == 120
    assert client.model_error_rate("codex-evolver/gpt-6.2-sol") == (2, 0, 0.0)


def test_evolver_errors_raise_and_count_as_cli_errors(client, monkeypatch):
    monkeypatch.setattr(frontier_eval, "_call_claude_evolver",
                        lambda *a, **k: ("", "claude-evolver timed out after 240s"))
    with pytest.raises(LLMError, match="timed out"):
        client.complete("claude-evolver/claude-opus-5-5:high", MESSAGES)
    assert client.model_error_rate("claude-evolver/claude-opus-5-5") == (1, 1, 1.0)
    assert client.recent_pai_error_rate() == (0, 0.0)  # CLI calls never pollute PAI telemetry


class _Response:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def _ok(content="<answer>7</answer>", total=30):
    return _Response(200, {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 10, "completion_tokens": total - 10, "total_tokens": total}})


def test_pai_error_rates_tokens_and_semaphore(client, monkeypatch):
    replies = iter([_Response(503), _ok(), _ok(total=50), _Response(400)])
    held = []

    def post(url, **kwargs):
        held.append(llm_client._PAI_SEMAPHORE._value == llm_client.PAI_CONCURRENCY - 1)
        return next(replies)

    monkeypatch.setattr(requests, "post", post)
    assert client.complete("deepseek-v4-pro:nothink", []).content == "<answer>7</answer>"
    assert client.complete("deepseek-v4-pro", []).content == "<answer>7</answer>"
    with pytest.raises(LLMError, match="HTTP 400"):
        client.complete("qwen-max", [])
    assert all(held) and len(held) == 4
    assert llm_client._PAI_SEMAPHORE._value == llm_client.PAI_CONCURRENCY

    # One outcome per logical request: the retried 503 still succeeded.
    assert client.recent_pai_error_rate() == (3, pytest.approx(1 / 3))
    assert client.recent_pai_error_rate(window=2) == (2, 0.5)
    assert client.model_error_rate("deepseek-v4-pro") == (2, 0, 0.0)
    assert client.model_error_rate("deepseek-v4-pro:nothink") == (1, 0, 0.0)
    assert client.model_error_rate("qwen-max") == (1, 1, 1.0)
    nothink = client.usage_stats["by_model"]["deepseek-v4-pro:nothink"]
    assert (nothink["requests"], nothink["responses"]) == (2, 1)  # HTTP attempts still counted
    assert client.model_error_rate("never-called") == (0, 0, 0.0)
    assert client.get_total_tokens() == 80
    # Usage schema unchanged (resume compatibility).
    assert set(client.usage_stats["total"]) == set(llm_client._empty_usage())


def test_transient_retries_that_succeed_are_not_errors(client, monkeypatch):
    replies = iter([_Response(429), _ok()] + [_Response(429)] * 2 + [_Response(429), _ok(total=40)])
    monkeypatch.setattr(requests, "post", lambda url, **kwargs: next(replies))
    assert client.complete("m", []).content == "<answer>7</answer>"
    assert client.recent_pai_error_rate() == (1, 0.0)
    with pytest.raises(LLMError, match="HTTP 429"):  # max_retries=1: both attempts fail
        client.complete("m", [])
    assert client.recent_pai_error_rate() == (2, 0.5)
    client.complete("m", [])
    assert client.recent_pai_error_rate() == (3, pytest.approx(1 / 3))
    assert client.model_error_rate("m") == (3, 1, pytest.approx(1 / 3))
    usage = client.usage_stats["by_model"]["m"]
    assert (usage["requests"], usage["responses"], usage["total_tokens"]) == (6, 2, 70)


def test_length_retry_is_one_logical_request(client, monkeypatch):
    empty = _Response(200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                            "usage": {"total_tokens": 5}})
    replies = iter([empty, _ok()])
    monkeypatch.setattr(requests, "post", lambda url, **kwargs: next(replies))
    assert client.complete("m", []).content == "<answer>7</answer>"
    assert client.recent_pai_error_rate() == (1, 0.0)
    assert client.usage_stats["by_model"]["m"]["requests"] == 2


def test_pai_outcome_window_is_bounded(client):
    for i in range(250):
        client._record_outcome("pai", "m", bool(i % 5))
    n, rate = client.recent_pai_error_rate(window=1000)
    assert n == llm_client._OUTCOME_WINDOW == 200 and rate == pytest.approx(0.2)
    assert client.model_error_rate("m") == (250, 50, 0.2)


def test_resumed_usage_without_error_fields_still_records(monkeypatch, tmp_path):
    monkeypatch.setenv("PAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("PAI_API_KEY", "test-only")
    old = {"total": llm_client._empty_usage(), "by_model": {"m": llm_client._empty_usage()}}
    old["total"]["total_tokens"] = 100
    resumed = LLMClient(tmp_path / "none.env", initial_usage=copy.deepcopy(old))
    resumed._record("m", 0.1, {"total_tokens": 5})
    resumed._record_outcome("pai", "m", True)
    assert resumed.get_total_tokens() == 105 and resumed.recent_pai_error_rate() == (1, 0.0)


# ----------------------------------------------------- base adapter: binary summaries


@pytest.fixture
def binary_task(tmp_path, asset_store):
    asset_db = tmp_path / "asset.sqlite"
    asset_db.write_bytes(_sqlite_bytes(tmp_path, "asset_src.sqlite"))
    asset_sha = asset_store.put_file(asset_db)
    task_dir = materialize_task(_task_spec(
        workspace_files={
            "orders.csv": "id,amount\n" + "".join(f"{i},{i * 10}\n" for i in range(1, 11)),
            "events.jsonl": "".join(json.dumps({"i": i}) + "\n" for i in range(8)),
            "notes.txt": "hello " * 400,
        },
        extra_environment_bytes={
            "workspace/db/main.sqlite": _sqlite_bytes(tmp_path),
            "workspace/warehouse.duckdb": _duckdb_bytes(tmp_path),
            "workspace/disguised.db": _duckdb_bytes(tmp_path, "disguised.duckdb"),
            "workspace/budget.xlsx": _xlsx_bytes(tmp_path),
            "workspace/blob.bin": b"\x00\x01garbage\xff" * 50,
            "workspace/cols.parquet": b"PAR1" + b"\x00" * 20,
        },
        solve_script="#!/bin/bash\n" + "echo solve\n" * 400,
    ), tmp_path / "tasks")
    (task_dir / "environment" / "workspace" / ".env").write_text("PAI_API_KEY=leak-me\n")
    _add_asset_refs(task_dir, {
        "workspace/ref/remote.sqlite": {"sha256": asset_sha, "mode": "ro"},
        "workspace/ref/lost.xlsx": {"sha256": "e" * 64, "mode": "copy"},
        "tests/hidden.sqlite": {"sha256": asset_sha, "mode": "copy"},
    })
    return load_task_dir(task_dir), asset_sha


def _section(ctx: str, rel: str) -> str:
    start = ctx.index(f"### workspace/{rel}")
    ends = [i for i in (ctx.find("\n### ", start + 1), ctx.find("\n## ", start + 1)) if i != -1]
    return ctx[start:min(ends)] if ends else ctx[start:]


def test_build_evolver_context_summarizes_binaries_safely(binary_task):
    task, asset_sha = binary_task
    ctx = DemoAdapter().build_evolver_context(task)
    assert "\x00" not in ctx and "SQLite format 3" not in ctx and "garbage" not in ctx
    assert "leak-me" not in ctx and "workspace/.env" not in ctx

    sqlite_sec = _section(ctx, "db/main.sqlite")
    assert "(SQLite database," in sqlite_sec and "SQLite database: 2 tables/views" in sqlite_sec
    assert "- table orders (5 rows)" in sqlite_sec and "CREATE TABLE orders" in sqlite_sec
    assert "- view big_orders (3 rows)" in sqlite_sec
    assert "columns: id, customer, amount, payload" in sqlite_sec
    orders_block = sqlite_sec[sqlite_sec.index("- table orders"):sqlite_sec.index("- view big_orders")]
    assert "(1, 'cust_1', 1.5, <blob 4 bytes>)" in orders_block and "'cust_4'" not in orders_block
    assert orders_block.count("    row: ") == 3

    duck_sec = _section(ctx, "warehouse.duckdb")
    assert "DuckDB database: 1 tables/views" in duck_sec and "- table sales (4 rows)" in duck_sec
    assert "region VARCHAR, units INTEGER" in duck_sec and "('east', 10)" in duck_sec
    assert "'north'" in duck_sec and "'south'" not in duck_sec  # 3 sample rows only
    assert "sales (4 rows)" in _section(ctx, "disguised.db")  # sniffed by magic, not suffix

    xlsx_sec = _section(ctx, "budget.xlsx")
    assert "Excel workbook: 2 sheets (Budget, Notes)" in xlsx_sec and "Formulas present: yes" in xlsx_sec
    assert "sheet 'Budget' dims=A1:B4 formulas=1" in xlsx_sec and "'=SUM(B2:B3)'" in xlsx_sec
    assert "sheet 'Notes'" in xlsx_sec and "'auditor'" in xlsx_sec

    csv_sec = _section(ctx, "orders.csv")
    assert "CSV: 10 data rows + header" in csv_sec and "id,amount" in csv_sec
    assert "5,50" in csv_sec and "6,60" not in csv_sec
    jsonl_sec = _section(ctx, "events.jsonl")
    assert "JSONL: 8 records" in jsonl_sec and '{"i": 4}' in jsonl_sec and '{"i": 5}' not in jsonl_sec

    assert "binary data: 500 bytes (binary; content not shown)" in _section(ctx, "blob.bin")
    assert "Apache Parquet file: 24 bytes" in _section(ctx, "cols.parquet")

    text_sec = _section(ctx, "notes.txt")
    assert text_sec.startswith("### workspace/notes.txt\n```\n") and "...[truncated]" in text_sec
    assert len(text_sec) < 1300

    ref_sec = _section(ctx, "ref/remote.sqlite")
    assert f"asset sha256:{asset_sha[:12]}, mode=ro" in ref_sec and "- table orders (5 rows)" in ref_sec
    assert "blob missing from local asset store" in _section(ctx, "ref/lost.xlsx")
    assert "hidden.sqlite" not in ctx  # tests/ assets are not workspace inputs

    oracle = ctx[ctx.index("## Current Oracle"):ctx.index("## Current Verifier")]
    assert "...[truncated]" in oracle and 2400 < len(oracle) < 2700


def test_sqlite_summary_is_bounded_with_many_tables(tmp_path):
    db = tmp_path / "wide.sqlite"
    db.write_bytes(_sqlite_bytes(tmp_path, tables=80))
    kind, body = summarize_workspace_file(db)
    assert kind == "SQLite database" and len(body) <= 3500
    assert "more tables omitted]" in body and "SQLite database: 81 tables/views" in body


def test_corrupt_binary_reports_instead_of_dumping(tmp_path):
    bad = tmp_path / "broken.xlsx"
    bad.write_bytes(b"PK\x03\x04" + b"\x00garbage" * 20)
    kind, body = summarize_workspace_file(bad)
    assert kind == "Excel workbook" and "could not be summarized" in body and "\x00" not in body
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    assert summarize_workspace_file(empty) == ("binary data", "binary data: 0 bytes (binary; content not shown)")


def test_summaries_leave_database_untouched(tmp_path):
    db = tmp_path / "ro.sqlite"
    db.write_bytes(_sqlite_bytes(tmp_path))
    db.chmod(0o444)
    before = db.read_bytes()
    summarize_workspace_file(db)
    assert db.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ro.sqlite", "src.sqlite"]


# ------------------------------------------------------------------ website sync


def _harbor_eval(gen: int, rows: list[tuple[str, str, bool, bool, float]]) -> dict:
    tasks: dict[str, list] = {}
    for task_id, model, passed, error, latency in rows:
        tasks.setdefault(task_id, []).append(
            {"model": model, "tier": "held_out", "passed": passed, "error": error, "latency_seconds": latency})
    return {"generation": gen, "arm": "rsi",
            "tasks": [{"task_id": t, "domain": "data", "evals": evs} for t, evs in tasks.items()]}


G0_HELD = _harbor_eval(0, [("s1", "claude/opus", True, False, 10.0), ("s2", "claude/opus", True, False, 20.0),
                           ("s1", "codex/sol", True, False, 8.0), ("s2", "codex/sol", False, True, 4.0)])
G2_HELD = _harbor_eval(2, [("s1", "claude/opus", True, False, 30.0), ("s2", "claude/opus", False, False, 60.0),
                           ("s1", "codex/sol", False, False, 12.0), ("s2", "codex/sol", False, False, 12.0)])


@pytest.fixture
def harbor_run(tmp_path):
    run = tmp_path / "runs" / "bird_rsi_s1"
    run.mkdir(parents=True)
    gen = {"tasks": 4, "scored": 4, "fallbacks": 0, "mean_fitness": 0.2, "mean_slope": 0.0, "saturation_rate": 1.0}
    summary = {
        "arm": "rsi", "seed": 1, "generations": 2,
        "ladder": [{"model_id": "weak-a", "tier": "weak"}, {"model_id": "strong-b", "tier": "strong"}],
        "by_generation": {
            "g0": gen,
            "g1": {**gen, "fallbacks": 2, "mean_slope": 0.3, "saturation_rate": 0.5,
                   "candidates_evaluated": 8, "gate_yield": 0.5},
            "g2": {**gen, "fallbacks": 1, "mean_slope": 0.5, "saturation_rate": 0.25,
                   "candidates_evaluated": 10, "gate_yield": 0.4},
        },
    }
    (run / "summary.json").write_text(json.dumps(summary))
    (run / "g0_held_out.json").write_text(json.dumps(G0_HELD))
    (run / "g2_held_out.json").write_text(json.dumps(G2_HELD))
    (run / "combined_held_out.json").write_text(json.dumps({"g0": G0_HELD, "final": G2_HELD}))
    data = tmp_path / "benchmarks.json"
    data.write_text(REAL_BENCHMARKS.read_text(encoding="utf-8"), encoding="utf-8")
    return run, data


def _sync(run: Path, data: Path, *extra: str, bench: str = "bird-sql") -> int:
    return sync_run.main(["--id", bench, "--summary", str(run / "summary.json"), "--data", str(data), *extra])


def _entry(data: Path, bench: str) -> dict:
    return next(b for b in json.loads(data.read_text())["benchmarks"] if b["id"] == bench)


def _assert_valid(data: Path) -> None:
    assert validate_data.validate_benchmarks(data) == []
    assert validate_data.main(["--benchmarks", str(data), "--experiments", str(REAL_EXPERIMENTS)]) == 0
    assert "_pilot_hints" not in data.read_text()


EXPECTED_HELD_OUT = {
    "stage": "g2",
    "models": [
        {"model": "claude/opus",
         "g0": {"passed": 2, "evaluated": 2, "errors": 0, "mean_latency_s": 15.0},
         "final": {"passed": 1, "evaluated": 2, "errors": 0, "mean_latency_s": 45.0},
         "latency_ratio": 3.0},
        {"model": "codex/sol",  # the errored s2 trial (4.0s) is excluded from latency
         "g0": {"passed": 1, "evaluated": 1, "errors": 1, "mean_latency_s": 8.0},
         "final": {"passed": 0, "evaluated": 2, "errors": 0, "mean_latency_s": 12.0},
         "latency_ratio": 1.5},
    ],
}


@pytest.mark.parametrize("mode", ["separate", "combined"])
def test_sync_harbor_held_out_g0_to_final(harbor_run, mode):
    run, data = harbor_run
    flags = (["--held-out", str(run / "g2_held_out.json"), "--held-out-g0", str(run / "g0_held_out.json")]
             if mode == "separate" else ["--held-out", str(run / "combined_held_out.json")])
    assert _sync(run, data, *flags) == 0
    entry = _entry(data, "bird-sql")
    record = entry["runs"][-1]
    assert record["held_out"] == EXPECTED_HELD_OUT
    assert record["headline"]["latency"] == {
        "model": "claude/opus", "role": "held_out", "g0_s": 15.0, "final_s": 45.0, "ratio": 3.0}
    assert entry["metrics"]["latency"]["ratio"] == 3.0
    if mode == "separate":
        assert record["source"]["held_out_g0"].endswith("bird_rsi_s1/g0_held_out.json")
    _assert_valid(data)


def test_sync_single_harbor_held_out_unchanged(harbor_run):
    run, data = harbor_run
    assert _sync(run, data, "--held-out", str(run / "g2_held_out.json")) == 0
    held = _entry(data, "bird-sql")["runs"][-1]["held_out"]
    assert held["stage"] == "g2"
    assert [set(row) for row in held["models"]] == [{"model", "final"}, {"model", "final"}]
    assert held["models"][0]["final"] == {"passed": 1, "evaluated": 2, "errors": 0, "mean_latency_s": 45.0}


@pytest.mark.parametrize("flags", [
    ["--held-out-g0", "{run}/g0_held_out.json"],
    ["--held-out", "{run}/combined_held_out.json", "--held-out-g0", "{run}/g0_held_out.json"],
    ["--held-out", "{run}/g2_held_out.json", "--held-out-g0", "{run}/summary.json"],
])
def test_sync_held_out_g0_misuse_is_rejected(harbor_run, flags, capsys):
    run, data = harbor_run
    before = data.read_text()
    assert _sync(run, data, *[f.format(run=run) for f in flags]) == 2
    assert "error:" in capsys.readouterr().err and data.read_text() == before


def test_sync_updates_existing_benchmark_metadata_in_place(harbor_run):
    run, data = harbor_run
    old = _entry(data, "bird-sql")
    assert _sync(run, data, "--status", "pilot_ready",
                 "--upstream-source", "BIRD-SQL mini-dev (2026 refresh)", "--upstream-tag", "",
                 "--note-en", "Updated English note.", "--verifier-zh", "确定性 SQL 结果比对。",
                 "--name", "BIRD-SQL v2") == 0
    new = _entry(data, "bird-sql")
    assert new["name"] == "BIRD-SQL v2"
    assert new["upstream"] == {**old["upstream"], "source": "BIRD-SQL mini-dev (2026 refresh)", "tag": None}
    assert new["note"] == {**old["note"], "en": "Updated English note."}
    assert new["verifier"] == {**old["verifier"], "zh": "确定性 SQL 结果比对。"}
    assert new["anti_goodhart"] == old["anti_goodhart"] and new["pilot"] == old["pilot"]
    _assert_valid(data)

    before = data.read_text()
    assert _sync(run, data, "--note-zh", "   ") == 2 and data.read_text() == before


def test_sync_metadata_only_leaves_arc_agi_3_queued(harbor_run):
    _, data = harbor_run
    old = _entry(data, "arc-agi-3")
    assert sync_run.main([
        "--id", "arc-agi-3", "--data", str(data), "--metadata-only",
        "--note-en", "Interactive World is an ARC-AGI-3-style local pilot.",
    ]) == 0
    assert _entry(data, "arc-agi-3") == {
        **old, "note": {**old["note"], "en": "Interactive World is an ARC-AGI-3-style local pilot."},
    }
    _assert_valid(data)


def test_sync_writes_explicit_pilot_block(harbor_run, tmp_path, capsys):
    run, data = harbor_run
    pilot = {"seeds": 4, "gate_passed": 3, "stages": "6/6 executed", "backend": "LocalSandboxBackend",
             "checked": "2026-12-04"}
    assert _sync(run, data, "--status", "pilot_ready", "--pilot-json", json.dumps(pilot)) == 0
    assert _entry(data, "bird-sql")["pilot"] == pilot
    _assert_valid(data)

    pilot_file = tmp_path / "pilot.json"
    pilot_file.write_text(json.dumps({**pilot, "gate_passed": 4}))
    assert _sync(run, data, "--status", "pilot_ready", "--pilot-json", str(pilot_file)) == 0
    assert _entry(data, "bird-sql")["pilot"]["gate_passed"] == 4

    before = data.read_text()
    for bad in ({**pilot, "gate_passed": 9}, {**pilot, "stages": ""}, {"seeds": 1}, [1, 2]):
        assert _sync(run, data, "--pilot-json", json.dumps(bad)) == 2
    assert "must be a JSON object" in capsys.readouterr().err
    assert _sync(run, data, "--pilot-json", "{not json") == 2
    assert data.read_text() == before


def test_sync_auto_populates_pilot_for_pilot_ready(harbor_run):
    run, data = harbor_run
    assert _entry(data, "terminal-bench")["pilot"] is None
    assert _sync(run, data, "--status", "pilot_ready", "--run-id", "tb_pilot", bench="terminal-bench") == 0
    entry = _entry(data, "terminal-bench")
    assert entry["status"] == "pilot_ready"
    assert entry["pilot"] == {
        "seeds": 4, "gate_passed": 3, "gate_passes": 8, "gate_candidates": 18, "gate_yield": 0.4444,
        "stages": "G0→G2 harbor run; gate 8 of 18 candidates", "backend": "unrecorded",
        "run_id": "tb_pilot", "checked": entry["runs"][-1]["synced_at"],
    }
    assert set(sync_run.PILOT_FIELDS) <= set(entry["pilot"])
    _assert_valid(data)

    # An existing pilot is never overwritten implicitly; verified status never auto-fills.
    assert _sync(run, data, "--status", "pilot_ready", "--run-id", "tb_pilot2", bench="terminal-bench") == 0
    assert _entry(data, "terminal-bench")["pilot"]["run_id"] == "tb_pilot"
    assert _sync(run, data, "--status", "verified", bench="dabstep") == 0
    assert _entry(data, "dabstep")["pilot"] is None
    assert _sync(run, data, "--pilot-json", "null", bench="terminal-bench") == 0
    assert _entry(data, "terminal-bench")["pilot"] is None
    _assert_valid(data)


# ------------------------------------------------- website sync: hardening (P1-10)


def _ev(model, tier, passed, error=False, latency=1.0):
    return {"model": model, "tier": tier, "passed": passed, "error": error, "latency_seconds": latency}


def _task_rec(task_id, domain, metrics, fallback=False, evals=()):
    return {"task_id": task_id, "seed_id": task_id.split("_")[0], "domain": domain, "fallback": fallback,
            "evals": list(evals), "metrics": metrics}


@pytest.fixture
def mixed_run(tmp_path):
    """A pooled two-domain rsi_harbor run (bird_sql + dabstep) with every per-domain input file."""
    run = tmp_path / "runs" / "mixed_rsi_s1"
    run.mkdir(parents=True)
    pooled = {"tasks": 2, "scored": 2, "fallbacks": 0, "mean_fitness": 0.3, "mean_slope": 0.2, "saturation_rate": 0.5}
    summary = {
        "arm": "rsi", "seed": 1, "generations": 1, "domains": ["bird_sql", "dabstep"],
        "ladder": [{"model_id": "weak", "tier": "weak"}, {"model_id": "strong", "tier": "strong"}],
        "by_generation": {"g0": pooled, "g1": {**pooled, "fallbacks": 1, "candidates_evaluated": 4, "gate_yield": 0.25}},
        "held_out_final_pass_rate": {"claude/opus": 0.5}, "isolation_mode": "jail",
    }
    ladder = lambda w, s, lat: [_ev("weak", "weak", w, latency=lat), _ev("strong", "strong", s, latency=lat)]  # noqa: E731
    g0 = {"generation": 0, "arm": "rsi", "tasks": [
        _task_rec("b1", "bird_sql", {"fitness": 0.1, "slope": 0.0, "saturated": True}, evals=ladder(True, True, 2.0)),
        _task_rec("d1", "dabstep", {"fitness": 0.5, "slope": 0.4, "saturated": False}, evals=ladder(False, True, 50.0)),
    ]}
    g1 = {"generation": 1, "arm": "rsi", "tasks": [
        _task_rec("b1_rsi_g1_c1", "bird_sql", {"fitness": 0.6, "slope": 0.5, "saturated": False},
                  evals=ladder(False, True, 4.0)),
        _task_rec("d1", "dabstep", {"fitness": 0.2, "slope": 0.0, "saturated": True}, fallback=True,
                  evals=ladder(True, True, 70.0)),
    ]}
    telemetry = [
        {"generation": 1, "domain": "bird_sql", "gate_passed": True, "shadow_coupled_passed": None},
        {"generation": 1, "domain": "bird_sql", "gate_passed": False, "shadow_coupled_passed": None},
        {"generation": 1, "domain": "dabstep", "gate_passed": False, "shadow_coupled_passed": None},
        {"generation": 1, "domain": "dabstep", "gate_passed": False, "shadow_coupled_passed": None},
    ]
    held = {"generation": 1, "arm": "rsi", "tasks": [
        {"task_id": "b1_rsi_g1_c1", "domain": "bird_sql", "evals": [_ev("claude/opus", "held_out", True, latency=9.0)]},
        {"task_id": "d1", "domain": "dabstep", "evals": [_ev("claude/opus", "held_out", False, latency=99.0)]},
    ]}
    (run / "summary.json").write_text(json.dumps(summary))
    (run / "g0_eval.json").write_text(json.dumps(g0))
    (run / "g1_eval.json").write_text(json.dumps(g1))
    (run / "telemetry.jsonl").write_text("".join(json.dumps(row) + "\n" for row in telemetry))
    (run / "g1_held_out.json").write_text(json.dumps(held))
    data = tmp_path / "benchmarks.json"
    data.write_text(REAL_BENCHMARKS.read_text(encoding="utf-8"), encoding="utf-8")
    return run, data


def test_sync_rejects_pooled_multi_domain_run(mixed_run, capsys):
    run, data = mixed_run
    before = data.read_text()
    assert _sync(run, data) == 2
    err = capsys.readouterr().err
    assert "mixes 2 domains (bird_sql, dabstep)" in err and "--filter-domain" in err
    assert _sync(run, data, "--filter-domain", "spider2_dbt") == 2
    assert "not found" in capsys.readouterr().err
    assert data.read_text() == before


def test_sync_filter_domain_recomputes_per_domain_stats(mixed_run):
    run, data = mixed_run
    assert _sync(run, data, "--filter-domain", "bird_sql", "--run-id", "mixed_bird",
                 "--held-out", str(run / "g1_held_out.json")) == 0
    record = _entry(data, "bird-sql")["runs"][-1]
    assert record["filter_domain"] == "bird_sql"
    assert record["trajectory"] == [
        {"gen": 0, "saturation": 1.0, "slope": 0.0, "fitness": 0.1},
        {"gen": 1, "saturation": 0.0, "slope": 0.5, "fitness": 0.6,
         "gate_passes": 1, "gate_candidates": 2, "gate_yield": 0.5},
    ]
    assert record["gate"] == {"passes": 1, "candidates": 2, "yield": 0.5}
    assert record["held_out_pass_rate"] == {"claude/opus": 1.0}
    assert record["held_out"]["models"] == [
        {"model": "claude/opus", "final": {"passed": 1, "evaluated": 1, "errors": 0, "mean_latency_s": 9.0}}]
    ladder = {row["model"]: row for row in record["ladder_eval"]["models"]}
    assert ladder["weak"]["g0"] == {"passed": 1, "evaluated": 1, "pass_rate": 1.0}
    assert ladder["strong"]["latency_g0_s"] == 2.0 and ladder["strong"]["latency_final_s"] == 4.0
    _assert_valid(data)

    # A mixed-domain held-out file is rejected for an otherwise single-domain sync too.
    single = run.parent / "single"
    single.mkdir()
    (single / "summary.json").write_text(json.dumps({
        **json.loads((run / "summary.json").read_text()), "domains": ["bird_sql"]}))
    before = data.read_text()
    assert _sync(single, data, "--held-out", str(run / "g1_held_out.json")) == 2
    assert data.read_text() == before


def test_sync_validates_before_writing(harbor_run, capsys):
    run, data = harbor_run
    before = data.read_text()
    assert _sync(run, data, "--status", "queued") == 2
    err = capsys.readouterr().err
    assert "validate_data.py" in err and "status='queued' must have metrics=null" in err
    assert _sync(run, data, "--status", "queued", "--dry-run") == 2
    domain = json.loads(before)["domains"][0]["id"]
    new = ["--add-new", "--name", "New Bench", "--domain", domain, "--no-headline"]
    assert _sync(run, data, *new, "--status", "verified", bench="new-bench") == 2
    assert "status='verified' requires non-null metrics" in capsys.readouterr().err
    for bad_id in ("New_Bench", "bench!", "b.c"):
        assert _sync(run, data, *new, bench=bad_id) == 2
        assert "must match" in capsys.readouterr().err
    assert data.read_text() == before

    assert _sync(run, data, *new, bench="new-bench") == 0  # new entries default to pilot_ready
    assert _entry(data, "new-bench")["status"] == "pilot_ready"
    _assert_valid(data)


def test_sync_keeps_status_unless_explicit(harbor_run):
    run, data = harbor_run
    assert _entry(data, "bird-sql")["status"] == "pilot_ready"
    assert _sync(run, data) == 0
    assert _entry(data, "bird-sql")["status"] == "pilot_ready"  # never silently promoted
    assert _sync(run, data, "--status", "verified") == 0
    assert _entry(data, "bird-sql")["status"] == "verified"
    _assert_valid(data)


def test_sync_rejects_nan(harbor_run, capsys):
    run, data = harbor_run
    summary = json.loads((run / "summary.json").read_text())
    summary["by_generation"]["g2"]["mean_fitness"] = float("nan")
    (run / "summary.json").write_text(json.dumps(summary))
    before = data.read_text()
    assert _sync(run, data) == 2
    assert "non-finite" in capsys.readouterr().err and data.read_text() == before


def test_sync_pilot_backend_from_isolation_mode_and_circuit_breaker_flag(harbor_run):
    run, data = harbor_run
    summary = json.loads((run / "summary.json").read_text())
    (run / "summary.json").write_text(json.dumps({**summary, "isolation_mode": "jail"}))
    assert _sync(run, data, "--status", "pilot_ready", "--run-id", "tb1", bench="terminal-bench") == 0
    entry = _entry(data, "terminal-bench")
    assert entry["pilot"]["backend"] == "jail"
    assert entry["runs"][-1]["circuit_breaker_triggered"] is False

    (run / "circuit_breaker.json").write_text(json.dumps({"reason": "Gate yield 10.0% below 40.0%"}))
    assert _sync(run, data, "--run-id", "tb2", bench="terminal-bench") == 0
    assert _entry(data, "terminal-bench")["runs"][-1]["circuit_breaker_triggered"] is True
    _assert_valid(data)


def test_ladder_stats_skip_errored_latency():
    stats = sync_run.ladder_stats({"tasks": [{"domain": "d", "evals": [
        _ev("m", "weak", True, latency=2.0), _ev("m", "weak", False, error=True, latency=150.0),
        _ev("m", "weak", False, error=True, latency=None)]}]}, None)
    assert stats["m"] == {"tier": "weak", "passed": 1, "evaluated": 1, "errors": 2,
                          "pass_rate": 1.0, "mean_latency_s": 2.0}
