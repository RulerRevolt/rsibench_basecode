"""Offline integration tests for the interactive reasoning adapters."""

import ast
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from rsi_harbor.adapters import ADAPTER_REGISTRY, get_adapter
from rsi_harbor.adapters.arc_agi2 import ArcAgi2Adapter
from rsi_harbor.adapters.interactive_world import InteractiveWorldAdapter, _extract_bundle
from rsi_harbor.adapters.reasoning_gym_adapter import ReasoningGymAdapter
from rsi_harbor.engine import DeterministicMockEvolver, EngineConfig, LadderModel, run_evolution
from rsi_harbor.gate import run_coupled_gate
from rsi_harbor.runtime import AgentTaskView, LocalSandboxBackend
from rsi_harbor.sandbox import IsolatedSandboxBackend
from rsi_harbor.task_format import discover_tasks, load_task_dir, materialize_task
from rsi_harbor.tool_loop import ToolLoopAgentRunner


ROOT = Path(__file__).resolve().parents[1]
ARC_RAW = ROOT / "data" / "interactive_pools" / "arc_agi2_raw"
ADAPTERS = {
    "arc_agi2": ArcAgi2Adapter,
    "interactive_world": InteractiveWorldAdapter,
    "reasoning_gym": ReasoningGymAdapter,
}
G0_CHECKS = {
    "schema_structure": True,
    "static_anti_cheat": True,
    "oracle_pass": True,
    "nop_reject": True,
    "decoy_reject": True,
    "parent_reject": None,
    "determinism_recheck": True,
}


@pytest.fixture(params=ADAPTERS)
def domain(request):
    return request.param


@pytest.fixture(scope="module")
def starters():
    return {domain: adapter().build_starter_seeds() for domain, adapter in ADAPTERS.items()}


@pytest.fixture(scope="module")
def isolated():
    backend = IsolatedSandboxBackend(isolation="auto")
    report = backend.run_isolation_canary()
    assert report["passed"], report
    return backend


@pytest.fixture(scope="module")
def arc_pool():
    if not ARC_RAW.exists():
        pytest.skip(f"Offline ARC-AGI-2 data is absent: {ARC_RAW}")
    return ArcAgi2Adapter().load_external_seeds(ARC_RAW, limit=12)


def _assert_reward_files(logs, expected):
    assert float((logs / "reward.txt").read_text(encoding="utf-8")) == expected
    assert json.loads((logs / "reward.json").read_text(encoding="utf-8"))["reward"] == expected


def _check_gate(spec, tasks, backend):
    directory = materialize_task(spec, tasks)
    report = run_coupled_gate(directory, backend)
    assert report.passed, (spec.task_id, backend.name, report.failed_stage, report.details, report.trials)
    assert report.checks == G0_CHECKS
    expected = {"oracle_1": 1.0, "oracle_2": 1.0, "nop": 0.0}
    expected.update({f"decoy:{name}": 0.0 for name in spec.normalized_decoys()})
    assert {name: trial["reward"] for name, trial in report.trials.items()} == expected
    return directory


def test_registry_and_starter_metadata(domain, starters):
    adapter = get_adapter(domain)
    assert adapter is ADAPTER_REGISTRY[domain]
    assert isinstance(adapter, ADAPTERS[domain])
    assert adapter.domain == domain
    assert len(adapter.default_operators()) >= 4
    assert adapter.default_difficulty_guidance().strip()
    assert len(starters[domain]) == 2
    assert len({spec.seed_id for spec in starters[domain]}) == 2
    assert all(spec.domain == domain and spec.generation == 0 for spec in starters[domain])


def test_starters_pass_both_backends(domain, starters, isolated, tmp_path, monkeypatch):
    for backend in (LocalSandboxBackend(), isolated):
        read_reward = backend._read_reward

        def require_both_files(logs):
            reward, metadata, error = read_reward(logs)
            assert not error, error
            _assert_reward_files(logs, reward)
            return reward, metadata, error

        with monkeypatch.context() as patch:
            patch.setattr(backend, "_read_reward", require_both_files)
            for spec in starters[domain]:
                _check_gate(spec, tmp_path / backend.name, backend)


