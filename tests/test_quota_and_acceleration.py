"""Offline regression checks for isolated Claude quota stops and ladder pruning."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
from threading import Barrier, Event, Semaphore, Thread
from types import SimpleNamespace

import pytest

from rsi_harbor import cli, engine
from rsi_harbor.adapters.bird_sql import BirdSQLAdapter
from rsi_harbor.engine import (
    DeterministicMockEvolver,
    EngineConfig,
    LadderModel,
    evaluate_candidate_on_ladder,
    evaluate_held_out,
    run_evolution,
)
from rsi_harbor.gate import HarborGateReport
from rsi_harbor.runtime import TrialResult
from rsi_harbor.task_format import discover_tasks, materialize_task
from src import frontier_eval, llm_client
from src.llm_client import ClaudeQuotaExhausted, Completion, LLMClient


CLAUDE = "claude/claude-opus-5-5"
CLAUDE_EVOLVER = "claude-evolver/claude-opus-5-5"
CODEX = "codex/gpt-6.2-sol"
QUOTA_ERROR = f"{frontier_eval.CLAUDE_QUOTA_PREFIX} usage limit reached"
LADDER = [LadderModel("weak", "weak"), LadderModel("strong", "strong")]


class TrialBackend:
    name = "test"

    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def run_trial(self, task_dir, agent, model, agent_runner=None):
        self.calls.append((task_dir.parent.name, task_dir.name, model))
        passed, error = self.outcome(task_dir, model)
        return TrialResult(
            task_dir.name, agent, model, self.name, float(passed), passed, 0.0, int(bool(error)),
            error=bool(error), error_reason=error,
        )


@pytest.fixture(autouse=True)
def quota_state(monkeypatch):
    frontier_eval.reset_claude_quota_state()
    monkeypatch.setattr(frontier_eval, "_CLAUDE_QUOTA_BACKOFFS", (0, 0))
    yield
    frontier_eval.reset_claude_quota_state()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_client, "_pai_settings", lambda path: ("https://example.invalid", "test"))
    monkeypatch.setattr(llm_client.requests, "post", lambda *args, **kwargs: pytest.fail("Unexpected HTTP request"))
    return LLMClient(tmp_path / "missing.env")


@pytest.fixture
def dataset(tmp_path):
    root = tmp_path / "seeds"
    for spec in BirdSQLAdapter().build_starter_seeds():
        materialize_task(spec, root)
    return root


@pytest.fixture
def passing_gate(monkeypatch):
    monkeypatch.setattr(
        engine, "run_coupled_gate",
        lambda *args, **kwargs: HarborGateReport(True, "coupled", "", "", {}),
    )


def read_json(path):
    return json.loads(path.read_text())


@pytest.mark.parametrize("signal", [
    "HTTP 429", "RATE LIMIT", "Rate_Limit_Error", "Usage Limit reached", "quota exceeded",
    "Credit balance too low", "Credit exhausted", "out of extra usage", "limit reached",
    "You've HIT YOUR LIMIT", "Too Many Requests", "insufficient_quota", "overloaded_error",
])
def test_quota_signals(signal):
    assert frontier_eval.is_claude_quota_error(signal)


@pytest.mark.parametrize("message", ["auth failed", "timed out", "exit 1: invalid model", "id=14290"])
def test_non_quota_errors(message):
    assert not frontier_eval.is_claude_quota_error(message)


@pytest.mark.parametrize("caller", [frontier_eval._call_claude, frontier_eval._call_claude_evolver])
@pytest.mark.parametrize("returncode,diagnostic", [
    (0, "API Error: 429 Usage Limit"), (0, "Usage Limit reached"), (1, "HTTP 429"),
])
def test_claude_quota_retries_twice_and_fast_fails(caller, returncode, diagnostic, monkeypatch):
    calls = []
    sleeps = []

    def fake_cli(cmd, **kwargs):
        calls.append((cmd[0], kwargs["cwd"]))
        return subprocess.CompletedProcess(cmd, returncode, stdout=diagnostic, stderr="")

    monkeypatch.setattr(frontier_eval, "_run_cli", fake_cli)
    monkeypatch.setattr(frontier_eval, "sleep", sleeps.append)
    reply, error = caller("test", "opus")
    assert reply == "" and error.startswith(frontier_eval.CLAUDE_QUOTA_PREFIX)
    stopped, reason = frontier_eval.is_claude_quota_stopped()
    assert stopped and diagnostic in reason
    # 3 native claude attempts + 1 agy fallback attempt, then fast-fail on both exhausted.
    assert [prog for prog, _ in calls] == ["claude", "claude", "claude", "agy"]
    assert len({cwd for _, cwd in calls}) == 4 and sleeps == [0, 0]
    assert frontier_eval._call_claude("test", "opus") == ("", error)
    assert frontier_eval._call_claude_evolver("test", "opus") == ("", error)
    assert len(calls) == 4


@pytest.mark.parametrize("caller", [frontier_eval._call_claude, frontier_eval._call_claude_evolver])
def test_claude_quota_falls_back_to_agy_claude(caller, monkeypatch):
    cmds = []

    def fake_cli(cmd, **kwargs):
        cmds.append(cmd)
        if cmd[0] == "claude":
            return subprocess.CompletedProcess(cmd, 1, stdout="HTTP 429 Usage Limit reached", stderr="")
        assert cmd[0] == "agy"
        assert "--model" in cmd and frontier_eval.CLAUDE_AGY_FALLBACK_MODEL in cmd
        assert "--sandbox" in cmd and "--disable-slash-commands" in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="fallback-ok", stderr="")

    monkeypatch.setattr(frontier_eval, "_run_cli", fake_cli)
    monkeypatch.setattr(frontier_eval, "sleep", lambda _: None)

    reply, error = caller("test", "claude-opus-5-5")
    assert (reply, error) == ("fallback-ok", "")
    assert frontier_eval.get_last_provider_fallback() == frontier_eval.CLAUDE_AGY_FALLBACK_LABEL
    assert frontier_eval.is_native_claude_quota_stopped()[0]
    assert not frontier_eval.is_claude_quota_stopped()[0]
    assert [c[0] for c in cmds] == ["claude", "claude", "claude", "agy"]

    # Subsequent calls skip native claude and go straight to agy fallback.
    reply2, error2 = caller("test2", "claude-opus-5-5")
    assert (reply2, error2) == ("fallback-ok", "")
    assert frontier_eval.get_last_provider_fallback() == frontier_eval.CLAUDE_AGY_FALLBACK_LABEL
    assert [c[0] for c in cmds] == ["claude", "claude", "claude", "agy", "agy"]


def test_claude_recovers_after_transient_error(monkeypatch):
    replies = iter([
        subprocess.CompletedProcess([], 1, stdout="HTTP 429", stderr="Request failed"),
        subprocess.CompletedProcess([], 0, stdout="429", stderr=""),
    ])
    monkeypatch.setattr(frontier_eval, "_run_cli", lambda *args, **kwargs: next(replies))
    assert frontier_eval._call_claude("test", "opus") == ("429", "")
    assert frontier_eval.is_claude_quota_stopped() == (False, "")


def test_claude_evolver_fallback_quota_is_preserved_after_native_error(client, monkeypatch):
    monkeypatch.setattr(frontier_eval, "_CLAUDE_TRANSIENT_BACKOFFS", ())
    monkeypatch.setattr(frontier_eval, "_log_claude_failure", lambda *args: None)

    def fake_cli(cmd, **kwargs):
        error = "usage limit reached" if cmd[0] == "agy" else "transport failed"
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=error)

    monkeypatch.setattr(frontier_eval, "_run_cli", fake_cli)
    with pytest.raises(ClaudeQuotaExhausted, match=r"claude_quota_exhausted: .*usage limit reached"):
        client.complete(CLAUDE_EVOLVER, [], json_mode=True)


def test_cli_quota_error_stays_out_of_pai_and_codex(client, monkeypatch):
    frontier_eval.mark_claude_quota_stopped("usage limit reached")
    monkeypatch.setattr(frontier_eval, "_run_cli", lambda *args, **kwargs: pytest.fail("Unexpected CLI process"))
    with pytest.raises(ClaudeQuotaExhausted, match=QUOTA_ERROR):
        client.complete(CLAUDE_EVOLVER, [])

    monkeypatch.setattr(frontier_eval, "_call_codex_evolver", lambda *args, **kwargs: ("codex", ""))
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: Completion("pai", "", "stop"))
    assert client.complete("codex-evolver/gpt-6.2-sol", []).content == "codex"
    assert client.complete("deepseek-v4-pro", []).content == "pai"
    assert client.recent_pai_error_rate() == (1, 0.0)
    assert client.model_error_rate(CLAUDE_EVOLVER) == (1, 1, 1.0)


@pytest.mark.parametrize("via_agy", [False, True])
def test_claude_evolver_recovers_interactive_world_json(client, monkeypatch, tmp_path, via_agy):
    from rsi_harbor.adapters.interactive_world import InteractiveWorldAdapter
    from rsi_harbor.playbook import build_default_playbook

    spec = InteractiveWorldAdapter().build_starter_seeds()[0]
    parent_path = materialize_task(spec, tmp_path)
    parent = discover_tasks(tmp_path)[0]
    playbook = build_default_playbook([parent.domain])
    operator = playbook.domains[parent.domain].operators[0]
    response = {
        "instruction": spec.instruction,
        "solve_script": spec.solve_script,
        "test_script": spec.test_script,
        "decoys": spec.decoys,
    }
    if via_agy:
        frontier_eval.mark_native_claude_quota_stopped("usage limit reached")

    def fake_cli(cmd, *, cwd, **kwargs):
        assert cmd[0] == ("agy" if via_agy else "claude")
        assert "evolver_result.json" in (cmd[-1] if via_agy else kwargs["stdin_text"])
        assert (Path(cwd) / "parent_test.sh").is_file()
        (Path(cwd) / "evolver_result.json").write_text(json.dumps(response))
        return subprocess.CompletedProcess(cmd, 0, stdout="Created and verified the task.", stderr="")

    monkeypatch.setattr(frontier_eval, "_run_cli", fake_cli)
    evolver = engine.LLMEvolver(client, CLAUDE_EVOLVER)
    result = evolver.evolve(parent, operator, playbook, 2, "rsi", 1)
    assert result.parent_id == parent_path.name
    assert result.solve_script == spec.solve_script
    response.pop("test_script")
    with pytest.raises(ValueError, match="test_script"):
        evolver.evolve(parent, operator, playbook, 2, "rsi", 1)


def test_claude_and_codex_have_independent_evolver_capacity(client, monkeypatch):
    exhausted = Semaphore(0)
    monkeypatch.setattr(llm_client, "_CLAUDE_EVOLVER_CLI_SEMAPHORE", exhausted)
    monkeypatch.setattr(frontier_eval, "_call_codex_evolver", lambda *args, **kwargs: ("codex", ""))
    finished = Event()

    def evaluate():
        if client.complete("codex-evolver/gpt-6.2-sol", []).content == "codex":
            finished.set()

    worker = Thread(target=evaluate, daemon=True)
    worker.start()
    try:
        assert finished.wait(timeout=2)
    finally:
        exhausted.release()
        worker.join(timeout=2)


def test_candidate_quota_stop_preserves_telemetry_and_checkpoints(
    dataset, tmp_path, passing_gate, client, monkeypatch,
):
    out = tmp_path / "run"
    monkeypatch.setattr(frontier_eval, "_call_claude_evolver", lambda *args, **kwargs: ("", QUOTA_ERROR))

    class QuotaEvolver(DeterministicMockEvolver):
        def evolve(self, **kwargs):
            if kwargs["generation"] == kwargs["candidate_idx"] == 2:
                client.complete(CLAUDE_EVOLVER, [])
            return super().evolve(**kwargs)

    backend = TrialBackend(lambda path, model: (model == "strong", ""))
    config = EngineConfig(arm="static", generations=2, candidates_per_seed=2, adaptive_candidates=False)
    summary = run_evolution(dataset, out, backend, QuotaEvolver(), LADDER, config, llm_client=client)
    assert summary == read_json(out / "summary.json")
    assert summary["status"] == "quota_stopped"
    assert summary["quota_stopped_provider"] == "claude"
    assert summary["quota_stopped_reason"] == QUOTA_ERROR
    assert summary["usage"]["by_model"][CLAUDE_EVOLVER]["requests"] == 1
    assert read_json(out / "quota_stopped.json") == {
        "provider": "claude", "status": "quota_stopped", "reason": QUOTA_ERROR, "generation": 2,
    }
    assert (out / "g0_eval.json").is_file()
    assert not (out / "g2_eval.json").exists()
    g1_before = (out / "g1_eval.json").read_bytes()
    telemetry = [json.loads(line) for line in (out / "telemetry.jsonl").read_text().splitlines()]
    assert [row["generation"] for row in telemetry] == [1, 1, 1, 1, 2]
    assert client.model_error_rate(CLAUDE_EVOLVER) == (1, 1, 1.0)

    backend.calls.clear()
    resumed = run_evolution(
        dataset, out, backend, DeterministicMockEvolver(), LADDER, replace(config, resume=True),
    )
    assert "g2" in resumed["by_generation"]
    assert all(stage == "g2_candidates" for stage, _, _ in backend.calls)
    assert (out / "g1_eval.json").read_bytes() == g1_before
    assert not (out / "quota_stopped.json").exists()


def test_meta_quota_stop_resumes_from_completed_ladder(dataset, tmp_path, passing_gate):
    out = tmp_path / "run"
    config = EngineConfig(generations=1, candidates_per_seed=1, seed_workers=2)
    backend = TrialBackend(lambda path, model: (model == "strong", ""))

    def stop(*args):
        raise ClaudeQuotaExhausted(QUOTA_ERROR)

    summary = run_evolution(
        dataset, out, backend, DeterministicMockEvolver(), LADDER, config,
        meta_evolver=SimpleNamespace(update_playbook=stop),
    )
    assert summary["status"] == "quota_stopped" and "g1" in summary["by_generation"]
    checkpoint = read_json(out / "g1_eval.json")
    assert checkpoint["meta_pending"]
    telemetry_before = (out / "telemetry.jsonl").read_bytes()
    backend.calls.clear()

    resumed = run_evolution(
        dataset, out, backend, DeterministicMockEvolver(), LADDER, replace(config, resume=True),
    )
    assert resumed["by_generation"] == summary["by_generation"]
    assert backend.calls == []
    assert (out / "playbooks" / "playbook_g1.json").is_file()
    assert (out / "telemetry.jsonl").read_bytes() == telemetry_before
    assert "meta_pending" not in read_json(out / "g1_eval.json")


@pytest.mark.parametrize("pre_stopped", [False, True])
def test_held_out_quota_skips_only_claude(dataset, tmp_path, pre_stopped):
    models = [LadderModel(model, "held_out") for model in (CLAUDE, CODEX, "deepseek-v4-pro")]
    tasks = discover_tasks(dataset)
    out = tmp_path / "heldout.json"
    second_codex_finished = Event()

    def outcome(path, model):
        if model == CLAUDE:
            return False, f"agent runner failed: {QUOTA_ERROR}"
        if model == CODEX:
            if path.name == tasks[0].task_id:
                assert second_codex_finished.wait(timeout=5)
            else:
                second_codex_finished.set()
        return True, ""

    backend = TrialBackend(outcome)
    if pre_stopped:
        frontier_eval.mark_claude_quota_stopped("usage limit reached")
    payload = evaluate_held_out(dataset, models, backend, out_path=out, max_workers=2)
    assert payload == read_json(out)
    assert payload["quota_stopped_models"] == {CLAUDE: QUOTA_ERROR}
    assert [model for _, _, model in backend.calls].count(CLAUDE) == int(not pre_stopped)
    assert payload["pass_rate_by_model"] == {CLAUDE: None, CODEX: 1.0, "deepseek-v4-pro": 1.0}
    assert len(payload["tasks"]) == len(tasks)
    for task in payload["tasks"]:
        claude, codex, pai = task["evals"]
        assert claude["quota_stopped"] and claude["error"] and QUOTA_ERROR in claude["error_reason"]
        assert codex["passed"] and pai["passed"]

    frontier_eval.reset_claude_quota_state()
    retry = TrialBackend(lambda path, model: (True, ""))
    resumed = evaluate_held_out(dataset, models, retry, out_path=out, max_workers=2, resume=True)
    assert resumed["quota_stopped_models"] == {}
    assert sorted(retry.calls) == sorted((dataset.name, task.task_id, CLAUDE) for task in tasks)
    assert set(resumed["pass_rate_by_model"].values()) == {1.0}


@pytest.mark.parametrize("outcome,pruning,expected", [
    ((False, ""), True, ["strong"]),
    ((True, ""), True, ["strong", "weak"]),
    ((False, "timeout"), True, ["strong", "weak"]),
    ((False, ""), False, ["weak", "strong"]),
])
def test_candidate_pruning_requires_clean_strong_failures(tmp_path, outcome, pruning, expected):
    backend = TrialBackend(lambda path, model: outcome if model == "strong" else (False, ""))
    rows = evaluate_candidate_on_ladder(tmp_path, LADDER, backend, strong_first_pruning=pruning)
    assert [model for _, _, model in backend.calls] == expected
    assert [row["model"] for row in rows] == (["strong"] if len(expected) == 1 else ["weak", "strong"])


def test_strong_models_run_in_parallel_before_weak(tmp_path):
    strong_done = Barrier(2, timeout=5)

    def outcome(path, model):
        if model != "weak":
            strong_done.wait()
        return model == "strong", ""

    backend = TrialBackend(outcome)
    ladder = [*LADDER, LadderModel("strong2", "strong")]
    rows = evaluate_candidate_on_ladder(tmp_path, ladder, backend, max_workers=2)
    assert [model for _, _, model in backend.calls][-1] == "weak"
    assert [row["model"] for row in rows] == ["weak", "strong", "strong2"]


@pytest.mark.parametrize("has_solved_candidate", [False, True])
def test_pruned_candidates_never_enter_selection(dataset, tmp_path, passing_gate, has_solved_candidate):
    def outcome(task_dir, model):
        candidate_solved = has_solved_candidate and task_dir.name.endswith("_c2")
        return model == "strong" and (task_dir.parent.name != "g1_candidates" or candidate_solved), ""

    backend = TrialBackend(outcome)
    out = tmp_path / "run"
    config = EngineConfig(arm="static", generations=1, candidates_per_seed=2, adaptive_candidates=False)
    run_evolution(dataset, out, backend, DeterministicMockEvolver(), LADDER, config)
    selected = read_json(out / "g1_eval.json")["tasks"]
    for task in selected:
        assert task["fallback"] is not has_solved_candidate
        assert [row["model"] for row in task["evals"]] == ["weak", "strong"]
        assert task["metrics"]["p_strong"] == 1

    telemetry = [json.loads(line) for line in (out / "telemetry.jsonl").read_text().splitlines()]
    pruned = [row for row in telemetry if row["weak_pruned"]]
    assert len(pruned) == len(selected) * (1 if has_solved_candidate else 2)
    assert all(row["metrics"]["fitness"] == 0 for row in pruned)
    assert all(
        not task_id.endswith("_c1")
        for stage, task_id, model in backend.calls
        if stage == "g1_candidates" and model == "weak"
    )
    if has_solved_candidate:
        full_out = tmp_path / "unpruned"
        run_evolution(
            dataset, full_out, TrialBackend(outcome), DeterministicMockEvolver(), LADDER,
            replace(config, strong_first_pruning=False),
        )
        assert read_json(full_out / "g1_eval.json")["tasks"] == selected


def test_cli_disables_pruning(dataset, tmp_path, monkeypatch):
    def capture(**kwargs):
        assert kwargs["config"].strong_first_pruning is False
        return {}

    monkeypatch.setattr(cli, "run_evolution", capture)
    assert cli.main([
        "run", "--dataset", str(dataset), "--out", str(tmp_path / "run"), "--mock",
        "--no-strong-first-pruning",
    ]) == 0


def test_claude_weekly_limit_detected_and_sign_in_warning_not_masking():
    import subprocess as _sp
    from src import frontier_eval as fe

    warn = ("Warning: this sign-in can end at any time from now until 2026-12-08. Renewing it does not "
            "move that date. Run claude auth login now, or use claude setup-token for unattended jobs.")
    proc = _sp.CompletedProcess(["claude"], 1, stdout="You've hit your weekly limit · resets 11pm (America/Chicago)\n",
                                stderr=warn + "\n")
    is_quota, detail = fe._extract_quota_error(proc)
    assert is_quota and "weekly limit" in detail
    assert not fe.is_claude_quota_error(warn)
    other = _sp.CompletedProcess(["claude"], 1, stdout="API Error: 500 internal\n", stderr=warn + "\n")
    assert fe._last_err_line(other) == "API Error: 500 internal"


def test_frontier_break_cap_prevents_all_zero_collapse():
    from rsi_harbor.engine import _frontier_break_cap

    assert _frontier_break_cap(6, 0.0) == 0
    assert _frontier_break_cap(6, 0.35) == 2
    assert _frontier_break_cap(6, 0.50) == 3
    assert _frontier_break_cap(6, 0.99) == 5  # never allows 6/6 all-zero when frac < 1.0
    assert _frontier_break_cap(2, 0.35) == 1  # leaves at least 1 strong-solvable
    assert _frontier_break_cap(1, 0.35) == 0
    assert _frontier_break_cap(10, 0.35) == 3


def test_frontier_break_admits_capped_breakers_and_blocks_collapse(tmp_path, passing_gate):
    from rsi_harbor.adapters import get_adapter
    from rsi_harbor.task_format import materialize_task, write_dataset_inventory

    ds = tmp_path / "ds6"
    ds.mkdir()
    adapter = get_adapter("bird_sql")
    base_specs = adapter.build_starter_seeds()
    dirs = []
    for idx in range(6):
        src = base_specs[idx % len(base_specs)]
        spec = replace(src, task_id=f"seed_{idx:02d}_g0", seed_id=f"seed_{idx:02d}")
        dirs.append(materialize_task(spec, ds, overwrite=True))
    write_dataset_inventory(ds, "ds6", dirs)

    # Every candidate stumps BOTH strong and weak; G0 parents remain strong-solvable.
    def outcome(path: Path, model: str) -> tuple[bool, str]:
        if path.parent.name == "g1_candidates":
            return False, ""
        return (model == "strong"), ""

    out = tmp_path / "run_fb"
    cfg = EngineConfig(
        arm="static",
        generations=1,
        candidates_per_seed=1,
        adaptive_candidates=False,
        frontier_break=True,
        frontier_break_max_fraction=0.35,
    )
    summary = run_evolution(ds, out, TrialBackend(outcome), DeterministicMockEvolver(), LADDER, cfg)
    g1 = read_json(out / "g1_eval.json")
    fb_tasks = [t for t in g1["tasks"] if t.get("frontier_break")]
    non_fb_tasks = [t for t in g1["tasks"] if not t.get("frontier_break")]
    assert len(fb_tasks) == 2  # floor(6 * 0.35) = 2 admitted
    assert len(non_fb_tasks) == 4  # 4/6 remain strong-solvable (no all-zero collapse)
    assert all(t["metrics"]["p_strong"] == 0.0 and t["metrics"]["p_weak"] == 0.0 for t in fb_tasks)
    assert all(t["metrics"]["p_strong"] == 1.0 for t in non_fb_tasks)
    assert summary["by_generation"]["g1"]["frontier_break_count"] == 2
    assert summary["by_generation"]["g1"]["frontier_break_rate"] == round(2 / 6, 4)


def test_frontier_break_prefers_clean_split_and_rejects_inverted(dataset, tmp_path, passing_gate):
    # Candidate 1 is a clean split (strong=1, weak=0); candidate 2 is frontier-break (strong=0, weak=0).
    # Clean split (~0.68) must still win over frontier-breaker (~0.60).
    def outcome_split_wins(path: Path, model: str) -> tuple[bool, str]:
        if path.parent.name == "g1_candidates" and path.name.endswith("_c1"):
            return (model == "strong"), ""
        if path.parent.name == "g1_candidates" and path.name.endswith("_c2"):
            return False, ""
        return True, ""

    out1 = tmp_path / "run_split"
    cfg = EngineConfig(
        arm="static", generations=1, candidates_per_seed=2, adaptive_candidates=False,
        frontier_break=True, frontier_break_max_fraction=0.5,
    )
    run_evolution(dataset, out1, TrialBackend(outcome_split_wins), DeterministicMockEvolver(), LADDER, cfg)
    g1 = read_json(out1 / "g1_eval.json")["tasks"]
    assert all(not t.get("frontier_break") and t["metrics"]["p_strong"] == 1.0 for t in g1)

    # Inverted candidate (weak=1, strong=0) must NEVER be tagged as a frontier-breaker.
    def outcome_inverted(path: Path, model: str) -> tuple[bool, str]:
        if path.parent.name == "g1_candidates":
            return (model == "weak"), ""
        return (model == "strong"), ""

    out2 = tmp_path / "run_inv"
    run_evolution(dataset, out2, TrialBackend(outcome_inverted), DeterministicMockEvolver(), LADDER, cfg)
    telemetry = [json.loads(line) for line in (out2 / "telemetry.jsonl").read_text().splitlines()]
    assert all(not row["frontier_break_candidate"] for row in telemetry)


def test_cli_enables_frontier_break(dataset, tmp_path, monkeypatch):
    def capture(**kwargs):
        assert kwargs["config"].frontier_break is True
        assert kwargs["config"].frontier_break_max_fraction == 0.4
        return {}

    monkeypatch.setattr(cli, "run_evolution", capture)
    assert cli.main([
        "run", "--dataset", str(dataset), "--out", str(tmp_path / "run"), "--mock",
        "--frontier-break", "--frontier-break-max-fraction", "0.4",
    ]) == 0
