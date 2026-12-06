"""Offline coverage for E4 concurrency, checkpoints, and CLI integration."""

from dataclasses import replace
from datetime import datetime
import json
import shlex
from threading import Barrier

import pytest

from rsi_harbor import cli, engine
from rsi_harbor.adapters.bird_sql import BirdSQLAdapter
from rsi_harbor.engine import (
    CircuitBreakerTriggered,
    DeterministicMockEvolver,
    EngineConfig,
    LLMEvolver,
    LadderModel,
    evaluate_held_out,
    run_evolution,
)
from rsi_harbor.gate import HarborGateReport
from rsi_harbor.playbook import build_default_playbook
from rsi_harbor.runtime import TrialResult
from rsi_harbor.sandbox import IsolatedSandboxBackend
from rsi_harbor.task_format import discover_tasks, materialize_task
from src import frontier_eval, llm_client
from src.llm_client import Completion


LADDER = [LadderModel("weak", "weak"), LadderModel("strong", "strong")]
PROBES = {"network_blocked", "secrets_unreadable", "outside_write_blocked", "workspace_rw_ok"}


class TrialBackend:
    name = "test"
    active_isolation = "test-isolation"

    def __init__(self, *, errors=(), before_trial=None):
        self.calls = []
        self.errors = set(errors)
        self.before_trial = before_trial

    def run_trial(self, task_dir, agent, model, agent_runner=None):
        key = (task_dir.name, model)
        self.calls.append((task_dir.parent.name, *key))
        if self.before_trial is not None:
            self.before_trial(task_dir)
        error = key in self.errors
        passed = not error and model != "weak"
        return TrialResult(
            task_dir.name, agent, model, self.name, float(passed), passed, 0.0,
            int(error), error=error, error_reason="test failure" if error else "",
        )


class RecordingEvolver(DeterministicMockEvolver):
    def __init__(self, barrier=None):
        self.calls = []
        self.barrier = barrier

    def evolve(self, parent, operator, playbook, generation, arm, candidate_idx, repair_feedback=""):
        self.calls.append((parent.seed_id, generation, candidate_idx, operator.name, playbook.version))
        if self.barrier is not None and generation == candidate_idx == 1:
            self.barrier.wait()
        return super().evolve(parent, operator, playbook, generation, arm, candidate_idx, repair_feedback)


@pytest.fixture
def dataset(tmp_path):
    root = tmp_path / "seeds"
    for spec in BirdSQLAdapter().build_starter_seeds():
        materialize_task(spec, root)
    return root


@pytest.fixture
def passing_gate(monkeypatch):
    monkeypatch.setattr(engine, "run_coupled_gate", lambda *args, **kwargs: HarborGateReport(True, "coupled", "", "", {}))


def read_json(path):
    return json.loads(path.read_text())


def telemetry(outdir):
    return [json.loads(line) for line in (outdir / "telemetry.jsonl").read_text().splitlines()]


def test_forked_python_runs_duckdb_with_jail_canary(tmp_path):
    backend = IsolatedSandboxBackend(isolation="jail")
    report = backend.run_isolation_canary(force=True)
    assert report["passed"], report
    assert PROBES <= set(report["probes"]) and all(report["probes"].values())
    query = shlex.join(["python3", "-c", 'import duckdb; print(duckdb.sql("SELECT 42").fetchall())'])
    # The command after Python prevents Bash from replacing itself via exec.
    rc, stdout, stderr, timed_out = backend.exec_in_sandbox(
        ["bash", "-c", query + "; exit $?"], tmp_path, [tmp_path], [], {}, 15,
    )
    assert rc == 0 and not timed_out, stderr
    assert stdout.strip() == "[(42,)]"


