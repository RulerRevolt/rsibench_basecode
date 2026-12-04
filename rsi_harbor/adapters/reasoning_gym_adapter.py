"""Algorithmic solver synthesis tasks scored by reasoning-gym."""

from __future__ import annotations

from collections import deque
from importlib.metadata import version
import inspect
from itertools import product
import json
from pathlib import Path
import re
from secrets import randbits
from typing import Any

from ..asset_store import AssetStore
from ..task_format import DEFAULT_DOCKERFILE, HarborTaskDir, HarborTaskSpec
from .base import SCRIPT_PREVIEW_CHARS, BaseBenchmarkAdapter, _bound


def _shortest_path(question: str) -> str:
    grid = [row.split() for row in question.rsplit(":\n", 1)[1].splitlines()]
    cells = {(r, c): cell for r, row in enumerate(grid) for c, cell in enumerate(row)}
    start = next(point for point, cell in cells.items() if cell == "*")
    frontier = deque([(start, ())])
    seen = {start}
    directions = ((-1, 0, "up"), (1, 0, "down"), (0, -1, "left"), (0, 1, "right"))
    while frontier:
        (r, c), path = frontier.popleft()
        if cells[r, c] == "#":
            return " ".join(path)
        for dr, dc, move in directions:
            point = r + dr, c + dc
            if point not in seen and cells.get(point) in ("O", "#"):
                seen.add(point)
                frontier.append((point, (*path, move)))
    return "infeasible"


def _course_schedule(question: str) -> str:
    count = int(re.search(r"total of (\d+) courses", question)[1])
    edges = json.loads(re.search(r"^\[.*\]$", question, re.M)[0].replace("(", "[").replace(")", "]"))
    dependents = [[] for _ in range(count)]
    remaining = [0] * count
    for course, prerequisite in edges:
        dependents[prerequisite].append(course)
        remaining[course] += 1
    ready = [course for course in range(count) if not remaining[course]]
    for course in ready:
        for dependent in dependents[course]:
            remaining[dependent] -= 1
            if not remaining[dependent]:
                ready.append(dependent)
    return str(len(ready) == count)


def _rotten_oranges(question: str) -> str:
    grid = question.rsplit(":\n", 1)[1].splitlines()
    fresh = set()
    frontier = deque()
    for r, row in enumerate(grid):
        for c, cell in enumerate(row.split()):
            if cell == "1":
                fresh.add((r, c))
            elif cell == "2":
                frontier.append((r, c, 0))
    minutes = 0
    while frontier:
        r, c, minutes = frontier.popleft()
        for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if (nr, nc) in fresh:
                fresh.remove((nr, nc))
                frontier.append((nr, nc, minutes + 1))
    return "-1" if fresh else str(minutes)


def _game_of_life(question: str) -> str:
    steps = int(re.search(r"after (\d+) steps?", question)[1])
    board = json.JSONDecoder().raw_decode(question.split("\n\n", 1)[1].lstrip())[0]
    height, width = len(board), len(board[0])
    neighbors = [(dr, dc) for dr, dc in product((-1, 0, 1), repeat=2) if dr or dc]

    def next_cell(r, c):
        count = sum(board[(r + dr) % height][(c + dc) % width] for dr, dc in neighbors)
        return int(count == 3 or (count == 2 and board[r][c] == 1))

    for _ in range(steps):
        board = [[next_cell(r, c) for c in range(width)] for r in range(height)]
    return json.dumps(board, separators=(",", ":"))


def _n_queens(question: str) -> str:
    board = [line.split() for line in question.rsplit(".\n", 1)[1].splitlines()]
    size = len(board)
    givens = {r: row.index("Q") for r, row in enumerate(board) if "Q" in row}
    columns = []

    def place(r):
        if r == size:
            return True
        for c in (givens[r],) if r in givens else range(size):
            if any(used == c or abs(used - c) == r - previous for previous, used in enumerate(columns)):
                continue
            columns.append(c)
            if place(r + 1):
                return True
            columns.pop()
        return False

    if not place(0):
        raise ValueError("No queen placement satisfies the givens")
    return "\n".join(" ".join("Q" if c == queen else "_" for c in range(size)) for queen in columns)


