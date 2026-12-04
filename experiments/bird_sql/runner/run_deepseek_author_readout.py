"""Score DeepSeek on the two frozen BIRD G0–G3 suites."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import sys

from run_bird_deepseek_swap import CAP, DeploymentClient, StrictBackend
from run_bird_exp_v2 import solver_prompt, write_json

ARMS = ("rsi", "static")
MODEL = "deepseek"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def suite_manifest(source, jobs):
    manifest = {}
    for _, _, _, path in jobs:
        names = [path / "instruction.md", path / "environment/workspace/schema.sql"]
        names.extend(p for p in (path / "tests").rglob("*") if p.is_file())
        for file in names:
            key = file.relative_to(source).as_posix()
            if key not in manifest:
                manifest[key] = digest(file)
    return manifest


class Solver(DeploymentClient):
    def complete(self, model, messages, **kwargs):
        prompt = messages[0]["content"]
        if "Business source rule." in prompt:
            prompt = prompt.replace("against two snapshots", "against multiple snapshots", 1)
        return super().complete(model, [{"role": "user", "content": prompt}], **kwargs)


def prime_g0(client, jobs, reference):
    reused = set()
    for _, gen, _, task in jobs:
        if gen != 0:
            continue
        payload = client.api_payload(MODEL, [{"role": "user", "content": solver_prompt(task)}])
        key = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        name = key + ".json"
        original = reference / "spool/inference" / name
        dest = client.root / "inference" / name
        if original.exists():
            reply = read(original)
            if reply.get("finish_reason") == "stop" and reply.get("content"):
                if not dest.exists():
                    shutil.copyfile(original, dest)
                if digest(original) == digest(dest):
                    reused.add(key)
    return reused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--g0-reference", type=Path)
    args = parser.parse_args()
    key = sys.stdin.readline().strip()
    if not key:
        parser.error("Expected the authorized MaaS credential on stdin")
    source = args.source
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    if (source / "exit-code").read_text().strip() != "0":
        raise ValueError("The source study must have completed")
    prior = read(source / "results.json")
    plan = prior["plan"]
    if plan["generations"] != 3 or plan["qwen_cap"] != CAP or tuple(plan["arms"]) != ARMS:
        raise ValueError("Expected the completed paired 120k desktop study")
    locks = read(source / "pre-holdout-lock.json")
    for item in locks:
        if digest(source / item["file"]) != item["sha256"]:
            raise ValueError(f"Original lock verification failed: {item['file']}")

    jobs = []
    for arm in ARMS:
        for gen in range(4):
            checkpoint = read(source / arm / f"g{gen}_eval.json")
            if [row["seed_id"] for row in checkpoint["tasks"]] != plan["seed_ids"]:
                raise ValueError("Cohort differs from the original plan")
            for row in checkpoint["tasks"]:
                jobs.append((arm, gen, row, source / arm / f"g{gen}_selected" / row["task_id"]))
    manifest = suite_manifest(source, jobs)
    saved = out / "locked-inputs.json"
    if saved.exists() and read(saved) != manifest:
        raise ValueError("The selected task or its verifier changed since the supplement began")
    write_json(saved, manifest)
    client = Solver(out / "spool", key, CAP, max_inflight_per_model=12, balance_deployments=True)
    if len(client.deployments.get(MODEL, ())) != 3:
        raise ValueError("Expected all three qualified DeepSeek deployments")
    reused = prime_g0(client, jobs, args.g0_reference) if args.g0_reference else set()
    print(f"Verified {len(jobs)} locked scoring rows; preloaded {len(reused)} exact G0 prompts.", flush=True)
    backend = StrictBackend(out, plan["image"], client, plan["backend"])
    trial_dir = out / "scores"
    trial_dir.mkdir(exist_ok=True)

    def score(job):
        arm, gen, row, task = job
        path = trial_dir / f"{arm}-g{gen}-{row['seed_id']}.json"
        if path.exists():
            return read(path)
        trial = backend.run_trial(task, "text", MODEL)
        result = {"arm": arm, "generation": gen, "seed_id": row["seed_id"], "task_id": row["task_id"],
                  "fallback": row["fallback"], "passed": trial.passed,
                  "error": trial.error, "error_reason": trial.error_reason,
                  "latency_seconds": trial.latency_seconds}
        write_json(path, result)
        print(f"{arm} G{gen} {row['seed_id']} {'pass' if trial.passed else 'fail'}", flush=True)
        return result

    with ThreadPoolExecutor(max_workers=12) as pool:
        scores = list(pool.map(score, jobs))
    if any(row["error"] for row in scores) or suite_manifest(source, jobs) != manifest:
        raise ValueError("Incomplete scores or changed frozen tasks")

    for arm in ARMS:
        for gen, row in enumerate(prior["comparison"][arm]):
            subset = [record for record in scores if record["arm"] == arm and record["generation"] == gen]
            row["counts"][MODEL] = Counter("pass" if record["passed"] else "fail" for record in subset)
    completions = []
    for path in sorted((out / "spool/inference").glob("*.json")):
        value = read(path)
        completions.append({"id": path.stem, "deployment": value.get("deployment"),
                            "served_model": value.get("served_model"), "usage": value.get("usage"),
                            "g0_reused": path.stem in reused, "finish_reason": value["finish_reason"]})
    prior["supplement"] = {"label": "DeepSeek V4.1 Flash (task author, post-hoc)",
                           "model": plan["author"], "reasoning_effort": "high", "max_tokens": CAP,
                           "selection_feedback": False, "selection_runs": list(ARMS),
                           "score_rows": len(scores), "locked_files": len(manifest),
                           "unique_completions": len(completions), "g0_reused": len(reused)}
    write_json(out / "deepseek-scores.json", scores)
    write_json(out / "deepseek-completions.json", completions)
    write_json(out / "results-with-deepseek.json", prior)
    print(json.dumps(prior["supplement"]), flush=True)


if __name__ == "__main__":
    main()