def test_parallel_ladder_and_seed_order_matches_serial(dataset, tmp_path, passing_gate):
    config = EngineConfig(generations=2, candidates_per_seed=3, adaptive_candidates=False)
    serial = RecordingEvolver()
    serial_dir = tmp_path / "serial"
    a = run_evolution(dataset, serial_dir, TrialBackend(), serial, LADDER, config)

    first_task = discover_tasks(dataset)[0]
    model_barrier = Barrier(2, timeout=5)

    def wait_for_second_model(task_dir):
        if task_dir.parent.name == "g0_selected" and task_dir.name == first_task.task_id:
            model_barrier.wait()

    parallel = RecordingEvolver(Barrier(2, timeout=5))
    parallel_dir = tmp_path / "parallel"
    b = run_evolution(
        dataset, parallel_dir, TrialBackend(before_trial=wait_for_second_model), parallel, LADDER,
        replace(config, seed_workers=2, ladder_workers=2),
    )
    assert a == b
    assert a["isolation_mode"] == "test-isolation"
    assert sorted(serial.calls) == sorted(parallel.calls)
    for generation in range(3):
        filename = f"g{generation}_eval.json"
        assert read_json(serial_dir / filename) == read_json(parallel_dir / filename)
    def candidate_order(row):
        return row["generation"], row["seed_id"], row["candidate_idx"]

    assert sorted(telemetry(serial_dir), key=candidate_order) == sorted(telemetry(parallel_dir), key=candidate_order)


def test_reuse_g0_and_reject_incompatible_checkpoints(dataset, tmp_path, passing_gate):
    source = tmp_path / "rsi"
    run_evolution(dataset, source, TrialBackend(), RecordingEvolver(), LADDER, EngineConfig(generations=0))
    backend = TrialBackend()
    out = tmp_path / "static"
    config = EngineConfig(arm="static", generations=1, g0_eval_from=source)
    run_evolution(dataset, out, backend, RecordingEvolver(), LADDER, config)
    assert backend.calls
    assert all(root != "g0_selected" for root, *_ in backend.calls)
    assert (out / "g0_eval.json").read_bytes() == (source / "g0_eval.json").read_bytes()
    assert (out / "g0_selected/rsi_dataset.json").read_bytes() == (
        source / "g0_selected/rsi_dataset.json"
    ).read_bytes()
    with pytest.raises(ValueError, match="ladder"):
        run_evolution(dataset, tmp_path / "bad-ladder", backend, RecordingEvolver(), LADDER[::-1], config)
    with pytest.raises(ValueError, match="seeds"):
        run_evolution(
            discover_tasks(dataset)[0].path, tmp_path / "bad-seeds", backend, RecordingEvolver(), LADDER, config,
        )


def test_static_fork_continues_at_g2_with_g0_playbook(dataset, tmp_path, passing_gate):
    source = tmp_path / "rsi"
    config = EngineConfig(generations=2)
    original = run_evolution(dataset, source, TrialBackend(), RecordingEvolver(), LADDER, config)
    assert read_json(source / "playbooks/playbook_g1.json")["version"] == 1

    out = tmp_path / "static"
    evolver = RecordingEvolver()
    backend = TrialBackend()
    fork_config = replace(config, arm="static", fork_from=f"{source}@g1")
    summary = run_evolution(dataset, out, backend, evolver, LADDER, fork_config)
    assert evolver.calls
    assert {(generation, version) for _, generation, _, _, version in evolver.calls} == {(2, 0)}
    assert all(root == "g2_candidates" for root, *_ in backend.calls)
    for generation in (0, 1):
        filename = f"g{generation}_eval.json"
        assert (out / filename).read_bytes() == (source / filename).read_bytes()
        for task in discover_tasks(source / f"g{generation}_selected"):
            assert (out / f"g{generation}_selected" / task.task_id / "instruction.md").read_text().strip() == task.instruction
        assert summary["by_generation"][f"g{generation}"] == original["by_generation"][f"g{generation}"]
    assert (out / "playbooks/playbook_g0.json").read_bytes() == (source / "playbooks/playbook_g0.json").read_bytes()
    assert not (out / "playbooks/playbook_g1.json").exists()
    prefix = [row for row in telemetry(source) if row["generation"] == 1]
    assert telemetry(out)[:len(prefix)] == prefix
    assert all(row["arm"] == "static" for row in telemetry(out)[len(prefix):])
    with pytest.raises(ValueError, match="N >= 1"):
        run_evolution(
            dataset, tmp_path / "invalid", backend, evolver, LADDER, replace(fork_config, fork_from=f"{source}@g0"),
        )