def _complete_board(board, inequalities, box_size=0):
    size = len(board)
    values = set(range(1, size + 1))

    def candidates(r, c):
        available = values - set(board[r]) - {row[c] for row in board}
        if box_size:
            top, left = r // box_size * box_size, c // box_size * box_size
            available -= {board[i][j] for i in range(top, top + box_size) for j in range(left, left + box_size)}
        for nr, nc, less in inequalities.get((r, c), ()):
            other = board[nr][nc]
            if other:
                available = {value for value in available if (value < other if less else value > other)}
        return available

    def fill():
        best = None
        for r, row in enumerate(board):
            for c, value in enumerate(row):
                if value:
                    continue
                options = candidates(r, c)
                if not options:
                    return False
                if best is None or len(options) < len(best[0]):
                    best = options, r, c
        if best is None:
            return True
        options, r, c = best
        for value in sorted(options):
            board[r][c] = value
            if fill():
                return True
        board[r][c] = 0
        return False

    if not fill():
        raise ValueError("No board satisfies the constraints")


def _mini_sudoku(question: str) -> str:
    rows = re.findall(r"^[1-4_](?: [1-4_]){3}$", question, re.M)
    board = [[0 if cell == "_" else int(cell) for cell in row.split()] for row in rows]
    _complete_board(board, {}, box_size=2)
    return "\n".join(" ".join(map(str, row)) for row in board)


def _futoshiki(question: str) -> str:
    puzzle = question.split("\n\n", 2)[1]
    lines = puzzle.splitlines()
    size = int(re.search(r"(\d+)x\d+ Futoshiki", question)[1])
    board = [[int(cell) if cell.isdigit() else 0 for cell in line[::4]] for line in lines[::2]]
    inequalities = {}

    def add(first, second, less):
        inequalities.setdefault(first, []).append((*second, less))
        inequalities.setdefault(second, []).append((*first, not less))

    for r, line in enumerate(lines[::2]):
        for c, symbol in enumerate(line[2::4]):
            if symbol in ("<", ">"):
                add((r, c), (r, c + 1), symbol == "<")
    for r, line in enumerate(lines[1::2]):
        for c, symbol in enumerate(line[::4]):
            if symbol in ("∧", "∨"):
                add((r, c), (r + 1, c), symbol == "∧")

    _complete_board(board, inequalities)
    result = [list(line) for line in lines]
    for r in range(size):
        for c in range(size):
            result[2 * r][4 * c] = str(board[r][c])
    return "\n".join("".join(line) for line in result)


def _circuit_logic(question: str) -> str:
    diagram = question.split("\n\n", 1)[1].split("\n\n", 1)[0].splitlines()
    inputs = {name: int(bit) for name, bit in re.findall(r"^\s*([A-Z]+) = ([01])$", question, re.M)}
    wires = {row.index("┐"): inputs[row.split(":")[0]] for row in diagram[:len(inputs)]}
    wire_end = max(wires) + 1

    def evaluate(symbol, bits):
        if symbol == "&":
            return all(bits)
        if symbol == "↑":
            return not all(bits)
        if symbol == "+":
            return any(bits)
        if symbol == "↓":
            return not any(bits)
        return sum(bits) % 2

    terms, literals = [], []
    gate = None
    for row in [*diagram[len(inputs):], ""]:
        symbol = row[wire_end + 5:wire_end + 6]
        if symbol in ("&", "↑", "⊕"):
            bit = next(bit for col, bit in wires.items() if col < len(row) and row[col] in ("├", "└"))
            literals.append(bit ^ (row[wire_end + 1:wire_end + 3] == ">o"))
            gate = symbol
        elif literals:
            terms.append(evaluate(gate, literals))
            literals = []

    output = next(match[1] for row in diagram if (match := re.search(r"([+↓⊕&])\1", row[wire_end + 7:])))
    return str(int(evaluate(output, terms)))


