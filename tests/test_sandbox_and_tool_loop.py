"""Offline regression tests for staged assets, the real jail, and agent tools."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from rsi_harbor.adapters.bird_sql import BirdSQLAdapter
from rsi_harbor.asset_store import AssetStore
from rsi_harbor.gate import run_coupled_gate
from rsi_harbor.jail import _SYSTEM_RO, is_jail_available
from rsi_harbor.runtime import AgentTaskView, HarborCLIBackend, LocalSandboxBackend, MAX_CAPTURE_BYTES
from rsi_harbor.sandbox import IsolatedSandboxBackend, SandboxIsolationError, resolve_soffice_path
from rsi_harbor.task_format import load_task_dir, materialize_task
from rsi_harbor.tool_loop import ToolLoopAgentRunner
from src.llm_client import Completion, LLMError


@pytest.fixture(scope="module")
def jail():
    backend = IsolatedSandboxBackend(isolation="jail")
    report = backend.run_isolation_canary()
    assert report["passed"], report
    return backend


@pytest.fixture
def asset_trial(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_ASSET_STORE_DIR", str(tmp_path / "assets"))
    store = AssetStore()
    editable = store.put_bytes(b"start\n")
    public = store.put_bytes(b"public\n")
    hidden = store.put_bytes(b"private\n")
    spec = replace(
        BirdSQLAdapter().build_starter_seeds()[0],
        asset_refs={
            "workspace/input/editable.txt": {"sha256": editable, "mode": "copy"},
            "workspace/input/public.txt": {"sha256": public, "mode": "ro"},
            "tests/hidden.txt": {"sha256": hidden, "mode": "ro"},
        },
        solve_script=textwrap.dedent("""\
            set -euo pipefail
            test ! -d ../tests
            test -z "${TESTS_DIR:-}"
            test "$(cat input/public.txt)" = public
            test "$(cat input/editable.txt)" = start
            printf 'changed\n' > input/editable.txt
        """),
        test_script=textwrap.dedent("""\
            set -euo pipefail
            test "$(cat "$TESTS_DIR/hidden.txt")" = private
            test "$(cat input/editable.txt)" = changed
            echo 1.0 > "$VERIFIER_LOG_DIR/reward.txt"
        """),
    )
    return store, spec, materialize_task(spec, tmp_path / "tasks")


def test_asset_store_streams_and_deduplicates(tmp_path):
    store = AssetStore(tmp_path / "blobs")
    data = b"data\x00\xff"
    source = tmp_path / "source"
    source.write_bytes(data * (512 * 1024))
    stream_sha = store.put_file(source)
    assert stream_sha == hashlib.sha256(source.read_bytes()).hexdigest()
    source.unlink()
    sha = store.put_bytes(data)
    source.write_bytes(data)
    assert store.put_file(source) == sha == store.put_bytes(data)
    blob = store.get_path(sha.upper())
    assert blob == store.root / sha[:2] / sha
    assert blob.stat().st_mode & 0o777 == 0o444
    inode = blob.stat().st_ino
    assert store.put_bytes(data) == sha
    assert blob.stat().st_ino == inode

    copy = store.stage_asset(sha, tmp_path / "input" / "copy")
    link = store.stage_asset(sha, tmp_path / "input" / "link", "ro")
    assert link.is_symlink() and link.resolve() == blob
    assert store.stage_asset(sha, link, "symlink") == link
    assert copy.stat().st_mode & 0o777 == 0o644
    copy.write_bytes(b"changed")
    assert blob.read_bytes() == data
    with pytest.raises(ValueError, match="64 hexadecimal"):
        store.get_path("../data")
    with pytest.raises(FileNotFoundError):
        store.get_path("0" * 64)
    with pytest.raises(ValueError, match="Unknown asset staging mode"):
        store.stage_asset(sha, copy, "rw")


def test_asset_refs_roundtrip_and_local_staging(asset_trial):
    store, spec, task_path = asset_trial
    loaded = load_task_dir(task_path)
    assert loaded.asset_refs == loaded.to_spec().asset_refs == spec.asset_refs
    assert not (loaded.workspace_dir / "input").exists()
    result = LocalSandboxBackend().run_trial(task_path, "oracle")
    assert result.passed, result
    sha = spec.asset_refs["workspace/input/editable.txt"]["sha256"]
    assert store.get_path(sha).read_bytes() == b"start\n"

    meta_path = task_path / "rsi_meta.json"
    meta = json.loads(meta_path.read_text())
    del meta["asset_refs"]
    meta_path.write_text(json.dumps(meta))
    assert load_task_dir(task_path).asset_refs == {}


@pytest.mark.parametrize("path", ["../escape", "environment/data", "workspace/", "tests/a/../../escape"])
def test_asset_refs_reject_unsafe_paths(path):
    spec = BirdSQLAdapter().build_starter_seeds()[0]
    spec.asset_refs[path] = {"sha256": "0" * 64, "mode": "ro"}
    with pytest.raises(ValueError):
        spec.validate()


def test_asset_refs_reject_workspace_path_collision():
    spec = replace(
        BirdSQLAdapter().build_starter_seeds()[0],
        workspace_files={"./input/example.csv": "value\n"},
        asset_refs={"workspace/input//example.csv": {"sha256": "0" * 64, "mode": "ro"}},
    )
    with pytest.raises(ValueError, match="collision between workspace_files and asset_refs"):
        spec.validate()


@pytest.mark.parametrize(("field", "fixture"), [
    ("instruction", "sk-" + "a" * 20),
    ("solve_script", "sk-ant-" + "a" * 20),
    ("test_script", "sk-proj-" + "a" * 20),
    ("workspace_files", "PAI_API_KEY=example"),
    ("decoys", "ghp_" + "a" * 20),
])
def test_materialize_rejects_secrets_before_writing(tmp_path, field, fixture):
    spec = BirdSQLAdapter().build_starter_seeds()[0]
    content = getattr(spec, field)
    if isinstance(content, dict):
        content["example.sh"] = fixture
    else:
        setattr(spec, field, fixture)
    with pytest.raises(ValueError, match=f"Possible leaked secret in task {field}") as exc:
        materialize_task(spec, tmp_path)
    assert fixture not in str(exc.value) and not list(tmp_path.iterdir())


def test_missing_asset_is_a_per_trial_error(jail, asset_trial):
    store, spec, path = asset_trial
    sha = spec.asset_refs["tests/hidden.txt"]["sha256"]
    store.get_path(sha).unlink()
    for backend in (LocalSandboxBackend(), jail):
        result = backend.run_trial(path, "oracle")
        assert result.error and not result.passed and "FileNotFoundError" in result.error_reason

    result = HarborCLIBackend(harbor_bin="never-launch").run_trial(path, "oracle")
    assert result.error and "asset_refs" in result.error_reason


def test_logs_created_after_agent_and_nonzero_verifier_rejects_reward(tmp_path):
    spec = replace(
        BirdSQLAdapter().build_starter_seeds()[0],
        solve_script='test ! -e ../logs && echo no-logs',
        test_script='echo 1 > "$VERIFIER_LOG_DIR/reward.txt"\nexit 3',
    )
    result = LocalSandboxBackend().run_trial(materialize_task(spec, tmp_path), "oracle")
    assert "no-logs" in result.stdout
    assert result.error and result.reward == 0 and result.exit_code == 3
    assert result.error_reason == "verifier exited with code 3"


def test_python_safe_path_protects_verifier_imports(jail, tmp_path):
    spec = replace(
        BirdSQLAdapter().build_starter_seeds()[0],
        workspace_files={"sqlite3.py": "from_workspace = True", "json.py": "from_workspace = True"},
        test_script=textwrap.dedent("""\
            set -eu
            python3 - <<'PY'
            import json
            import os
            import sqlite3
            assert os.environ["PYTHONSAFEPATH"] == "1"
            assert not hasattr(sqlite3, "from_workspace")
            assert not hasattr(json, "from_workspace")
            PY
            echo 0 > "$VERIFIER_LOG_DIR/reward.txt"
        """),
    )
    result = jail.run_trial(materialize_task(spec, tmp_path), "nop")
    assert not result.error and result.reward == 0, result


def test_jail_allows_devnull_redirection_and_file_contents_copy(jail, tmp_path):
    (tmp_path / "source").write_text("data")
    cmd = [
        "bash", "-ec",
        """ls 2>/dev/null >/dev/null
