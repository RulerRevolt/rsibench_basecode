"""ARC-AGI-2 grid synthesis tasks with isolated, exact-match scoring."""

from __future__ import annotations

from collections.abc import Callable
import inspect
import json
from pathlib import Path
import re

from ..task_format import HarborTaskDir, HarborTaskSpec
from .base import SCRIPT_PREVIEW_CHARS, BaseBenchmarkAdapter, _bound


Grid = list[list[int]]
Pair = tuple[Grid, Grid]

_ALLOWED_IMPORTS = (
    "__future__", "bisect", "collections", "collections.abc", "copy",
    "functools", "heapq", "itertools", "math", "operator", "typing",
)

_INSTRUCTION = """Inspect `task.json` in the workspace. Infer the deterministic grid transformation
that maps every `train` input to its output, then apply the same rule to novel grids.
The `test` entries show inputs only.

Write `solution.py` in the workspace with this function:

```python
def transform(grid: list[list[int]]) -> list[list[int]]:
    ...
```

Return a non-empty rectangular list of lists containing integers from 0 to 9.
Implement the rule in pure, deterministic Python. Leave the input grid unchanged.
The function receives its input directly and has no file, environment, network, or
process access. Use built-in operations or the supported standard library modules
`bisect`, `collections`, `copy`, `functools`, `heapq`, `itertools`, `math`,
`operator`, and `typing`. The verifier requires an exact match on every grid.

You can create `solution.py` with `write_file`, `python`, `bash`, or
`finish(files={"solution.py": ...})`.
"""


def _valid_grid(grid):
    return (
        type(grid) is list and bool(grid)
        and type(grid[0]) is list and bool(grid[0])
        and all(
            type(row) is list and len(row) == len(grid[0])
            and all(type(cell) is int and 0 <= cell <= 9 for cell in row)
            for row in grid
        )
    )


_WORKER = '''import builtins
import importlib
import json
import resource
import sys
from types import SimpleNamespace

allowed_modules = {}
for name in ALLOWED_IMPORTS:
    module = importlib.import_module(name)
    exports = getattr(module, "__all__", dir(module))
    allowed_modules[name] = SimpleNamespace(**{
        symbol: getattr(module, symbol) for symbol in exports
        if not symbol.startswith("_") and symbol not in {"attrgetter", "methodcaller"}
    })
allowed_modules["collections"].abc = allowed_modules["collections.abc"]
safe_builtins = {
    name: getattr(builtins, name)
    for name in (
        "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter",
        "float", "frozenset", "int", "isinstance", "issubclass", "iter", "len",
        "list", "map", "max", "min", "next", "object", "pow", "range", "repr",
        "reversed", "round", "set", "slice", "sorted", "str", "sum", "super",
        "tuple", "type", "zip", "Exception", "IndexError", "KeyError",
        "RuntimeError", "StopIteration", "TypeError", "ValueError", "__build_class__",
    )
}

def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if not level and name in allowed_modules:
        return allowed_modules[name if fromlist else name.split(".")[0]]
    raise ImportError(name)

safe_builtins["__import__"] = safe_import
source, grid = json.load(sys.stdin)
original = [row[:] for row in grid]
code = compile(source, "solution.py", "exec", dont_inherit=True)
namespace = {"__builtins__": safe_builtins, "__name__": "solution"}

# Apply a memory limit even when the verifier runs under LocalSandboxBackend.
_, hard_limit = resource.getrlimit(resource.RLIMIT_AS)
limit = 256 * 1024 * 1024
if hard_limit != resource.RLIM_INFINITY:
    limit = min(limit, hard_limit)
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

def restrict_runtime(event, args):
    if event == "builtins.id":
        return  # The JSON encoder uses object identity to detect cycles.
    if event != "exec" or args[0] is not code:
        raise PermissionError(event)

sys.addaudithook(restrict_runtime)
exec(code, namespace)
answer = namespace["transform"](grid)
if grid != original or not _valid_grid(answer):
    sys.exit(1)
json.dump(answer, sys.stdout, separators=(",", ":"))
'''