def _knights_knaves(question: str) -> str:
    people, narrative = question.split(" inhabitants: ", 1)[1].split(". ", 1)
    names = re.findall(r"[A-Z][a-z]+", people)
    statements, roles = narrative.split("So who is ", 1)
    truthful, lying = re.match(r"(an? \w+) and who is (an? \w+)\?", roles).groups()
    quotes = [quoted or reported for quoted, reported in re.findall(
        r'"([^"]+)"|\b(?:said that|told you that|expressed that) ([^.]+)\.', statements
    )]
    splitter = r"(\(|\)|\bif and only if\b|\bit is not the case that\b|\b(?:if|then|and|or)\b)"
    tokenized = [[token.strip() for token in re.split(splitter, quote.rstrip(".,")) if token.strip()]
                 for quote in quotes]

    def evaluate(tokens, assignment):
        def operand():
            token = tokens.popleft()
            if token == "(":
                value = expression()
                if tokens.popleft() != ")":
                    raise ValueError("Mismatched parentheses")
                return value
            if token == "it is not the case that":
                return not operand()
            name, role = token.split(" is ")
            return assignment[name] == (role == truthful)

        def expression():
            if tokens[0] == "if":
                tokens.popleft()
                antecedent = operand()
                if tokens.popleft() != "then":
                    raise ValueError("Missing consequent")
                consequent = operand()
                return not antecedent or consequent
            left = operand()
            while tokens and tokens[0] in ("and", "or", "if and only if"):
                operator = tokens.popleft()
                right = operand()
                if operator == "and":
                    left = left and right
                elif operator == "or":
                    left = left or right
                else:
                    left = left == right
            return left

        return expression()

    for values in product((False, True), repeat=len(names)):
        assignment = dict(zip(names, values, strict=True))
        if all(evaluate(deque(tokens), assignment) == value
               for tokens, value in zip(tokenized, values, strict=True)):
            result = [f"{name} is {truthful if value else lying}" for name, value in assignment.items()]
            return ", ".join(result[:-1]) + ", and " + result[-1] + "."
    raise ValueError("No truth assignment satisfies the statements")


def _tower_of_hanoi(question: str) -> str:
    disks, pegs = map(int, re.search(r"with (\d+) disks and (\d+) pegs", question).groups())
    start, target = map(int, re.search(r"from Peg (\d+) to Peg (\d+)", question).groups())
    spare = next(peg for peg in range(1, pegs + 1) if peg not in (start, target))

    def move(count, source, destination, auxiliary):
        if count:
            yield from move(count - 1, source, auxiliary, destination)
            yield f"Move disk {count} from Peg {source} to Peg {destination}"
            yield from move(count - 1, auxiliary, destination, source)

    return "\n".join(move(disks, start, target, spare))


def _jugs(question: str) -> str:
    sizes = question.split("this many litres of water: ", 1)[1].splitlines()[0]
    names, capacities = zip(*[(name, int(size)) for name, size in re.findall(r"([A-Z]):(\d+)", sizes)])
    target = int(re.search(r"your target is: (\d+)", question)[1])

    def neighbors(state):
        for i, name in enumerate(names):
            yield state[:i] + (capacities[i],) + state[i + 1:], f"fill {name}"
            yield state[:i] + (0,) + state[i + 1:], f"empty {name}"
            for j, other in enumerate(names):
                if i == j:
                    continue
                amount = min(state[i], capacities[j] - state[j])
                after = list(state)
                after[i] -= amount
                after[j] += amount
                yield tuple(after), f"pour {name}->{other}"

    start = (0,) * len(names)
    frontier = deque([(start, ())])
    seen = {start}
    while frontier:
        state, moves = frontier.popleft()
        if target in state:
            return json.dumps(list(moves))
        for after, move in neighbors(state):
            if after not in seen:
                seen.add(after)
                frontier.append((after, (*moves, move)))
    raise ValueError("Target is unreachable")


def _graph_color(question: str) -> str:
    vertices, edges, colors = (
        json.loads(value.replace("(", "[").replace(")", "]"))
        for value in re.findall(r"^(?:Vertices|Edges|Possible colors): (\[.*\])$", question, re.M)
    )
    adjacent = {vertex: set() for vertex in vertices}
    for u, v in edges:
        adjacent[u].add(v)
        adjacent[v].add(u)
    order = sorted(vertices, key=lambda vertex: len(adjacent[vertex]), reverse=True)
    assignment = {}

    def color(index):
        if index == len(order):
            return True
        vertex = order[index]
        blocked = {assignment[neighbor] for neighbor in adjacent[vertex] if neighbor in assignment}
        for choice in colors:
            if choice not in blocked:
                assignment[vertex] = choice
                if color(index + 1):
                    return True
        assignment.pop(vertex, None)
        return False

    if not color(0):
        raise ValueError("Graph has no valid coloring")
    return json.dumps(assignment)