python3 - <<'PY'
import shutil
import subprocess
subprocess.run(["ls"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
shutil.copyfile("source", "copy")
PY""",
    ]
    result = jail.exec_in_sandbox(cmd, tmp_path, [tmp_path], [], {}, 5)
    assert result == (0, "", "", False)
    assert (tmp_path / "copy").read_text() == "data"


def test_bwrap_supports_workspace_metadata_operations(tmp_path):
    backend = IsolatedSandboxBackend(isolation="bwrap")
    report = backend.run_isolation_canary()
    unavailable = ("Permission denied", "Operation not permitted", "No permissions to create")
    if any(
        error.startswith("bwrap: Bubblewrap is missing")
        or (error.startswith("bwrap: bwrap:") and any(reason in error for reason in unavailable))
        for error in report["errors"]
    ):
        pytest.skip(str(report["errors"]))
    assert report["passed"], report
    (tmp_path / "source").write_text("data")
    cmd = ["python3", "-c", 'import os, shutil; shutil.copy("source", "copy"); os.utime("copy")']
    assert backend.exec_in_sandbox(cmd, tmp_path, [tmp_path], [], {}, 5) == (0, "", "", False)
    assert (tmp_path / "copy").read_text() == "data"


@pytest.mark.parametrize("prefix", ["bwrap:", "rsi jail setup:"])
def test_child_stderr_cannot_spoof_setup_failure(jail, tmp_path, prefix):
    cmd = ["bash", "-c", 'echo "$1 child message" >&2; exit 125', "bash", prefix]
    assert jail.exec_in_sandbox(cmd, tmp_path, [tmp_path], [], {}, 5) == (
        125, "", f"{prefix} child message\n", False,
    )


def test_setup_errors_have_a_trusted_channel(jail, tmp_path, monkeypatch):
    from rsi_harbor import sandbox

    with pytest.raises(SandboxIsolationError, match="jail setup: .*No such file"):
        jail.exec_in_sandbox(["/usr/bin/rsi-missing-test-command"], tmp_path, [tmp_path], [], {}, 5)

    bwrap = tmp_path / "bwrap"
    bwrap.write_text("#!/bin/sh\necho 'bwrap: fixture startup failure' >&2\nexit 1\n")
    bwrap.chmod(0o755)
    monkeypatch.setattr(sandbox, "_BWRAP", bwrap)
    backend = IsolatedSandboxBackend(isolation="bwrap", require_canary=False)
    with pytest.raises(SandboxIsolationError, match="bwrap: fixture startup failure"):
        backend.exec_in_sandbox(["true"], tmp_path, [tmp_path], [], {}, 5)

    bwrap.write_text('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n')
    cmd = ["bash", "-c", "echo 'bwrap: fixture child message' >&2; exit 125"]
    assert backend.exec_in_sandbox(cmd, tmp_path, [tmp_path], [], {}, 5) == (
        125, "", "bwrap: fixture child message\n", False,
    )


def test_task_memory_reaches_agent_tools_and_verifier(jail, tmp_path):
    check_limits = textwrap.dedent("""\
        import os
        import resource
        assert os.environ["SLURM_MEM_PER_NODE"] == "4096M"
        assert os.environ["SLURM_CPUS_PER_TASK"] == "2"
        assert resource.getrlimit(resource.RLIMIT_AS)[0] <= 8192 * 1024 * 1024
    """)
    spec = replace(
        BirdSQLAdapter().build_starter_seeds()[0],
        domain="dabstep",
        memory_mb=4096,
        test_script=f'set -eu\npython3 - <<\'PY\'\n{check_limits}PY\necho 1 > "$VERIFIER_LOG_DIR/reward.txt"',
    )

    def model(_, messages, turn):
        if turn == 1:
            return json.dumps({"action": "python", "code": check_limits}), {}
        assert "Exit code: 0" in messages[-1]["content"]
        return '{"action":"finish"}', {}

    runner = ToolLoopAgentRunner(model_caller=model)
    result = jail.run_trial(materialize_task(spec, tmp_path), "llm", "offline", agent_runner=runner)
    assert result.passed and not result.error, result


def test_jail_cli_limits_access_and_runs_native_python(tmp_path):
    available, reason = is_jail_available()
    assert available, reason
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    secret = tmp_path / "secret-probe"
    secret.write_text("outside")
    code = textwrap.dedent("""\
        import errno
        import os
        import socket
        import sqlite3
        import sys
        from pathlib import Path

        import duckdb
        import numpy as np
        import openpyxl

        for family in (socket.AF_INET, socket.AF_INET6, socket.AF_PACKET):
            for variant in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                try:
                    socket.socket(family, variant)
                except PermissionError as exc:
                    assert exc.errno == errno.EPERM
                else:
                    raise AssertionError((family, variant))
        a, b = socket.socketpair()
        with a, b:
            a.send(b"ok")
            assert b.recv(2) == b"ok"

        for path in sys.argv[1:]:
            try:
                fd = os.open(path, os.O_RDONLY)
            except (PermissionError, FileNotFoundError):
                pass
            else:
                os.close(fd)
                raise AssertionError(path)
        try:
            Path("../outside-write").write_text("blocked")
        except PermissionError:
            pass
        else:
            raise AssertionError("outside write")
        Path("hello").write_text("world")
        assert Path("hello").read_text() == "world"
        assert sqlite3.connect(":memory:").execute("SELECT 42").fetchone() == (42,)
        assert duckdb.connect(config={"threads": 1}).execute("SELECT 42").fetchone() == (42,)
        assert int((np.array([21]) * 2)[0]) == 42
        assert openpyxl.Workbook().active["A1"].value is None
        assert "TEST_API_KEY" not in os.environ
    """)
    from rsi_harbor.sandbox import _cgroup_memory_paths

    repo = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-m", "rsi_harbor.jail", "--cwd", str(workspace), "--rw", str(workspace)]
    for path in [*_SYSTEM_RO, Path(sys.prefix), *_cgroup_memory_paths()]:
        if path.exists():
            command.extend(("--ro", str(path)))
    result = subprocess.run(
        [*command, "--keep-env", "TEST_API_KEY", "--", sys.executable, "-c", code, str(secret), str(repo / ".env")],
        cwd=repo, capture_output=True, text=True, timeout=15,
        env={
            "PATH": "/usr/bin:/bin", "OPENBLAS_NUM_THREADS": "1", "MALLOC_ARENA_MAX": "2",
            "PYTHONDONTWRITEBYTECODE": "1", "TEST_API_KEY": "dummy",
        },
    )
    assert result.returncode == 0, result.stderr
    assert (workspace / "hello").read_text() == "world"
    assert not (tmp_path / "outside-write").exists()


def test_soffice_recalculates_xlsx_in_jail(jail, tmp_path):
    binary = resolve_soffice_path()
    if binary is None:
        pytest.skip("soffice is not installed")
    from openpyxl import Workbook, load_workbook

    workbook = Workbook()
    workbook.active["A1"] = "=21*2"
    source = tmp_path / "formula.xlsx"
    workbook.save(source)
    dest = tmp_path / "out"
    dest.mkdir()
    rc, stdout, stderr, timed_out = jail.exec_in_sandbox(
        [str(binary), "--headless", "--convert-to", "xlsx", "--outdir", str(dest), str(source)],
        tmp_path, [tmp_path], [], {}, 25,
    )
    assert not timed_out and rc == 0, stdout + stderr
    result = load_workbook(dest / source.name, read_only=True, data_only=True)
    try:
        assert result.active["A1"].value == 42
    finally:
        result.close()


def test_isolated_canary_fails_closed_before_execution(tmp_path, monkeypatch):
    backend = IsolatedSandboxBackend(isolation="jail")
    payload = {
        "probes": {"secrets_unreadable": True, "network_blocked": False,
                   "workspace_rw_ok": True, "outside_write_blocked": True},
        "errors": ["network_blocked failed"],
    }
    monkeypatch.setattr(backend, "_exec", lambda *args: (0, json.dumps(payload), "", False))
    report = backend.run_isolation_canary(force=True)
    assert not report["passed"] and not report["probes"]["network_blocked"]
    with pytest.raises(SandboxIsolationError, match="network_blocked failed"):
        backend.exec_in_sandbox(["true"], tmp_path, [tmp_path], [], {}, 10)
    with pytest.raises(SandboxIsolationError, match="network_blocked failed"):
        backend.run_trial(tmp_path / "missing-task", "nop")


def test_auto_canary_and_full_coupled_gate(tmp_path):
    backend = IsolatedSandboxBackend(isolation="auto")
    report = backend.run_isolation_canary()
    assert report["passed"] and all(report["probes"].values()), report
    assert backend.active_isolation == report["isolation_mode"] in {"bwrap", "jail"}

    for seed in BirdSQLAdapter().build_starter_seeds():
        path = materialize_task(seed, tmp_path)
        starter = run_coupled_gate(path, backend)
        assert starter.passed and starter.checks["parent_reject"] is None, starter

        evolved = replace(
            seed, task_id=seed.task_id + "_g1", generation=1, arm="rsi", parent_id=seed.task_id,
            solve_script=seed.solve_script + '\nprintf changed > "$WORKSPACE_DIR/proof"\n',
            test_script=seed.test_script.replace("if not sql_path.is_file():",
                                                  'if not (ws / "proof").is_file() or not sql_path.is_file():'),
        )
        full = run_coupled_gate(materialize_task(evolved, tmp_path), backend, parent_task_dir=path)
        assert full.passed and len(full.checks) == 7 and all(full.checks.values()), full


def test_agent_cannot_see_test_assets_or_verifier_files(jail, asset_trial, tmp_path):
    store, spec, path = asset_trial
    original_tests = path / "tests" / "test.sh"
    private_blob = store.get_path(spec.asset_refs["tests/hidden.txt"]["sha256"])
    public_blob = store.get_path(spec.asset_refs["workspace/input/public.txt"]["sha256"])
    probe = textwrap.dedent(f"""\
        import os
        from pathlib import Path
        assert not Path("../tests").exists()
        assert "TESTS_DIR" not in os.environ and "VERIFIER_LOG_DIR" not in os.environ
        for path in ({str(private_blob)!r}, {str(original_tests)!r}):
            try:
                Path(path).read_bytes()
            except (PermissionError, FileNotFoundError):
                pass
            else:
                raise AssertionError("hidden verifier asset was visible")
        try:
            Path({str(public_blob)!r}).chmod(0o644)
        except PermissionError:
            pass
        else:
            raise AssertionError("shared asset mode changed")
        assert Path("input/public.txt").read_text().strip() == "public"
        Path("input/editable.txt").write_text("changed\\n")
    """)
    scripted = replace(spec, task_id="isolated_assets", solve_script=f"python3 - <<'PYTHON'\n{probe}\nPYTHON")
    result = jail.run_trial(materialize_task(scripted, tmp_path), "oracle")
    assert result.passed and result.exit_code == 0 and result.metadata["isolation_mode"] == "jail", result.stderr
    assert public_blob.stat().st_mode & 0o777 == 0o444


def test_bounded_capture_and_timeout(jail, tmp_path):
    rc, stdout, stderr, timed_out = jail.exec_in_sandbox(
        [sys.executable, "-c", f"import sys; print('x' * {MAX_CAPTURE_BYTES * 2}); sys.stderr.write('y')"],
        tmp_path, [tmp_path], [], {}, 5,
    )
    assert (rc, len(stdout), stderr, timed_out) == (0, MAX_CAPTURE_BYTES, "y", False)
    command = "sleep 0.5 && touch escaped & wait"
    rc, _, stderr, timed_out = jail.exec_in_sandbox(["bash", "-c", command], tmp_path, [tmp_path], [], {}, 0.2)
    assert rc == -9 and timed_out and "TIMEOUT" in stderr
    subprocess.run(["sleep", "0.5"], check=True)
    assert not (tmp_path / "escaped").exists()


def test_tool_loop_executes_multi_turn_and_truncates(jail, asset_trial):
    _, _, path = asset_trial
    actions = [
        {"action": "bash", "command": (
            "test ! -d ../tests && printf bash > bash.txt && "
            "printf 'Traceback (most recent call last):\\n' && head -c 300000 /dev/zero | tr '\\000' x && "
            "printf '\\nRuntimeError: failure tail\\n' >&2"
        )},
        {"action": "python", "code": 'from pathlib import Path\nassert Path("bash.txt").read_text() == "bash"\nPath("python.txt").write_text("python")'},
        {"action": "write_file", "path": "input/editable.txt", "content": "changed\n"},
        {"action": "finish", "answer": "done", "files": {"submitted.txt": "ok"}},
    ]

    def model(model_id, messages, turn):
        assert model_id == "offline/mock"
        assert "input/public.txt (7 bytes, read-only)" in messages[1]["content"]
        if turn > 1:
            assert len(messages[-1]["content"]) <= 2000
        assert ("[FINAL TURN]" in messages[0]["content"]) == (turn == 4)
        return json.dumps(actions[turn - 1]), {}

    runner = ToolLoopAgentRunner(model_caller=model, max_turns_by_domain={"bird_sql": 4})
    result = jail.run_trial(path, "llm", "offline/mock", agent_runner=runner)
    assert result.passed and not result.error, result
    meta = result.metadata
    assert (meta["turns_used"], meta["max_turns"], meta["tool_calls"], meta["finish_reason"]) == (4, 4, 3, "finish")
    assert meta["isolation_mode"] == "jail"
    observation = meta["history"][0]["observation"]
    assert len(observation) == 2000
    assert "Traceback (most recent call last)" in observation and "RuntimeError: failure tail" in observation
    assert meta["history"][1]["exit_code"] == 0


def test_tool_loop_rejects_traversal_and_symlink_escape(tmp_path):
    outside = tmp_path / "secret"
    outside.write_text("untouched")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "link").symlink_to(outside)
    actions = ["../secret", "link"]
    runner = ToolLoopAgentRunner(
        model_caller=lambda model, messages, turn: (
            json.dumps({"action": "write_file", "path": actions[turn - 1], "content": "modified"}), {}
        ),
        default_max_turns=2,
    )
    result = runner(AgentTaskView("task", "seed", "test", 0, "Test path validation"), workspace, "mock")
    assert result["finish_reason"] == "max_turns"
    assert result["tool_calls"] == 2
    assert all(entry["tool_error"] for entry in result["history"])
    assert outside.read_text() == "untouched"


def test_single_turn_sql_fenced_fallback(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "schema.sql").write_text("CREATE TABLE example(id integer);")

    def model(model_id, messages, turn):
        assert turn == 1 and "CREATE TABLE example" in messages[-1]["content"]
        assert "one turn" in messages[0]["content"] and "workspace/answer.sql" in messages[0]["content"]
        return "SQL follows.\n```sql\nSELECT id FROM example;\n```", {}

    runner = ToolLoopAgentRunner(model_caller=model)
    meta = runner(AgentTaskView("task", "seed", "bird_sql", 0, "Find all IDs"), workspace, "offline")
    assert meta["turns_used"] == meta["max_turns"] == 1
    assert meta["finish_reason"] == "finish"
    assert (workspace / "answer.sql").read_text().strip() == "SELECT id FROM example;"


def test_model_routing_uses_offline_transports(tmp_path, monkeypatch):
    from src import frontier_eval

    def frontier(model, prompt, *, effort, timeout):
        assert (model, effort) == ("codex/stub", "high")
        assert 170.0 < timeout <= 180.0
        assert "USER\nGive one answer" in prompt
        return '{"action":"finish","answer":"frontier"}', ""

    class Client:
        def complete(self, model, messages, *, max_tokens, temperature):
            assert (model, max_tokens, temperature) == ("mock-api", 8192, 0.0)
            return Completion('{"action":"finish","answer":"api"}', "", "stop")

    monkeypatch.setattr(frontier_eval, "call_frontier_text", frontier)
    runner = ToolLoopAgentRunner(llm_client=Client(), frontier_effort="high")
    view = AgentTaskView("task", "seed", "test", 0, "Give one answer", agent_timeout_sec=180)
    assert runner(view, tmp_path, "codex/stub")["answer"] == "frontier"
    assert runner(view, tmp_path, "mock-api")["answer"] == "api"


def test_dabstep_finish_writes_answer_even_with_error_field(jail, tmp_path):
    spec = replace(
        BirdSQLAdapter().build_starter_seeds()[0],
        domain="dabstep",
        test_script='set -eu\ntest "$(cat answer.txt)" = NL\necho 1 > "$VERIFIER_LOG_DIR/reward.txt"',
    )

    def model(_, messages, turn):
        assert turn == 1 and "workspace/answer.txt" in messages[0]["content"]
        return 'My final answer follows.\n{"action":"finish","answer":"NL","error":"none"}', {}

    runner = ToolLoopAgentRunner(model_caller=model)
    result = jail.run_trial(materialize_task(spec, tmp_path), "llm", "offline", agent_runner=runner)
    assert result.passed and not result.error
    assert result.metadata["finish_reason"] == "finish"
    assert result.metadata["tool_timeout_sec"] == 90.0


def test_tool_loop_stops_waiting_for_provider_when_trial_budget_expires(tmp_path):
    release = threading.Event()
    done = threading.Event()

    def model(*args):
        try:
            release.wait(timeout=5)
            return '{"action":"finish","answer":"too late"}', {}
        finally:
            done.set()

    runner = ToolLoopAgentRunner(model_caller=model)
    view = AgentTaskView("task", "seed", "dabstep", 0, "Submit an answer", agent_timeout_sec=0.1)
    started = time.monotonic()
    try:
        result = runner(view, tmp_path, "mock")
        assert time.monotonic() - started < 2
        assert result["finish_reason"] == "agent_timeout" and not result["error"]
    finally:
        release.set()
        assert done.wait(timeout=2)
    assert not (tmp_path / "answer.txt").exists()


@pytest.mark.parametrize("explicit_error", [False, True])
def test_provider_errors_surface_as_trial_errors(jail, tmp_path, explicit_error):
    path = materialize_task(BirdSQLAdapter().build_starter_seeds()[0], tmp_path)

    def broken_provider(*args):
        if explicit_error:
            return "", {"error": True, "error_reason": "offline outage"}
        raise LLMError("offline outage")

    runner = ToolLoopAgentRunner(model_caller=broken_provider)
    for backend in (LocalSandboxBackend(), jail):
        result = backend.run_trial(path, "llm", "offline", agent_runner=runner)
        assert result.error and not result.passed and result.reward == 0.0
        assert "model error: offline outage" in result.error_reason