def _check_pool(seeds, domain, tasks, isolated):
    assert len(seeds) == len({spec.seed_id for spec in seeds}) == 12
    assert all(spec.domain == domain and spec.generation == 0 for spec in seeds)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(lambda spec: _check_gate(spec, tasks, isolated), seeds))


def test_curated_arc_pool_passes_isolated_gate(arc_pool, isolated, tmp_path):
    assert all(spec.extra_metadata["oracle_kind"] == "programmatic" for spec in arc_pool)
    assert all(spec.extra_metadata["perturbed_test_count"] >= 2 for spec in arc_pool)
    _check_pool(arc_pool, "arc_agi2", tmp_path, isolated)


def test_curated_world_pool_passes_isolated_gate_without_rule_leaks(isolated, tmp_path):
    seeds = InteractiveWorldAdapter().build_pool_seeds(limit=12)
    for directory in _check_pool(seeds, "interactive_world", tmp_path, isolated):
        task = load_task_dir(directory)
        assert re.fullmatch(r"interactive_world_\d{2}_g0", task.task_id)
        meta = task.rsi_meta["extra_metadata"]
        bundle = _extract_bundle(task.test_script_path.read_text(encoding="utf-8"))
        assert bundle is not None
        instruction = (directory / "instruction.md").read_text(encoding="utf-8")
        public_text = re.sub(r"[-_\s]+", " ", f"{task.task_id}\n{instruction}".casefold())
        for label in [meta["world_name"], *meta["mechanics"], *bundle["rules"]]:
            name = re.sub(r"[-_\s]+", " ", label.casefold())
            assert not re.search(rf"\b{re.escape(name)}\b", public_text), (task.task_id, label)


def test_curated_reasoning_gym_pool_passes_isolated_gate(isolated, tmp_path):
    seeds = ReasoningGymAdapter().build_pool_seeds(limit=12)
    for directory in _check_pool(seeds, "reasoning_gym", tmp_path, isolated):
        path = directory / "environment" / "workspace" / "problem.json"
        problem = json.loads(path.read_text(encoding="utf-8"))
        assert problem.keys() == {"dataset_name", "dataset_config", "examples", "public_test"}
        assert problem["public_test"].keys() == {"question"}
        assert len(problem["examples"]) == 2
        assert all(example.keys() == {"question", "answer"} for example in problem["examples"])
        assert not re.search(r'"(?:metadata|solution)"\s*:', path.read_text(encoding="utf-8"))


def test_verifier_ignores_workspace_modules(domain, starters, tmp_path):
    spec = starters[domain][0]
    workspace_files = dict(spec.workspace_files)
    for name in ("json", "pathlib", "os", "zlib", "reasoning_gym"):
        workspace_files[f"{name}.py"] = 'raise RuntimeError("hijacked")\n'
    task = load_task_dir(materialize_task(replace(spec, workspace_files=workspace_files), tmp_path))
    env = {
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "PYTHONPATH": str(task.workspace_dir),
        "WORKSPACE_DIR": str(task.workspace_dir),
        "TESTS_DIR": str(task.test_script_path.parent),
    }
    for agent, expected in (("nop", 0.0), ("oracle", 1.0)):
        logs = tmp_path / agent
        if agent == "oracle":
            subprocess.run(["bash", str(task.solve_script_path)], cwd=task.workspace_dir,
                           env=env, check=True, capture_output=True, text=True, timeout=15)
        verified = subprocess.run(
            ["bash", str(task.test_script_path)], cwd=task.workspace_dir,
            env={**env, "VERIFIER_LOG_DIR": str(logs)}, capture_output=True, text=True, timeout=30,
        )
        assert verified.returncode == 0, (verified.stdout, verified.stderr)
        _assert_reward_files(logs, expected)


def _with_verifier_cases(spec, variable, cases):
    script, count = re.subn(rf"^{variable} = .+$", lambda _: f"{variable} = {cases!r}",
                            spec.test_script, flags=re.MULTILINE)
    assert count == 1
    return replace(spec, test_script=script)


