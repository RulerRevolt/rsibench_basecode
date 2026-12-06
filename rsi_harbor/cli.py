"""Unified CLI for Harbor-native RSI-Bench (`python -m rsi_harbor ...`)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any

from .adapters import ADAPTER_REGISTRY, ExternalHarborAdapter, get_adapter
from .asset_store import AssetStore
from .audit import export_blind_audit_pack, score_blind_audit
from .engine import (
    DeterministicMockEvolver,
    EngineConfig,
    LLMEvolver,
    LLMMetaEvolver,
    LadderModel,
    SUPPORTED_ARMS,
    TelemetryHeuristicMetaEvolver,
    evaluate_held_out,
    run_evolution,
)
from .gate import run_coupled_gate, run_naive_gate
from .playbook import HarborPlaybook, build_default_playbook
from .runtime import AgentTaskView, ExecutionBackend, HarborCLIBackend, LocalSandboxBackend
from .sandbox import IsolatedSandboxBackend
from .task_format import discover_tasks, load_task_dir, materialize_task, write_dataset_inventory
from .tool_loop import DOMAIN_MAX_TURNS, ToolLoopAgentRunner

ISOLATIONS = ("auto", "bwrap", "jail")


def _make_backend(
    name: str, env_type: str | None = None, jobs_root: Path | None = None, *, isolation: str = "auto",
) -> ExecutionBackend:
    if name == "local":
        return LocalSandboxBackend()
    if name == "isolated":
        return IsolatedSandboxBackend(isolation=isolation)
    if name == "harbor-cli":
        return HarborCLIBackend(environment_type=env_type, jobs_root=jobs_root)
    raise ValueError(f"Unknown backend: {name}")


def cmd_init_seeds(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    domains = args.domains or sorted(ADAPTER_REGISTRY.keys())
    materialized: list[Path] = []
    for domain in domains:
        if domain not in ADAPTER_REGISTRY:
            raise ValueError(f"Unknown built-in domain {domain!r}; available: {sorted(ADAPTER_REGISTRY)}")
        adapter = ADAPTER_REGISTRY[domain]
        for spec in adapter.build_starter_seeds():
            task_dir = materialize_task(spec, out_dir, overwrite=True)
            materialized.append(task_dir)
    inventory = write_dataset_inventory(out_dir, args.name, materialized)
    pb = build_default_playbook(domains)
    pb_path = out_dir / "playbook_g0.json"
    pb.save(pb_path)
    print(f"Materialized {len(materialized)} Harbor starter tasks in {out_dir}")
    print(f"  Inventory : {inventory}")
    print(f"  Playbook  : {pb_path}")
    return 0


def cmd_import_harbor(args: argparse.Namespace) -> int:
    adapter = ExternalHarborAdapter(domain_name=args.domain)
    imported = adapter.import_dataset(Path(args.source), Path(args.out), limit=args.limit)
    write_dataset_inventory(Path(args.out), args.domain, [t.path for t in imported])
    print(f"Imported {len(imported)} Harbor tasks into {args.out} (domain={args.domain})")
    return 0


def cmd_prepare_seeds(args: argparse.Namespace) -> int:
    specs = get_adapter(args.domain).load_external_seeds(args.source, limit=args.limit)
    paths = [materialize_task(spec, args.out) for spec in specs]
    write_dataset_inventory(args.out, args.domain, paths)
    build_default_playbook([args.domain]).save(args.out / "playbook_g0.json")
    print(f"Materialized {len(paths)} {args.domain} seeds in {args.out}")
    return 0


def cmd_canary(args: argparse.Namespace) -> int:
    backend = IsolatedSandboxBackend(isolation=args.isolation, require_canary=False)
    report = backend.run_isolation_canary(force=True)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


def cmd_heldout(args: argparse.Namespace) -> int:
    from src.llm_client import LLMClient

    if args.backend != "isolated":
        # The tool loop would run model-chosen commands directly on the host, where they can
        # read `.env`, `~/.ssh`, raw gold data and the asset store (same rule as `cmd_run`).
        raise SystemExit(
            "Error: `heldout` runs real model tool commands and requires `--backend isolated`; "
            f"`--backend {args.backend}` has no OS-level isolation."
        )
    backend = _make_backend(args.backend, isolation=args.isolation)
    sandbox = backend if isinstance(backend, IsolatedSandboxBackend) else None
    client = None
    if any(not model.startswith(("codex/", "claude/", "gemini/", "agy/")) for model in args.models):
        client = LLMClient()
    agent_runner = ToolLoopAgentRunner(llm_client=client, sandbox=sandbox, frontier_effort=args.frontier_effort)
    result = evaluate_held_out(
        args.dataset, [LadderModel(model, "held_out") for model in args.models], backend, agent_runner,
        out_path=args.out, generation=args.generation, arm=args.arm, max_workers=args.workers, resume=args.resume,
    )
    print(json.dumps(result, indent=2))
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    backend = _make_backend(args.backend, args.env_type, isolation=args.isolation)
    tasks = discover_tasks(Path(args.dataset))
    if not tasks:
        print(f"No Harbor tasks found under {args.dataset}", file=sys.stderr)
        return 1
    parent_root = Path(args.parent_dataset) if args.parent_dataset else None
    passed = 0
    for task in tasks:
        parent_dir = None
        if parent_root is not None and task.parent_id:
            candidate_parent = parent_root / task.parent_id
            if candidate_parent.is_dir():
                parent_dir = candidate_parent
        report = (
            run_naive_gate(task.path, backend)
            if args.naive
            else run_coupled_gate(
                task.path,
                backend,
                parent_task_dir=parent_dir,
                min_decoys=args.min_decoys,
                require_determinism_repeat=not args.no_repeat,
                strict_network_check=not args.allow_verifier_network,
            )
        )
        status = "PASS" if report.passed else f"FAIL ({report.failed_stage})"
        print(f"[{status:28s}] {task.task_id:24s} | domain={task.domain:14s} | {report.details}")
        if report.passed:
            passed += 1
    print(f"Summary: {passed}/{len(tasks)} tasks passed {('naive' if args.naive else 'coupled')} gate.")
    return 0 if passed == len(tasks) else 1


def _make_mock_agent_runner(dataset_root: Path, sandbox: IsolatedSandboxBackend | None = None):
    """Build an offline mock runner (only used with `--mock`) that solves based on tier & task hash."""

    def runner(view: AgentTaskView, workspace: Path, model: str) -> dict[str, Any]:
        tier_prob = 0.85 if "strong" in model else 0.30
        if view.generation == 0:
            tier_prob = 1.0  # Simulate saturated G0 seeds
        h = int(hashlib.sha256(f"{view.task_id}:{model}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        if h < tier_prob:
            # Locate solve.sh inside the run tree for mock simulation only
            matches = sorted(dataset_root.rglob(f"{view.task_id}/solution/solve.sh"))
            if matches:
                solve = matches[0]
                if sandbox is None:
                    subprocess.run(["bash", str(solve.resolve())], cwd=str(workspace), check=False)
                    return {"mock_solved": True}
                task = load_task_dir(solve.parents[1])
                assets = [
                    AssetStore().get_path(ref["sha256"])
                    for path, ref in task.asset_refs.items()
                    if path.startswith("workspace/") and ref["mode"] == "ro"
                ]
                with TemporaryDirectory(prefix="rsi_mock_solve_") as tmp:
                    script = Path(tmp) / "solve.sh"
                    shutil.copy2(solve, script)
                    rc, _, _, _ = sandbox.exec_in_sandbox(
                        ["bash", str(script)], workspace, [workspace], [script, *assets],
                        {"WORKSPACE_DIR": str(workspace), "RSI_TASK_ID": view.task_id, "RSI_DOMAIN": view.domain},
                        task.agent_timeout_sec,
                    )
                return {"mock_solved": rc == 0}
        return {"mock_solved": False}

    return runner


def cmd_run(args: argparse.Namespace) -> int:
    outdir = Path(args.outdir)
    dataset_path = Path(args.dataset)
    jobs_root = (outdir / "harbor_jobs") if (args.backend == "harbor-cli" and args.keep_jobs) else None
    backend = _make_backend(args.backend, args.env_type, jobs_root=jobs_root, isolation=args.isolation)
    sandbox = backend if isinstance(backend, IsolatedSandboxBackend) else None
    playbook = HarborPlaybook.load(Path(args.playbook)) if args.playbook else None
    client = None

    if args.mock:
        evolver = DeterministicMockEvolver()
        meta_evolver = TelemetryHeuristicMetaEvolver()
        ladder = [
            LadderModel(model_id="mock-weak-a", tier="weak", agent="llm"),
            LadderModel(model_id="mock-weak-b", tier="weak", agent="llm"),
            LadderModel(model_id="mock-strong-a", tier="strong", agent="llm"),
            LadderModel(model_id="mock-strong-b", tier="strong", agent="llm"),
        ]
        held_out_ladder = [LadderModel(model_id="mock-strong-heldout", tier="held_out", agent="llm")]
        agent_runner = _make_mock_agent_runner(outdir, sandbox)
    else:
        # Strict preflight validation BEFORE creating any output directories!
        if args.backend == "local":
            raise SystemExit(
                "Error: Non-mock evolution cannot run real agents on `--backend local` "
                "(no OS container isolation / no container agent harness). "
                "Use `--backend isolated` or `--backend harbor-cli --env-type docker` "
                "(or `--mock` for offline dry runs)."
            )
        if not args.weak_models or not args.strong_models:
            raise SystemExit(
                "Error: Non-mock runs require at least one `--weak-models` and one `--strong-models` entry."
            )
        if set(args.weak_models) & set(args.strong_models):
            raise SystemExit("Error: `--weak-models` and `--strong-models` must be disjoint.")

        from src.llm_client import LLMClient

        client = LLMClient()
        evolver = LLMEvolver(client, model=args.evolver_model)
        meta_evolver = (
            TelemetryHeuristicMetaEvolver()
            if args.heuristic_meta
            else LLMMetaEvolver(client, model=args.meta_model or args.evolver_model)
        )
        agent = "llm" if sandbox is not None else args.agent
        ladder = [
            *[LadderModel(model_id=m, tier="weak", agent=agent) for m in args.weak_models],
            *[LadderModel(model_id=m, tier="strong", agent=agent) for m in args.strong_models],
        ]
        held_out_ladder = [
            LadderModel(model_id=m, tier="held_out", agent=agent)
            for m in (args.held_out_models or [])
        ] or None
        agent_runner = None
        if sandbox is not None:
            turn_limit = args.max_turns
            agent_runner = ToolLoopAgentRunner(
                llm_client=client,
                sandbox=sandbox,
                max_turns_by_domain=dict.fromkeys(DOMAIN_MAX_TURNS, turn_limit) if turn_limit is not None else None,
                default_max_turns=turn_limit if turn_limit is not None else 4,
                frontier_effort=args.frontier_effort,
            )

    cfg = EngineConfig(
        arm=args.arm,
        generations=args.generations,
        candidates_per_seed=args.candidates_per_seed,
        max_repairs=args.max_repairs,
        adaptive_candidates=not args.no_adaptive,
        strong_first_pruning=not args.no_strong_first_pruning,
        frontier_break=args.frontier_break,
        frontier_break_max_fraction=args.frontier_break_max_fraction,
        adaptive_threshold=args.adaptive_threshold,
        seed=args.seed,
        resume=args.resume,
        strict_network_check=not args.allow_verifier_network,
        ladder_workers=args.workers,
        seed_workers=args.seed_workers,
        g0_eval_from=args.g0_eval_from,
        fork_from=args.fork_from,
        circuit_breaker=not (args.mock or args.no_circuit_breaker),
        circuit_max_tokens=args.max_tokens_budget,
    )
    summary = run_evolution(
        dataset_dir=dataset_path,
        outdir=outdir,
        backend=backend,
        evolver=evolver,
        ladder=ladder,
        config=cfg,
        meta_evolver=meta_evolver,
        playbook=playbook,
        agent_runner=agent_runner,
        held_out_ladder=held_out_ladder,
        llm_client=client,
    )
    print(json.dumps(summary, indent=2))
    return 0


def cmd_export_audit(args: argparse.Namespace) -> int:
    arm_dirs = {}
    for pair in args.arm_dir:
        arm, path_str = pair.split("=", 1)
        arm_dirs[arm] = Path(path_str)
    key_out = Path(args.key_out) if args.key_out else None
    res = export_blind_audit_pack(
        arm_dirs,
        Path(args.out),
        samples_per_arm=args.samples_per_arm,
        seed=args.seed,
        exclude_fallbacks=not args.include_fallbacks,
        key_out_path=key_out,
    )
    print(json.dumps(res, indent=2))
    return 0


def cmd_score_audit(args: argparse.Namespace) -> int:
    res = score_blind_audit(Path(args.key), Path(args.annotator_a), Path(args.annotator_b))
    print(json.dumps(res, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m rsi_harbor", description="Harbor-native RSI-Bench CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-seeds", help="Materialize validated built-in Harbor starter seeds")
    p_init.add_argument("--out", required=True, help="Output dataset directory")
    p_init.add_argument("--name", default="rsi-harbor-pilot-g0", help="Dataset name for rsi_dataset.json")
    p_init.add_argument("--domains", nargs="*", help="Subset of built-in domains to include")
    p_init.set_defaults(func=cmd_init_seeds)

    p_imp = sub.add_parser("import-harbor", help="Import an existing external Harbor dataset directory")
    p_imp.add_argument("--source", required=True, help="External Harbor dataset directory")
    p_imp.add_argument("--out", required=True, help="Destination directory")
    p_imp.add_argument("--domain", default="harbor_external", help="Domain label")
    p_imp.add_argument("--limit", type=int, default=None, help="Max tasks to import")
    p_imp.set_defaults(func=cmd_import_harbor)

    p_prepare = sub.add_parser("prepare-seeds", help="Materialize external seeds through a domain adapter")
    p_prepare.add_argument("--domain", required=True)
    p_prepare.add_argument("--source", type=Path, required=True)
    p_prepare.add_argument("--out", type=Path, required=True)
    p_prepare.add_argument("--limit", type=int)
    p_prepare.set_defaults(func=cmd_prepare_seeds)

    p_canary = sub.add_parser("canary", help="Check isolated sandbox access controls")
    p_canary.add_argument("--isolation", choices=ISOLATIONS, default="auto")
    p_canary.set_defaults(func=cmd_canary)

    p_heldout = sub.add_parser("heldout", help="Evaluate Harbor tasks on held-out models")
    p_heldout.add_argument("--dataset", type=Path, required=True)
    p_heldout.add_argument("--models", nargs="+", required=True)
    p_heldout.add_argument("--backend", choices=("isolated", "local"), default="isolated",
                           help="`local` is refused: held-out models always run in the isolated sandbox")
    p_heldout.add_argument("--isolation", choices=ISOLATIONS, default="auto")
    p_heldout.add_argument("--out", type=Path, required=True)
    p_heldout.add_argument("--generation", type=int, default=0)
    p_heldout.add_argument("--arm", default="eval")
    p_heldout.add_argument("--workers", type=int, default=4)
    p_heldout.add_argument("--resume", action="store_true")
    p_heldout.add_argument("--frontier-effort", default="medium")
    p_heldout.set_defaults(func=cmd_heldout)

    p_val = sub.add_parser("validate", help="Run the 7-stage coupled adversarial gate on a Harbor dataset")
    p_val.add_argument("--dataset", required=True, help="Harbor task or dataset directory")
    p_val.add_argument("--parent-dataset", default=None, help="Optional parent dataset dir for stage-6 parent_reject")
    p_val.add_argument("--backend", choices=("local", "isolated", "harbor-cli"), default="local")
    p_val.add_argument("--isolation", choices=ISOLATIONS, default="auto")
    p_val.add_argument("--env-type", default=None, help="Harbor CLI env type (docker/daytona/modal)")
    p_val.add_argument("--min-decoys", type=int, default=2)
    p_val.add_argument("--no-repeat", action="store_true", help="Skip stage 7 determinism recheck")
    p_val.add_argument("--allow-verifier-network", action="store_true", help="Allow curl/wget in external TB2 test.sh")
    p_val.add_argument("--naive", action="store_true", help="Run uncoupled naive gate baseline")
    p_val.set_defaults(func=cmd_validate)

    p_run = sub.add_parser("run", help="Run a multi-generation evolution arm on a Harbor dataset")
    p_run.add_argument("--dataset", required=True, help="Input G0 Harbor dataset directory")
    p_run.add_argument("--outdir", required=True, help="Output run directory")
    p_run.add_argument("--arm", choices=SUPPORTED_ARMS, default="rsi")
    p_run.add_argument("--backend", choices=("local", "isolated", "harbor-cli"), default="local")
    p_run.add_argument("--isolation", choices=ISOLATIONS, default="auto")
    p_run.add_argument("--env-type", default=None)
    p_run.add_argument("--playbook", default=None, help="Optional starting HarborPlaybook JSON")
    p_run.add_argument("--generations", type=int, default=2)
    p_run.add_argument("--candidates-per-seed", type=int, default=2)
    p_run.add_argument("--max-repairs", type=int, default=1)
    p_run.add_argument("--no-adaptive", action="store_true")
    p_run.add_argument("--no-strong-first-pruning", action="store_true",
                       help="Evaluate both ladder tiers on every candidate")
    p_run.add_argument("--frontier-break", action="store_true",
                       help="Allow coupled-gate-verified p_strong==0 tasks up to --frontier-break-max-fraction per domain instead of pruning to fitness=0")
    p_run.add_argument("--frontier-break-max-fraction", type=float, default=0.35,
                       help="Max fraction of tasks per domain allowed to be p_strong==0 frontier-breakers (default: 0.35; prevents all-zero collapse)")
    p_run.add_argument("--adaptive-threshold", type=float, default=0.55)
    p_run.add_argument("--seed", type=int, default=42)
    p_run.add_argument("--resume", action="store_true", help="Resume from saved per-generation checkpoints")
    source = p_run.add_mutually_exclusive_group()
    source.add_argument("--g0-eval-from", type=Path, help="Reuse G0 evaluations and selected seeds from a run directory")
    source.add_argument("--fork-from", help="Start at the checkpoint <run_dir>@g<N>")
    p_run.add_argument("--workers", type=int, default=1, help="Parallel ladder models per task")
    p_run.add_argument("--seed-workers", type=int, default=1, help="Parallel seeds per generation")
    p_run.add_argument("--max-tokens-budget", type=int, help="Stop when the LLM client's token usage exceeds this budget")
    p_run.add_argument("--no-circuit-breaker", action="store_true", help="Disable automatic run circuit breakers")
    p_run.add_argument("--frontier-effort", default="medium")
    p_run.add_argument("--max-turns", type=int, help="Override the tool loop's turn limit for every domain")
    p_run.add_argument("--keep-jobs", action="store_true", help="Retain Harbor CLI trial job directories")
    p_run.add_argument("--allow-verifier-network", action="store_true", help="Allow curl/wget in external TB2 test.sh")
    p_run.add_argument("--mock", action="store_true", help="Run zero-API offline deterministic mock evolution")
    p_run.add_argument("--evolver-model", default="codex-evolver/gpt-6.2-sol:medium")
    p_run.add_argument("--meta-model", default=None, help="Model for LLMMetaEvolver (defaults to --evolver-model)")
    p_run.add_argument("--heuristic-meta", action="store_true", help="Use deterministic heuristic Meta-Evolver")
    p_run.add_argument("--agent", default="codex", help="Harbor CLI agent name for real runs")
    p_run.add_argument("--weak-models", nargs="*", default=[])
    p_run.add_argument("--strong-models", nargs="*", default=[])
    p_run.add_argument("--held-out-models", nargs="*", default=[])
    p_run.set_defaults(func=cmd_run)

    p_exp = sub.add_parser("export-audit", help="Export double-blind human audit packet across arms")
    p_exp.add_argument("--arm-dir", action="append", required=True, help="arm=/path/to/g3_selected")
    p_exp.add_argument("--out", required=True, help="Output reviewer-facing audit directory")
    p_exp.add_argument("--key-out", default=None, help="Optional separate private path for sealed_answer_key.json")
    p_exp.add_argument("--samples-per-arm", type=int, default=20)
    p_exp.add_argument("--seed", type=int, default=42)
    p_exp.add_argument("--include-fallbacks", action="store_true", help="Include fallback tasks in audit pool")
    p_exp.set_defaults(func=cmd_export_audit)

    p_sc = sub.add_parser("score-audit", help="Unseal and score double-blind annotator ratings + Cohen's kappa")
    p_sc.add_argument("--key", required=True, help="sealed_answer_key.json")
    p_sc.add_argument("--annotator-a", required=True)
    p_sc.add_argument("--annotator-b", required=True)
    p_sc.set_defaults(func=cmd_score_audit)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