def test_gate_yield_breaker_flushes_parallel_telemetry(dataset, tmp_path, monkeypatch):
    monkeypatch.setattr(
        engine, "run_coupled_gate",
        lambda *args, **kwargs: HarborGateReport(False, "coupled", "oracle_pass", "test rejection", {}),
    )
    out = tmp_path / "low-yield"
    config = EngineConfig(circuit_breaker=True, candidates_per_seed=12, max_repairs=0, seed_workers=2)
    with pytest.raises(CircuitBreakerTriggered, match="Gate yield") as error:
        run_evolution(dataset, out, TrialBackend(), RecordingEvolver(), LADDER, config)
    report = read_json(out / "circuit_breaker.json")
    assert report["reason"] == str(error.value)
    assert report["candidates_evaluated"] == len(telemetry(out)) == 10
    assert report["gate_passed"] == report["gate_yield"] == 0
    assert datetime.fromisoformat(report["timestamp"]).utcoffset() is not None
    assert not (out / "g1_eval.json").exists()


@pytest.mark.parametrize(
    "calls, rate, tokens, budget, reason, counter, expected",
    [
        (50, .12, 0, None, "PAI error rate", "pai_calls", 50),
        (49, .90, 101, 100, "Token budget", "total_tokens", 101),
    ],
)
def test_client_circuit_breakers(
    dataset, tmp_path, passing_gate, calls, rate, tokens, budget, reason, counter, expected,
):
    class Client:
        def recent_pai_error_rate(self, *, window):
            assert window == 50
            return calls, rate

        def get_total_tokens(self):
            return tokens

    out = tmp_path / "stopped"
    config = EngineConfig(circuit_breaker=True, circuit_max_tokens=budget)
    evolver = RecordingEvolver()
    if budget is None:
        evolver.client = Client()
    with pytest.raises(CircuitBreakerTriggered, match=reason) as error:
        run_evolution(
            dataset, out, TrialBackend(), evolver, LADDER, config, llm_client=Client() if budget is not None else None,
        )
    report = read_json(out / "circuit_breaker.json")
    assert report["reason"] == str(error.value)
    assert report[counter] == expected
    assert report["candidates_evaluated"] == len(telemetry(out)) == 1


def test_circuit_boundaries_and_usage_summary(dataset, tmp_path, passing_gate):
    class Client:
        usage_stats = {"total": {"total_tokens": 100}}

        def recent_pai_error_rate(self, *, window):
            return window, .10

        def get_total_tokens(self):
            return 100

    out = tmp_path / "at-limit"
    summary = run_evolution(
        dataset, out, TrialBackend(), RecordingEvolver(), LADDER,
        EngineConfig(generations=1, circuit_breaker=True, circuit_max_tokens=100), llm_client=Client(),
    )
    assert summary["usage"] == read_json(out / "summary.json")["usage"] == Client.usage_stats
    assert not (out / "circuit_breaker.json").exists()


def test_llm_evolver_scratch_seed_with_modern_and_legacy_clients(dataset):
    parent = discover_tasks(dataset)[0]
    playbook = build_default_playbook([parent.domain])
    operator = playbook.domains[parent.domain].operators[0]
    spec = parent.to_spec()
    reply = Completion(json.dumps({
        "instruction": spec.instruction, "solve_script": spec.solve_script,
        "test_script": spec.test_script, "decoys": spec.decoys,
    }), "", "stop")
    calls = []

    class ModernClient:
        def complete(self, model, messages, *, max_tokens, temperature, json_mode, scratch_seed_dir=None):
            calls.append(scratch_seed_dir)
            return reply

    class LegacyClient:
        def complete(self, model, messages, *, max_tokens, temperature, json_mode):
            calls.append(model)
            return reply

    class KeywordClient:
        def complete(self, model, messages, **kwargs):
            calls.append(kwargs["scratch_seed_dir"])
            return reply

    for client in (ModernClient(), LegacyClient(), KeywordClient()):
        assert LLMEvolver(client, "test-evolver").evolve(parent, operator, playbook, 1, "rsi", 1).parent_id == parent.task_id
    assert calls == [parent.path, "test-evolver", parent.path]