_VERIFIER = r'''
def score_task():
    logs = Path(sys.argv[2])
    score = 0.0
    try:
        source = read_solution(Path(sys.argv[1]) / "solution.py")
        if audit(source) and all(check(source, grid, expected) for grid, expected in PAIRS):
            score = 1.0
    except Exception:
        pass
    finally:
        for name, content in (
            ("reward.txt", f"{score:.1f}\n"),
            ("reward.json", json.dumps({"reward": score})),
        ):
            path = logs / name
            try:
                path.unlink(missing_ok=True)
            except IsADirectoryError:
                shutil.rmtree(path)
            path.write_text(content, encoding="utf-8")


def read_solution(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise ValueError("Expected a regular solution.py of at most 64 KiB")
        data = file.read(65537)
    if len(data) > 65536:
        raise ValueError("solution.py is too large")
    return data.decode("utf-8")


def audit(source):
    forbidden_names = {"open", "eval", "exec", "compile", "globals", "locals",
                       "vars", "getattr", "setattr", "delattr", "breakpoint",
                       "subprocess", "TESTS_DIR", "VERIFIER_LOG_DIR"}
    forbidden_paths = re.compile(r"/tests\b|/logs/verifier|TESTS_DIR|VERIFIER_LOG_DIR|reward\.(txt|json)")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name not in ALLOWED_IMPORTS for alias in node.names):
                return False
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                return False
            if any(alias.name.startswith("_") or alias.name == "*" for alias in node.names):
                return False
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in forbidden_names:
                return False
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in {
                "environ", "attrgetter", "methodcaller", "format", "format_map",
            }:
                return False
        elif isinstance(node, ast.MatchClass):
            if any(attr.startswith("_") for attr in node.kwd_attrs):
                return False
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            value = node.value if isinstance(node.value, str) else node.value.decode(errors="ignore")
            if "__" in value or forbidden_paths.search(value):
                return False
    return True


def check(source, grid, expected):
    result = subprocess.run(
        [sys.executable, "-I", "-c", WORKER],
        input=json.dumps([source, grid]), text=True, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, cwd="/", env={}, timeout=5.0,
    )
    if result.returncode != 0:
        return False
    answer = json.loads(result.stdout)
    return _valid_grid(answer) and answer == expected
'''


def _verifier_script(pairs: list[Pair]) -> str:
    validator = inspect.getsource(_valid_grid)
    child = f"ALLOWED_IMPORTS = {_ALLOWED_IMPORTS!r}\n{validator}\n{_WORKER}"
    return f'''#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${{VERIFIER_LOG_DIR:-/logs/verifier}}"
write_failure_reward() {{
    mkdir -p -- "$LOG_DIR"
    rm -rf -- "$LOG_DIR/reward.txt" "$LOG_DIR/reward.json"
    printf '%s\\n' '0.0' > "$LOG_DIR/reward.txt"
    printf '%s\\n' '{{"reward": 0.0}}' > "$LOG_DIR/reward.json"
}}
trap 'if (( $? != 0 )); then write_failure_reward; fi' EXIT
trap 'exit 1' HUP INT TERM
mkdir -p "$LOG_DIR"
python3 -I - "${{WORKSPACE_DIR:-$PWD}}" "$LOG_DIR" <<'PY'
import ast
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

PAIRS = {pairs!r}
ALLOWED_IMPORTS = {_ALLOWED_IMPORTS!r}

{_VERIFIER}

{validator}
WORKER = {child!r}
score_task()
PY
'''


def _write_solution(source: str) -> str:
    return f'''#!/usr/bin/env bash
set -euo pipefail
cat > "${{WORKSPACE_DIR:-$PWD}}/solution.py" <<'PY'
{source.rstrip()}
PY
'''


def _replay(pairs: list[Pair]) -> str:
    return f"""def transform(grid):
    for example, answer in {pairs!r}:
        if grid == example:
            return answer
    return [list(row) for row in grid]
"""


def _grid(rows: str) -> Grid:
    return [[int(cell) for cell in row] for row in rows.split("/")]


def _most_common(grid):
    from collections import Counter

    color = Counter(cell for row in grid for cell in row).most_common(1)[0][0]
    return [[color] * len(row) for row in grid]


def _fill_down(grid):
    last = [0] * len(grid[0])
    result = []
    for row in grid:
        last = [cell or above for cell, above in zip(row, last)]
        result.append(last)
    return result


def _uniform_rows(grid):
    return [[5 if len(set(row)) == 1 else 0] * len(row) for row in grid]


def _rotate_half_turn(grid):
    return [row[::-1] for row in reversed(grid)]


def _transpose(grid):
    return [list(column) for column in zip(*grid)]


def _keep_mode(grid):
    from collections import Counter

    color = Counter(cell for row in grid for cell in row).most_common(1)[0][0]
    return [[cell if cell == color else 5 for cell in row] for row in grid]


def _rotate_counterclockwise(grid):
    return [list(column) for column in zip(*grid)][::-1]


def _shift_down(grid):
    return [[0] * len(grid[0])] + [row[:] for row in grid[:-1]]


def _classify_symmetry(grid):
    return [[1 if all(row == row[::-1] for row in grid) else 7]]


def _compact_cells(grid):
    return [[cell for row in grid for cell in row if cell]]


def _recolor_and_shift_down(grid):
    return [[0] * len(grid[0])] + [[2 if cell else 0 for cell in row] for row in grid[:-1]]


