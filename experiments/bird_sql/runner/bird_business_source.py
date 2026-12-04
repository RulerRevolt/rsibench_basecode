"""Evolve BIRD tasks that require choosing a data source from business rules."""

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import time

from rsi_harbor.adapters import bird_grader
from rsi_harbor.adapters.bird_evolution import candidate_query, read_contract, require_query
from rsi_harbor.adapters.bird_external import build_sqlite_task, primary_only, readonly
from rsi_harbor.engine import LLMEvolver
from src.llm_client import extract_json_object


FIELDS = {"question", "source_sql", "alternative_sql", "reference_sql", "check_sql", "wrong_queries", "ordered"}
CUTOFF = "2026-06-30"
PROTOCOL = "business source selection with source-swap and policy-only counterfactuals"


def relation_names(generation):
    return f"batch_{generation}_m", f"batch_{generation}_n", f"batch_{generation}_register"


def resolve_source(generation):
    first, second, register = relation_names(generation)
    predicate = (
        f"review_state = 'approved' AND coverage = 'full' "
        f"AND valid_from <= '{CUTOFF}' AND valid_through >= '{CUTOFF}'"
    )
    return " UNION ALL ".join(
        f"SELECT * FROM {name} WHERE EXISTS (SELECT 1 FROM {register} "
        f"WHERE relation_name = '{name}' AND {predicate})"
        for name in (first, second)
    )


def bind_source(sql, source):
    """Supply the source rows before the author SQL, preserving existing CTEs."""
    match = re.match(r"^WITH\s+(RECURSIVE\s+)?", sql, flags=re.IGNORECASE)
    if match:
        prefix = "WITH RECURSIVE" if match[1] else "WITH"
        return f"{prefix} policy_rows AS ({source}), {sql[match.end():]}"
    return f"WITH policy_rows AS ({source})\n{sql}"


def prompt(parent, operator, playbook, generation, slot, repair):
    fixtures, _ = read_contract(parent)
    question = parent.instruction.split("\n\nBusiness source rule.", 1)[0]
    return (
        "Write one executable SQLite benchmark task that advances the parent business question. "
        "The new task must use a pair of plausible, identically shaped data feeds with conflicting rows. "
        "The runner assigns neutral table names and handles source choice with a review, coverage, and effective-date rule. "
        "It swaps the two feeds in a hidden copy of the public data. Do not name a preferred table or embed a routing hint. "
        "Describe the fields in the incoming business data by their column names and ask a concrete relational question. "
        "Do not repeat platform instructions, source names, or the parent's source policy.\n\n"
        "Return one JSON object with exactly these keys.\n"
        "question: the business question before the runner appends its source rule.\n"
        "source_sql: SELECT/WITH over existing schema that returns authoritative feed rows. "
        "Use natural business data. Scope the feed narrowly with business predicates if a relation has over 20,000 rows.\n"
        "alternative_sql: SELECT/WITH over existing schema yielding the same column names and SQLite types, "
        "but with plausible data differences that change the final result, such as an older reporting filter or adjusted measure. "
        "Do not use an empty feed, duplicate every row, or change the column layout.\n"
        "reference_sql and check_sql: two distinct correct SELECT/WITH queries. "
        "Both must use the CTE policy_rows, which is supplied for you and represents the currently applicable feed. "
        "They may join with existing dimensions. Leave the choice of physical table out of these queries.\n"
        "wrong_queries: two to four distinct executable SELECT/WITH queries that omit different relational requirements. "
        "Prefer wrong queries that would give a different result in real cases, not just rare ties. They may use policy_rows.\n"
        "ordered: boolean. Keep any requested row order and tie rules explicit.\n\n"
        "The authoritative result must differ between the original data and the original answer-changing mutation. "
        "The parent solution must execute on the new snapshots and give a different result at least once. "
        "Keep queries bounded and set-based. Do not generate DDL or scripts.\n\n"
        f"Generation {generation}, candidate slot {slot}. Operator {operator.name}. {operator.instructions}\n"
        f"Verifier guidance: {operator.verifier_pattern}\n"
        f"Difficulty guidance: {playbook.domains[parent.domain].difficulty_guidance}\n"
        f"Playbook guardrails: {playbook.global_guardrails}\n\n"
        f"Parent question:\n{question}\nParent reference:\n{(fixtures / 'reference.sql').read_text()}\n"
        f"Public schema:\n{(parent.workspace_dir / 'schema.sql').read_text()}\n"
        + (f"Previous gate feedback: {repair}\n" if repair else "")
    )


