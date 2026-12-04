"""DeepSeek evolves BIRD-SQL tasks using Qwen and Hy4 feedback; GPT stays held out."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import sys
import time
from threading import Lock
from types import SimpleNamespace

from audit_exp_v2 import main as audit
from bird_business_source import BusinessSourceEvolver, PROTOCOL
from rsi_harbor.engine import EngineConfig, LadderModel, run_evolution
from rsi_harbor.task_format import discover_tasks
from run_bird_deepseek_swap import (
    AUTHOR_RETRY_CAP, CAP, AuthorDeploymentClient, DeploymentClient,
    MetaDeploymentClient, RepairableMetaEvolver, StrictBackend,
)
from run_bird_exp_v2 import MODELS, solver_prompt, write_json

ARMS = ("rsi", "static")
HY = "hy4-flash"
LADDER = [LadderModel("qwen", "strong", "text"), LadderModel(HY, "weak", "text")]
HOLDOUT = (0, 3)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class PanelClient(DeploymentClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.bridge_locks = {}

    def complete(self, model, messages, **kwargs):
        prompt = "\n\n".join(message["content"] for message in messages)
        if "Business source rule." in prompt:
            prompt = prompt.replace("against two snapshots", "against multiple snapshots", 1)
        if model == "qwen":
            return super().complete(model, [{"role": "user", "content": prompt}], **kwargs)
        role, expected = ("hy_solve", HY) if model == HY else ("solve", MODELS["codex"])
        key = hashlib.sha256(f"{role}\n{prompt}".encode()).hexdigest()
        request = self.root / "requests" / f"{key}.json"
        response = self.root / "responses" / request.name
        with self.bridge_locks.setdefault(key, Lock()):
            if not request.exists():
                write_json(request, {"id": key, "role": role, "prompt": prompt})
            deadline = time.monotonic() + 1800
            while not response.exists() and time.monotonic() < deadline:
                time.sleep(1)
            if not response.exists():
                raise RuntimeError(f"{expected} bridge timed out")
            receipt = read(response)
            if receipt["error"] or receipt["model"] != expected:
                raise RuntimeError(f"{expected} request failed: {receipt['error'] or 'wrong model'}")
            return SimpleNamespace(content=receipt["content"], finish_reason=receipt.get("finish_reason", "stop"))


def prime_qwen(client, tasks, reference):
    reused = 0
    for task in tasks:
        prompt = solver_prompt(task.path)
        payload = client.api_payload("qwen", [{"role": "user", "content": prompt}])
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        source = reference / "spool/inference" / f"{digest}.json"
        target = client.root / "inference" / source.name
        if source.is_file() and not target.exists():
            shutil.copyfile(source, target)
            reused += 1
    print(f"Imported {reused} exact Qwen G0 request receipts", flush=True)


def selected(root, arm, gen):
    return [(row, root / arm / f"g{gen}_selected" / row["task_id"])
            for row in read(root / arm / f"g{gen}_eval.json")["tasks"]]


def freeze(root):
    manifest = []
    for arm in ARMS:
        for gen in range(4):
            checkpoint = root / arm / f"g{gen}_eval.json"
            manifest.append({"file": str(checkpoint.relative_to(root)),
                             "sha256": hashlib.sha256(checkpoint.read_bytes()).hexdigest()})
            if gen not in HOLDOUT:
                continue
            for _, task in selected(root, arm, gen):
                files = [task / "instruction.md", task / "environment/workspace/schema.sql",
                         *sorted((task / "tests/fixtures").glob("*"))]
                for file in files:
                    if file.is_file():
                        with file.open("rb") as stream:
                            digest = hashlib.file_digest(stream, "sha256").hexdigest()
                        manifest.append({"file": str(file.relative_to(root)), "sha256": digest})
    saved = root / "pre-holdout-lock.json"
    if saved.exists() and read(saved) != manifest:
        raise ValueError("Frozen task or evaluation artifact changed")
    write_json(saved, manifest)


def test_holdout(root, backend):
    jobs = []
    for arm in ARMS:
        for generation in HOLDOUT:
            jobs.extend((arm, generation, row, path) for row, path in selected(root, arm, generation))

    def score(job):
        arm, generation, row, path = job
        trial = backend.run_trial(path, "text", "codex")
        return {"arm": arm, "generation": generation, "seed_id": row["seed_id"],
                "task_id": row["task_id"], "passed": trial.passed, "error": trial.error,
                "error_reason": trial.error_reason, "latency_seconds": trial.latency_seconds}

    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(score, jobs))
    write_json(root / "holdout.json", records)
    return records


def summarize(root, plan, held):
    curves = {}
    for arm in ARMS:
        curves[arm] = []
        for generation in range(4):
            checkpoint = read(root / arm / f"g{generation}_eval.json")
            counts = {model: Counter() for model in ("qwen", HY)}
            for task in checkpoint["tasks"]:
                for trial in task["evals"]:
                    counts[trial["model"]]["pass" if trial["passed"] else "fail"] += 1
            if generation in HOLDOUT:
                counts["codex"] = Counter("pass" if row["passed"] else "fail" for row in held
                                           if row["arm"] == arm and row["generation"] == generation)
            curves[arm].append({"generation": generation, "counts": counts,
                                "fallbacks": sum(row["fallback"] for row in checkpoint["tasks"]),
                                **({"summary": checkpoint["summary"]} if "summary" in checkpoint else {})})
    write_json(root / "results.json", {"plan": plan, "comparison": curves})
    print(json.dumps(curves), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    key = sys.stdin.readline().strip()
    if not key:
        parser.error("Expected the authorized MaaS credential on stdin.")
    root = args.out
    root.mkdir(parents=True, exist_ok=True)
    ref = read(args.reference / "plan.json")
    tasks = discover_tasks(args.dataset)
    ids = [task.seed_id for task in tasks]
    if ids != ref["seed_ids"] or ref["api_output_tokens"] != CAP:
        raise ValueError("Expected the locked eight-seed 120k reference cohort")
    plan = dict(seed_ids=ids, generations=3, arms=ARMS, seed=ref["seed"],
                candidate_budget=ref["candidate_budget"], early_stop_threshold=ref["early_stop_threshold"],
                image=ref["image"], backend=ref["backend"], author=MODELS["deepseek"], author_cap=CAP,
                author_retry_cap=AUTHOR_RETRY_CAP, meta=MODELS["deepseek"], meta_reasoning="none",
                meta_cap=CAP, qwen=MODELS["qwen"], qwen_cap=CAP, hy=HY, codex=MODELS["codex"],
                cli_caps="provider defaults", hy_protocol="WorkBuddy desktop 5.12.3; fresh task, SQL-only instruction, observed zero-credit receipt", codex_effort="medium", codex_in_ladder=False,
                holdout_generations=HOLDOUT, ladder=[model.to_dict() for model in LADDER],
                g0_source=args.reference.name, task_protocol=PROTOCOL,
                g0_kinds="Exact Qwen cache reuse where available; Hy fresh; GPT scored after lock")
    plan = json.loads(json.dumps(plan))
    if (root / "plan.json").exists() and read(root / "plan.json") != plan:
        raise ValueError("Existing plan differs from requested experiment")
    write_json(root / "plan.json", plan)
    panel = PanelClient(root / "spool", key, CAP, balance_deployments=True)
    if not all(panel.deployments.get(role) for role in ("qwen", "deepseek")):
        raise ValueError("Expected qualified Qwen and DeepSeek deployments")
    prime_qwen(panel, tasks, args.reference)
    author = AuthorDeploymentClient(root / "author", key, CAP, balance_deployments=True)
    meta = MetaDeploymentClient(root / "meta", key, CAP, balance_deployments=True, reasoning_effort="none")
    for client in (author, meta):
        for attr in ("inflight", "routing_lock", "active_deployments", "next_deployment"):
            setattr(client, attr, getattr(panel, attr))
    backend = StrictBackend(root, plan["image"], panel, plan["backend"])

    def evolve(arm):
        print(f"Starting {arm}", flush=True)
        run_evolution(
            args.dataset, root / arm, backend, BusinessSourceEvolver(author, "deepseek", max_tokens=CAP),
            LADDER, EngineConfig(arm=arm, generations=3, candidates_per_seed=plan["candidate_budget"],
                                 adaptive_candidates=True, adaptive_threshold=plan["early_stop_threshold"],
                                 seed=plan["seed"], resume=True, lineage_workers=8, model_workers=2),
            meta_evolver=RepairableMetaEvolver(meta, "deepseek", max_tokens=CAP) if arm == "rsi" else None,
        )
        print(f"{arm} G0–G3 complete", flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(evolve, ARMS))
    previous_argv = sys.argv
    try:
        sys.argv = ["audit_exp_v2.py", "--run", str(root)]
        if audit():
            raise ValueError("Final Docker replay failed")
    finally:
        sys.argv = previous_argv
    freeze(root)
    print("Both arms locked; starting GPT hold-out", flush=True)
    held = test_holdout(root, backend)
    summarize(root, plan, held)


if __name__ == "__main__":
    main()