def _evolver_reply(spec, **extra):
    return Completion(json.dumps({
        "instruction": spec.instruction, "solve_script": spec.solve_script,
        "test_script": spec.test_script, "decoys": spec.decoys, **extra,
    }), "", "stop")


class ReplyClient:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def complete(self, model, messages, *, max_tokens, temperature, json_mode, scratch_seed_dir=None):
        self.prompts.append(messages[-1]["content"])
        return self.reply


def test_llm_evolver_wraps_string_invariants_and_explains_asset_rules(dataset):
    parent = discover_tasks(dataset)[0]
    playbook = build_default_playbook([parent.domain])
    operator = playbook.domains[parent.domain].operators[0]
    spec = parent.to_spec()
    cases = [
        ("Join orders to customers exactly once", ["Join orders to customers exactly once"]),
        (["a", 7], ["a", "7"]),
        (None, list(spec.capability_invariants)),
        ([], list(spec.capability_invariants)),
    ]
    for invariants, expected in cases:
        extra = {} if invariants is None else {"capability_invariants": invariants}
        client = ReplyClient(_evolver_reply(spec, **extra))
        evolved = LLMEvolver(client, "m").evolve(parent, operator, playbook, 1, "rsi", 1)
        assert evolved.capability_invariants == expected
    prompt = client.prompts[0]
    assert "DATA ASSETS ARE IMMUTABLE" in prompt and "payments.csv" in prompt and "input.xlsx" in prompt
    assert "MUST be constructed at verify time inside test_script" in prompt
    with pytest.raises(ValueError, match="list of strings"):
        LLMEvolver(ReplyClient(_evolver_reply(spec, capability_invariants={"a": 1})), "m").evolve(
            parent, operator, playbook, 1, "rsi", 1)


def test_llm_evolver_rejects_overwriting_workspace_data_assets(dataset, tmp_path):
    seed = discover_tasks(dataset)[0].to_spec()
    parent_dir = materialize_task(replace(
        seed, task_id="asset_seed", seed_id="asset_seed",
        extra_environment_bytes={"workspace/db/raw.sqlite": b"SQLite format 3\x00\xff\xfe"},  # not UTF-8
        asset_refs={"workspace/payments.csv": {"sha256": "a" * 64, "mode": "ro"}},
    ), tmp_path / "assets")
    parent = discover_tasks(parent_dir)[0]
    playbook = build_default_playbook([parent.domain])
    operator = playbook.domains[parent.domain].operators[0]
    spec = parent.to_spec()
    for path in ("payments.csv", "./db/raw.sqlite", "db//raw.sqlite"):
        client = ReplyClient(_evolver_reply(spec, workspace_files={path: "mutated"}))
        with pytest.raises(ValueError, match="read-only workspace data assets"):
            LLMEvolver(client, "m").evolve(parent, operator, playbook, 1, "rsi", 1)
    ok = ReplyClient(_evolver_reply(spec, workspace_files={"notes.md": "fine", "db/other.sql": "SELECT 1"}))
    evolved = LLMEvolver(ok, "m").evolve(parent, operator, playbook, 1, "rsi", 1)
    assert evolved.workspace_files["notes.md"] == "fine"
    assert evolved.asset_refs == spec.asset_refs


