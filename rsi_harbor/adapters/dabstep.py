"""Deterministic scoring of DABstep's public development questions."""

from __future__ import annotations

from collections import Counter
import inspect
import json
import math
from pathlib import Path
import re
import shlex
from typing import Any

from ..asset_store import AssetStore
from ..task_format import HarborTaskSpec
from .base import BaseBenchmarkAdapter


_CONTEXT_FILES = (
    "payments.csv", "fees.json", "manual.md", "merchant_category_codes.csv",
    "merchant_data.json", "payments-readme.md", "acquirer_countries.csv",
)


def _number(text: str) -> float | None:
    compact = re.sub(r"[\s$%]", "", text)
    if "," in compact and not re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", compact):
        return None
    try:
        number = float(compact.replace(",", ""))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _list_item(text: str) -> float | str:
    number = _number(text)
    return number if number is not None else text.strip().casefold()


def _answer_matches(prediction: str, gold: str) -> bool:
    expected = _number(gold)
    if expected is not None:
        actual = _number(prediction)
        return actual is not None and math.isclose(actual, expected, rel_tol=1e-4, abs_tol=1e-4)
    key, _, value = gold.partition(":")
    expected = _number(value) if ";" not in gold else None
    if expected is not None:
        actual_key, _, actual_value = prediction.partition(":")
        return actual_key.strip().casefold() == key.strip().casefold() and _answer_matches(actual_value, value)
    delimiter = ";" if ";" in gold else ","
    if delimiter in gold:
        return Counter(map(_list_item, prediction.split(delimiter))) == Counter(map(_list_item, gold.split(delimiter)))
    return prediction.strip().casefold() == gold.strip().casefold()


def _write_answer(answer: str) -> str:
    return (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f"printf '%s\\n' {shlex.quote(answer)} > \"${{WORKSPACE_DIR:-$PWD}}/answer.txt\"\n"
    )


def _build_task(
    task_id: str, question: str, guidelines: str, answer: str,
    *, asset_refs: dict[str, dict[str, str]] | None = None,
    context: dict[str, bytes] | None = None, metadata: dict[str, Any] | None = None,
) -> HarborTaskSpec:
    number = _number(answer)
    key, _, value = answer.partition(":")
    keyed_number = _number(value) if ";" not in answer else None
    if number is not None:
        perturbed = str(number + max(1.5, abs(number) * 0.01))
    elif keyed_number is not None:
        perturbed = f"{key}:{keyed_number + max(1.5, abs(keyed_number) * 0.01)}"
    elif ";" in answer or "," in answer:
        perturbed = answer.rsplit(";" if ";" in answer else ",", 1)[0]
    else:
        perturbed = "no" if answer.strip().casefold() == "yes" else "US"
    wrong = [candidate for candidate in ("UNKNOWN", perturbed, "0", "-999")
             if not _answer_matches(candidate, answer)]
    decoy_1 = wrong[0]
    decoy_2 = next(candidate for candidate in wrong[1:] if not _answer_matches(candidate, decoy_1))
    scorer = "\n\n".join(inspect.getsource(fn) for fn in (_number, _list_item, _answer_matches))
    test_script = f"""#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${{VERIFIER_LOG_DIR:-/logs/verifier}}"
mkdir -p "$LOG_DIR"
python3 -I - "${{WORKSPACE_DIR:-$PWD}}" "$LOG_DIR" <<'PY'
from collections import Counter
import math
from pathlib import Path
import re
import sys

gold = {answer!r}
{scorer}
answer_path = Path(sys.argv[1]) / 'answer.txt'
try:
    actual = answer_path.read_text(encoding='utf-8') if answer_path.is_file() and answer_path.stat().st_size <= 65536 else None
except (OSError, UnicodeError):
    actual = None
score = float(actual is not None and _answer_matches(actual, gold))
(Path(sys.argv[2]) / 'reward.txt').write_text(f'{{score:.1f}}\\n', encoding='utf-8')
PY
"""
    return HarborTaskSpec(
        task_id=f"{task_id}_g0", seed_id=task_id, domain="dabstep", generation=0,
        arm="seed", parent_id=None, operator_used="seed", capability_tag="payment_analytics",
        capability_invariants=["Use the provided payment and reference data.",
                               "Write the final answer in the requested format."],
        instruction=(f"Inspect the payment context files in the workspace.\n\n{question}\n\n"
                     f"{guidelines}\n\nWrite only the final answer value to `answer.txt` in the workspace "
                     "(`workspace/answer.txt`)."),
        solve_script=_write_answer(answer), test_script=test_script,
        decoys={"decoy_01_empty_or_na.sh": _write_answer(decoy_1),
                "decoy_02_perturbed.sh": _write_answer(decoy_2)},
        extra_environment_bytes={f"workspace/{name}": blob for name, blob in (context or {}).items()},
        asset_refs=asset_refs or {}, extra_metadata=metadata or {},
        verifier_timeout_sec=30.0, agent_timeout_sec=180.0,
    )


