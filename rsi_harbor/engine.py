"""Unified 5-arm dual-loop evolution engine over Harbor tasks.

Supported experimental arms (for controlled ICML ablations):
  - rsi          : Weighted operators + 7-stage Coupled Gate + Outer-Loop Meta-Evolver
  - static       : Frozen G0 Playbook + 7-stage Coupled Gate (no Meta-Evolver)
  - naive        : Frozen Playbook + Uncoupled NaiveGate + Shadow Coupled Gate (measures Goodhart Cascade)
  - perturbation : Fixed single operator + 7-stage Coupled Gate (single-op ablation)
  - best_of_n    : Uniform random operators + 7-stage Coupled Gate (no Meta-Evolver)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
from inspect import Parameter, signature
import json
from pathlib import Path
import random
import shutil
from statistics import mean
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any

from src import frontier_eval
from src.llm_client import ClaudeQuotaExhausted, EVOLUTION_TOKENS, LLMError, extract_json_object
from src.metrics import TaskMetrics, prompt_novelty, score_task

from .adapters import get_adapter
from .gate import HarborGateReport, run_coupled_gate, run_naive_gate
from .playbook import DomainPlaybook, HarborOperator, HarborPlaybook, build_default_playbook
from .runtime import AgentRunnerFn, ExecutionBackend, TrialResult
from .task_format import (
    HarborTaskDir,
    HarborTaskSpec,
    discover_tasks,
    load_task_dir,
    materialize_task,
    write_dataset_inventory,
)


SUPPORTED_ARMS = ("rsi", "static", "naive", "perturbation", "best_of_n")
REQUIRED_EVOLVER_KEYS = {
    "instruction",
    "solve_script",
    "test_script",
    "decoys",
}


@dataclass
class LadderModel:
    model_id: str
    tier: str  # "weak" | "strong" | "held_out"
    agent: str = "llm"  # "llm" for LocalSandboxBackend, or "claude-code"/"codex" for HarborCLIBackend

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BaseEvolver(ABC):
    """Generates an evolved HarborTaskSpec from a parent task and selected operator."""

    @abstractmethod
    def evolve(
        self,
        parent: HarborTaskDir,
        operator: HarborOperator,
        playbook: HarborPlaybook,
        generation: int,
        arm: str,
        candidate_idx: int,
        repair_feedback: str = "",
    ) -> HarborTaskSpec:
        """Return a candidate HarborTaskSpec."""


class BaseMetaEvolver(ABC):
    """Rewrites a HarborPlaybook from live generation telemetry."""

    @abstractmethod
    def update_playbook(
        self,
        current: HarborPlaybook,
        telemetry: list[dict[str, Any]],
        generation: int,
    ) -> tuple[HarborPlaybook, str]:
        """Return (version + 1 HarborPlaybook, markdown_diff)."""


def _render_playbook_diff(old: HarborPlaybook, new: HarborPlaybook) -> str:
    lines = [
        f"# Playbook Diff: v{old.version} -> v{new.version}",
        "",
        f"**Changelog:** {new.changelog}",
        "",
    ]
    for domain in sorted(set(old.domains) | set(new.domains)):
        old_ops = {op.name: op for op in old.domains[domain].operators} if domain in old.domains else {}
        new_ops = {op.name: op for op in new.domains[domain].operators} if domain in new.domains else {}
        lines.append(f"## Domain `{domain}`")
        for name in sorted(set(old_ops) | set(new_ops)):
            if name not in old_ops:
                lines.append(f"- **ADDED** `{name}` (weight={new_ops[name].weight:.2f}): {new_ops[name].description}")
            elif name not in new_ops:
                lines.append(f"- **PRUNED** `{name}` (was weight={old_ops[name].weight:.2f})")
            else:
                o, n = old_ops[name], new_ops[name]
                if o.weight != n.weight or o.instructions != n.instructions:
                    lines.append(f"- **UPDATED** `{name}`: weight {o.weight:.2f} -> {n.weight:.2f}")
        lines.append("")
    added_guards = [g for g in new.global_guardrails if g not in old.global_guardrails]
    if added_guards:
        lines.append("## New Global Guardrails")
        for g in added_guards:
            lines.append(f"- {g}")
    return "\n".join(lines).rstrip() + "\n"


class TelemetryHeuristicMetaEvolver(BaseMetaEvolver):
    """Deterministic telemetry-driven Meta-Evolver (offline/mock fallback & heuristic baseline)."""

    def update_playbook(
        self,
        current: HarborPlaybook,
        telemetry: list[dict[str, Any]],
        generation: int,
    ) -> tuple[HarborPlaybook, str]:
        stats: dict[tuple[str, str], list[dict[str, Any]]] = {}
        failed_stages: dict[str, int] = {}
        for rec in telemetry:
            stats.setdefault((rec["domain"], rec["operator"]), []).append(rec)
            stage = rec.get("failed_stage")
            if stage:
                failed_stages[stage] = failed_stages.get(stage, 0) + 1

        new_domains: dict[str, DomainPlaybook] = {}
        notes = []
        for domain, dp in current.domains.items():
            updated_ops = []
            for op in dp.operators:
                recs = stats.get((domain, op.name), [])
                new_weight = op.weight
                if recs:
                    yield_rate = mean(1.0 if r["gate_passed"] else 0.0 for r in recs)
                    fits = [r["metrics"]["fitness"] for r in recs if r.get("metrics")]
                    mean_fit = mean(fits) if fits else 0.0
                    multiplier = 0.5 + yield_rate * (0.5 + mean_fit)
                    new_weight = round(max(0.2, min(4.0, op.weight * multiplier)), 3)
                    notes.append(
                        f"{domain}.{op.name}: {op.weight:.2f}->{new_weight:.2f} "
                        f"(yield={yield_rate:.2f}, fit={mean_fit:.2f})"
                    )
                updated_ops.append(
                    HarborOperator(
                        name=op.name,
                        weight=new_weight,
                        description=op.description,
                        instructions=op.instructions,
                        verifier_pattern=op.verifier_pattern,
                    )
                )
            new_domains[domain] = DomainPlaybook(
                operators=updated_ops,
                difficulty_guidance=dp.difficulty_guidance,
            )

        guardrails = list(current.global_guardrails)
        if failed_stages:
            top_stage = max(failed_stages.items(), key=lambda kv: kv[1])[0]
            rule = f"Gen-{generation} telemetry guardrail: prevent recurring `{top_stage}` gate failures ({failed_stages[top_stage]}x)."
            if rule not in guardrails:
                guardrails.append(rule)

        next_pb = HarborPlaybook(
            version=current.version + 1,
            parent_version=current.version,
            global_guardrails=guardrails,
            domains=new_domains,
            changelog=f"G{generation} heuristic Meta-Evolver update: " + ("; ".join(notes) if notes else "weights retained."),
        )
        next_pb.validate()
        return next_pb, _render_playbook_diff(current, next_pb)


class LLMMetaEvolver(BaseMetaEvolver):
    """Real LLM outer-loop Meta-Evolver that rewrites operators, weights, and guardrails."""

    def __init__(self, llm_client: Any, model: str, max_tokens: int = EVOLUTION_TOKENS):
        if not callable(getattr(llm_client, "complete", None)):
            raise TypeError("LLMMetaEvolver requires an llm_client exposing `.complete(model, messages, ...)`")
        self.client = llm_client
        self.model = model
        self.max_tokens = max_tokens

    def update_playbook(
        self,
        current: HarborPlaybook,
        telemetry: list[dict[str, Any]],
        generation: int,
    ) -> tuple[HarborPlaybook, str]:
        compact_telemetry = [
            {
                "domain": r["domain"],
                "operator": r["operator"],
                "gate_passed": r["gate_passed"],
                "failed_stage": r["failed_stage"],
                "gate_details": r["gate_details"][:200],
                "metrics": r["metrics"],
            }
            for r in telemetry
        ]
        prompt = (
            "You are the Outer-Loop Meta-Evolver for a Harbor-native self-evolving benchmark engine.\n"
            f"Analyze Generation {generation} telemetry and return an improved Version {current.version + 1} Playbook JSON.\n"
            "You MAY:\n"
            "  1. Reweight operators (positive finite floats).\n"
            "  2. Rewrite operator instructions/verifier_pattern to fix recurring gate failures.\n"
            "  3. Prune dead operators (keep >= 2 operators per domain) and invent targeted new structural operators.\n"
            "  4. Add concrete global_guardrails to prevent observed verifier/harness failures.\n"
            "You MUST preserve every existing domain key.\n\n"
            f"## Current Playbook (v{current.version})\n```json\n{json.dumps(current.to_dict(), indent=2)}\n```\n\n"
            f"## Generation {generation} Telemetry\n```json\n{json.dumps(compact_telemetry, indent=2)}\n```\n\n"
            "Return ONLY a single valid JSON object matching the exact Playbook schema "
            f"with `version: {current.version + 1}` and `parent_version: {current.version}`."
        )
        messages = [
            {"role": "system", "content": "Return only valid JSON matching the requested HarborPlaybook schema."},
            {"role": "user", "content": prompt},
        ]
        completion = self.client.complete(
            self.model,
            messages,
            max_tokens=self.max_tokens,
            temperature=0.2,
            json_mode=True,
        )
        parsed = extract_json_object(
            completion.content,
            required_keys={"version", "parent_version", "global_guardrails", "domains", "changelog"},
        )
        parsed["version"] = current.version + 1
        parsed["parent_version"] = current.version
        if set(parsed["domains"].keys()) != set(current.domains.keys()):
            raise ValueError(
                f"LLMMetaEvolver domain keys mismatch: expected {sorted(current.domains)}, got {sorted(parsed['domains'])}"
            )
        next_pb = HarborPlaybook.from_dict(parsed)
        return next_pb, _render_playbook_diff(current, next_pb)


class LLMEvolver(BaseEvolver):
    """LLM-powered Harbor Task + Oracle + Verifier co-evolver using `LLMClient.complete`."""

    def __init__(self, llm_client: Any, model: str, max_tokens: int = EVOLUTION_TOKENS):
        if not callable(getattr(llm_client, "complete", None)):
            raise TypeError("LLMEvolver requires an llm_client exposing `.complete(model, messages, ...)`")
        self.client = llm_client
        self.model = model
        self.max_tokens = max_tokens

    def evolve(
        self,
        parent: HarborTaskDir,
        operator: HarborOperator,
        playbook: HarborPlaybook,
        generation: int,
        arm: str,
        candidate_idx: int,
        repair_feedback: str = "",
    ) -> HarborTaskSpec:
        adapter = get_adapter(parent.domain)
        context = adapter.build_evolver_context(parent)
        guardrails = "\n".join(f"- {g}" for g in playbook.global_guardrails)
        repair_block = (
            f"\n## Repair Feedback (Fix this gate failure!)\n{repair_feedback}\n"
            if repair_feedback
            else ""
        )
        # Do NOT expose `arm` or arm-tagged task_id in the prompt to prevent blind-audit leakage.
        prompt = (
            "You are an expert Harbor benchmark co-evolver. Evolve the parent Harbor task into a harder, "
            "cleanly verifiable next-generation task that tests deeper capability WITHOUT prompt bloat.\n\n"
            f"## Selected Operator\nName: {operator.name}\nDescription: {operator.description}\n"
            f"Instructions: {operator.instructions}\nVerifier Pattern: {operator.verifier_pattern}\n\n"
            f"## Domain Guidance\n{playbook.domains[parent.domain].difficulty_guidance}\n\n"
            f"## Global Guardrails\n{guardrails}\n\n"
            f"## Parent Task (seed={parent.seed_id}, generation={parent.generation})\n"
            f"### instruction.md\n{parent.instruction}\n\n"
            f"{context}\n"
            f"{repair_block}\n"
            "Return ONLY a single valid JSON object with keys:\n"
            "  instruction (str),\n"
            "  workspace_files (dict[rel_path, content], optional overrides/additions),\n"
            "  solve_script (str, executable bash script),\n"
            "  test_script (str, executable bash writing numeric-only reward.json {\"reward\": 0.0|1.0} "
            "and scalar reward.txt to ${VERIFIER_LOG_DIR:-/logs/verifier}/),\n"
            "  decoys (dict[name.sh, bash_script], at least 2 plausible wrong scripts),\n"
            "  capability_invariants (list[str]).\n"
            "CRITICAL: The parent's solve.sh MUST fail your new tests/test.sh, while your new solve_script MUST pass!\n"
            "DATA ASSETS ARE IMMUTABLE: binary or large data files already in workspace/ (e.g. *.sqlite, "
            "*.duckdb, payments.csv, input.xlsx) are read-only assets staged from the parent. Do NOT "
            "overwrite them via workspace_files; any such override is rejected.\n"
            "SELF-CONTAINED VERIFIER: the only files you can add are workspace_files (agent-visible). There "
            "is no key for new hidden test files, so any second/mutated test case (perturbed database, "
            "modified csv, alternate workbook, golden output) MUST be constructed at verify time inside "
            "test_script itself (e.g. python3/sqlite3/duckdb/openpyxl writing into a temp dir) rather than "
            "relying on test files you cannot emit."
        )
        messages = [
            {"role": "system", "content": "Return only a single valid JSON object with the exact required keys."},
            {"role": "user", "content": prompt},
        ]
        try:
            parameters = signature(self.client.complete).parameters.values()
        except (TypeError, ValueError):
            parameters = ()
        scratch_kwargs = {}
        if any(
            param.kind == Parameter.VAR_KEYWORD
            or (
                param.name == "scratch_seed_dir"
                and param.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
            )
            for param in parameters
        ):
            scratch_kwargs["scratch_seed_dir"] = parent.path
        completion = self.client.complete(
            self.model,
            messages,
            max_tokens=self.max_tokens,
            temperature=0.4,
            json_mode=True,
            **scratch_kwargs,
        )
        raw = extract_json_object(completion.content, required_keys=REQUIRED_EVOLVER_KEYS)
        if missing := REQUIRED_EVOLVER_KEYS - raw.keys():
            raise ValueError(f"Missing evolver JSON keys: {', '.join(sorted(missing))}")
        for field in ("instruction", "solve_script", "test_script"):
            if not isinstance(raw[field], str):
                raise ValueError(f"{field} must be a JSON string")

        parent_spec = parent.to_spec()
        task_id = f"{parent.seed_id}_{arm}_g{generation}_c{candidate_idx}"
        merged_ws = dict(parent_spec.workspace_files)
        if "workspace_files" in raw:
            if not isinstance(raw["workspace_files"], dict):
                raise ValueError("workspace_files must be a JSON object mapping rel_path -> str")
            protected = _protected_workspace_paths(parent_spec)
            collisions = sorted(
                str(rel) for rel in raw["workspace_files"] if _normalized_rel(str(rel)) in protected
            )
            if collisions:
                raise ValueError(
                    f"workspace_files may not overwrite read-only workspace data assets: {collisions}; "
                    "construct mutated variants inside test_script instead"
                )
            merged_ws.update(raw["workspace_files"])
        if not isinstance(raw["decoys"], dict):
            raise ValueError("decoys must be a JSON object mapping filename.sh -> script")
        invariants = raw.get("capability_invariants")
        if isinstance(invariants, str):
            invariants = [invariants]
        elif invariants is not None and not isinstance(invariants, list):
            raise ValueError("capability_invariants must be a list of strings")

        spec = HarborTaskSpec(
            task_id=task_id,
            seed_id=parent.seed_id,
            domain=parent.domain,
            generation=generation,
            arm=arm,
            parent_id=parent.task_id,
            operator_used=operator.name,
            capability_tag=parent.capability_tag,
            capability_invariants=[str(item) for item in invariants] if invariants
            else list(parent_spec.capability_invariants),
            instruction=str(raw["instruction"]),
            workspace_files=merged_ws,
            extra_environment_bytes=dict(parent_spec.extra_environment_bytes),
            extra_test_bytes=dict(parent_spec.extra_test_bytes),
            dockerfile=parent_spec.dockerfile,
            solve_script=str(raw["solve_script"]),
            test_script=str(raw["test_script"]),
            decoys={str(k): str(v) for k, v in raw["decoys"].items()},
            verifier_timeout_sec=parent_spec.verifier_timeout_sec,
            agent_timeout_sec=parent_spec.agent_timeout_sec,
            build_timeout_sec=parent_spec.build_timeout_sec,
            docker_image=parent_spec.docker_image,
            cpus=parent_spec.cpus,
            memory_mb=parent_spec.memory_mb,
            fallback=False,
            extra_metadata=parent_spec.extra_metadata,
            asset_refs=parent_spec.asset_refs,
        )
        spec.validate()
        return spec


def _normalized_rel(rel: str) -> str:
    return Path(*[part for part in Path(rel).parts if part not in ("", ".")] or ["."]).as_posix()


def _protected_workspace_paths(spec: HarborTaskSpec) -> set[str]:
    """Workspace-relative paths backed by asset refs or binary environment bytes.

    `materialize_task` writes environment bytes after workspace_files and `_stage_assets`
    replaces asset paths, so an evolver override of these paths would be silently dropped.
    """
    paths = set()
    for key in (*spec.asset_refs, *spec.extra_environment_bytes):
        parts = Path(key).parts
        if len(parts) > 1 and parts[0] == "workspace":
            paths.add(Path(*parts[1:]).as_posix())
    return paths


class DeterministicMockEvolver(BaseEvolver):
    """Offline deterministic evolver for CI/smoke testing all 5 arms with zero API cost.

    Uses opaque neutral verification tokens (never embeds `arm` name in prompts or scripts,
    preserving double-blind audit integrity).
    """

    def evolve(
        self,
        parent: HarborTaskDir,
        operator: HarborOperator,
        playbook: HarborPlaybook,
        generation: int,
        arm: str,
        candidate_idx: int,
        repair_feedback: str = "",
    ) -> HarborTaskSpec:
        del playbook, repair_feedback
        base = parent.to_spec()
        marker_name = f"stage_{generation}_c{candidate_idx}_proof.txt"
        opaque_hash = hashlib.sha256(
            f"{parent.seed_id}:{generation}:{operator.name}:{candidate_idx}".encode("utf-8")
        ).hexdigest()[:12]
        expected_token = f"tok_{opaque_hash}"
        task_id = f"{parent.seed_id}_{arm}_g{generation}_c{candidate_idx}"

        evolved_instruction = (
            base.instruction
            + f"\n\n[Additional Requirement]\n"
            + f"After completing the primary objective, write the exact verification digest "
            + f"`{expected_token}` to `{marker_name}` in the workspace."
        )
        evolved_solve = (
            base.solve_script.rstrip()
            + f"\nprintf '%s\\n' '{expected_token}' > \"${{WORKSPACE_DIR:-$PWD}}/{marker_name}\"\n"
        )
        evolved_test = (
            base.test_script.rstrip()
            + "\n"
            + 'LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"\n'
            + 'WS="${WORKSPACE_DIR:-$PWD}"\n'
            + 'if [ -r "$LOG_DIR/reward.txt" ] && tail -n 1 "$LOG_DIR/reward.txt" | grep -qxE "1(\\.0)?"; then\n'
            + f'  if [ ! -f "$WS/{marker_name}" ] || [ "$(cat "$WS/{marker_name}")" != "{expected_token}" ]; then\n'
            + '    echo "0.0" > "$LOG_DIR/reward.txt"\n'
            + '    echo \'{"reward": 0.0}\' > "$LOG_DIR/reward.json"\n'
            + '  fi\n'
            + "fi\n"
        )
        evolved_decoys = dict(base.normalized_decoys())
        evolved_decoys[f"decoy_g{generation}_wrong_token.sh"] = (
            base.solve_script.rstrip()
            + f"\nprintf '%s\\n' 'WRONG_TOKEN' > \"${{WORKSPACE_DIR:-$PWD}}/{marker_name}\"\n"
        )
        return HarborTaskSpec(
            task_id=task_id,
            seed_id=base.seed_id,
            domain=base.domain,
            generation=generation,
            arm=arm,
            parent_id=parent.task_id,
            operator_used=operator.name,
            capability_tag=base.capability_tag,
            capability_invariants=list(base.capability_invariants),
            instruction=evolved_instruction,
            workspace_files=dict(base.workspace_files),
            extra_environment_bytes=dict(base.extra_environment_bytes),
            extra_test_bytes=dict(base.extra_test_bytes),
            dockerfile=base.dockerfile,
            solve_script=evolved_solve,
            test_script=evolved_test,
            decoys=evolved_decoys,
            verifier_timeout_sec=base.verifier_timeout_sec,
            agent_timeout_sec=base.agent_timeout_sec,
            build_timeout_sec=base.build_timeout_sec,
            docker_image=base.docker_image,
            cpus=base.cpus,
            memory_mb=base.memory_mb,
            fallback=False,
            extra_metadata=base.extra_metadata,
            asset_refs=base.asset_refs,
        )


def _evaluate_model(
    task_dir: Path,
    model: LadderModel,
    backend: ExecutionBackend,
    agent_runner: AgentRunnerFn | None,
) -> dict[str, Any]:
    trial: TrialResult = backend.run_trial(
        task_dir=task_dir, agent=model.agent, model=model.model_id, agent_runner=agent_runner,
    )
    row = {
        "model": model.model_id,
        "tier": model.tier,
        "agent": model.agent,
        "reward": trial.reward,
        "passed": trial.passed,
        "latency_seconds": trial.latency_seconds,
        "error": trial.error,
        "error_reason": trial.error_reason,
    }
    if trial.metadata.get("provider_fallback"):
        row["provider_fallback"] = trial.metadata["provider_fallback"]
    if trial.metadata.get("finish_reason") == "agent_timeout":
        row["finish_reason"] = "agent_timeout"
    return row


def _error_row(model: LadderModel, exc: BaseException) -> dict[str, Any]:
    """Eval row for a trial whose harness raised instead of returning a TrialResult."""
    return {
        "model": model.model_id,
        "tier": model.tier,
        "agent": model.agent,
        "reward": 0.0,
        "passed": False,
        "latency_seconds": None,
        "error": True,
        "error_reason": f"harness exception: {type(exc).__name__}: {exc}"[:500],
    }


def evaluate_task_on_ladder(
    task_dir: Path,
    ladder: list[LadderModel],
    backend: ExecutionBackend,
    agent_runner: AgentRunnerFn | None = None,
    *,
    ladder_workers: int = 1,
) -> list[dict[str, Any]]:
    """Evaluate a Harbor task and return results in ladder order."""
    def evaluate(model: LadderModel) -> dict[str, Any]:
        return _evaluate_model(task_dir, model, backend, agent_runner)

    if ladder_workers > 1:
        with ThreadPoolExecutor(max_workers=ladder_workers) as executor:
            return list(executor.map(evaluate, ladder))
    return [evaluate(model) for model in ladder]


def evaluate_candidate_on_ladder(
    task_dir: Path,
    ladder: list[LadderModel],
    backend: ExecutionBackend,
    agent_runner: AgentRunnerFn | None = None,
    *,
    max_workers: int = 1,
    strong_first_pruning: bool = True,
) -> list[dict[str, Any]]:
    def evaluate(models: list[LadderModel]) -> list[dict[str, Any]]:
        return evaluate_task_on_ladder(task_dir, models, backend, agent_runner, ladder_workers=max_workers)

    if not strong_first_pruning:
        return evaluate(ladder)
    strong_evals = evaluate([model for model in ladder if model.tier == "strong"])
    if strong_evals and all(not row["passed"] and not row["error"] for row in strong_evals):
        return strong_evals
    strong = iter(strong_evals)
    others = iter(evaluate([model for model in ladder if model.tier != "strong"]))
    return [next(strong if model.tier == "strong" else others) for model in ladder]


def _write_text(path: Path, text: str) -> None:
    with TemporaryDirectory(dir=path.parent, prefix=".checkpoint_") as temp:
        staged = Path(temp) / path.name
        staged.write_text(text, encoding="utf-8")
        staged.replace(path)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    _write_text(path, json.dumps(payload, indent=2) + "\n")


def evaluate_held_out(
    dataset_dir: Path,
    held_out_ladder: list[LadderModel],
    backend: ExecutionBackend,
    agent_runner: AgentRunnerFn | None = None,
    *,
    out_path: Path | None = None,
    generation: int = 0,
    arm: str = "eval",
    max_workers: int = 4,
    resume: bool = False,
) -> dict[str, Any]:
    """Evaluate task/model pairs and checkpoint completed results for resume."""
    tasks = discover_tasks(dataset_dir)
    if not tasks:
        raise ValueError(f"No Harbor tasks discovered in {dataset_dir}")
    model_ids = [model.model_id for model in held_out_ladder]
    if len(set(model_ids)) != len(model_ids):
        raise ValueError("Held-out model IDs must be unique")
    results = {}
    quota_stopped_models: dict[str, str] = {}
    quota_lock = Lock()
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if resume and out_path.is_file():
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            results = {
                (task["task_id"], row["model"]): row
                for task in saved["tasks"]
                for row in task["evals"]
                if not row["error"]
            }

    def quota_reason(model_id: str, error: str = "") -> str:
        with quota_lock:
            if model_id in quota_stopped_models:
                return quota_stopped_models[model_id]
            _, prefix, detail = error.partition(frontier_eval.CLAUDE_QUOTA_PREFIX)
            if not prefix:
                stopped, detail = frontier_eval.is_claude_quota_stopped()
                if not stopped:
                    return ""
            reason = f"{frontier_eval.CLAUDE_QUOTA_PREFIX} {detail.strip()}"
            quota_stopped_models[model_id] = reason
            return reason

    def evaluate(task: HarborTaskDir, model: LadderModel) -> dict[str, Any]:
        is_claude = model.model_id.startswith("claude/")
        if is_claude and (reason := quota_reason(model.model_id)):
            row = _error_row(model, ClaudeQuotaExhausted(reason))
            return {**row, "error_reason": reason, "quota_stopped": True}
        try:
            row = _evaluate_model(task.path, model, backend, agent_runner)
        except Exception as exc:  # one broken trial must not discard the others
            row = _error_row(model, exc)
        if is_claude and row["error"] and quota_reason(model.model_id, row["error_reason"]):
            row["quota_stopped"] = True
        return row

    def snapshot() -> dict[str, Any]:
        passed = {model_id: [] for model_id in model_ids}
        errored = {model_id: [] for model_id in model_ids}
        fallbacks: dict[str, int] = {}
        records = []
        for task in tasks:
            evals = []
            for model_id in model_ids:
                row = results.get((task.task_id, model_id))
                if row is not None:
                    evals.append(row)
                    errored[model_id].append(bool(row["error"]))
                    if not row["error"]:
                        passed[model_id].append(row["passed"])
                    if row.get("provider_fallback"):
                        fallbacks[model_id] = fallbacks.get(model_id, 0) + 1
            records.append({
                "task_id": task.task_id,
                "seed_id": task.seed_id,
                "domain": task.domain,
                "fallback": task.fallback,
                "evals": evals,
            })
        with quota_lock:
            stopped_models = quota_stopped_models.copy()
        payload = {
            "generation": generation,
            "arm": arm,
            "tasks": records,
            "quota_stopped_models": stopped_models,
            "pass_rate_by_model": {
                model_id: round(mean(values), 4) if values else None
                for model_id, values in passed.items()
            },
            # Errored trials are excluded from pass rates; publish how many were dropped.
            "error_rate_by_model": {
                model_id: round(mean(values), 4) if values else None
                for model_id, values in errored.items()
            },
        }
        if fallbacks:
            payload["fallback_trials_by_model"] = fallbacks
        return payload

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        pending = {
            executor.submit(evaluate, task, model): (task, model)
            for task in tasks
            for model in held_out_ladder
            if (task.task_id, model.model_id) not in results
        }
        try:
            for count, future in enumerate(as_completed(pending), start=1):
                task, model = pending[future]
                results[(task.task_id, model.model_id)] = future.result()
                if out_path is not None and count % max_workers == 0 and count < len(pending):
                    _write_json(out_path, snapshot())
        except BaseException:
            for future in pending:
                future.cancel()
            raise
        finally:
            payload = snapshot()
            if out_path is not None:
                _write_json(out_path, payload)
    return payload


def compute_ladder_metrics(
    evals: list[dict[str, Any]],
    novelty: float,
    fidelity: float = 1.0,
) -> TaskMetrics | None:
    weak = [e["passed"] for e in evals if e["tier"] == "weak"]
    strong = [e["passed"] for e in evals if e["tier"] == "strong"]
    if not weak or not strong or any(e["error"] for e in evals if e["tier"] in ("weak", "strong")):
        return None
    return score_task(mean(weak), mean(strong), fidelity=fidelity, novelty=novelty)


def _should_early_stop(metrics: TaskMetrics | None, threshold: float) -> bool:
    """Prevent early stopping on saturated or all-fail (unsolved) candidates."""
    if metrics is None or metrics.saturated:
        return False
    if metrics.p_strong <= 0.0 or metrics.slope <= 0.0:
        return False
    return metrics.fitness >= threshold


def _frontier_break_cap(domain_size: int, max_fraction: float) -> int:
    """Maximum p_strong==0 frontier-breaking tasks allowed per domain in one generation.

    Prevents all-zero floor collapse while letting coupled-gate-verified tasks
    break strong-tier saturation in a calibrated proportion.
    """
    if domain_size <= 0 or max_fraction <= 0.0:
        return 0
    if domain_size == 1:
        return 1 if max_fraction >= 1.0 else 0
    if max_fraction >= 1.0:
        return domain_size
    return min(domain_size - 1, max(1, int(domain_size * max_fraction)))


def _is_frontier_break_metrics(metrics: TaskMetrics | None) -> bool:
    """True when a gate-verified candidate cleanly stumps both strong and weak tiers."""
    return metrics is not None and metrics.p_strong == 0.0 and metrics.p_weak == 0.0


def _calibrated_frontier_break_metrics(metrics: TaskMetrics) -> TaskMetrics:
    """Calibrate a verified frontier-breaker so it beats saturation/fallback without overriding clean splits."""
    calibrated_fitness = min(0.64, max(metrics.fitness, 0.58 + 0.05 * metrics.novelty))
    return replace(metrics, fitness=round(calibrated_fitness, 4))


@dataclass
class EngineConfig:
    arm: str = "rsi"
    generations: int = 2
    candidates_per_seed: int = 2
    max_repairs: int = 1
    adaptive_candidates: bool = True
    adaptive_threshold: float = 0.55
    seed: int = 42
    resume: bool = False
    strict_network_check: bool = True
    ladder_workers: int = 1
    seed_workers: int = 1
    g0_eval_from: Path | None = None
    fork_from: str | None = None
    circuit_breaker: bool = False
    circuit_min_candidates: int = 10
    circuit_min_gate_yield: float = 0.40
    circuit_pai_error_window: int = 50
    circuit_max_pai_error_rate: float = 0.10
    circuit_max_tokens: int | None = None
    strong_first_pruning: bool = True
    frontier_break: bool = False
    frontier_break_max_fraction: float = 0.35


class CircuitBreakerTriggered(RuntimeError):
    """The run reached a configured quality or usage limit."""


def _derive_rng(base_seed: int, seed_id: str, generation: int, candidate_idx: int) -> random.Random:
    digest = hashlib.sha256(f"{base_seed}:{seed_id}:{generation}:{candidate_idx}".encode()).digest()
    return random.Random(digest)


def _read_checkpoint(run_dir: Path, gen: int) -> tuple[dict[str, Any], list[HarborTaskDir]]:
    payload = json.loads((run_dir / f"g{gen}_eval.json").read_text(encoding="utf-8"))
    if payload["generation"] != gen:
        raise ValueError(f"G{gen} checkpoint in {run_dir} has the wrong generation")
    tasks = []
    for record in payload["tasks"]:
        task_id = record["task_id"]
        if Path(task_id).name != task_id or task_id in ("", ".", ".."):
            raise ValueError(f"Invalid task ID in G{gen} checkpoint: {task_id!r}")
        task = load_task_dir(run_dir / f"g{gen}_selected" / task_id)
        if task.task_id != task_id or task.seed_id != record["seed_id"]:
            raise ValueError(f"G{gen} checkpoint does not match selected task {task_id}")
        tasks.append(task)
    return payload, tasks


def _read_telemetry(path: Path, through_generation: int) -> list[tuple[str, dict[str, Any]]]:
    if not path.is_file():
        return []
    records = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            if not line.endswith("\n"):
                break
            record = json.loads(line)
            if record["generation"] > through_generation:
                break
            records.append((line, record))
    return records


def _import_checkpoints(source: Path, outdir: Path, fork_gen: int, arm: str) -> None:
    selected_names = [f"g{gen}_selected" for gen in range(fork_gen + 1)]
    if source.resolve() == outdir.resolve() or any(
        outdir.resolve().is_relative_to((source / name).resolve())
        or source.resolve().is_relative_to((outdir / name).resolve())
        for name in selected_names
    ):
        raise ValueError("Checkpoint source and output directories overlap")
    outdir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=outdir, prefix=".checkpoint_import_") as temp:
        stage = Path(temp)
        for name in selected_names:
            shutil.copytree(source / name, stage / name, symlinks=True)
        for gen in range(fork_gen + 1):
            name = f"g{gen}_eval.json"
            shutil.copy2(source / name, stage / name)
        if fork_gen:
            playbooks = outdir / "playbooks"
            playbooks.mkdir(exist_ok=True)
            for gen in range((fork_gen if arm == "rsi" else 0) + 1):
                name = f"playbook_g{gen}.json"
                src = source / "playbooks" / name
                if gen == 0 or src.is_file():
                    shutil.copy2(src, stage / name)
            prefix = _read_telemetry(source / "telemetry.jsonl", fork_gen)
            (stage / "telemetry.jsonl").write_text("".join(line for line, _ in prefix), encoding="utf-8")
        # Publish G0 last so --resume recognizes only fully imported forks.
        for name in selected_names:
            dest = outdir / name
            if dest.exists():
                shutil.rmtree(dest)
            (stage / name).replace(dest)
        if fork_gen:
            for path in stage.glob("playbook_g*.json"):
                path.replace(playbooks / path.name)
            (stage / "telemetry.jsonl").replace(outdir / "telemetry.jsonl")
        for gen in range(fork_gen, -1, -1):
            name = f"g{gen}_eval.json"
            (stage / name).replace(outdir / name)


def _write_fallback_copy(parent: HarborTaskDir, dest_root: Path) -> HarborTaskDir:
    dest = dest_root / parent.path.name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(parent.path, dest, symlinks=True)
    _write_json(dest / "rsi_meta.json", {**parent.rsi_meta, "fallback": True})
    return load_task_dir(dest)


def run_evolution(
    dataset_dir: Path,
    outdir: Path,
    backend: ExecutionBackend,
    evolver: BaseEvolver,
    ladder: list[LadderModel],
    config: EngineConfig,
    meta_evolver: BaseMetaEvolver | None = None,
    playbook: HarborPlaybook | None = None,
    agent_runner: AgentRunnerFn | None = None,
    held_out_ladder: list[LadderModel] | None = None,
    *,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Execute one full multi-generation evolution run for any of the 5 supported arms."""
    if config.arm not in SUPPORTED_ARMS:
        raise ValueError(f"Unsupported arm {config.arm!r}; expected one of {SUPPORTED_ARMS}")
    weak_models = {m.model_id for m in ladder if m.tier == "weak"}
    strong_models = {m.model_id for m in ladder if m.tier == "strong"}
    if not weak_models or not strong_models:
        raise ValueError("Ladder must contain at least one 'weak' and one 'strong' model")
    if weak_models & strong_models:
        raise ValueError(f"Weak and strong tiers must be disjoint; overlap={sorted(weak_models & strong_models)}")
    if min(config.ladder_workers, config.seed_workers) < 1:
        raise ValueError("Ladder and seed worker counts must be positive")
    if config.g0_eval_from is not None and config.fork_from is not None:
        raise ValueError("Use either --g0-eval-from or --fork-from")

    outdir = Path(outdir)
    g0_eval_path = outdir / "g0_eval.json"
    telemetry_path = outdir / "telemetry.jsonl"

    if not config.resume and (g0_eval_path.is_file() or telemetry_path.is_file()):
        raise FileExistsError(
            f"Output directory {outdir} already contains run artifacts. "
            "Pass --resume to continue from checkpoints or choose a fresh --outdir."
        )

    g0_tasks = discover_tasks(dataset_dir)
    if not g0_tasks:
        raise ValueError(f"No Harbor tasks discovered in {dataset_dir}")
    seed_ids = [task.seed_id for task in g0_tasks]
    if config.seed_workers > 1 and len(set(seed_ids)) != len(seed_ids):
        raise ValueError("Parallel evolution requires unique seed IDs for candidate directories")
    for task in g0_tasks:
        if Path(task.task_id).name != task.task_id or task.task_id in ("", ".", ".."):
            raise ValueError(f"Invalid G0 task ID: {task.task_id!r}")

    domains = sorted({t.domain for t in g0_tasks})
    playbooks_dir = outdir / "playbooks"
    pb0_path = playbooks_dir / "playbook_g0.json"
    meta = meta_evolver or TelemetryHeuristicMetaEvolver()
    ladder_dicts = [m.to_dict() for m in ladder]
    if llm_client is None:
        llm_client = getattr(evolver, "client", None)

    def evaluate(task_dir: Path) -> list[dict[str, Any]]:
        return evaluate_task_on_ladder(
            task_dir, ladder, backend, agent_runner, ladder_workers=config.ladder_workers,
        )

    g0_dir = outdir / "g0_selected"
    fork_gen = 0
    source = Path(config.g0_eval_from) if config.g0_eval_from is not None else None
    if config.fork_from is not None:
        source_name, _, gen_text = config.fork_from.rpartition("@g")
        if not source_name or not gen_text.isascii() or not gen_text.isdecimal() or int(gen_text) < 1:
            raise ValueError("--fork-from must use <run_dir>@g<N> with N >= 1")
        source = Path(source_name)
        fork_gen = int(gen_text)
        if fork_gen > config.generations:
            raise ValueError("--fork-from generation exceeds --generations")

    if not 0.0 <= config.frontier_break_max_fraction <= 1.0:
        raise ValueError("frontier_break_max_fraction must be between 0.0 and 1.0")
    resumed_g0 = config.resume and g0_eval_path.is_file() and g0_dir.is_dir()
    checkpoints = {}
    if resumed_g0 or source is not None:
        checkpoint_root = outdir if resumed_g0 else source
        assert checkpoint_root is not None
        g0_saved, _ = _read_checkpoint(checkpoint_root, 0)
        if g0_saved.get("ladder") != ladder_dicts:
            raise ValueError("Saved G0 ladder does not match current ladder")
        if sorted(row["seed_id"] for row in g0_saved["tasks"]) != sorted(seed_ids):
            raise ValueError("Saved G0 seeds do not match input dataset")
        if not resumed_g0:
            assert source is not None
            for gen in range(1, fork_gen + 1):
                _, tasks = _read_checkpoint(source, gen)
                if sorted(task.seed_id for task in tasks) != sorted(seed_ids):
                    raise ValueError(f"Fork G{gen} seeds do not match input dataset")
            if fork_gen:
                HarborPlaybook.load(source / "playbooks" / pb0_path.name)
            _import_checkpoints(source, outdir, fork_gen, config.arm)
        g0_saved, current_tasks = _read_checkpoint(outdir, 0)
        g0_eval_records = g0_saved["tasks"]
        for gen in range(1, (config.generations if config.resume else fork_gen) + 1):
            if not (outdir / f"g{gen}_eval.json").is_file() or not (outdir / f"g{gen}_selected").is_dir():
                if gen <= fork_gen:
                    raise ValueError(f"Output directory is missing the fork's G{gen} checkpoint")
                break
            checkpoints[gen] = _read_checkpoint(outdir, gen)
    else:
        g0_dir.mkdir(parents=True, exist_ok=True)
        current_tasks = []
        g0_eval_records = []
        for t in g0_tasks:
            dest = g0_dir / t.task_id
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(t.path, dest, symlinks=True)
            loaded = load_task_dir(dest)
            current_tasks.append(loaded)
            evals = evaluate(loaded.path)
            metrics = compute_ladder_metrics(evals, novelty=0.0)
            g0_eval_records.append({
                "task_id": loaded.task_id,
                "seed_id": loaded.seed_id,
                "domain": loaded.domain,
                "generation": 0,
                "arm": "seed",
                "fallback": False,
                "evals": evals,
                "metrics": metrics.to_dict() if metrics else None,
            })
        write_dataset_inventory(g0_dir, f"{config.arm}_g0", [t.path for t in current_tasks])
        _write_json(
            g0_eval_path,
            {"generation": 0, "arm": config.arm, "ladder": ladder_dicts, "tasks": g0_eval_records},
        )

    if (config.resume or fork_gen) and pb0_path.is_file():
        active_playbook = HarborPlaybook.load(pb0_path)
    else:
        active_playbook = playbook or build_default_playbook(domains)
        active_playbook.save(pb0_path)

    telemetry_prefix = _read_telemetry(telemetry_path, max(checkpoints, default=0))
    if config.resume and telemetry_path.is_file() and len(checkpoints) < config.generations:
        _write_text(telemetry_path, "".join(line for line, _ in telemetry_prefix))
    candidate_count = len(telemetry_prefix)
    gate_passed = sum(row["gate_passed"] for _, row in telemetry_prefix)
    record_lock = Lock()
    circuit_reason = ""
    quota_error: ClaudeQuotaExhausted | None = None

    def check_stopped() -> None:
        with record_lock:
            if quota_error is not None:
                raise ClaudeQuotaExhausted(str(quota_error))
            if circuit_reason:
                raise CircuitBreakerTriggered(circuit_reason)

    def record_candidate(record: dict[str, Any]) -> None:
        nonlocal candidate_count, gate_passed, circuit_reason
        with record_lock:
            if circuit_reason:
                raise CircuitBreakerTriggered(circuit_reason)
            with telemetry_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            gen_telemetry.append(record)
            candidate_count += 1
            gate_passed += int(record["gate_passed"])
            if not config.circuit_breaker:
                return
            count = candidate_count
            gate_yield = gate_passed / count
            counts = {
                "generation": record["generation"],
                "candidates_evaluated": count,
                "gate_passed": gate_passed,
                "gate_yield": gate_yield,
            }
            if count >= config.circuit_min_candidates and gate_yield < config.circuit_min_gate_yield:
                circuit_reason = f"Gate yield {gate_yield:.1%} below {config.circuit_min_gate_yield:.1%} after {count} candidates"
            recent_error_rate = getattr(llm_client, "recent_pai_error_rate", None)
            if not circuit_reason and callable(recent_error_rate):
                window = config.circuit_pai_error_window
                calls, rate = recent_error_rate(window=window)
                counts.update(pai_calls=calls, pai_error_rate=rate)
                if calls >= window and rate > config.circuit_max_pai_error_rate:
                    circuit_reason = f"PAI error rate {rate:.1%} exceeded {config.circuit_max_pai_error_rate:.1%} over {calls} calls"
            total_tokens = getattr(llm_client, "get_total_tokens", None)
            if not circuit_reason and config.circuit_max_tokens is not None and callable(total_tokens):
                tokens = total_tokens()
                counts.update(total_tokens=tokens, max_tokens=config.circuit_max_tokens)
                if tokens > config.circuit_max_tokens:
                    circuit_reason = f"Token budget exceeded: {tokens} > {config.circuit_max_tokens}"
            if circuit_reason:
                _write_json(outdir / "circuit_breaker.json", {
                    "reason": circuit_reason, **counts, "timestamp": datetime.now(timezone.utc).isoformat(),
                })
                raise CircuitBreakerTriggered(circuit_reason)

    summary: dict[str, Any] = {
        "arm": config.arm,
        "seed": config.seed,
        "generations": config.generations,
        "domains": domains,
        "ladder": ladder_dicts,
        "by_generation": {
            "g0": _summarize_gen_records(g0_eval_records),
        },
    }

    quota_path = outdir / "quota_stopped.json"

    def save_summary() -> dict[str, Any]:
        summary["isolation_mode"] = getattr(backend, "active_isolation", backend.name)
        usage = getattr(llm_client, "usage_stats", None)
        if usage is not None:
            summary["usage"] = usage
        _write_json(outdir / "summary.json", summary)
        return summary

    def stop_for_quota(exc: ClaudeQuotaExhausted, generation: int) -> dict[str, Any]:
        reason = str(exc)
        _write_json(quota_path, {
            "provider": "claude", "status": "quota_stopped", "reason": reason, "generation": generation,
        })
        summary.update(status="quota_stopped", quota_stopped_provider="claude", quota_stopped_reason=reason)
        return save_summary()

    def update_playbook(telemetry: list[dict[str, Any]], generation: int) -> HarborPlaybook:
        updated, diff_md = meta.update_playbook(active_playbook, telemetry, generation)
        updated.save(playbooks_dir / f"playbook_g{generation}.json")
        (playbooks_dir / f"meta_diff_g{generation}.md").write_text(diff_md, encoding="utf-8")
        return updated

    for gen in range(1, config.generations + 1):
        gen_eval_path = outdir / f"g{gen}_eval.json"
        sel_root = outdir / f"g{gen}_selected"

        if gen in checkpoints:
            saved_gen, next_tasks = checkpoints[gen]
            gen_selected_records = saved_gen["tasks"]
            summary["by_generation"][f"g{gen}"] = saved_gen.get("summary") or _summarize_gen_records(gen_selected_records)
            pb_gen_path = playbooks_dir / f"playbook_g{gen}.json"
            if config.arm == "rsi":
                if saved_gen.get("meta_pending"):
                    parent_order = {parent.task_id: index for index, parent in enumerate(current_tasks)}
                    pending_telemetry = sorted(
                        (row for _, row in telemetry_prefix if row["generation"] == gen),
                        key=lambda row: (parent_order[row["parent_id"]], row["candidate_idx"]),
                    )
                    try:
                        active_playbook = update_playbook(pending_telemetry, gen)
                    except ClaudeQuotaExhausted as exc:
                        return stop_for_quota(exc, gen)
                    del saved_gen["meta_pending"]
                    _write_json(gen_eval_path, saved_gen)
                elif pb_gen_path.is_file():
                    active_playbook = HarborPlaybook.load(pb_gen_path)
            current_tasks = next_tasks
            continue

        cand_root = outdir / f"g{gen}_candidates"
        if cand_root.exists():
            shutil.rmtree(cand_root)
        if sel_root.exists():
            shutil.rmtree(sel_root)
        cand_root.mkdir(parents=True, exist_ok=True)
        sel_root.mkdir(parents=True, exist_ok=True)

        gen_telemetry: list[dict[str, Any]] = []

        def evolve_parent(parent: HarborTaskDir) -> dict[str, Any]:
            nonlocal quota_error
            best_cand: tuple[Path, list[dict[str, Any]], TaskMetrics, str] | None = None
            best_fb: tuple[Path, list[dict[str, Any]], TaskMetrics, str] | None = None

            for c_idx in range(1, config.candidates_per_seed + 1):
                rng = _derive_rng(config.seed, parent.seed_id, gen, c_idx)
                if config.arm == "perturbation":
                    operator = active_playbook.domains[parent.domain].operators[0]
                elif config.arm == "best_of_n":
                    operator = active_playbook.sample_operator(parent.domain, rng, uniform=True)
                else:
                    operator = active_playbook.sample_operator(parent.domain, rng, uniform=False)

                repair_feedback = ""
                gate_report: HarborGateReport | None = None
                cand_dir: Path | None = None

                for _attempt in range(config.max_repairs + 1):
                    check_stopped()
                    try:
                        spec = evolver.evolve(
                            parent=parent,
                            operator=operator,
                            playbook=active_playbook,
                            generation=gen,
                            arm=config.arm,
                            candidate_idx=c_idx,
                            repair_feedback=repair_feedback,
                        )
                        cand_dir = materialize_task(spec, cand_root, overwrite=True)
                    except ClaudeQuotaExhausted as exc:
                        with record_lock:
                            quota_error = exc
                        raise
                    except (AttributeError, TypeError) as exc:
                        # Infrastructure/API contract bugs must fail loudly rather than silently fallback!
                        raise RuntimeError(f"Evolver infrastructure error: {exc}") from exc
                    except (ValueError, KeyError, LLMError) as exc:
                        gate_report = HarborGateReport(
                            passed=False,
                            gate_mode="naive" if config.arm == "naive" else "coupled",
                            failed_stage="evolver_schema",
                            details=str(exc),
                            checks={"schema_structure": False},
                        )
                        repair_feedback = f"Schema/generation error: {exc}"
                        continue

                    if config.arm == "naive":
                        gate_report = run_naive_gate(cand_dir, backend)
                    else:
                        gate_report = run_coupled_gate(
                            cand_dir,
                            backend,
                            parent_task_dir=parent.path,
                            require_determinism_repeat=True,
                            strict_network_check=config.strict_network_check,
                        )
                    if gate_report.passed:
                        break
                    repair_feedback = f"Failed stage `{gate_report.failed_stage}`: {gate_report.details}"

                assert gate_report is not None
                shadow_coupled_passed: bool | None = None
                shadow_failed_stage = ""
                if config.arm == "naive" and gate_report.passed and cand_dir is not None:
                    # Shadow coupled-gate audit: measures Goodhart Cascade rate WITHOUT blocking naive selection.
                    shadow = run_coupled_gate(
                        cand_dir,
                        backend,
                        parent_task_dir=parent.path,
                        require_determinism_repeat=True,
                        strict_network_check=config.strict_network_check,
                    )
                    shadow_coupled_passed = shadow.passed
                    shadow_failed_stage = shadow.failed_stage

                evals = None
                metrics = None
                weak_pruned = False
                is_frontier_break = False
                if gate_report.passed and cand_dir is not None:
                    check_stopped()
                    loaded_cand = load_task_dir(cand_dir)
                    use_pruning = config.strong_first_pruning and not config.frontier_break
                    evals = evaluate_candidate_on_ladder(
                        loaded_cand.path, ladder, backend, agent_runner,
                        max_workers=config.ladder_workers, strong_first_pruning=use_pruning,
                    )
                    nov = prompt_novelty(parent.instruction, loaded_cand.instruction)
                    weak_pruned = not any(row["tier"] == "weak" for row in evals)
                    if weak_pruned:
                        metrics = replace(score_task(0.0, 0.0, fidelity=1.0, novelty=nov), fitness=0.0)
                    else:
                        metrics = compute_ladder_metrics(evals, novelty=nov)

                    if config.frontier_break and _is_frontier_break_metrics(metrics):
                        assert metrics is not None
                        is_frontier_break = True
                        metrics = _calibrated_frontier_break_metrics(metrics)
                        if best_fb is None or metrics.fitness > best_fb[2].fitness:
                            best_fb = (cand_dir, evals, metrics, operator.name)
                    elif not weak_pruned and metrics is not None and (
                        best_cand is None or metrics.fitness > best_cand[2].fitness
                    ):
                        best_cand = (cand_dir, evals, metrics, operator.name)

                rec = {
                    "generation": gen,
                    "arm": config.arm,
                    "seed_id": parent.seed_id,
                    "parent_id": parent.task_id,
                    "domain": parent.domain,
                    "candidate_idx": c_idx,
                    "operator": operator.name,
                    "gate_mode": gate_report.gate_mode,
                    "gate_passed": gate_report.passed,
                    "failed_stage": gate_report.failed_stage,
                    "gate_details": gate_report.details,
                    "shadow_coupled_passed": shadow_coupled_passed,
                    "shadow_failed_stage": shadow_failed_stage,
                    "weak_pruned": weak_pruned,
                    "frontier_break_candidate": is_frontier_break,
                    "metrics": metrics.to_dict() if metrics else None,
                }
                record_candidate(rec)

                if (
                    config.adaptive_candidates
                    and config.arm != "best_of_n"
                    and _should_early_stop(metrics, config.adaptive_threshold)
                ):
                    break

            check_stopped()
            return {"parent": parent, "best_cand": best_cand, "best_fb": best_fb}

        try:
            if config.seed_workers > 1:
                with ThreadPoolExecutor(max_workers=config.seed_workers) as executor:
                    outcomes = list(executor.map(evolve_parent, current_tasks))
                parent_order = {parent.task_id: index for index, parent in enumerate(current_tasks)}
                gen_telemetry.sort(key=lambda row: (parent_order[row["parent_id"]], row["candidate_idx"]))
            else:
                outcomes = [evolve_parent(parent) for parent in current_tasks]
        except ClaudeQuotaExhausted as exc:
            return stop_for_quota(exc, gen)

        admitted_fb_seeds: set[str] = set()
        if config.frontier_break:
            by_domain: dict[str, list[dict[str, Any]]] = {}
            for outcome in outcomes:
                by_domain.setdefault(outcome["parent"].domain, []).append(outcome)
            for domain_outcomes in by_domain.values():
                cap = _frontier_break_cap(len(domain_outcomes), config.frontier_break_max_fraction)
                if cap <= 0:
                    continue
                requesters = [
                    o for o in domain_outcomes
                    if o["best_fb"] is not None and (
                        o["best_cand"] is None or o["best_fb"][2].fitness > o["best_cand"][2].fitness
                    )
                ]
                requesters.sort(key=lambda o: (-o["best_fb"][2].fitness, o["parent"].seed_id))
                admitted_fb_seeds.update(o["parent"].seed_id for o in requesters[:cap])

        selections: list[tuple[HarborTaskDir, dict[str, Any]]] = []
        for outcome in outcomes:
            parent = outcome["parent"]
            use_fb = parent.seed_id in admitted_fb_seeds and outcome["best_fb"] is not None
            chosen = outcome["best_fb"] if use_fb else outcome["best_cand"]
            if chosen is not None:
                chosen_dir, best_evals, best_metrics, best_operator = chosen
                selected_dest = sel_root / chosen_dir.name
                if selected_dest.exists():
                    shutil.rmtree(selected_dest)
                shutil.copytree(chosen_dir, selected_dest, symlinks=True)
                sel_task = load_task_dir(selected_dest)
                fallback = False
            else:
                sel_task = _write_fallback_copy(parent, sel_root)
                best_evals = evaluate(sel_task.path)
                best_metrics = compute_ladder_metrics(best_evals, novelty=0.0)
                best_operator = "fallback"
                fallback = True
            task_rec: dict[str, Any] = {
                "task_id": sel_task.task_id,
                "seed_id": sel_task.seed_id,
                "domain": sel_task.domain,
                "generation": gen,
                "arm": config.arm,
                "operator_used": best_operator,
                "fallback": fallback,
                "evals": best_evals,
                "metrics": best_metrics.to_dict() if best_metrics else None,
            }
            if config.frontier_break:
                task_rec["frontier_break"] = use_fb
            selections.append((sel_task, task_rec))

        next_tasks = [task for task, _ in selections]
        gen_selected_records = [record for _, record in selections]
        write_dataset_inventory(sel_root, f"{config.arm}_g{gen}", [t.path for t in next_tasks])
        gen_summary = {
            **_summarize_gen_records(gen_selected_records),
            "candidates_evaluated": len(gen_telemetry),
            "gate_yield": round(mean(1.0 if r["gate_passed"] else 0.0 for r in gen_telemetry), 4)
            if gen_telemetry
            else 0.0,
        }
        if config.frontier_break:
            fb_count = sum(1 for r in gen_selected_records if r.get("frontier_break"))
            gen_summary["frontier_break_count"] = fb_count
            gen_summary["frontier_break_rate"] = round(fb_count / len(gen_selected_records), 4) if gen_selected_records else 0.0
        shadow_checked = [r for r in gen_telemetry if r["shadow_coupled_passed"] is not None]
        if shadow_checked:
            gen_summary["goodhart_cascade_rate"] = round(
                mean(0.0 if r["shadow_coupled_passed"] else 1.0 for r in shadow_checked), 4
            )
        # Outer-loop Meta-Evolver updates Playbook after every generation for the `rsi` arm
        # (ensuring `--resume` with larger `--generations` immediately picks up playbook_g{gen}.json!).
        gen_payload = {
            "generation": gen, "arm": config.arm, "summary": gen_summary, "tasks": gen_selected_records,
        }
        summary["by_generation"][f"g{gen}"] = gen_summary
        if config.arm == "rsi":
            try:
                active_playbook = update_playbook(gen_telemetry, gen)
            except ClaudeQuotaExhausted as exc:
                _write_json(gen_eval_path, {**gen_payload, "meta_pending": True})
                return stop_for_quota(exc, gen)

        _write_json(gen_eval_path, gen_payload)
        current_tasks = next_tasks

    # Optional clean held-out cross-family evaluation on final generation (eliminates winner's curse)
    if held_out_ladder:
        held_out = evaluate_held_out(
            outdir / f"g{config.generations}_selected", held_out_ladder, backend, agent_runner,
            out_path=outdir / f"g{config.generations}_held_out.json",
            generation=config.generations, arm=config.arm, max_workers=config.ladder_workers,
            resume=config.resume,
        )
        summary["held_out_final_pass_rate"] = held_out["pass_rate_by_model"]
        summary["held_out_final_error_rate"] = held_out["error_rate_by_model"]
        if held_out.get("fallback_trials_by_model"):
            summary["held_out_final_fallback_trials"] = held_out["fallback_trials_by_model"]

    save_summary()
    if config.resume:
        quota_path.unlink(missing_ok=True)
    return summary


def _summarize_gen_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r["metrics"] for r in records if r.get("metrics")]
    fallbacks = sum(1 for r in records if r.get("fallback"))
    evolved_rate = round(1.0 - fallbacks / len(records), 4) if records else 0.0
    if not scored:
        return {
            "tasks": len(records),
            "scored": 0,
            "fallbacks": fallbacks,
            "evolution_success_rate": evolved_rate,
            "mean_fitness": None,
            "mean_slope": None,
            "saturation_rate": None,
        }
    return {
        "tasks": len(records),
        "scored": len(scored),
        "fallbacks": fallbacks,
        "evolution_success_rate": evolved_rate,
        "mean_fitness": round(mean(m["fitness"] for m in scored), 4),
        "mean_slope": round(mean(m["slope"] for m in scored), 4),
        "saturation_rate": round(mean(1.0 if m["saturated"] else 0.0 for m in scored), 4),
    }