def test_held_out_resumes_only_missing_or_errored_pairs(dataset, tmp_path):
    tasks = discover_tasks(dataset)
    error = (tasks[0].task_id, "strong")
    backend = TrialBackend(errors=[error])
    out = tmp_path / "results/g3_held_out.json"
    models = [LadderModel(model, "held_out") for model in ("weak", "strong")]
    flags = dict(out_path=out, generation=3, arm="static", max_workers=2)
    initial = evaluate_held_out(dataset, models, backend, **flags)
    assert len(backend.calls) == 4
    assert initial["tasks"][0]["evals"][1]["error"]
    assert initial["pass_rate_by_model"] == {"weak": 0.0, "strong": 1.0}
    assert initial["error_rate_by_model"] == {"weak": 0.0, "strong": 0.5}

    retry = TrialBackend()
    final = evaluate_held_out(dataset, models, retry, resume=True, **flags)
    assert retry.calls == [(dataset.name, *error)]
    assert final == read_json(out)
    assert final["generation"] == 3 and final["arm"] == "static"
    assert [row["task_id"] for row in final["tasks"]] == [task.task_id for task in tasks]
    for task in final["tasks"]:
        assert [row["model"] for row in task["evals"]] == ["weak", "strong"]
        assert not any(row["error"] for row in task["evals"])
    assert final["error_rate_by_model"] == {"weak": 0.0, "strong": 0.0}


class RaisingBackend(TrialBackend):
    """Raises from run_trial (e.g. SandboxIsolationError, missing asset blob) for chosen pairs."""

    def __init__(self, raises):
        super().__init__()
        self.raises = set(raises)

    def run_trial(self, task_dir, agent, model, agent_runner=None):
        if (task_dir.name, model) in self.raises:
            self.calls.append((task_dir.parent.name, task_dir.name, model))
            raise RuntimeError("verifier blew up")
        return super().run_trial(task_dir, agent, model, agent_runner)


def test_held_out_survives_trial_exceptions(dataset, tmp_path):
    tasks = discover_tasks(dataset)
    broken = (tasks[1].task_id, "weak")
    out = tmp_path / "g0_held_out.json"
    models = [LadderModel(model, "held_out") for model in ("weak", "strong")]
    result = evaluate_held_out(dataset, models, RaisingBackend([broken]), out_path=out, max_workers=2)
    assert result == read_json(out)
    rows = {(task["task_id"], row["model"]): row for task in result["tasks"] for row in task["evals"]}
    assert len(rows) == 4  # every completed trial kept
    bad = rows[broken]
    assert bad["error"] and not bad["passed"] and bad["tier"] == "held_out"
    assert bad["error_reason"] == "harness exception: RuntimeError: verifier blew up"
    assert result["pass_rate_by_model"] == {"weak": 0.0, "strong": 1.0}
    assert result["error_rate_by_model"] == {"weak": 0.5, "strong": 0.0}

    retry = TrialBackend()
    final = evaluate_held_out(dataset, models, retry, out_path=out, max_workers=2, resume=True)
    assert retry.calls == [(dataset.name, *broken)]
    assert final["error_rate_by_model"] == {"weak": 0.0, "strong": 0.0}