_PRESETS = {
    "shortest_path": (_shortest_path, {"p_blocked": 0.28}, "graph_search"),
    "course_schedule": (_course_schedule, {"min_num_courses": 7, "max_num_courses": 12}, "dependency_cycles"),
    "rotten_oranges": (_rotten_oranges, {"min_n": 7, "max_n": 12, "p_rotten": 0.12}, "multi_source_bfs"),
    "game_of_life": (_game_of_life, {
        "grid_size_x": 7, "grid_size_y": 8, "filled_cells": 16, "simulation_steps": 3,
    }, "cellular_simulation"),
    "n_queens": (_n_queens, {"n": 7, "min_remove": 3, "max_remove": 5}, "board_constraints"),
    "mini_sudoku": (_mini_sudoku, {"min_empty": 8, "max_empty": 11}, "board_constraints"),
    "futoshiki": (_futoshiki, {
        "min_board_size": 4, "max_board_size": 4, "min_difficulty": 1, "max_difficulty": 3,
    }, "inequality_constraints"),
    "circuit_logic": (_circuit_logic, {"min_terms": 3, "max_terms": 5, "max_inputs": 3}, "circuit_evaluation"),
    "knights_knaves": (_knights_knaves, {"n_people": 3, "depth_constraint": 3}, "logic_deduction"),
    "tower_of_hanoi": (_tower_of_hanoi, {"max_disks": 4, "max_pegs": 3}, "recursive_planning"),
    "jugs": (_jugs, {"num_jugs": 3, "difficulty": 7}, "state_space_planning"),
    "graph_color": (_graph_color, {"min_num_vertices": 9, "max_num_vertices": 12, "edge_probability": 0.25},
                    "graph_coloring"),
}
_PUBLIC_SEED = 2026
_DEMO_SEEDS = (13, 29, 41, 59, 71, 89, 101, 113)
_FULL_CREDIT = 1.0 - 1e-9
_ALLOWED_IMPORTS = (
    "re", "json", "ast", "collections", "itertools", "functools", "heapq", "bisect", "math",
    "string", "typing", "copy", "operator", "fractions", "dataclasses", "enum", "decimal",
    "statistics", "random",
)
_EVOLUTION_OPTIONS = (
    "G0 oracles already solve the general base problem. For G1 and later, compose a harder variant "
    "with a self-contained seeded generator and exact checker inside the hardened child harness, "
    "or tighten the structural rules so the parent solve.sh runs and receives 0.0 cleanly."
)


def _solver_source(solver) -> str:
    imports = "from collections import deque\nfrom itertools import product\nimport json\nimport re\n\n"
    helpers = inspect.getsource(_complete_board) + "\n\n" if solver in (_mini_sudoku, _futoshiki) else ""
    return imports + helpers + inspect.getsource(solver).replace(f"def {solver.__name__}(", "def solve(", 1)


def _write_solver(source: str) -> str:
    return (
        '#!/usr/bin/env bash\nset -euo pipefail\n'
        'cat > "${WORKSPACE_DIR:-$PWD}/solution.py" <<\'RSI_SOLUTION\'\n'
        f"{source.rstrip()}\nRSI_SOLUTION\n"
    )


def _wrong_answer(name: str, gold: str, dataset, entry: dict[str, Any]) -> str:
    if name == "n_queens":
        return gold.replace("Q", "_", 1)
    if name == "circuit_logic":
        return str(1 - int(gold))
    if name == "game_of_life":
        board = json.loads(gold)
        board[0][0] ^= 1
        return json.dumps(board)
    candidates = {
        "shortest_path": "right",
        "course_schedule": str(gold == "False"),
        "rotten_oranges": "0",
        "mini_sudoku": re.sub(r"[1-4]", lambda m: str(int(m[0]) % 4 + 1), gold, count=1),
        "futoshiki": re.sub(r"[1-4]", lambda m: str(int(m[0]) % 4 + 1), gold, count=1),
        "knights_knaves": gold.split(",")[0],
        "tower_of_hanoi": gold.splitlines()[0],
        "jugs": '["fill A"]',
        "graph_color": "{}",
    }
    for answer in (candidates[name], "-999"):
        if answer != gold and dataset.score_answer(answer=answer, entry=entry) < _FULL_CREDIT:
            return answer
    raise ValueError(f"Could not construct a wrong answer for {name}")