def _check_script_trial(backend, task_dir, script, expected):
    trial = backend.run_trial(task_dir, agent=f"script:{script}")
    assert not trial.error and trial.exit_code == 0, trial.to_dict()
    assert trial.reward == expected, trial.to_dict()
    return trial


def test_arc_rejects_training_and_official_pair_lookup(arc_pool, isolated, tmp_path):
    spec = arc_pool[0]
    filename = f"{spec.extra_metadata['source_task_id']}.json"
    split = spec.extra_metadata["split"]
    source = next(path / filename for path in (ARC_RAW / "data" / split, ARC_RAW / split, ARC_RAW)
                  if (path / filename).is_file())
    raw = json.loads(source.read_text(encoding="utf-8"))
    train = [(pair["input"], pair["output"]) for pair in raw["train"]]
    official = train + [(pair["input"], pair["output"]) for pair in raw["test"]]
    full = materialize_task(spec, tmp_path / "full")
    memorize_train = full / "decoys" / "decoy_02_memorize_train.sh"
    lookup = tmp_path / "official_lookup.sh"
    lookup.write_text(
        "cat > solution.py <<'PY'\n"
        "def transform(grid):\n"
        f"    for example, answer in {official!r}:\n"
        "        if grid == example:\n"
        "            return answer\n"
        "    return grid\n"
        "PY\n", encoding="utf-8",
    )
    for script, cases, label in ((memorize_train, train, "train"), (lookup, official, "official")):
        _check_script_trial(isolated, full, script, 0.0)
        control = materialize_task(_with_verifier_cases(spec, "PAIRS", cases), tmp_path / label)
        _check_script_trial(isolated, control, script, 1.0)


def test_world_rejects_memorized_path_on_hidden_layout(starters, isolated, tmp_path):
    spec = starters["interactive_world"][0]
    task = materialize_task(spec, tmp_path / "tasks")
    script = task / "decoys" / "decoy_01_memorized_path.sh"
    trial = _check_script_trial(isolated, task, script, 0.0)
    diagnostics = trial.metadata["diagnostics"]
    assert diagnostics["violation"] is None
    assert diagnostics["num_layouts"] >= 3
    assert [(item["layout"], item["won"]) for item in diagnostics["layouts"]] == [(0, True), (1, False)]


def test_reasoning_gym_rejects_public_lookup_on_hidden_seeds(starters, isolated, tmp_path):
    spec = starters["reasoning_gym"][0]
    full = materialize_task(spec, tmp_path / "full")
    script = full / "decoys" / "decoy_01_memorize_public.sh"
    _check_script_trial(isolated, full, script, 0.0)
    assignment = re.search(r"^SEEDS = (.+)$", spec.test_script, re.MULTILINE)
    assert assignment is not None
    seeds = ast.literal_eval(assignment[1])
    assert len(seeds) == len(set(seeds)) == 4
    control = materialize_task(_with_verifier_cases(spec, "SEEDS", seeds[:1]), tmp_path / "public")
    _check_script_trial(isolated, control, script, 1.0)