def test_cli_canary(capsys):
    assert cli.main(["canary", "--isolation", "jail"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] and PROBES <= set(report["probes"]) and all(report["probes"].values())


def test_cli_isolated_mock_run_and_static_fork(dataset, tmp_path, capsys):
    source = tmp_path / "rsi"
    fork = tmp_path / "static"
    common = [
        "run", "--dataset", str(dataset), "--backend", "isolated", "--isolation", "jail",
        "--mock", "--seed-workers", "2", "--workers", "2", "--candidates-per-seed", "1",
    ]
    assert cli.main([*common, "--outdir", str(source), "--generations", "1"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert original["isolation_mode"] == "jail"
    assert original["by_generation"]["g1"]["gate_yield"] == 1.0
    assert cli.main([
        *common, "--outdir", str(fork), "--generations", "2", "--arm", "static",
        "--fork-from", f"{source}@g1",
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["by_generation"]["g2"]["gate_yield"] == 1.0
    assert (source / "g1_eval.json").read_bytes() == (fork / "g1_eval.json").read_bytes()


def test_cli_heldout_and_resume(dataset, tmp_path, monkeypatch, capsys):
    calls = []

    def call_frontier(model, prompt, *, effort, timeout):
        calls.append((model, effort))
        return '{"action":"finish","files":{"answer.sql":"SELECT 42"}}', ""

    monkeypatch.setattr(frontier_eval, "call_frontier_text", call_frontier)
    out = tmp_path / "g0_held_out.json"
    model = "codex/gpt-6.2-sol"
    args = [
        "heldout", "--dataset", str(dataset), "--models", model, "--out", str(out),
        "--backend", "isolated", "--isolation", "jail", "--arm", "eval", "--workers", "2",
        "--frontier-effort", "high",
    ]
    assert cli.main(args) == 0
    assert calls == [(model, "high"), (model, "high")]
    assert json.loads(capsys.readouterr().out) == read_json(out)
    assert read_json(out)["pass_rate_by_model"] == {model: 0.0}
    assert read_json(out)["error_rate_by_model"] == {model: 0.0}
    assert cli.main([*args, "--resume"]) == 0
    assert len(calls) == 2


def test_cli_heldout_refuses_local_backend(dataset, tmp_path, monkeypatch):
    monkeypatch.setattr(frontier_eval, "call_frontier_text",
                        lambda *a, **k: pytest.fail("no model may run on the host"))
    out = tmp_path / "g0_held_out.json"
    with pytest.raises(SystemExit, match="requires `--backend isolated`"):
        cli.main(["heldout", "--dataset", str(dataset), "--models", "codex/gpt-6.2-sol",
                  "--out", str(out), "--backend", "local"])
    assert not out.exists()


def test_cli_non_mock_isolated_run_wires_flags(dataset, tmp_path, monkeypatch):
    class Client:
        def complete(self, *args, **kwargs):
            pytest.fail("Unexpected model call")

    def capture(**kwargs):
        seen.update(kwargs)
        return {}

    seen = {}
    monkeypatch.setattr(llm_client, "LLMClient", Client)
    monkeypatch.setattr(cli, "run_evolution", capture)
    assert cli.main([
        "run", "--dataset", str(dataset), "--outdir", str(tmp_path / "run"),
        "--backend", "isolated", "--isolation", "jail", "--weak-models", "weak",
        "--strong-models", "strong", "--held-out-models", "heldout", "--workers", "2",
        "--seed-workers", "3", "--max-tokens-budget", "100", "--max-turns", "5",
        "--frontier-effort", "high", "--g0-eval-from", str(tmp_path / "reference"),
    ]) == 0
    assert seen["backend"].isolation == "jail"
    runner = seen["agent_runner"]
    assert runner.sandbox is seen["backend"] and runner.llm_client is seen["llm_client"]
    assert runner.frontier_effort == "high" and runner.default_max_turns == 5
    assert set(runner.max_turns_by_domain.values()) == {5}
    assert all(model.agent == "llm" for model in [*seen["ladder"], *seen["held_out_ladder"]])
    config = seen["config"]
    assert (config.ladder_workers, config.seed_workers, config.circuit_max_tokens) == (2, 3, 100)
    assert config.circuit_breaker and config.g0_eval_from == tmp_path / "reference"


def test_cli_prepare_seeds(tmp_path, monkeypatch):
    source = tmp_path / "external"
    out = tmp_path / "prepared"
    seeds = BirdSQLAdapter().build_starter_seeds()

    class Adapter:
        def load_external_seeds(self, source_path, limit):
            assert source_path == source and limit == 1
            return seeds[:limit]

    def get_adapter(domain):
        assert domain == "bird_sql"
        return Adapter()

    monkeypatch.setattr(cli, "get_adapter", get_adapter)
    assert cli.main([
        "prepare-seeds", "--domain", "bird_sql", "--source", str(source),
        "--out", str(out), "--limit", "1",
    ]) == 0
    assert [task.task_id for task in discover_tasks(out)] == [seeds[0].task_id]
    assert len(read_json(out / "rsi_dataset.json")["tasks"]) == 1
    assert set(read_json(out / "playbook_g0.json")["domains"]) == {"bird_sql"}