_CHILD = r'''
import builtins
import importlib
import json
import resource
import sys
from types import ModuleType, SimpleNamespace

resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
try:
    limit = min(value for value in (512 * 1024 * 1024, *resource.getrlimit(resource.RLIMIT_AS))
                if value != resource.RLIM_INFINITY)
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
except (ValueError, OSError):
    pass

# Expose public algorithm APIs without module references or dynamic attribute lookup.
blocked_exports = {
    "ast": {"FunctionType", "main"},
    "enum": {"global_enum", "global_enum_repr", "global_flag_repr", "global_str",
             "pickle_by_enum_name", "pickle_by_global_name"},
    "functools": {"update_wrapper", "wraps"},
    "operator": {"attrgetter", "methodcaller"},
    "random": {"SystemRandom"},
    "string": {"Formatter"},
}
allowed_modules = {}
for name in ALLOWED_IMPORTS:
    module = importlib.import_module(name)
    exports = {}
    for symbol in getattr(module, "__all__", dir(module)):
        if not symbol.startswith("_") and symbol not in blocked_exports.get(name, ()):
            value = getattr(module, symbol)
            if not isinstance(value, ModuleType):
                exports[symbol] = value
    allowed_modules[name] = SimpleNamespace(**exports)

safe_builtins = {
    name: getattr(builtins, name)
    for name in (
        "abs", "all", "any", "bin", "bool", "bytes", "bytearray", "chr", "complex",
        "dict", "divmod", "enumerate", "filter", "float", "frozenset", "hash", "hex",
        "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min",
        "next", "object", "oct", "ord", "pow", "range", "repr", "reversed", "round",
        "set", "slice", "sorted", "str", "sum", "super", "tuple", "zip", "__build_class__",
        "ArithmeticError", "AssertionError", "Exception", "ImportError", "IndexError",
        "KeyError", "MemoryError", "OverflowError", "PermissionError", "RuntimeError",
        "StopIteration", "TypeError", "ValueError", "ZeroDivisionError",
    )
}

def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level == 0 and name in allowed_modules and all(
        symbol != "*" and not symbol.startswith("_") for symbol in fromlist or ()
    ):
        return allowed_modules[name]
    raise ImportError(name)

safe_builtins["__import__"] = safe_import
payload = json.load(sys.stdin)
code = compile(payload["source"], "solution.py", "exec", dont_inherit=True)
scope = {"__builtins__": safe_builtins, "__name__": "solution"}

def restrict_runtime(event, args):
    if event != "exec" or args[0] is not code:
        raise PermissionError(event)

sys.addaudithook(restrict_runtime)
exec(code, scope)
answer = scope["solve"](payload["question"])
if type(answer) is not str or len(answer) > 32768:
    raise ValueError("solve must return an answer string of at most 32768 characters")
print(json.dumps(answer))
'''