def _extend_edges(grid):
    top = [0, *grid[0], 0]
    bottom = [0, *grid[-1], 0]
    return [top] + [[row[0], *row, row[-1]] for row in grid] + [bottom]


def _flip_horizontal(grid):
    return [row[::-1] for row in grid]


def _double_cells(grid):
    result = []
    for row in grid:
        doubled = [cell for cell in row for _ in range(2)]
        result.extend([doubled, doubled[:]])
    return result


_CURATED: dict[str, tuple[Callable[[Grid], Grid], tuple[str, str]]] = {
    "5582e5ca": (_most_common, ("727/377/291", "6464/1824/1414")),
    "d037b0a7": (_fill_down, ("040/000/207", "0060/3000/0800/0001")),
    "25d8a9c8": (_uniform_rows, ("111/314/222", "2424/8888/3434/3322")),
    "3c9b0459": (_rotate_half_turn, ("246/335/748", "1084/3102/6093")),
    "74dd1130": (_transpose, ("102/733/431", "0942/2835/1153")),
    "9565186b": (_keep_mode, ("335/353/333", "2268/2822/6228/2662")),
    "ed36ccf7": (_rotate_counterclockwise, ("330/300/030", "0077/7700/0700")),
    "25ff71a9": (_shift_down, ("030/033/000", "4400/0400/0000")),
    "44f52bb0": (_classify_symmetry, ("020/202/020", "2020/2000/0000")),
    "d631b094": (_compact_cells, ("330/003/000", "7000/0007/0700")),
    "a79310a0": (_recolor_and_shift_down, ("880/080/000", "0000/0080/0880/0000")),
    "49d1d64f": (_extend_edges, ("406/217", "28/53/14/64")),
}


def _verify_rule(
    task_id: str, transform: Callable[[Grid], Grid], pairs: list[Pair], hidden_grids: tuple[str, str],
) -> tuple[str, list[Pair]]:
    for grid, expected in pairs:
        if transform(grid) != expected:
            raise ValueError(f"Programmatic oracle disagrees with {task_id}")
    inputs = [_grid(rows) for rows in hidden_grids]
    if inputs[0] == inputs[1] or any(grid == known for grid in inputs for known, _ in pairs):
        raise ValueError(f"Perturbed inputs must be new and distinct for {task_id}")
    unseen = [(grid, transform(grid)) for grid in inputs]
    if not all(_valid_grid(output) for _, output in unseen) or not any(a != b for a, b in unseen):
        raise ValueError(f"Invalid perturbations or identity passes all perturbations for {task_id}")
    source = inspect.getsource(transform).replace(f"def {transform.__name__}(grid):", "def transform(grid):", 1)
    return source, unseen


def _build_task(
    source_id: str, split: str, train: list[Pair], test: list[Pair], *,
    rule: tuple[Callable[[Grid], Grid], tuple[str, str]] | None = None,
) -> HarborTaskSpec:
    pairs = train + test
    if rule is None:
        oracle, unseen = _replay(pairs), []
    else:
        transform, hidden_grids = rule
        oracle, unseen = _verify_rule(source_id, transform, pairs, hidden_grids)

    seed_id = f"arc_agi2_{source_id}"
    task_data = {
        "train": [{"input": grid, "output": output} for grid, output in train],
        "test": [{"input": grid} for grid, _ in test],
    }
    return HarborTaskSpec(
        task_id=f"{seed_id}_g0", seed_id=seed_id, domain="arc_agi2", generation=0,
        arm="seed", parent_id=None, operator_used="seed", capability_tag="inductive_grid_synthesis",
        capability_invariants=[
            "Infer one deterministic grid transformation from the training pairs.",
            "Submit a pure Python transform(grid) in solution.py that generalizes to unseen inputs.",
            "Match every expected grid and keep test outputs out of the workspace.",
        ],
        instruction=_INSTRUCTION,
        solve_script=_write_solution(oracle),
        test_script=_verifier_script(pairs + unseen),
        decoys={
            "decoy_01_identity.sh": _write_solution("def transform(grid):\n    return [list(r) for r in grid]\n"),
            "decoy_02_memorize_train.sh": _write_solution(_replay(train)),
        },
        workspace_files={"task.json": json.dumps(task_data, indent=2) + "\n"},
        extra_metadata={
            "benchmark": "arc_agi2", "split": split, "source_task_id": source_id,
            "oracle_kind": "programmatic" if rule else "official_pair_replay",
            "perturbed_test_count": len(unseen),
        },
        verifier_timeout_sec=45.0,
        agent_timeout_sec=600.0,
    )