def materialize_snapshot(origin, destination, generation, approved_sql, alternate_sql, swap, disqualification):
    for query in (approved_sql, alternate_sql):
        result = candidate_query(origin, query, "feed construction")
        if not result[1]:
            raise ValueError("both feeds must contain records")
    first, second, register = relation_names(generation)
    approved, alternate = (second, first) if swap else (first, second)
    with closing(readonly(origin)) as source, closing(sqlite3.connect(":memory:")) as target:
        source.backup(target)
        deadline = time.monotonic() + 15
        target.set_progress_handler(lambda: time.monotonic() >= deadline, 5000)
        try:
            target.execute(f"CREATE TABLE {approved} AS {approved_sql}")
            target.execute(f"CREATE TABLE {alternate} AS {alternate_sql}")
            schemas = [target.execute(f"PRAGMA table_info({name})").fetchall() for name in (first, second)]
            if schemas[0] != schemas[1]:
                raise ValueError("feeds must have the same column names and declared SQLite types; CAST derived fields consistently")
            target.execute(
                f"CREATE TABLE {register} (relation_name TEXT PRIMARY KEY, review_state TEXT, "
                "coverage TEXT, valid_from TEXT, valid_through TEXT)"
            )
            approved_policy = ("approved", "full", "2026-01-01", "2026-12-31")
            other_policy = list(approved_policy)
            other_policy[disqualification] = ("pending", "partial", "2027-01-01", "2026-03-31")[disqualification]
            target.executemany(f"INSERT INTO {register} VALUES (?, ?, ?, ?, ?)",
                               [(approved, *approved_policy), (alternate, *other_policy)])
            destination.write_bytes(target.serialize())
        except sqlite3.Error as error:
            raise ValueError(f"feed materialization on {origin.name}: {error}") from error


def flip_eligibility(public, destination, generation, swap):
    first, second, register = relation_names(generation)
    formerly_approved = second if swap else first
    with closing(readonly(public)) as original, closing(sqlite3.connect(":memory:")) as target:
        original.backup(target)
        target.execute(f"UPDATE {register} SET review_state = CASE relation_name WHEN ? THEN 'pending' ELSE 'approved' END",
                       (formerly_approved,))
        destination.write_bytes(target.serialize())