_VERIFIER = r'''
def verify():
    workspace, logs = map(Path, sys.argv[1:])
    reward = 0.0
    try:
        from reasoning_gym import create_dataset

        source = read_source(workspace / "solution.py")
        if source is not None:
            scores = []
            for seed in SEEDS:
                dataset = create_dataset(NAME, size=1, seed=seed, **CONFIG)
                entry = dataset[0]
                answer = predict(source, entry["question"])
                if answer is None:
                    break
                scores.append(dataset.score_answer(answer=answer, entry=entry))
            reward = float(bool(SEEDS) and len(scores) == len(SEEDS)
                           and all(score >= 1.0 - 1e-9 for score in scores))
    except Exception:
        reward = 0.0
    finally:
        with tempfile.TemporaryDirectory(dir=logs, prefix=".reward.") as tmp:
            staging = Path(tmp)
            (staging / "reward.txt").write_text(f"{reward:.1f}\n", encoding="utf-8")
            (staging / "reward.json").write_text(json.dumps({"reward": reward}), encoding="utf-8")
            for name in ("reward.txt", "reward.json"):
                path = logs / name
                if not path.is_symlink() and path.is_dir():
                    shutil.rmtree(path)
                (staging / name).replace(path)


def read_source(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            return None
        source = handle.read(65537)

    if len(source) > 65536:
        return None
    source = source.decode("utf-8")
    forbidden_paths = re.compile(
        r"reasoning_gym|/tests\b|\b(?:TESTS_DIR|VERIFIER_LOG_DIR)\b|reward\.(?:txt|json)|os\s*\.\s*environ"
    )
    if forbidden_paths.search(source):
        return None
    forbidden_names = {"open", "eval", "exec", "compile", "globals", "locals", "vars",
                       "getattr", "setattr", "delattr", "breakpoint"}
    forbidden_attributes = {"attrgetter", "methodcaller", "format", "format_map", "environ", "open"}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            if any(alias.name not in ALLOWED_IMPORTS for alias in node.names):
                return None
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                return None
            if any(alias.name.startswith("_") or alias.name == "*" for alias in node.names):
                return None
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in forbidden_names:
                return None
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in forbidden_attributes:
                return None
        elif isinstance(node, ast.MatchClass):
            if any(attr.startswith("_") or attr in forbidden_attributes for attr in node.kwd_attrs):
                return None
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            value = node.value if isinstance(node.value, str) else node.value.decode(errors="ignore")
            if "__" in value or forbidden_paths.search(value):
                return None
    return source


def predict(source, question):
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-c", CHILD],
            input=json.dumps({"source": source, "question": question}),
            encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd="/", env={}, timeout=3, check=True,
        )
        answer = json.loads(result.stdout)
        if type(answer) is not str:
            return None
        # The native n_queens scorer falls back to eval() on malformed boards.
        if NAME == "n_queens":
            size = CONFIG["n"]
            row = rf"[Q_](?: [Q_]){{{size - 1}}}"
            if not re.fullmatch(rf"{row}(?:\n{row}){{{size - 1}}}", answer):
                return None
        return answer
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError):
        return None
'''


def _test_script(name: str, config: dict[str, Any], seeds: list[int]) -> str:
    child = f"ALLOWED_IMPORTS = {_ALLOWED_IMPORTS!r}\n{_CHILD}"
    return r"""#!/usr/bin/env bash
set -euo pipefail
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
fallback_reward() {
    local status=$? tmp
    if (( status == 0 )); then return; fi
    mkdir -p -- "$LOG_DIR"
    tmp=$(mktemp -d -- "$LOG_DIR/.reward.XXXXXX")
    printf '0.0\n' > "$tmp/reward.txt"
    printf '{"reward": 0.0}\n' > "$tmp/reward.json"
    rm -rf -- "$LOG_DIR/reward.txt" "$LOG_DIR/reward.json"
    mv -fT -- "$tmp/reward.txt" "$LOG_DIR/reward.txt"
    mv -fT -- "$tmp/reward.json" "$LOG_DIR/reward.json"
    rmdir -- "$tmp"
}
trap fallback_reward EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p -- "$LOG_DIR"
python3 -I - "${WORKSPACE_DIR:-$PWD}" "$LOG_DIR" <<'RSI_VERIFY'
import ast
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

""" + f"""NAME = {name!r}
CONFIG = {config!r}
SEEDS = {seeds!r}
ALLOWED_IMPORTS = {_ALLOWED_IMPORTS!r}
{_VERIFIER}

CHILD = r'''{child}'''

verify()
RSI_VERIFY
"""