def _read_task(path: Path, max_dim: int, min_train: int) -> tuple[int, list[Pair], list[Pair]] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        train, test = (
            [(pair["input"], pair["output"]) for pair in raw[key]]
            for key in ("train", "test")
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not train or len(train) < min_train or not test:
        return None
    pairs = train + test
    if not all(_valid_grid(grid) for pair in pairs for grid in pair):
        return None
    dimension = max(max(len(grid), len(grid[0])) for pair in pairs for grid in pair)
    if dimension > max_dim:
        return None
    known = {}
    for grid, output in pairs:
        key = tuple(map(tuple, grid))
        if known.setdefault(key, output) != output:
            return None
    return dimension, train, test


class ArcAgi2Adapter(BaseBenchmarkAdapter):
    domain = "arc_agi2"

    def build_evolver_context(self, task: HarborTaskDir) -> str:
        context = super().build_evolver_context(task)
        solve = task.solve_script_path.read_text(encoding="utf-8", errors="replace")
        test = task.test_script_path.read_text(encoding="utf-8", errors="replace")

        def script_blocks(limit: int) -> str:
            return (
                f"## Current Oracle (solution/solve.sh)\n```bash\n{_bound(solve, limit)}\n```\n\n"
                f"## Current Verifier (tests/test.sh)\n```bash\n{_bound(test, limit)}\n```"
            )

        return context.removesuffix(script_blocks(SCRIPT_PREVIEW_CHARS)) + script_blocks(9500)

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        tasks = [
            ("starter_flip", _flip_horizontal, ("021/321", "90/24", "127/003/450"),
             "0120/0430", ("230/058", "1208/0490/8765")),
            ("starter_double", _double_cells, ("21/03", "432", "0/6"),
             "304/001", ("80/17/05", "0673")),
        ]
        seeds = []
        for task_id, transform, train_rows, test_rows, hidden in tasks:
            train = [(grid, transform(grid)) for grid in map(_grid, train_rows)]
            grid = _grid(test_rows)
            seeds.append(_build_task(task_id, "starter", train, [(grid, transform(grid))], rule=(transform, hidden)))
        return seeds

    def load_external_seeds(
        self, source_path: Path, limit: int | None = None, *,
        split: str = "training", max_dim: int = 12, min_train: int = 3, curated_only: bool = False,
    ) -> list[HarborTaskSpec]:
        if limit is not None and limit <= 0:
            return []
        source = Path(source_path)
        root = next((path for path in (source / "data" / split, source / split, source) if path.is_dir()), None)
        if root is None:
            raise FileNotFoundError(source)
        seeds = []
        for task_id, rule in _CURATED.items():
            data = _read_task(root / f"{task_id}.json", max_dim, min_train)
            if data is not None:
                _, train, test = data
                seeds.append(_build_task(task_id, split, train, test, rule=rule))
                if len(seeds) == limit:
                    return seeds
        if curated_only or limit == len(_CURATED):
            return seeds

        candidates = []
        for path in root.glob("*.json"):
            task_id = path.stem
            if task_id in _CURATED or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,115}", task_id):
                continue
            data = _read_task(path, max_dim, min_train)
            if data is None:
                continue
            dimension, train, test = data
            # A finite replay oracle is suitable only when both decoys fail the official data.
            if all(grid == output for grid, output in train + test):
                continue
            if all(next((gold for example, gold in train if example == grid), grid) == output for grid, output in test):
                continue
            candidates.append((dimension, -len(train), task_id, train, test))
        remaining = None if limit is None else limit - len(seeds)
        for _, _, task_id, train, test in sorted(candidates)[:remaining]:
            seeds.append(_build_task(task_id, split, train, test))
        return seeds

    def default_operators(self) -> list[dict[str, str | float]]:
        operators = [
            ("compositional_rule_chaining", "Compose two interacting grid operations.",
             "Show cases where omitting either operation or reversing their order changes the result."),
            ("conditional_color_or_topology_gate", "Choose a grid operation using a color or topology predicate.",
             "Exercise each branch with similar inputs that differ in the deciding feature."),
            ("object_segmentation_and_relative_alignment", "Segment objects and place them relative to an anchor.",
             "Move the anchor and vary object shapes to distinguish relative placement from fixed coordinates."),
            ("symmetry_or_tiling_generalization", "Infer an axis, tile period, or symmetry from each grid.",
             "Change the grid dimensions and vary the axis or repetition count."),
        ]
        return [
            {
                "name": name, "weight": 1.0, "description": description,
                "instructions": (
                    "Provide training examples that determine the changed rule and emit a genuine "
                    "programmatic transform(grid) oracle in solution/solve.sh."
                ),
                "verifier_pattern": (
                    f"{pattern} Compute gold with the oracle for at least two fresh unseen grids "
                    "and embed those pairs only in tests/test.sh. Score every grid by exact match."
                ),
            }
            for name, description, pattern in operators
        ]

    def default_difficulty_guidance(self) -> str:
        return (
            "Add one inferable rule interaction and keep grids small. Use discriminating examples "
            "to show the interaction and check generalization on at least two fresh hidden grids."
        )