def build_candidate(parent, raw, operator, generation, arm, slot):
    if set(raw) != FIELDS or type(raw["ordered"]) is not bool:
        raise ValueError("business source proposal must follow the exact JSON contract")
    question, ordered = raw["question"], raw["ordered"]
    if not isinstance(question, str) or not question.strip():
        raise ValueError("expected a nonempty business question")
    names = relation_names(generation)
    if any(name in question.casefold() for name in names) or "policy_rows" in question.casefold():
        raise ValueError("question must describe the business rules without using routing implementation names")
    approved, alternate = map(require_query, (raw["source_sql"], raw["alternative_sql"]))
    wrong = raw["wrong_queries"]
    if not isinstance(wrong, list) or not 2 <= len(wrong) <= 4:
        raise ValueError("expected two to four executable semantic wrong queries")
    gold_sql, check_sql, *semantic = map(require_query, (raw["reference_sql"], raw["check_sql"], *wrong))
    if any(not re.search(r"\bpolicy_rows\b", sql, re.I) for sql in (gold_sql, check_sql)):
        raise ValueError("both solutions must read the builder-supplied policy_rows CTE")
    if any(re.search(r"\bpolicy_rows\s+AS\b", sql, re.I) for sql in (gold_sql, check_sql, *semantic)):
        raise ValueError("policy_rows is supplied by the runner and must not be redefined")
    if len({" ".join(sql.casefold().split()) for sql in (gold_sql, check_sql, *semantic)}) != len(semantic) + 2:
        raise ValueError("reference, independent check, and semantic wrong queries must be distinct")
    chooser = resolve_source(generation)
    reference, independent = (bind_source(sql, chooser) for sql in (gold_sql, check_sql))
    decoys = {f"semantic-{i}.sh": bind_source(sql, chooser) for i, sql in enumerate(semantic, 1)}
    for i, name in enumerate(names[:2], 1):
        decoys[f"fixed-feed-{i}.sh"] = bind_source(gold_sql, f"SELECT * FROM {name}")
    fixtures, contract = read_contract(parent)
    old_reference = (fixtures / "reference.sql").read_text(encoding="utf-8")
    public, hidden = (fixtures / name for name in (contract["snapshots"][0], contract["snapshots"][-1]))
    assignment = (sum(parent.seed_id.encode()) + generation + slot) % 2 == 0
    with TemporaryDirectory(prefix="bird-source-") as temp:
        directory = Path(temp)
        snapshots = [directory / name for name in ("public.sqlite", "swapped.sqlite", "eligibility.sqlite", "hidden.sqlite")]
        for path, origin, swap, invalid in zip((snapshots[0], snapshots[1], snapshots[3]), (public, public, hidden),
                                               (assignment, not assignment, not assignment), (0, 3, 1), strict=True):
            materialize_snapshot(origin, path, generation, approved, alternate, swap, invalid)
        flip_eligibility(snapshots[0], snapshots[2], generation, assignment)
        results = [candidate_query(path, reference, "reference") for path in snapshots]
        if any(not rows or not any(any(value is not None for value in row) for row in rows) for _, rows in results):
            raise ValueError("reference must give an informative answer on all snapshots")
        if not bird_grader.equal(results[0], results[1], ordered):
            raise ValueError("reference answer must stay the same when only the physical feed assignment switches")
        if bird_grader.equal(results[0], results[2], ordered):
            raise ValueError("changing the approved feed alone must change the answer")
        if bird_grader.equal(results[0], results[3], ordered):
            raise ValueError("the independent data mutation must change the authoritative result")
        matches = {label: [] for label in decoys}
        parent_matches = []
        for path, expected in zip(snapshots, results, strict=True):
            check = candidate_query(path, independent, "independent check", timeout=30)
            if not bird_grader.equal(expected, check, ordered):
                raise ValueError("both correct SQL queries must agree on all snapshots")
            parent_matches.append(bird_grader.equal(expected, candidate_query(path, old_reference, "parent reference"), ordered))
            for label, sql in decoys.items():
                matches[label].append(bird_grader.equal(expected, candidate_query(path, sql, label), ordered))
        if all(parent_matches):
            raise ValueError("parent answer still passes all snapshots; add a real task requirement")
        for label, outcomes in matches.items():
            if all(outcomes):
                raise ValueError(f"{label} still passes all snapshots; make the omitted condition affect the result")
            if label.startswith("fixed-feed-") and sum(outcomes[:2]) != 1:
                raise ValueError("each fixed feed must pass exactly one of the public and source-swapped snapshots")

        decoys["cached_primary.sh"] = primary_only(results[0])
        if len(decoys["cached_primary.sh"].encode()) > bird_grader.MAX_ANSWER_BYTES:
            raise ValueError("public result is too large for the cached-answer decoy")
        first, second, register = names
        instruction = (
            "Write one executable SQLite query to /workspace/answer.sql."
            + (" Preserve the result order requested below." if ordered else "")
            + f"\n\n{question.strip()}\n\nBusiness source rule. The tables {first} and {second} hold compatible alternative data feeds. "
            f"Use the records from the feed which has an approved review, full coverage, and a validity window "
            f"that includes {CUTOFF} (inclusive). The table {register} records these business properties, "
            "with relation_name matching each feed table name, review_state holding the review status, "
            "coverage holding the scope, and valid_from/valid_through holding the dates. "
            "Exactly one feed qualifies in each database. The answer must follow the rule on each snapshot."
        )
        return build_sqlite_task(
            task_id=f"{parent.seed_id}_{arm}_g{generation}_c{slot}", seed_id=parent.seed_id,
            parent_id=parent.task_id, generation=generation, arm=arm, operator=operator.name,
            capability_tag=parent.capability_tag, invariants=parent.capability_invariants,
            snapshots=snapshots, reference=reference, wrong=decoys, ordered=ordered,
            instruction=instruction, extra={**parent.rsi_meta.get("extra_metadata", {}), "business_source_generation": generation},
        )


class BusinessSourceEvolver(LLMEvolver):
    def evolve(self, parent, operator, playbook, generation, arm, candidate_idx, repair_feedback=""):
        request = prompt(parent, operator, playbook, generation, candidate_idx, repair_feedback)
        reply = self.client.complete(self.model, [{"role": "user", "content": request}],
                                     max_tokens=self.max_tokens, temperature=0.4, json_mode=True)
        raw = extract_json_object(reply.content, required_keys=tuple(sorted(FIELDS)))
        return build_candidate(parent, raw, operator, generation, arm, candidate_idx)