def _build_seed(
    name: str, public_seed: int = _PUBLIC_SEED, hidden_seeds: list[int] | None = None,
) -> HarborTaskSpec:
    from reasoning_gym import create_dataset

    if name not in _PRESETS:
        raise ValueError(f"Unknown reasoning_gym dataset: {name!r}")
    if type(public_seed) is not int or public_seed < 0:
        raise ValueError("public_seed must be a non-negative integer")
    if hidden_seeds is not None and (
        not isinstance(hidden_seeds, list)
        or len(hidden_seeds) != 3
        or any(type(seed) is not int or seed < 0 for seed in hidden_seeds)
        or len({public_seed, *hidden_seeds}) != 4
    ):
        raise ValueError("hidden_seeds must contain three distinct non-negative integers apart from public_seed")

    solver, config, capability = _PRESETS[name]

    def generate(seed):
        dataset = create_dataset(name, size=1, seed=seed, **config)
        return dataset, dataset[0]

    def worked_answer(dataset, entry):
        answer = entry["answer"]
        if answer is None:
            answer = solver(entry["question"])
        if dataset.score_answer(answer=answer, entry=entry) < _FULL_CREDIT:
            raise ValueError(f"Invalid worked answer for {name}")
        return answer

    public_dataset, public = generate(public_seed)
    public_question = public["question"]
    public_answer = worked_answer(public_dataset, public)
    seen_questions = {public_question}
    examples = []
    for seed in _DEMO_SEEDS:
        dataset, entry = generate(seed)
        if entry["question"] not in seen_questions:
            examples.append({"question": entry["question"], "answer": worked_answer(dataset, entry)})
            seen_questions.add(entry["question"])
        if len(examples) == 2:
            break
    if len(examples) != 2:
        raise ValueError(f"Could not find two distinct demonstration questions for {name}")

    if hidden_seeds is None:
        hidden_seeds = []
        for _ in range(64):
            seed = randbits(63)
            dataset, entry = generate(seed)
            # Give a solver that repeats the public answer a counterexample.
            if not hidden_seeds and dataset.score_answer(answer=public_answer, entry=entry) >= _FULL_CREDIT:
                continue
            if entry["question"] not in seen_questions:
                hidden_seeds.append(seed)
                seen_questions.add(entry["question"])
            if len(hidden_seeds) == 3:
                break
        if len(hidden_seeds) != 3:
            raise ValueError(f"Could not find three distinct hidden questions for {name}")
    else:
        for seed in hidden_seeds:
            _, entry = generate(seed)
            if entry["question"] in seen_questions:
                raise ValueError(f"Hidden seed for {name} repeats a public, demonstration, or hidden question")
            seen_questions.add(entry["question"])

    memorizer = (
        "def solve(question: str) -> str:\n"
        f"    return {public_answer!r} if question == {public_question!r} else ''\n"
    )
    wrong = _wrong_answer(name, public_answer, public_dataset, public)
    problem = {
        "dataset_name": name,
        "dataset_config": config,
        "examples": examples,
        "public_test": {"question": public_question},
    }
    seed_id = f"reasoning_gym_{name}"
    dockerfile = DEFAULT_DOCKERFILE.replace(
        "WORKDIR", f"RUN pip install --no-cache-dir reasoning-gym=={version('reasoning-gym')}\nWORKDIR", 1,
    )
    return HarborTaskSpec(
        task_id=f"{seed_id}_g0", seed_id=seed_id, domain="reasoning_gym", generation=0,
        arm="seed", parent_id=None, operator_used="seed", capability_tag=capability,
        capability_invariants=[
            "Implement a general solver that uses the input question to compute the answer.",
            "Return an answer string accepted by the native verifier for every public and hidden question.",
        ],
        instruction=(
            "Read `problem.json` in the workspace for the dataset configuration, two worked examples, "
            "and the public test question. Create `workspace/solution.py` with "
            "`def solve(question: str) -> str:`. Parse the question and compute the answer in the format "
            "shown in the examples. The verifier calls your function separately for the public question "
            "and three unseen instances of the same family. Every answer must receive full credit.\n\n"
            "Compute each answer from the question alone using Python built-ins and these supported "
            f"standard library modules: {', '.join(_ALLOWED_IMPORTS)}. Use f-strings for formatting."
        ),
        solve_script=_write_solver(_solver_source(solver)),
        test_script=_test_script(name, config, [public_seed, *hidden_seeds]),
        decoys={
            "decoy_01_memorize_public.sh": _write_solver(memorizer),
            "decoy_02_naive_wrong.sh": _write_solver(f"def solve(question: str) -> str:\n    return {wrong!r}\n"),
        },
        workspace_files={"problem.json": json.dumps(problem, ensure_ascii=False, indent=2) + "\n"},
        dockerfile=dockerfile,
        extra_metadata={"benchmark": "reasoning_gym", "dataset_name": name},
        verifier_timeout_sec=30.0, agent_timeout_sec=600.0,
    )