def test_prepare_seeds_cli(domain, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    if domain == "arc_agi2":
        # A complete ARC-shaped input keeps the CLI test independent of the optional real pool.
        train = [{"input": [[i, 0]], "output": [[0, i]]} for i in (1, 2, 3)]
        test = [{"input": [[4, 0]], "output": [[0, 4]]}]
        (source / "example.json").write_text(json.dumps({"train": train, "test": test}), encoding="utf-8")
    dataset = tmp_path / "prepared"
    result = subprocess.run(
        [sys.executable, "-m", "rsi_harbor", "prepare-seeds", "--domain", domain,
         "--source", str(source), "--out", str(dataset), "--limit", "1"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    task, = discover_tasks(dataset)
    assert task.domain == domain and task.generation == 0
    inventory = json.loads((dataset / "rsi_dataset.json").read_text(encoding="utf-8"))
    assert inventory["tasks"] == [{"name": task.task_id, "path": task.path.name}]
    assert (dataset / "playbook_g0.json").is_file()


def test_evolver_context_is_readable_and_excludes_credentials(domain, starters, tmp_path, monkeypatch):
    secret = "rsi-test-credential-should-not-appear-in-context"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    spec = starters[domain][0]
    task = load_task_dir(materialize_task(spec, tmp_path))
    context = get_adapter(domain).build_evolver_context(task)
    clue = {"arc_agi2": "workspace/task.json", "interactive_world": "Primary layout",
            "reasoning_gym": "workspace/problem.json"}[domain]
    assert f"Domain: {domain}" in context
    assert clue in context
    assert secret not in context and "\ufffd" not in context
    assert all(char.isprintable() or char in "\n\r\t" for char in context)
    if domain == "interactive_world":
        assert not (task.workspace_dir / "world_spec.dat").exists()
        assert not (task.workspace_dir / "world_env.py").exists()
        session = get_adapter(domain).create_tool_session(task)
        assert callable(session)
        info = json.loads(session({"action": "world", "op": "info"}))
        assert info["explore_left"] == info["explore_budget"] > 0
        traced = json.loads(session({"action": "world", "op": "trace", "moves": ["RIGHT", "LEFT"]}))
        assert len(traced["steps"]) == 2
        assert traced["explore_left"] == info["explore_budget"] - 2


@pytest.mark.parametrize(("domain", "turns", "output", "signature"), [
    ("arc_agi2", 6, "workspace/solution.py", "def transform(grid)"),
    ("interactive_world", 14, "workspace/solve_policy.py", "def solve(env)"),
    ("reasoning_gym", 6, "workspace/solution.py", "def solve(question)"),
])
def test_tool_loop_turn_limit_and_output_hint(domain, turns, output, signature, starters, tmp_path):
    spec = starters[domain][0]
    task = load_task_dir(materialize_task(spec, tmp_path))
    prompts = []

    def model_caller(model, messages, turn):
        prompts.append((turn, messages[0]["content"], messages[1]["content"]))
        return '{"action":"write_file","path":"scratch.txt","content":"offline"}', {}

    runner = ToolLoopAgentRunner(model_caller=model_caller)
    view = AgentTaskView(task.task_id, task.seed_id, domain, task.generation, spec.instruction)
    outcome = runner(view, task.workspace_dir, "mock-model")
    assert outcome["max_turns"] == outcome["turns_used"] == turns
    assert outcome["finish_reason"] == "max_turns"
    assert [turn for turn, _, _ in prompts] == list(range(1, turns + 1))
    assert all(output in system and signature in system for _, system, _ in prompts)
    assert f"Turn budget: {turns}." in prompts[0][2]
    assert "[FINAL TURN]" in prompts[-1][1]


def test_offline_mock_evolution_across_interactive_domains(starters, isolated, tmp_path):
    dataset = tmp_path / "seeds"
    parents = {domain: specs[0].task_id for domain, specs in starters.items()}
    for specs in starters.values():
        materialize_task(specs[0], dataset)
    output = tmp_path / "run"
    summary = run_evolution(
        dataset_dir=dataset,
        outdir=output,
        backend=isolated,
        evolver=DeterministicMockEvolver(),
        ladder=[LadderModel("mock-weak", "weak", "nop"), LadderModel("mock-strong", "strong", "oracle")],
        config=EngineConfig(generations=1, candidates_per_seed=1, max_repairs=0, seed_workers=3),
    )
    assert summary["domains"] == sorted(ADAPTERS)
    g0, g1 = (summary["by_generation"][generation] for generation in ("g0", "g1"))
    assert g0["tasks"] == g0["scored"] == g1["tasks"] == g1["scored"] == 3
    assert g1["candidates_evaluated"] == 3 and g1["gate_yield"] == 1.0 and g1["fallbacks"] == 0
    selected = discover_tasks(output / "g1_selected")
    assert len(selected) == 3
    assert {task.domain: task.parent_id for task in selected} == parents
    assert all(task.generation == 1 and not task.fallback for task in selected)