class DABstepAdapter(BaseBenchmarkAdapter):
    domain = "dabstep"

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        context = {
            "payments.csv": b"id,mcc,amount,country,fraud\n1,5812,100,NL,0\n2,5812,40,BE,1\n3,5411,20,NL,1\n",
            "fees.json": b'{"5812": 0.02, "5411": 0.01}\n',
            "manual.md": b"The fee is the payment amount multiplied by the MCC rate.\n",
            "merchant_category_codes.csv": b"mcc,description\n5812,Restaurants\n5411,Grocery\n",
        }
        return [
            _build_task("dabstep_01", "What is the total fee on fraudulent payments?",
                        "Answer with a number in EUR.", "1.00", context=context),
            _build_task("dabstep_02", "What countries have fraudulent restaurant payments?",
                        "Answer with the comma-separated country codes.", "BE", context=context),
        ]

    def default_operators(self) -> list[dict[str, Any]]:
        return [
            {"name": "multi_rule_fee_interaction", "weight": 1.0,
             "description": "Combine fee tiers, schemes, acquirers, and merchant categories.",
             "instructions": "Add interacting eligibility rules that require joining payment and fee context.",
             "verifier_pattern": "Include a transaction that meets each rule individually but fails their conjunction."},
            {"name": "programmatic_mutation_recheck", "weight": 1.0,
             "description": "Require a program that recomputes its answer on fresh payment data.",
             "instructions": "Require solution.py to read the context and produce answer.txt for the supplied payments.csv.",
             "verifier_pattern": "Run solution.py against the primary and a hidden mutated payments.csv and score both answers."},
            {"name": "edge_case_exception_slice", "weight": 1.0,
             "description": "Add a date, conversion, or fraud threshold boundary.",
             "instructions": "Require the agent to apply an exception to a precisely defined transaction slice.",
             "verifier_pattern": "Include payments on both sides of the boundary and exactly at the cutoff."},
        ]

    def default_difficulty_guidance(self) -> str:
        return (
            "Combine payment data with fee rules in fees.json and manual.md, and join merchant_data.json "
            "and merchant_category_codes.csv where relevant. Increase the reasoning through rule interactions "
            "and boundary cases while keeping the question and output format concise."
        )

    def load_external_seeds(
        self, source_path: Path, limit: int | None = None, *, asset_store: AssetStore | None = None,
    ) -> list[HarborTaskSpec]:
        if limit is not None and limit <= 0:
            return []
        root = Path(source_path).resolve() / "data"
        dev_path = root / "tasks" / "dev.jsonl"
        if dev_path.resolve() != dev_path:
            raise ValueError("DABstep requires the public dev file at data/tasks/dev.jsonl")
        with dev_path.open(encoding="utf-8") as source:
            items = [json.loads(line) for line in source if line.strip()][:limit]
        if not items:
            return []
        store = asset_store if asset_store is not None else AssetStore()
        refs = {}
        for name in _CONTEXT_FILES:
            file = root / "context" / name
            if file.resolve() != file:
                raise ValueError(f"Expected a DABstep context file at {file}")
            refs[f"workspace/{name}"] = {"sha256": store.put_file(file), "mode": "ro"}
        return [
            _build_task(f"dabstep_dev_{item['task_id']}", item["question"], item["guidelines"], item["answer"],
                        asset_refs=refs, metadata={"benchmark": "dabstep", "split": "dev",
                                                   "source_task_id": str(item["task_id"]), "level": item["level"]})
            for item in items
        ]