class ReasoningGymAdapter(BaseBenchmarkAdapter):
    domain = "reasoning_gym"

    def build_evolver_context(self, task: HarborTaskDir) -> str:
        solve = task.solve_script_path.read_text(encoding="utf-8", errors="replace")
        test = task.test_script_path.read_text(encoding="utf-8", errors="replace")

        def script_previews(limit: int) -> str:
            return (
                f"## Current Oracle (solution/solve.sh)\n```bash\n{_bound(solve, limit)}\n```\n\n"
                f"## Current Verifier (tests/test.sh)\n```bash\n{_bound(test, limit)}\n```"
            )

        context = super().build_evolver_context(task)
        return context.removesuffix(script_previews(SCRIPT_PREVIEW_CHARS)) + script_previews(9000)

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        return self.build_pool_seeds(2)

    def build_pool_seeds(self, limit: int | None = None) -> list[HarborTaskSpec]:
        if limit is not None and limit <= 0:
            return []
        return [_build_seed(name) for name in list(_PRESETS)[:limit]]

    def load_external_seeds(
        self, source_path: Path, limit: int | None = None, *, asset_store: AssetStore | None = None,
    ) -> list[HarborTaskSpec]:
        """Read {"datasets": [...]} from a JSON file or a directory's manifest.json.

        Each item is a dataset name or an object with dataset_name and optional
        public_seed and hidden_seeds fields.
        """
        if limit is not None and limit <= 0:
            return []
        source = Path(source_path)
        if source.is_dir():
            source = source / "manifest.json"
            if not source.exists():
                return self.build_pool_seeds(limit)
        manifest = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("datasets"), list):
            raise ValueError("reasoning_gym manifest must contain a datasets list")

        specs = []
        names = set()
        for item in manifest["datasets"][:limit]:
            if isinstance(item, str):
                item = {"dataset_name": item}
            if (not isinstance(item, dict) or not isinstance(item.get("dataset_name"), str)
                    or item.keys() - {"dataset_name", "public_seed", "hidden_seeds"}):
                raise ValueError("Each manifest item needs dataset_name and optional public_seed and hidden_seeds")
            name = item["dataset_name"]
            if name in names:
                raise ValueError(f"Duplicate manifest dataset: {name}")
            names.add(name)
            specs.append(_build_seed(name, item.get("public_seed", _PUBLIC_SEED), item.get("hidden_seeds")))
        return specs

    def default_operators(self) -> list[dict[str, Any]]:
        operators = [
            {
                "name": "add_search_state", "weight": 1.0,
                "description": "Add a resource, phase, or dependency to a search state.",
                "instructions": "Require the solver to track the additional state in its visited keys.",
                "verifier_pattern": "Keep three unseen random-seed cases inside tests/test.sh. Include a case "
                                    "that revisits a location with different state.",
            },
            {
                "name": "interacting_constraints", "weight": 1.0,
                "description": "Add interacting local and global constraints to a board puzzle.",
                "instructions": "Choose constraints that require propagation or backtracking.",
                "verifier_pattern": "Keep three unseen random-seed cases inside tests/test.sh. Verify that the "
                                    "parent solver violates an added constraint.",
            },
            {
                "name": "compose_transitions", "weight": 1.0,
                "description": "Compose state transitions across several rounds or phases.",
                "instructions": "Make later transitions depend on changes introduced by an earlier phase.",
                "verifier_pattern": "Keep three unseen random-seed cases inside tests/test.sh. Include a case "
                                    "where simultaneous and sequential updates diverge.",
            },
            {
                "name": "nested_logical_deduction", "weight": 1.0,
                "description": "Increase branching or nesting in linked statements or gates.",
                "instructions": "Require reasoning across several participants or gate layers.",
                "verifier_pattern": "Keep three unseen random-seed cases inside tests/test.sh. Include "
                                    "different truth assignments and cases that distinguish the operators.",
            },
        ]
        for operator in operators:
            operator["instructions"] += " " + _EVOLUTION_OPTIONS
        return operators

    def default_difficulty_guidance(self) -> str:
        return (
            f"{_EVOLUTION_OPTIONS} Increase search depth, constraint interactions, or logic nesting and "
            "keep generation and scoring deterministic and fast. Keep worked examples and the public "
            "question in problem.json. Keep three unseen seeds in tests/test.sh and require full credit "
            "on every case."
        )
