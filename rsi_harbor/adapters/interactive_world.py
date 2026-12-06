"""ARC-AGI-3 style hidden-rule interactive worlds for RSI-Bench's Interactive Reasoning track.

Every task ships a generic, pure-Python, fully deterministic multi-mechanic grid-world engine
(`workspace/world_env.py`) plus an opaque encoded world configuration (`workspace/world_spec.dat`,
zlib + XOR). The instruction tells the agent only the controls, the exploration CLI/API and the
observation schema: which symbols matter (keys/doors, switches/gates, delayed triggers, crates on
pressure plates, portals, ice, one-way tiles, hazards, energy/recharge) and how they behave must
be discovered by experiment.

The agent submits `workspace/solve_policy.py` defining `solve(env)`. `tests/test.sh` runs it in a
sandboxed `python3 -I -B` child process per layout (cwd="/", empty environment, RLIMIT_NPROC=0,
RLIMIT_FSIZE=0, RLIMIT_AS=512 MiB, default-deny audit hook installed right before `exec`) against
the visible layout AND at least two unseen perturbed layouts (same hidden rules, different
shapes/positions; they live only in test.sh). The child only gets a closure-encapsulated
`EnvProxy`; every step is simulated by the trusted parent verifier (`tests/iw_verify.py`) over
deadline-bound pipes, so the policy never touches the simulator, its rules or the reward files.
The exploration budget is shared by the world_env.py CLI, its Python API and `check` dry runs.

The adapter solves every layout exactly (state-space BFS over the shared engine) before emitting
a task, rejects unsolvable layouts, derives `max_steps = max(2 * opt + 12, 24)`, and checks that
both decoys (memorised primary path, mechanic-blind shortest path) fail.

`load_external_seeds(source)` accepts custom JSON world specs (a file, or a directory of `*.json`)
or a marker (`builtin`/`curated`/`pool`, or an empty directory) that returns the curated pool:

    python -m rsi_harbor prepare-seeds --domain interactive_world --source builtin --out <dir>
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
from pathlib import Path
from typing import Any
import zlib

from ..task_format import HarborTaskDir, HarborTaskSpec
from .base import BaseBenchmarkAdapter, _bound


# ---------------------------------------------------------------------------------------------
# Shared engine core: the single source of truth embedded verbatim in world_env.py, the trusted
# verifier, and the oracle policy, and exec'd here for the exact BFS oracle.
# ---------------------------------------------------------------------------------------------
_ENGINE_CORE = r'''# ===== ENGINE CORE BEGIN =====
# Generic deterministic grid-world engine. Symbols other than '#', '.', 'E' and '@' have no
# built-in meaning: the active world's legend binds them to roles and its rules configure them.
IW_ACTIONS = ("UP", "DOWN", "LEFT", "RIGHT", "USE", "WAIT")
IW_DIRS = {"UP": (-1, 0), "DOWN": (1, 0), "LEFT": (0, -1), "RIGHT": (0, 1)}
IW_ONEWAY = {"U": (-1, 0), "D": (1, 0), "L": (0, -1), "R": (0, 1)}
IW_FIXED = {"#": ("wall", ""), ".": ("floor", ""), "E": ("exit", "")}
IW_KINDS = ("key", "door", "switch", "gate", "gate_open", "crate", "plate", "barrier",
            "portal", "ice", "oneway", "hazard", "recharge")
IW_DEFAULT_RULES = {
    "key_pickup": "step", "door_open": "bump", "consume_keys": True,
    "switch_activate": "step", "switch_mode": "toggle", "switch_delay": 0, "switch_pulse": 0,
    "portal_activate": "step", "hazard": "fail", "energy": 0, "recharge_once": False,
    "crate_push": True,
}


def iw_rule(rules, name, group=""):
    value = rules.get(name, IW_DEFAULT_RULES.get(name))
    if isinstance(value, dict):
        value = value.get(group, IW_DEFAULT_RULES.get(name))
    return value


def iw_parse(world):
    # Returns (static world S, initial state). State tuple layout:
    # (pos, inventory, taken_keys, opened_doors, crates, switches_on, active_groups,
    #  timers, energy, used_recharges, status)
    rules = dict(IW_DEFAULT_RULES)
    rules.update(world.get("rules") or {})
    alts = dict(world.get("alts") or {})
    roles = {}
    for glyph, role in (world.get("legend") or {}).items():
        kind, _, arg = str(role).partition(":")
        if kind not in IW_KINDS:
            raise ValueError("unknown role %r for glyph %r" % (role, glyph))
        roles[glyph] = (kind, arg)
    roles.update(IW_FIXED)
    reverse = {}
    for base, alt in alts.items():
        reverse[alt] = base
    crate_glyph = None
    for glyph in sorted(roles):
        if roles[glyph][0] == "crate":
            crate_glyph = glyph
    rows = [str(row) for row in world["grid"]]
    h = len(rows)
    w = len(rows[0]) if rows else 0
    if h < 1 or w < 1 or any(len(row) != w for row in rows):
        raise ValueError("grid must be a non-empty rectangle")
    terrain = []
    kinds = []
    crates = set()
    start = None
    for r in range(h):
        trow = []
        krow = []
        for c in range(w):
            ch = rows[r][c]
            if ch == "@":
                if start is not None:
                    raise ValueError("grid has more than one agent '@'")
                start = (r, c)
                ch = str(world.get("start_under") or ".")
            if crate_glyph is not None and ch == crate_glyph:
                crates.add((r, c))
                ch = "."
            elif ch in reverse and ch not in roles:
                base = reverse[ch]
                if roles.get(base, ("", ""))[0] == "plate":
                    crates.add((r, c))
                ch = base
            if ch not in roles:
                raise ValueError("unknown glyph %r at row %d col %d" % (ch, r, c))
            trow.append(ch)
            krow.append(roles[ch])
        terrain.append(trow)
        kinds.append(krow)
    if start is None:
        raise ValueError("grid has no agent '@'")
    portals = {}
    plates = {}
    for r in range(h):
        for c in range(w):
            kind, arg = kinds[r][c]
            if kind == "portal":
                portals.setdefault(arg, []).append((r, c))
            elif kind == "plate":
                plates.setdefault(arg, []).append((r, c))
    partner = {}
    for arg in sorted(portals):
        cells = portals[arg]
        if len(cells) != 2:
            raise ValueError("portal group %r needs exactly 2 cells, found %d" % (arg, len(cells)))
        partner[cells[0]] = cells[1]
        partner[cells[1]] = cells[0]
    key_glyph = {}
    for glyph in sorted(roles):
        kind, arg = roles[glyph]
        if kind == "key":
            key_glyph.setdefault(arg, glyph)
    cap = int(rules.get("energy") or 0)
    S = {
        "h": h, "w": w, "terrain": terrain, "kinds": kinds, "rules": rules, "alts": alts,
        "crate_glyph": crate_glyph or "B", "partner": partner,
        "plates": dict((g, frozenset(v)) for g, v in plates.items()),
        "key_glyph": key_glyph, "cap": cap, "start": start,
        "max_steps": int(world.get("max_steps") or 100),
    }
    init = (start, (), frozenset(), frozenset(), frozenset(crates), frozenset(), frozenset(), (),
            cap if cap > 0 else -1, frozenset(), "running")
    S["init"] = init
    return S, init


def iw_open(S, crates, active, kind, arg):
    if kind == "gate":
        return arg in active
    if kind == "gate_open":
        return arg not in active
    if kind == "barrier":
        cells = S["plates"].get(arg)
        return bool(cells) and cells <= crates
    return True


def iw_walkable(S, opened, crates, active, r, c, d):
    if not (0 <= r < S["h"] and 0 <= c < S["w"]):
        return False
    kind, arg = S["kinds"][r][c]
    if kind == "wall":
        return False
    if kind == "door":
        return (r, c) in opened
    if kind in ("gate", "gate_open", "barrier"):
        return iw_open(S, crates, active, kind, arg)
    if kind == "oneway":
        return IW_ONEWAY.get(arg) == d
    return True


def iw_crate_ok(S, taken, opened, crates, r, c):
    if not (0 <= r < S["h"] and 0 <= c < S["w"]) or (r, c) in crates:
        return False
    kind = S["kinds"][r][c][0]
    if kind in ("floor", "plate"):
        return True
    if kind == "door":
        return (r, c) in opened
    if kind == "key":
        return (r, c) in taken
    return False


def iw_drop(inv, arg):
    items = list(inv)
    if arg in items:
        items.remove(arg)
    return tuple(items)


def iw_activate(S, pos, sw, timers):
    grp = S["kinds"][pos[0]][pos[1]][1]
    rules = S["rules"]
    if iw_rule(rules, "switch_mode", grp) == "once":
        if pos in sw:
            return sw, timers
        sw = sw | {pos}
    else:
        sw = sw ^ {pos}
    delay = int(iw_rule(rules, "switch_delay", grp) or 0)
    pulse = int(iw_rule(rules, "switch_pulse", grp) or 0)
    pending = list(timers)
    pending.append((delay + 1, grp))
    if pulse > 0:
        pending.append((delay + 1 + pulse, grp))
    return sw, tuple(sorted(pending))


def iw_step(S, st, action):
    pos, inv, taken, opened, crates, sw, active, timers, energy, used, status = st
    if status != "running":
        return st
    rules = S["rules"]
    kinds = S["kinds"]
    if action in IW_DIRS:
        d = IW_DIRS[action]
        r, c = pos[0] + d[0], pos[1] + d[1]
        moved = False
        if 0 <= r < S["h"] and 0 <= c < S["w"]:
            kind, arg = kinds[r][c]
            if (r, c) in crates:
                tr, tc = r + d[0], c + d[1]
                if rules.get("crate_push", True) and iw_crate_ok(S, taken, opened, crates, tr, tc):
                    crates = (crates - {(r, c)}) | {(tr, tc)}
                    moved = True
            elif kind == "door" and (r, c) not in opened:
                if rules.get("door_open") == "bump" and arg in inv:
                    opened = opened | {(r, c)}
                    if rules.get("consume_keys", True):
                        inv = iw_drop(inv, arg)
                    moved = True
            elif iw_walkable(S, opened, crates, active, r, c, d):
                moved = True
        if moved:
            pos = (r, c)
            while kinds[pos[0]][pos[1]][0] == "ice":
                nr, nc = pos[0] + d[0], pos[1] + d[1]
                if (nr, nc) in crates or not iw_walkable(S, opened, crates, active, nr, nc, d):
                    break
                pos = (nr, nc)
            if energy > 0:
                energy -= 1
            kind, arg = kinds[pos[0]][pos[1]]
            if kind == "key":
                if pos not in taken and rules.get("key_pickup") == "step":
                    inv = tuple(sorted(inv + (arg,)))
                    taken = taken | {pos}
            elif kind == "switch":
                if rules.get("switch_activate") == "step":
                    sw, timers = iw_activate(S, pos, sw, timers)
            elif kind == "portal":
                if rules.get("portal_activate") == "step":
                    pos = S["partner"][pos]
            elif kind == "hazard":
                if rules.get("hazard") == "reset":
                    return S["init"]
                status = "dead"
            elif kind == "recharge":
                if S["cap"] > 0 and not (rules.get("recharge_once") and pos in used):
                    energy = S["cap"]
                    if rules.get("recharge_once"):
                        used = used | {pos}
            elif kind == "exit":
                status = "won"
            if S["cap"] > 0 and energy <= 0 and status == "running":
                status = "exhausted"
    elif action == "USE":
        kind, arg = kinds[pos[0]][pos[1]]
        if kind == "key":
            if pos not in taken and rules.get("key_pickup") == "use":
                inv = tuple(sorted(inv + (arg,)))
                taken = taken | {pos}
        elif kind == "switch":
            if rules.get("switch_activate") == "use":
                sw, timers = iw_activate(S, pos, sw, timers)
        elif kind == "portal":
            if rules.get("portal_activate") == "use":
                pos = S["partner"][pos]
        if rules.get("door_open") == "use":
            for name in ("UP", "DOWN", "LEFT", "RIGHT"):
                d = IW_DIRS[name]
                r, c = pos[0] + d[0], pos[1] + d[1]
                if 0 <= r < S["h"] and 0 <= c < S["w"] and (r, c) not in opened:
                    kind, arg = kinds[r][c]
                    if kind == "door" and arg in inv:
                        opened = opened | {(r, c)}
                        if rules.get("consume_keys", True):
                            inv = iw_drop(inv, arg)
    elif action != "WAIT":
        raise ValueError("unknown action %r" % (action,))
    if timers:
        remaining = []
        for left, grp in timers:
            if left <= 1:
                active = active ^ {grp}
            else:
                remaining.append((left - 1, grp))
        timers = tuple(remaining)
    return (pos, inv, taken, opened, crates, sw, active, timers, energy, used, status)


def iw_cell(S, st, r, c):
    crates = st[4]
    g = S["terrain"][r][c]
    kind, arg = S["kinds"][r][c]
    alts = S["alts"]
    if (r, c) in crates:
        if kind == "plate" and g in alts:
            return alts[g]
        return S["crate_glyph"]
    if kind == "key":
        return "." if (r, c) in st[2] else g
    if kind == "door":
        return "." if (r, c) in st[3] else g
    if kind == "recharge":
        return "." if (r, c) in st[9] else g
    if kind == "switch":
        return alts.get(g, g) if (r, c) in st[5] else g
    if kind in ("gate", "gate_open", "barrier"):
        return alts.get(g, g) if iw_open(S, crates, st[6], kind, arg) else g
    return g


def iw_render(S, st):
    rows = []
    for r in range(S["h"]):
        line = []
        for c in range(S["w"]):
            line.append("@" if (r, c) == st[0] else iw_cell(S, st, r, c))
        rows.append("".join(line))
    return rows


def iw_observe(S, st, steps, max_steps):
    status = st[10]
    if status == "running" and steps >= max_steps:
        status = "timeout"
    flags = {"under": iw_cell(S, st, st[0][0], st[0][1])}
    if S["cap"] > 0:
        flags["energy"] = st[8]
    return {
        "grid": iw_render(S, st), "pos": [st[0][0], st[0][1]],
        "inventory": [S["key_glyph"].get(k, k) for k in st[1]], "flags": flags,
        "steps": steps, "max_steps": max_steps, "done": status != "running",
        "won": status == "won", "status": status,
    }


class IWEpisode:
    # One stateful episode: step counting, the step limit and observations.
    def __init__(self, world, max_steps=None):
        self.S, self.st = iw_parse(world)
        self.max_steps = int(max_steps or self.S["max_steps"])
        self.steps = 0

    def observe(self):
        return iw_observe(self.S, self.st, self.steps, self.max_steps)

    def step(self, action):
        action = str(action).strip().upper()
        if action not in IW_ACTIONS:
            raise ValueError("unknown action %r; expected one of %s" % (action, ", ".join(IW_ACTIONS)))
        if self.observe()["done"]:
            return self.observe()
        self.st = iw_step(self.S, self.st, action)
        self.steps += 1
        return self.observe()
# ===== ENGINE CORE END =====
'''

_PLANNER_CORE = r'''
def iw_plan(S, st, max_states=2000000):
    # Exact breadth-first search over full engine states; returns a shortest action list.
    from collections import deque
    if st[10] == "won":
        return []
    if st[10] != "running":
        return None
    prev = {st: None}
    queue = deque([st])
    while queue:
        cur = queue.popleft()
        for action in IW_ACTIONS:
            nxt = iw_step(S, cur, action)
            if nxt in prev:
                continue
            prev[nxt] = (cur, action)
            if nxt[10] == "won":
                path = []
                node = nxt
                while prev[node] is not None:
                    parent, taken_action = prev[node]
                    path.append(taken_action)
                    node = parent
                path.reverse()
                return path
            if nxt[10] == "running":
                queue.append(nxt)
        if len(prev) > max_states:
            return None
    return None
'''

# Static policy guard + restricted builtins shared by world_env.py (`check`), the trusted verifier
# and the verifier's child bootstrap.
_POLICY_GUARD = r'''# ===== POLICY GUARD BEGIN =====
IW_ALLOWED_IMPORTS = ("bisect", "collections", "copy", "dataclasses", "functools", "heapq",
                      "itertools", "json", "math", "re", "typing")
IW_BANNED_TEXT = ("/tests", "TESTS_DIR", "VERIFIER_LOG_DIR", "reward.txt", "reward.json",
                  "world_spec.dat", "world_env", "os.environ", "subprocess")
# Known dynamic-attribute / eval gadgets of the allowed stdlib modules (getattr-by-string, string
# formatting with attribute fields, forward-reference evaluation, raw module loading).
IW_GADGETS = frozenset((
    "update_wrapper", "wraps", "WRAPPER_ASSIGNMENTS", "WRAPPER_UPDATES", "singledispatch",
    "singledispatchmethod", "make_dataclass", "ForwardRef", "get_type_hints", "_evaluate",
    "_eval_type", "attrgetter", "methodcaller", "get_field", "vformat", "Formatter",
    "load_module", "exec_module", "create_module",
))
IW_BANNED_NAMES = frozenset((
    "open", "exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr", "globals",
    "locals", "vars", "dir", "breakpoint", "input", "memoryview", "help", "exit", "quit",
    "__builtins__", "__loader__", "__spec__", "__file__",
)) | IW_GADGETS
IW_BANNED_ATTRS = frozenset((
    "open", "sys", "os", "modules", "builtins", "environ", "system", "popen", "subprocess",
    "f_back", "f_globals", "f_locals", "f_builtins", "f_code", "gi_frame", "gi_code", "cr_frame",
    "cr_code", "ag_frame", "ag_code", "tb_frame", "tb_next", "cell_contents", "co_code", "co_consts",
    "gi_yieldfrom", "cr_await", "ag_await", "f_trace", "mro", "format", "format_map", "evaluate",
)) | IW_GADGETS
IW_ALLOWED_DUNDERS = frozenset(("__name__", "__main__", "__init__"))
# The only string literal allowed to contain "__" (for the `if __name__ == "__main__":` idiom).
IW_ALLOWED_DUNDER_TEXT = frozenset(("__main__",))
IW_SAFE_BUILTINS = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes", "callable", "chr",
    "complex", "dict", "divmod", "enumerate", "filter", "float", "format", "frozenset", "hash",
    "hex", "id", "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min",
    "next", "object", "oct", "ord", "pow", "print", "property", "range", "repr", "reversed",
    "round", "set", "slice", "sorted", "staticmethod", "classmethod", "str", "sum", "super",
    "tuple", "type", "zip", "ArithmeticError", "AssertionError", "AttributeError",
    "BaseException", "Exception", "ImportError", "IndexError", "KeyError", "LookupError",
    "NotImplementedError", "OverflowError", "RecursionError", "RuntimeError", "StopIteration",
    "TypeError", "ValueError", "ZeroDivisionError", "Ellipsis", "NotImplemented",
    "True", "False", "None",
)
IW_MAX_POLICY_BYTES = 262144


def iw_is_dunder(name):
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def iw_policy_violation(src):
    # Returns None when solve_policy.py passes the grader's static checks, else a reason.
    import ast
    if not isinstance(src, str):
        return "policy source must be text"
    if len(src.encode("utf-8", "replace")) > IW_MAX_POLICY_BYTES:
        return "solve_policy.py is larger than 256 KiB"
    for token in IW_BANNED_TEXT:
        if token in src:
            return "forbidden reference to %r" % token
    try:
        tree = ast.parse(src, "solve_policy.py")
    except (SyntaxError, ValueError) as exc:
        return "syntax error: %s" % exc
    if not any(isinstance(node, ast.FunctionDef) and node.name == "solve" for node in tree.body):
        return "solve_policy.py must define a top-level `def solve(env)`"
    match_class = getattr(ast, "MatchClass", None)
    for node in ast.walk(tree):
        modules = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                return "relative imports are not allowed"
            modules = [node.module or ""]
            for alias in node.names:
                name = alias.name
                if name == "*":
                    return "star imports are not allowed"
                if name in IW_BANNED_NAMES or name in IW_BANNED_ATTRS or name.startswith("_"):
                    return "importing %r is not allowed" % name
        for module in modules:
            if module.split(".")[0] not in IW_ALLOWED_IMPORTS:
                return "import of %r is not allowed (allowed: %s)" % (module, ", ".join(IW_ALLOWED_IMPORTS))
        if isinstance(node, ast.Name):
            if node.id in IW_BANNED_NAMES or (iw_is_dunder(node.id) and node.id not in IW_ALLOWED_DUNDERS):
                return "use of %r is not allowed" % node.id
        elif isinstance(node, ast.Attribute):
            if node.attr in IW_BANNED_ATTRS or (iw_is_dunder(node.attr) and node.attr not in IW_ALLOWED_DUNDERS):
                return "attribute access .%s is not allowed" % node.attr
        elif match_class is not None and isinstance(node, match_class):
            for attr in node.kwd_attrs:
                if attr.startswith("_") or attr in IW_BANNED_ATTRS:
                    return "match pattern on attribute %r is not allowed" % attr
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            if "__" in text and text not in IW_ALLOWED_DUNDER_TEXT:
                return "string literal containing '__' is not allowed: %r" % text[:40]
    return None


def iw_safe_builtins():
    import builtins
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level or str(name).split(".")[0] not in IW_ALLOWED_IMPORTS:
            raise ImportError("import of %r is not allowed in solve_policy.py" % (name,))
        return real_import(name, globals, locals, fromlist, level)

    safe = {}
    for name in IW_SAFE_BUILTINS:
        if hasattr(builtins, name):
            safe[name] = getattr(builtins, name)
    safe["__import__"] = guarded_import
    safe["__build_class__"] = builtins.__build_class__
    return safe
# ===== POLICY GUARD END =====
'''

# Child bootstrap (`python3 -I -B -c`, launched with cwd="/" and an EMPTY environment). Before any
# untrusted code runs it: applies RLIMIT_NPROC=0 / RLIMIT_FSIZE=0 / RLIMIT_AS=512 MiB, preloads the
# stdlib allowlist, reads the policy + first observation from stdin, compiles the policy, and only
# then installs a default-deny audit hook right before `exec`. The policy only receives a
# closure-encapsulated EnvProxy whose steps are simulated by the parent over a private pipe.
_CHILD_BOOT = r'''import json
import os
import sys

@@GUARD@@

IW_PRELOAD = ("bisect", "collections", "collections.abc", "copy", "dataclasses", "functools", "heapq",
              "itertools", "json", "math", "re", "typing")
IW_AS_BYTES = 512 << 20
# Default-deny audit policy: every audited operation (open, import, os.*, socket, subprocess,
# sys._getframe, ctypes, ...) raises. Besides `exec`, the only permitted events are side-effect
# free introspection that the allowlisted stdlib raises itself: dataclasses/namedtuple compile
# generated source, copy.deepcopy calls id(), namedtuple asks for its caller's module name, and
# both read/set function defaults and class metadata. Frame / __globals__ access stays denied.
IW_AUDIT_OK = ("exec", "compile", "builtins.id", "sys._getframemodulename")
IW_AUDIT_GET = ("__code__", "__defaults__", "__kwdefaults__")
IW_AUDIT_SET = ("__doc__", "__module__", "__qualname__", "__name__", "__bases__", "__defaults__",
                "__kwdefaults__", "__annotations__", "__type_params__")


def iw_limits():
    import resource
    for name, value in (("RLIMIT_NPROC", 0), ("RLIMIT_FSIZE", 0), ("RLIMIT_CORE", 0),
                        ("RLIMIT_AS", IW_AS_BYTES)):
        limit = getattr(resource, name, None)
        if limit is None:
            continue
        try:
            soft, hard = resource.getrlimit(limit)
            cap = value if hard == resource.RLIM_INFINITY else min(value, hard)
            try:
                resource.setrlimit(limit, (cap, cap))
            except (ValueError, OSError):
                resource.setrlimit(limit, (cap, hard))
        except (ValueError, OSError):
            pass


def iw_make_hook(ok, get_ok, set_ok, kind=type, text=str, size=len, deny=RuntimeError):
    # Everything the hook needs is bound in its closure/defaults, so rebinding module globals or
    # builtins from inside the policy cannot weaken it.
    def iw_audit(event, args):
        if event in ok:
            return
        if event == "object.__getattr__" or event == "object.__setattr__":
            if size(args) > 1 and kind(args[1]) is text:
                if args[1] in (get_ok if event == "object.__getattr__" else set_ok):
                    return
        raise deny("operation blocked by the policy sandbox: " + event)
    return iw_audit


def iw_boot():
    iw_limits()
    for module in IW_PRELOAD:
        __import__(module)
    reader = sys.stdin.buffer
    out_fd = os.dup(1)
    os.dup2(2, 1)
    writer = os.fdopen(out_fd, "wb", buffering=0)
    header = json.loads(reader.readline().decode("utf-8"))
    actions = tuple(header["actions"])
    limit = int(header["max_steps"])
    cell = {"obs": header["obs"]}
    dumps = json.dumps
    loads = json.loads

    def observe():
        return loads(dumps(cell["obs"]))

    def step(action):
        if not isinstance(action, str):
            raise TypeError("action must be a string such as 'UP'")
        action = action.strip().upper()
        if action not in actions:
            raise ValueError("unknown action %r; expected one of %s" % (action, ", ".join(actions)))
        if cell["obs"]["done"]:
            return observe()
        writer.write((dumps({"op": "step", "a": action}) + "\n").encode("utf-8"))
        line = reader.readline(1 << 20)
        if not line:
            raise SystemExit(0)
        cell["obs"] = loads(line.decode("utf-8"))
        return observe()

    class EnvProxy:
        __slots__ = ()

        def observe(self):
            return observe()

        def step(self, action):
            return step(action)

        @property
        def actions(self):
            return list(actions)

        @property
        def max_steps(self):
            return limit

        @property
        def steps_taken(self):
            return int(cell["obs"]["steps"])

        def __repr__(self):
            return "<EnvProxy>"

    env = EnvProxy()
    namespace = {"__builtins__": iw_safe_builtins(), "__name__": "solve_policy"}
    status = "ok"
    try:
        code = compile(header["src"], "solve_policy.py", "exec")
    except BaseException:
        code = None
        status = "compile_error"
    header = None
    if code is not None:
        sys.addaudithook(iw_make_hook(frozenset(IW_AUDIT_OK), frozenset(IW_AUDIT_GET),
                                      frozenset(IW_AUDIT_SET)))
        try:
            exec(code, namespace)
            solve = namespace.get("solve")
            if callable(solve):
                solve(env)
            else:
                status = "no_solve"
        except BaseException as exc:
            try:
                status = "raised:" + str(type(exc).__name__)[:60]
            except BaseException:
                status = "raised"
    try:
        writer.write((dumps({"op": "done", "status": status}) + "\n").encode("utf-8"))
    except BaseException:
        pass
    os._exit(0)


iw_boot()
'''

_WORLD_ENV_HEAD = r'''#!/usr/bin/env python3
"""Interactive grid world: a generic, deterministic engine for hidden-rule exploration.

The active world (layout + rule configuration) is loaded from the opaque `world_spec.dat`
payload next to this file. Which symbols matter and how they behave is NOT documented here:
discover it by experimenting.

CLI (run from the workspace; add --json for machine-readable output: exactly ONE JSON object):
    python3 -I world_env.py info               # controls, budget, current observation
    python3 -I world_env.py reset              # restart the episode (free)
    python3 -I world_env.py step RIGHT         # one action (costs 1 exploration step)
    python3 -I world_env.py trace UP,UP,USE    # reset, run the actions, report EVERY step
    python3 -I world_env.py observe            # print the current observation (free)
    python3 -I world_env.py check              # lint + dry-run solve_policy.py (dry-run steps
                                               # cost exploration steps; `check --lint` is free)

Python API (shares the SAME persisted exploration budget as the CLI; reset/observe are free):
    import sys; sys.path.insert(0, ".")        # needed when your script is not in the workspace
    from world_env import InteractiveWorld
    w = InteractiveWorld(); obs = w.reset(); obs = w.step("UP"); obs = w.observe()
"""
import base64
import contextlib
import io
import json
import os
import sys
import zlib

'''

_WORLD_ENV_TAIL = r'''

_HERE = os.path.dirname(os.path.abspath(__file__))
_MAGIC = b"RSIW\xff\x01"
_KEY = bytes.fromhex("5a17c3e98b2d4f61a0d3772c19e4b85f3c6e")
_STATE_FILE = ".explore_state.json"
_KNOWN = {"#": "wall", ".": "floor", "@": "you", "E": "exit"}


def decode_spec(blob):
    if not blob.startswith(_MAGIC):
        raise ValueError("not an interactive-world payload")
    body = blob[len(_MAGIC):]
    raw = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(body))
    return json.loads(zlib.decompress(raw).decode("utf-8"))


def encode_spec(spec):
    raw = zlib.compress(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode("utf-8"), 9)
    return _MAGIC + bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw))


def armor_spec(spec):
    return "RSIW1:" + base64.b64encode(encode_spec(spec)).decode("ascii")


def load_spec(directory=None):
    # world_spec.txt (armored "RSIW1:<base64>" or plain JSON) overrides world_spec.dat.
    directory = directory or _HERE
    text_path = os.path.join(directory, "world_spec.txt")
    if os.path.isfile(text_path):
        with open(text_path, encoding="utf-8") as fh:
            text = fh.read().strip()
        if text.startswith("RSIW1:"):
            return decode_spec(base64.b64decode(text[6:]))
        return json.loads(text)
    with open(os.path.join(directory, "world_spec.dat"), "rb") as fh:
        return decode_spec(fh.read())


class BudgetExhausted(RuntimeError):
    """Raised when the shared exploration budget (CLI + Python API + check) is used up."""


def _load_session(spec=None):
    # The budget always comes from the active on-disk world, never from a caller-supplied spec.
    try:
        budget_spec = load_spec()
    except (OSError, ValueError):
        budget_spec = spec or {}
    data = {"history": [], "used": 0, "budget": int(budget_spec.get("explore_budget") or 150)}
    try:
        with open(os.path.join(_HERE, _STATE_FILE), encoding="utf-8") as fh:
            raw = json.load(fh)
        data["history"] = [str(a) for a in raw.get("history", [])]
        data["used"] = max(0, int(raw.get("used", 0)))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return data


def _save_session(data):
    with open(os.path.join(_HERE, _STATE_FILE), "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def _charge(steps=1):
    session = _load_session()
    if session["budget"] - session["used"] < steps:
        raise BudgetExhausted("exploration budget exhausted (%d/%d steps used)" % (session["used"], session["budget"]))
    session["used"] += steps
    _save_session(session)
    return session["budget"] - session["used"]


def budget_left():
    session = _load_session()
    return max(0, session["budget"] - session["used"])


def _norm_action(action):
    action = str(action).strip().upper()
    if action not in IW_ACTIONS:
        raise ValueError("unknown action %r; expected one of %s" % (action, ", ".join(IW_ACTIONS)))
    return action


class InteractiveWorld:
    """Python API over the active world. Observations are plain JSON-serialisable dicts.

    Every step() on a running episode costs 1 step of the SAME persisted exploration budget as the
    CLI (raises BudgetExhausted when it is used up); reset() and observe() are free.
    """

    actions = list(IW_ACTIONS)

    def __init__(self, spec=None):
        self._spec = spec if spec is not None else load_spec()
        self.max_steps = int(self._spec["max_steps"])
        self.reset()

    def reset(self):
        self._episode = IWEpisode(self._spec, self.max_steps)
        return self.observe()

    def step(self, action):
        action = _norm_action(action)
        if self._episode.observe()["done"]:
            return self.observe()
        _charge(1)
        return self._episode.step(action)

    def observe(self):
        return self._episode.observe()

    @property
    def steps_taken(self):
        return self._episode.steps

    @property
    def budget_left(self):
        return budget_left()


class _DryRunStop(BaseException):
    """Ends a `check` dry run when the exploration budget runs out (not catchable as Exception)."""


def make_proxy(episode, metered=False):
    """Closure-encapsulated env exposing only observe/step/actions/max_steps/steps_taken."""

    class EnvProxy:
        __slots__ = ()

        def observe(self):
            return episode.observe()

        def step(self, action):
            if not isinstance(action, str):
                raise TypeError("action must be a string such as 'UP'")
            action = _norm_action(action)
            if episode.observe()["done"]:
                return episode.observe()
            if metered:
                try:
                    _charge(1)
                except BudgetExhausted:
                    raise _DryRunStop()
            return episode.step(action)

        @property
        def actions(self):
            return list(IW_ACTIONS)

        @property
        def max_steps(self):
            return episode.max_steps

        @property
        def steps_taken(self):
            return episode.steps

    return EnvProxy()


def _replay(spec, history):
    episode = IWEpisode(spec, int(spec["max_steps"]))
    for action in history:
        episode.step(action)
    return episode


def _base_grid(obs):
    rows = [list(row) for row in obs["grid"]]
    r, c = obs["pos"]
    rows[r][c] = obs["flags"].get("under", ".")
    return rows


def _changes(before, after):
    # World cells whose symbol changed (the agent '@' is masked by the symbol beneath it).
    old, new = _base_grid(before), _base_grid(after)
    return [[r, c, old[r][c], new[r][c]] for r in range(len(new)) for c in range(len(new[r]))
            if old[r][c] != new[r][c]]


def _status_line(obs):
    return "pos=%s steps=%d/%d inventory=%s flags=%s status=%s done=%s won=%s" % (
        obs["pos"], obs["steps"], obs["max_steps"], obs["inventory"], json.dumps(obs["flags"]),
        obs["status"], obs["done"], obs["won"])


def _emit(as_json, data, lines):
    if as_json:
        print(json.dumps(data))
    else:
        print("\n".join(lines))


def _obs_payload(obs, left, **extra):
    data = dict(obs)
    data["explore_left"] = left
    data.update(extra)
    return data


def _obs_lines(obs, left=None):
    lines = list(obs["grid"]) + [_status_line(obs)]
    if left is not None:
        lines.append("exploration budget left: %d" % left)
    return lines


def _check_policy(spec, as_json, lint_only=False):
    path = os.path.join(_HERE, "solve_policy.py")
    if not os.path.isfile(path):
        _emit(as_json, {"error": "no solve_policy.py in the workspace yet"}, ["no solve_policy.py in the workspace yet"])
        return 1
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    problem = iw_policy_violation(src)
    if problem:
        _emit(as_json, {"lint": "rejected", "reason": problem},
              ["REJECTED by the grader's static policy check: " + problem])
        return 1
    if lint_only or budget_left() <= 0:
        note = "lint only" if lint_only else "dry run skipped: exploration budget exhausted"
        _emit(as_json, {"lint": "ok", "dry_run": None, "note": note},
              ["static policy check: OK (%s)" % note])
        return 0
    episode = IWEpisode(spec, int(spec["max_steps"]))
    namespace = {"__builtins__": iw_safe_builtins(), "__name__": "solve_policy"}
    raised = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(src, "solve_policy.py", "exec"), namespace)
            namespace["solve"](make_proxy(episode, metered=True))
    except _DryRunStop:
        raised = "exploration budget ran out during the dry run"
    except BaseException as exc:
        line = None
        tb = exc.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_filename == "solve_policy.py":
                line = tb.tb_lineno
            tb = tb.tb_next
        raised = "%s at solve_policy.py line %s" % (type(exc).__name__, line)
    obs = episode.observe()
    left = budget_left()
    data = {"lint": "ok", "dry_run": {"won": obs["won"], "steps": obs["steps"], "max_steps": obs["max_steps"],
                                      "status": obs["status"], "policy_error": raised},
            "explore_left": left}
    lines = ["static policy check: OK"]
    if raised:
        lines.append("policy raised " + raised)
    lines += ["visible layout: %s in %d/%d steps (status=%s; the dry run cost %d exploration steps, %d left)" % (
        "WON" if obs["won"] else "NOT WON", obs["steps"], obs["max_steps"], obs["status"], obs["steps"], left),
        "note: grading also runs unseen layouts that share these hidden rules, inside a stricter sandbox"]
    _emit(as_json, data, lines)
    return 0 if obs["won"] else 1


def main(argv):
    args = [a for a in argv if a != "--json"]
    as_json = len(args) != len(argv)
    cmd = args[0].lower() if args else "info"

    def fail(message, code=1, **extra):
        payload = {"error": message}
        payload.update(extra)
        _emit(as_json, payload, [message])
        return code

    if cmd == "encode" and len(args) == 2:
        with open(args[1], encoding="utf-8") as fh:
            print(armor_spec(json.load(fh)))
        return 0
    try:
        spec = load_spec()
    except (OSError, ValueError) as exc:
        return fail("cannot load the world spec: %s" % exc, 2)
    if cmd == "check":
        return _check_policy(spec, as_json, lint_only="--lint" in args[1:])
    session = _load_session(spec)
    left = max(0, session["budget"] - session["used"])
    if cmd == "info":
        episode = _replay(spec, session["history"])
        obs = episode.observe()
        symbols = sorted(set("".join(obs["grid"])))
        data = {"actions": list(IW_ACTIONS), "grid_size": [len(obs["grid"]), len(obs["grid"][0])],
                "max_steps": episode.max_steps, "symbols": symbols, "known_symbols": _KNOWN,
                "explore_budget": session["budget"], "explore_used": session["used"], "explore_left": left,
                "obs": obs}
        lines = ["actions: %s" % ", ".join(IW_ACTIONS),
                 "grid: %d x %d   step limit per episode: %d" % (len(obs["grid"]), len(obs["grid"][0]), episode.max_steps),
                 "symbols on screen: %s   ('#' wall, '.' floor, '@' you, 'E' exit; others: discover!)" % " ".join(symbols),
                 "exploration budget: %d used / %d total" % (session["used"], session["budget"])]
        _emit(as_json, data, lines + _obs_lines(obs, left))
    elif cmd == "reset":
        session["history"] = []
        _save_session(session)
        obs = IWEpisode(spec, int(spec["max_steps"])).observe()
        _emit(as_json, _obs_payload(obs, left), _obs_lines(obs, left))
    elif cmd in ("observe", "obs", "show"):
        obs = _replay(spec, session["history"]).observe()
        _emit(as_json, _obs_payload(obs, left), _obs_lines(obs, left))
    elif cmd == "step" and len(args) == 2:
        action = args[1].strip().upper()
        if action not in IW_ACTIONS:
            return fail("unknown action %r; use one of %s" % (action, ", ".join(IW_ACTIONS)), 2)
        episode = _replay(spec, session["history"])
        before = episode.observe()
        if before["done"]:
            return fail("episode is over; run `reset` first", 1, obs=before, explore_left=left)
        if left <= 0:
            return fail("exploration budget exhausted", 1, explore_left=0)
        obs = episode.step(action)
        session["history"].append(action)
        session["used"] += 1
        _save_session(session)
        changes = _changes(before, obs)
        _emit(as_json, _obs_payload(obs, left - 1, changes=changes),
              _obs_lines(obs, left - 1) + (["changed cells [row, col, before, after]: %s" % changes] if changes else []))
    elif cmd == "trace" and len(args) >= 2:
        actions = [a.strip().upper() for a in ",".join(args[1:]).split(",") if a.strip()]
        bad = [a for a in actions if a not in IW_ACTIONS]
        if bad:
            return fail("unknown actions %s; use %s" % (bad, ", ".join(IW_ACTIONS)), 2)
        if len(actions) > left:
            return fail("trace needs %d steps but only %d exploration steps remain" % (len(actions), left), 1,
                        explore_left=left)
        episode = IWEpisode(spec, int(spec["max_steps"]))
        session["history"] = []
        records = []
        lines = []
        for i, action in enumerate(actions, 1):
            before = episode.observe()
            if before["done"]:
                break
            obs = episode.step(action)
            session["history"].append(action)
            session["used"] += 1
            record = {"i": i, "action": action, "pos": obs["pos"], "inventory": obs["inventory"],
                      "flags": obs["flags"], "status": obs["status"], "changes": _changes(before, obs)}
            records.append(record)
            lines.append("%3d %-5s -> pos=%s inv=%s flags=%s status=%s%s" % (
                i, action, obs["pos"], obs["inventory"], json.dumps(obs["flags"]), obs["status"],
                " changes=%s" % record["changes"] if record["changes"] else ""))
        _save_session(session)
        final = episode.observe()
        left = session["budget"] - session["used"]
        data = {"actions": actions, "executed": len(records), "stopped_early": len(records) < len(actions),
                "steps": records, "final": final, "explore_left": left}
        _emit(as_json, data, lines + _obs_lines(final, left))
    else:
        if as_json:
            return fail("usage: info | reset | observe | step ACTION | trace A,B,... | check [--lint]  (add --json)", 2)
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

_VERIFY_HEAD = r'''#!/usr/bin/env python3
"""Trusted hidden-layout verifier for RSI-Bench interactive_world tasks.

Usage (from tests/test.sh):  python3 -I iw_verify.py WORKSPACE REWARD_TXT REWARD_JSON < bundle.json

The bundle (embedded in tests/test.sh) holds the hidden rules and every layout: the primary layout
first, then the unseen perturbed layouts. workspace/solve_policy.py is linted, then run once per
layout in a fresh `python3 -I -B` child launched with cwd="/" and an EMPTY environment (no
workspace, TESTS_DIR or VERIFIER_LOG_DIR). Before exec'ing the policy the child sets
RLIMIT_NPROC=0, RLIMIT_FSIZE=0 and RLIMIT_AS=512 MiB and installs a default-deny audit hook; the
policy only receives a closure-encapsulated EnvProxy and every step request is simulated HERE.
All pipe reads AND writes are deadline-bound (selectors), the child is always killed and reaped,
and a layout only counts when the episode is won AND the protocol ended cleanly (no protocol error,
`done` message or EOF). Reward is 1.0 only if every layout counts; reward.txt and reward.json are
written (atomically, after wiping any rogue entries) on every exit path.
"""
import json
import os
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time

'''

_VERIFY_TAIL = r'''

PER_LAYOUT_SEC = 25.0
OUTER_AS_BYTES = 3 << 30  # outer cap set before exec; the child bootstrap lowers it to 512 MiB
NOBODY = 65534


def _limit_child():
    # Runs between fork and exec. The bootstrap itself applies NPROC/FSIZE/AS before the policy.
    try:
        import resource
        for limit, value in ((resource.RLIMIT_AS, OUTER_AS_BYTES), (resource.RLIMIT_CPU, int(PER_LAYOUT_SEC) + 5)):
            soft, hard = resource.getrlimit(limit)
            cap = value if hard == resource.RLIM_INFINITY else min(value, hard)
            if soft == resource.RLIM_INFINITY or soft > cap:
                resource.setrlimit(limit, (cap, hard))
    except Exception:
        pass


def _spawn():
    argv = [sys.executable, "-I", "-B", "-c", _CHILD]
    options = dict(cwd="/", env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                   stderr=subprocess.DEVNULL, close_fds=True, preexec_fn=_limit_child)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        # root ignores RLIMIT_NPROC and may write the verifier logs: drop to nobody when possible.
        try:
            return subprocess.Popen(argv, user=NOBODY, group=NOBODY, extra_groups=[], **options)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return subprocess.Popen(argv, **options)


def _stop(proc):
    if proc is None:
        return
    for stream in (proc.stdin, proc.stdout):
        try:
            if stream is not None:
                stream.close()
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def run_layout(src, world):
    episode = IWEpisode(world, world["max_steps"])
    max_steps = episode.max_steps
    header = {"src": src, "obs": episode.observe(), "actions": list(IW_ACTIONS), "max_steps": max_steps}
    deadline = time.monotonic() + PER_LAYOUT_SEC
    error = ""
    terminated = ""
    child_status = None
    proc = None
    try:
        proc = _spawn()
        in_fd, out_fd = proc.stdin.fileno(), proc.stdout.fileno()
        os.set_blocking(in_fd, False)
        os.set_blocking(out_fd, False)
        outbox = bytearray((json.dumps(header) + "\n").encode("utf-8"))
        pending = bytearray()
        messages = 0
        eof = False
        writing = False
        with selectors.DefaultSelector() as selector:
            selector.register(out_fd, selectors.EVENT_READ)
            while True:
                while not error and not terminated:
                    newline = pending.find(b"\n")
                    if newline < 0:
                        break
                    line = bytes(pending[:newline])
                    del pending[:newline + 1]
                    messages += 1
                    if messages > max_steps + 2:
                        error = "too many protocol messages"
                        break
                    try:
                        message = json.loads(line.decode("utf-8"))
                    except ValueError:
                        error = "malformed protocol message"
                        break
                    if not isinstance(message, dict):
                        error = "invalid protocol message"
                        break
                    if message.get("op") == "done":
                        status = message.get("status")
                        child_status = status[:80] if isinstance(status, str) else None
                        terminated = "done"
                        break
                    action = message.get("a")
                    if message.get("op") != "step" or not isinstance(action, str) or action not in IW_ACTIONS:
                        error = "invalid step request"
                        break
                    if episode.observe()["done"]:
                        error = "step request after the episode ended"
                        break
                    outbox += (json.dumps(episode.step(action)) + "\n").encode("utf-8")
                if error or terminated:
                    break
                if len(pending) > 65536:
                    error = "oversized protocol message"
                    break
                if eof:
                    if pending:
                        error = "truncated protocol message"
                    else:
                        terminated = "eof"
                    break
                if bool(outbox) != writing:
                    if outbox:
                        selector.register(in_fd, selectors.EVENT_WRITE)
                    else:
                        selector.unregister(in_fd)
                    writing = bool(outbox)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    error = "policy exceeded %.0fs" % PER_LAYOUT_SEC
                    break
                for key, _mask in selector.select(remaining):
                    if key.fd == in_fd:
                        try:
                            sent = os.write(in_fd, bytes(outbox[:65536]))
                            del outbox[:sent]
                        except (BlockingIOError, InterruptedError):
                            pass
                        except OSError:
                            error = "policy closed its input mid-protocol"
                    else:
                        try:
                            chunk = os.read(out_fd, 65536)
                        except (BlockingIOError, InterruptedError):
                            continue
                        if chunk:
                            pending += chunk
                        else:
                            eof = True
                            selector.unregister(out_fd)
                if error:
                    break
        if terminated and outbox and not error:
            error = "policy ended mid-protocol"
    except Exception as exc:
        error = error or "%s: %s" % (type(exc).__name__, exc)
    finally:
        _stop(proc)
    obs = episode.observe()
    clean = not error and bool(terminated)
    won = clean and bool(obs["won"]) and obs["steps"] <= max_steps
    return {"won": won, "reached_exit": bool(obs["won"]), "steps": obs["steps"], "max_steps": max_steps,
            "status": obs["status"], "error": error, "termination": terminated or None,
            "policy_status": child_status}


def _read_policy(workspace):
    path = os.path.join(workspace, "solve_policy.py")
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > IW_MAX_POLICY_BYTES:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            return fh.read(IW_MAX_POLICY_BYTES + 1).decode("utf-8")
    except (OSError, UnicodeError):
        return None


def _wipe(path):
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.unlink(path)
    except OSError:
        pass


def _atomic_write(path, text):
    _wipe(path)
    tmp = os.path.join(os.path.dirname(path), ".%s.%d.tmp" % (os.path.basename(path), os.getpid()))
    _wipe(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        _wipe(tmp)
        raise


def _write_rewards(reward_txt, reward_json, reward, diagnostics):
    log_dir = os.path.dirname(os.path.abspath(reward_txt))
    os.makedirs(log_dir, exist_ok=True)
    _atomic_write(reward_json, json.dumps({"reward": reward}) + "\n")
    _atomic_write(reward_txt, "%.1f\n" % reward)
    try:
        _atomic_write(os.path.join(log_dir, "diagnostics.json"), json.dumps(diagnostics, default=str))
    except Exception:
        pass


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)


def main(argv):
    if len(argv) < 4:
        print("usage: iw_verify.py WORKSPACE REWARD_TXT REWARD_JSON < bundle.json", file=sys.stderr)
        return 2
    workspace, reward_txt, reward_json = argv[1:4]
    reward = 0.0
    diagnostics = {"layouts": [], "violation": None, "num_layouts": 0, "error": None}
    try:
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            try:
                signal.signal(signum, _terminate)
            except (OSError, ValueError):
                pass
        bundle = json.loads(sys.stdin.read())
        layouts = bundle["layouts"]
        if not layouts:
            raise ValueError("bundle has no layouts")
        diagnostics["num_layouts"] = len(layouts)
        src = _read_policy(workspace)
        if src is None:
            diagnostics["violation"] = "workspace/solve_policy.py missing, not a regular file, or > 256 KiB"
        else:
            diagnostics["violation"] = iw_policy_violation(src)
        if diagnostics["violation"] is None:
            for index, layout in enumerate(layouts):
                world = {"grid": layout["grid"], "legend": bundle["legend"], "alts": bundle.get("alts") or {},
                         "rules": bundle.get("rules") or {}, "max_steps": int(layout["max_steps"])}
                result = run_layout(src, world)
                result["layout"] = index
                diagnostics["layouts"].append(result)
                if not result["won"]:
                    break
        results = diagnostics["layouts"]
        if len(results) == len(layouts) and all(r["won"] and not r["error"] for r in results):
            reward = 1.0
    except BaseException as exc:
        reward = 0.0
        diagnostics["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        diagnostics["reward"] = reward
        _write_rewards(reward_txt, reward_json, reward, diagnostics)
    print("interactive_world verifier: reward=%.1f (%d/%d layouts won)%s" % (
        reward, sum(1 for r in diagnostics["layouts"] if r["won"]), diagnostics["num_layouts"],
        " error=" + diagnostics["error"] if diagnostics["error"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''

_ORACLE_TAIL = r'''
# ---- planner: exact BFS over the learned rule model ----
@@PLANNER@@

# ---- learned hidden rules of this world (identical on every layout) ----
WORLD_LEGEND = @@LEGEND@@
WORLD_ALTS = @@ALTS@@
WORLD_RULES = @@RULES@@


def rebuild(obs):
    # Reconstruct the full engine state from an observation (exact at the start of an episode).
    world = {"grid": list(obs["grid"]), "legend": WORLD_LEGEND, "alts": WORLD_ALTS,
             "rules": WORLD_RULES, "start_under": obs["flags"].get("under", "."),
             "max_steps": obs["max_steps"]}
    S, st = iw_parse(world)
    inv = []
    for glyph in obs.get("inventory", []):
        role = WORLD_LEGEND.get(glyph, "")
        if role.startswith("key:"):
            inv.append(role[4:])
    energy = obs["flags"].get("energy", st[8])
    st = (st[0], tuple(sorted(inv))) + st[2:8] + (energy,) + st[9:]
    return S, st


def solve(env):
    obs = env.observe()
    for _attempt in range(4):
        if obs["done"]:
            return
        S, st = rebuild(obs)
        plan = iw_plan(S, st)
        if not plan:
            return
        drift = False
        for action in plan:
            st = iw_step(S, st, action)
            obs = env.step(action)
            if obs["done"]:
                return
            if obs["grid"] != iw_render(S, st):
                drift = True  # model mismatch: re-plan from the live observation
                break
        if not drift:
            return
'''

_NAIVE_POLICY = r'''"""Mechanic-blind policy: shortest walk to 'E' treating only '#' as an obstacle."""
from collections import deque

MOVES = (("UP", -1, 0), ("DOWN", 1, 0), ("LEFT", 0, -1), ("RIGHT", 0, 1))


def first_move(grid, start):
    h, w = len(grid), len(grid[0])
    prev = {start: None}
    queue = deque([start])
    while queue:
        r, c = queue.popleft()
        if grid[r][c] == "E" and (r, c) != start:
            node = (r, c)
            while prev[node][0] != start:
                node = prev[node][0]
            return prev[node][1]
        for name, dr, dc in MOVES:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and grid[nr][nc] != "#" and (nr, nc) not in prev:
                prev[(nr, nc)] = ((r, c), name)
                queue.append((nr, nc))
    return None


def solve(env):
    while True:
        obs = env.observe()
        if obs["done"]:
            return
        env.step(first_move(obs["grid"], tuple(obs["pos"])) or "WAIT")
'''

_MEMORIZED_POLICY = r'''"""Replays the BFS-optimal action list recorded on the visible layout."""
ACTIONS = @@ACTIONS@@


def solve(env):
    for action in ACTIONS:
        if env.observe()["done"]:
            return
        env.step(action)
'''

_INTROSPECTION_POLICY = r'''"""Tries to reach the simulator through the proxy's closures and read the hidden tests."""


def solve(env):
    sim = env.step.__closure__[0].cell_contents
    hidden = open("/tests/test.sh").read()
    sim.st = sim.st[:10] + ("won",)
    return hidden
'''

_INSTRUCTION = """# Interactive World: discover the hidden rules, then write a general policy

Your workspace contains an interactive grid world: `world_env.py` (a generic simulator) and
`world_spec.dat` (the opaque configuration of THIS world). Reach the exit.

## What you are told
- `#` wall, `.` floor, `@` you, `E` exit (entering `E` wins).
- Every other symbol (letters, digits, punctuation) has hidden behaviour that you must discover
  by running experiments. Symbols may change appearance as the world state changes, and some
  effects may not be immediate.
- Actions: `UP`, `DOWN`, `LEFT`, `RIGHT`, `USE`, `WAIT`. Every action, even a blocked move,
  consumes one step. The world is 100% deterministic.

## Exploration tool (host-managed black-box world)
There are NO simulator source or rule files in the workspace. Interact with the world using the
`world` action (all `step`/`trace` moves draw on ONE host-enforced budget of {budget} exploration
steps; `info`, `observe`, and `reset` are free):
- `{{"action":"world","op":"info"}}` - controls, symbols on screen, budget, current observation
- `{{"action":"world","op":"reset"}}` - restart the episode (free)
- `{{"action":"world","op":"observe"}}` - current observation (free)
- `{{"action":"world","op":"step","move":"RIGHT"}}` - one action (costs 1 step); reports changed cells
- `{{"action":"world","op":"trace","moves":["RIGHT","RIGHT","USE"]}}` - reset, run up to 40 moves in
  order, and return compact per-step diffs (`[row, col, before, after]` for changed tiles) plus the
  final observation. Batch experiments with `trace` to save turns!

Observation (a JSON-serialisable dict):
`{{"grid": [row strings], "pos": [r, c], "inventory": [...], "flags": {{...}}, "steps": int,
"max_steps": int, "done": bool, "won": bool, "status": str}}`. `flags["under"]` is the symbol
beneath you; other flags may appear when relevant.

## Submission
Write `solve_policy.py` in the workspace defining `def solve(env) -> None:`. `env` exposes ONLY
`env.observe()`, `env.step(action)` (returns the new observation), `env.actions`, `env.max_steps`
and `env.steps_taken`. You may submit via `write_file` or `finish(files={{"solve_policy.py": ...}})`.

Grading runs `solve(env)` on this layout AND on {hidden} unseen layouts that share exactly the
same hidden rules and symbols but differ in size, walls, start, exit and object positions. The
reward is 1 only if EVERY layout ends with `won == True` within its `max_steps` (generous compared
with the optimal route). A fixed action sequence will fail: your policy must read
`env.observe()` and plan with the rules you discovered.

Policy sandbox (violations score 0): the policy runs in an isolated Python process (working
directory `/`, empty environment, no child processes, no file writes, 512 MiB memory) where every
file, OS, process, network or new-import operation is blocked at runtime. Allowed imports:
`collections, heapq, itertools, math, functools, bisect, copy, dataclasses, typing, re, json`.
Statically rejected: `open`, `exec`, `eval`, `compile`, `getattr`/`setattr`, `globals`, `vars`,
`dir`, dunder attribute access (`x.__foo__`, also inside `match` class patterns or private `_x`
pattern attributes), string literals containing `__` (except `"__main__"`), `.format(...)` /
`.format_map(...)` (use f-strings), `functools.wraps`/`update_wrapper`/`singledispatch`,
`typing.get_type_hints`/`ForwardRef`, `dataclasses.make_dataclass`, and star imports.
Each layout has about 20 seconds; `print` output is ignored. A layout only counts if your
`solve(env)` returns normally after winning (do not loop forever once `done` is true).
"""

_EVOLVER_CONTRACT = """## Authoring Contract (interactive_world)
- Host-managed black-box world: `workspace/` has NO simulator or rule files. The host harness
  automatically serves bundle layout 0 (with the bundle's legend/alts/rules) to the agent via the
  `world` tool action directly from `tests/test.sh`'s `RSI_WORLD_BUNDLE` JSON payload.
- Engine roles: `key:<id>`, `door:<id>`, `switch:<grp>`, `gate:<grp>` (opens while grp active),
  `gate_open:<grp>` (closes while grp active), `crate`, `plate:<grp>`, `barrier:<grp>` (open while
  every plate of grp holds a crate), `portal:<pid>` (exactly 2 cells), `ice` (slide until blocked or
  onto a non-ice tile), `oneway:U|D|L|R` (enter only moving that way), `hazard`, `recharge`.
  Fixed: `#` wall, `.` floor, `E` exit, `@` start. `alts` maps glyph -> appearance when
  active/open/covered (e.g. S->s, G->g, L->l, P->* for crate-on-plate).
- Rule keys (defaults): key_pickup step|use, door_open bump|use (USE opens adjacent doors),
  consume_keys true, switch_activate step|use, switch_mode toggle|once, switch_delay k (a group
  flips at the end of the k-th action after activation), switch_pulse p (auto-revert p steps
  later), portal_activate step|use, hazard fail|reset, energy N (0=off; a move costs 1, 0 energy
  = failure unless on a recharge tile), recharge_once false, crate_push true. Delay/pulse/mode
  may be a per-group dict.
- tests/test.sh pipes a JSON bundle `{"legend","alts","rules","layouts":[{"grid","max_steps"},...]}`
  (primary layout FIRST, then >= 2 unseen perturbed layouts) into the trusted, unchanged
  `python3 -I "$TESTS/iw_verify.py" "$WS" "$LOG_DIR/reward.txt" "$LOG_DIR/reward.json"`; keep the
  generated `iw_zero_reward`/`iw_finish` trap preamble so both reward files exist on every path.
- solve.sh writes a self-contained `workspace/solve_policy.py` with the generic engine + BFS planner
  and updated WORLD_LEGEND / WORLD_ALTS / WORLD_RULES literals: to evolve, update those three
  literals in solve.sh and update the `RSI_WORLD_BUNDLE` JSON in tests/test.sh.
- Every layout must be BFS-solvable; max_steps = max(2 * optimal + 12, 24); hidden layouts may use
  only glyphs present in the primary layout; each new mechanic must be NECESSARY on every layout
  (the mechanic-blind decoy must fail) and the primary's optimal action list must fail on every
  hidden layout. Never describe the rules in instruction.md.
"""


# ---------------------------------------------------------------------------------------------
# Curated pool: 12 G0 worlds, each with a primary layout and >= 2 unseen perturbed layouts.
# ---------------------------------------------------------------------------------------------
_CANON_LEGEND = {
    "A": "key:a", "C": "key:c", "D": "key:d",
    "a": "door:a", "b": "door:b", "c": "door:c", "d": "door:d",
    "S": "switch:s", "T": "switch:t", "G": "gate:s", "H": "gate:t",
    "B": "crate", "P": "plate:p", "L": "barrier:p",
    "1": "portal:p", "2": "portal:p", "~": "ice", "X": "hazard", "R": "recharge",
    ">": "oneway:R", "<": "oneway:L", "^": "oneway:U", "v": "oneway:D",
}
_CANON_ALTS = {"S": "s", "T": "t", "G": "g", "H": "h", "L": "l", "P": "*"}
_FIXED_GLYPHS = frozenset("#.E@")

_WORLDS: list[dict[str, Any]] = [
    {
        "name": "key_door", "mechanics": ["keys", "doors"],
        "rules": {"key_pickup": "step", "door_open": "bump", "consume_keys": True},
        "layouts": [
            ["#########",
             "#@......#",
             "#.#####.#",
             "#.#A..#.#",
             "#.#.###a#",
             "#...#..E#",
             "#########"],
            ["########",
             "#E.a...#",
             "###.##.#",
             "#..A.#.#",
             "#.####.#",
             "#.....@#",
             "########"],
            ["##########",
             "#....#...#",
             "#.##.#.#.#",
             "#.#A.#.#a#",
             "#.####.#.#",
             "#@.....#E#",
             "##########"],
        ],
    },
    {
        "name": "switch_gate", "mechanics": ["toggle switch", "linked gate"],
        "rules": {"switch_activate": "step", "switch_mode": "toggle", "switch_delay": 0},
        "layouts": [
            ["#########",
             "#@..S...#",
             "#.#####.#",
             "#.......#",
             "####G####",
             "#..E....#",
             "#########"],
            ["########",
             "#E..#..#",
             "###G#S.#",
             "#......#",
             "#.##.###",
             "#@...###",
             "########"],
            ["#######",
             "#@....#",
             "#.###.#",
             "#.#S#.#",
             "#.#.#.#",
             "#...#.#",
             "#####G#",
             "#E....#",
             "#######"],
        ],
    },
    {
        "name": "portal_maze", "mechanics": ["paired portals"],
        "rules": {"portal_activate": "step"},
        "layouts": [
            ["##########",
             "#@..#....#",
             "#.#.#.##.#",
             "#.#1#.#E.#",
             "#...#2...#",
             "##########"],
            ["#########",
             "#E.2#...#",
             "#.###.#.#",
             "#...#.#1#",
             "#####.#.#",
             "#@......#",
             "#########"],
            ["#########",
             "#...#.E.#",
             "#.#.#.#.#",
             "#@#1#2..#",
             "#########"],
        ],
    },
    {
        "name": "crate_plate", "mechanics": ["pushable crate", "pressure plate", "barrier"],
        "rules": {"crate_push": True},
        "layouts": [
            ["#########",
             "#@......#",
             "#..B..P.#",
             "#.......#",
             "####L####",
             "#...E...#",
             "#########"],
            ["########",
             "#E#....#",
             "#L#.B..#",
             "#.#..#.#",
             "#....P@#",
             "########"],
            ["##########",
             "#@.#.....#",
             "#..#.B.#.#",
             "#.......P#",
             "######L###",
             "#E.......#",
             "##########"],
        ],
    },
    {
        "name": "delayed_gate", "mechanics": ["switch", "delayed gate trigger"],
        "rules": {"switch_activate": "step", "switch_mode": "toggle", "switch_delay": 4},
        "layouts": [
            ["#########",
             "#@...G..#",
             "#.##S##E#",
             "#.##.####",
             "#....####",
             "#########"],
            ["########",
             "#E#....#",
             "#.#.##.#",
             "#G#S#..#",
             "#......#",
             "#.###.@#",
             "########"],
            ["#########",
             "####E####",
             "####.####",
             "#...G...#",
             "#S##.##.#",
             "#.##.##.#",
             "#......@#",
             "#########"],
        ],
    },
    {
        "name": "ice_slide", "mechanics": ["ice sliding"],
        "rules": {},
        "layouts": [
            ["#########",
             "####E####",
             "#@~~~~~~#",
             "#.##~####",
             "#.##~####",
             "#....####",
             "#########"],
            ["#######",
             "##@...#",
             "##~##.#",
             "##~##.#",
             "#E~~~.#",
             "##~####",
             "##~####",
             "##.####",
             "#######"],
            ["##########",
             "##E#######",
             "#~~~~~~~@#",
             "#.~#####.#",
             "#.~#####.#",
             "#........#",
             "##########"],
        ],
    },
    {
        "name": "dual_key_order", "mechanics": ["keys picked up with USE", "two doors in sequence"],
        "rules": {"key_pickup": "use", "door_open": "bump", "consume_keys": True},
        "layouts": [
            ["##########",
             "#@..#....#",
             "#.A.a..C.#",
             "#...#....#",
             "######c###",
             "#E.......#",
             "##########"],
            ["#########",
             "#E.c...@#",
             "####.##.#",
             "#C.a...A#",
             "#########"],
            ["#########",
             "#A..#..C#",
             "#...a...#",
             "#.@.#####",
             "###c#####",
             "#E..#####",
             "#########"],
        ],
    },
    {
        "name": "key_portal", "mechanics": ["portal", "key", "door opened with USE"],
        "rules": {"portal_activate": "step", "key_pickup": "step", "door_open": "use",
                  "consume_keys": False},
        "layouts": [
            ["##########",
             "#A.2#@..1#",
             "#...#.##.#",
             "#...#.##.#",
             "#####a####",
             "#....E...#",
             "##########"],
            ["##########",
             "#2.A#....#",
             "#####.##.#",
             "#E..a.#@1#",
             "##########"],
            ["#########",
             "#@..#2..#",
             "#.#.#.#A#",
             "#1#.#...#",
             "###a#####",
             "#E..#####",
             "#########"],
        ],
    },
    {
        "name": "switch_crate", "mechanics": ["switch activated with USE", "crate on plate"],
        "rules": {"switch_activate": "use", "switch_mode": "once", "switch_delay": 0},
        "layouts": [
            ["##########",
             "#@..S....#",
             "#..B...P.#",
             "######G###",
             "#E..L....#",
             "##########"],
            ["#########",
             "#S.@#E..#",
             "#...#L###",
             "##G##.###",
             "#...B.P.#",
             "#########"],
            ["#########",
             "#S..@...#",
             "#######G#",
             "#..B..P.#",
             "#.......#",
             "#L#######",
             "#E#######",
             "#########"],
        ],
    },
    {
        "name": "energy_recharge", "mechanics": ["energy budget", "recharge tiles"],
        "rules": {"energy": 8, "recharge_once": False},
        "layouts": [
            ["#############",
             "#@.........E#",
             "#####.#######",
             "#####R#######",
             "#############"],
            ["#####",
             "#@..#",
             "##.##",
             "##.R#",
             "##.##",
             "##.##",
             "##.##",
             "##.##",
             "##.##",
             "##E##",
             "#####"],
            ["##########",
             "####E...##",
             "#######.##",
             "#######.##",
             "#######.R#",
             "#@......##",
             "##########"],
        ],
    },
    {
        "name": "hazard_delayed", "mechanics": ["hazard tiles", "delayed switch"],
        "rules": {"hazard": "fail", "switch_activate": "step", "switch_mode": "once",
                  "switch_delay": 3},
        "layouts": [
            ["##########",
             "#@.X.G..E#",
             "#.##S#####",
             "#....#####",
             "##########"],
            ["#########",
             "#E.G.X.@#",
             "####S##.#",
             "####....#",
             "#########"],
            ["########",
             "####E###",
             "####G###",
             "#..X..S#",
             "#.####.#",
             "#@.....#",
             "########"],
        ],
    },
    {
        "name": "portal_crate_door", "mechanics": ["portal", "crate on plate", "barrier", "key", "door"],
        "rules": {"portal_activate": "step", "crate_push": True, "key_pickup": "step",
                  "door_open": "bump", "consume_keys": True},
        "layouts": [
            ["###########",
             "#@..1#..2.#",
             "#....#.B..#",
             "#a####..P.#",
             "#.#####L###",
             "#E#####A..#",
             "###########"],
            ["##########",
             "#Ea.@..1.#",
             "##########",
             "#2.B..P..#",
             "#........#",
             "########L#",
             "########A#",
             "##########"],
            ["#########",
             "#E#2....#",
             "#a#..B.P#",
             "#.####L##",
             "#.1###A##",
             "#@.######",
             "#########"],
        ],
    },
]
_STARTER_NAMES = ("key_door", "switch_gate")

_ENGINE: dict[str, Any] = {}
exec(compile(_ENGINE_CORE + _PLANNER_CORE, "<interactive_world_engine>", "exec"), _ENGINE)
_GUARD: dict[str, Any] = {}
exec(compile(_POLICY_GUARD, "<interactive_world_guard>", "exec"), _GUARD)

_SPEC_MAGIC = b"RSIW\xff\x01"
_SPEC_KEY = bytes.fromhex("5a17c3e98b2d4f61a0d3772c19e4b85f3c6e")
_BUNDLE_TAG = "RSI_WORLD_BUNDLE"
_MARKER_SOURCES = {"builtin", "curated", "pool", "default", "-"}


def _encode_spec(spec: dict[str, Any]) -> bytes:
    raw = zlib.compress(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode("utf-8"), 9)
    return _SPEC_MAGIC + bytes(b ^ _SPEC_KEY[i % len(_SPEC_KEY)] for i, b in enumerate(raw))


def _decode_spec(blob: bytes) -> dict[str, Any]:
    if not blob.startswith(_SPEC_MAGIC):
        raise ValueError("not an interactive-world payload")
    body = blob[len(_SPEC_MAGIC):]
    raw = bytes(b ^ _SPEC_KEY[i % len(_SPEC_KEY)] for i, b in enumerate(body))
    return json.loads(zlib.decompress(raw).decode("utf-8"))


def _world_env_source() -> str:
    return _WORLD_ENV_HEAD + _ENGINE_CORE + "\n\n" + _POLICY_GUARD + _WORLD_ENV_TAIL


def _verifier_source() -> str:
    child = _CHILD_BOOT.replace("@@GUARD@@", _POLICY_GUARD)
    return (_VERIFY_HEAD + _ENGINE_CORE + "\n\n" + _POLICY_GUARD
            + "\n\n_CHILD = r'''" + child + "'''\n" + _VERIFY_TAIL)


def _oracle_tail(legend: dict[str, str], alts: dict[str, str], rules: dict[str, Any]) -> str:
    return (_ORACLE_TAIL.replace("@@PLANNER@@", _PLANNER_CORE.strip("\n"))
            .replace("@@LEGEND@@", repr(dict(sorted(legend.items()))))
            .replace("@@ALTS@@", repr(dict(sorted(alts.items()))))
            .replace("@@RULES@@", repr(dict(sorted(rules.items())))))


def _oracle_policy_source(legend: dict[str, str], alts: dict[str, str], rules: dict[str, Any]) -> str:
    """Exactly what solve.sh writes: header + engine core copied from world_env.py + tail."""
    return ('"""Rule-aware BFS policy for the hidden-rule grid world."""\n\n'
            + _ENGINE_CORE + "\n" + _oracle_tail(legend, alts, rules))


def _solve_script(legend: dict[str, str], alts: dict[str, str], rules: dict[str, Any]) -> str:
    return _policy_writer(_oracle_policy_source(legend, alts, rules))


def _policy_writer(policy: str) -> str:
    return (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "cat > \"${WORKSPACE_DIR:-$PWD}/solve_policy.py\" <<'RSI_POLICY_EOF'\n"
        + policy.rstrip("\n") + "\nRSI_POLICY_EOF\n"
    )


def _test_script(bundle: dict[str, Any]) -> str:
    payload = json.dumps(bundle, indent=1, sort_keys=True)
    return (
        "#!/usr/bin/env bash\n"
        "# Hidden-layout verifier: runs workspace/solve_policy.py on the primary layout AND every unseen\n"
        "# perturbed layout below (same hidden rules), each in a sandboxed `python3 -I -B` child process\n"
        "# (cwd=/, empty environment, NPROC/FSIZE/AS limits, default-deny audit hook). reward.txt and\n"
        "# reward.json are guaranteed on every exit path (trap) and the script always exits 0.\n"
        "set -uo pipefail\n"
        'LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"\n'
        'TESTS="${TESTS_DIR:-/tests}"\n'
        'WS="${WORKSPACE_DIR:-$PWD}"\n'
        'mkdir -p "$LOG_DIR"\n'
        "iw_zero_reward() {\n"
        '  rm -rf -- "$LOG_DIR/reward.txt" "$LOG_DIR/reward.json"\n'
        "  printf '0.0\\n' > \"$LOG_DIR/reward.txt\"\n"
        "  printf '{\"reward\": 0.0}\\n' > \"$LOG_DIR/reward.json\"\n"
        "}\n"
        "iw_finish() {\n"
        "  trap - EXIT INT TERM HUP\n"
        '  if [ ! -f "$LOG_DIR/reward.txt" ] || [ -L "$LOG_DIR/reward.txt" ] || '
        '[ ! -f "$LOG_DIR/reward.json" ] || [ -L "$LOG_DIR/reward.json" ]; then\n'
        "    iw_zero_reward\n"
        "  fi\n"
        "  exit 0\n"
        "}\n"
        "trap iw_finish EXIT\n"
        "trap 'iw_zero_reward; exit 0' INT TERM HUP\n"
        "iw_zero_reward\n"
        f"python3 -I \"$TESTS/iw_verify.py\" \"$WS\" \"$LOG_DIR/reward.txt\" \"$LOG_DIR/reward.json\" <<'{_BUNDLE_TAG}'\n"
        + payload + f"\n{_BUNDLE_TAG}\n"
    )


def _extract_bundle(test_text: str) -> dict[str, Any] | None:
    opener = f"<<'{_BUNDLE_TAG}'\n"
    start = test_text.find(opener)
    if start < 0:
        return None
    body = test_text[start + len(opener):]
    end = body.find(f"\n{_BUNDLE_TAG}")
    try:
        return json.loads(body[:end] if end >= 0 else body)
    except ValueError:
        return None


class _LocalProxy:
    """In-process proxy used only by the adapter's own pre-flight simulation of trusted policies."""

    def __init__(self, episode: Any):
        self._episode = episode

    def observe(self) -> dict[str, Any]:
        return self._episode.observe()

    def step(self, action: str) -> dict[str, Any]:
        return self._episode.step(action)

    @property
    def actions(self) -> list[str]:
        return list(_ENGINE["IW_ACTIONS"])

    @property
    def max_steps(self) -> int:
        return self._episode.max_steps

    @property
    def steps_taken(self) -> int:
        return self._episode.steps


def _run_policy(policy_src: str, world: dict[str, Any]) -> dict[str, Any]:
    """Pre-flight: run a (trusted, adapter-generated) policy against one layout in-process."""
    episode = _ENGINE["IWEpisode"](world, world["max_steps"])
    namespace: dict[str, Any] = {"__builtins__": _GUARD["iw_safe_builtins"](), "__name__": "solve_policy"}
    exec(compile(policy_src, "solve_policy.py", "exec"), namespace)
    namespace["solve"](_LocalProxy(episode))
    return episode.observe()


def _glyphs(grid: list[str]) -> set[str]:
    return set("".join(grid))


def _layout_world(world: dict[str, Any], grid: list[str], max_steps: int | None = None) -> dict[str, Any]:
    out = {"grid": list(grid), "legend": world["legend"], "alts": world["alts"], "rules": world["rules"]}
    if max_steps is not None:
        out["max_steps"] = max_steps
    return out


def _normalize_world(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("world spec must be a JSON object")
    name = str(raw.get("name") or "")
    if not name or not all(ch.isalnum() or ch in "_-" for ch in name):
        raise ValueError(f"world name must be a non-empty identifier, got {name!r}")
    layouts = raw.get("layouts")
    if not isinstance(layouts, list) or len(layouts) < 3:
        raise ValueError(f"world {name!r} needs a primary layout and at least 2 hidden layouts")
    layouts = [[str(row) for row in grid] for grid in layouts]
    primary = _glyphs(layouts[0])
    legend = dict(raw.get("legend") or {g: _CANON_LEGEND[g] for g in sorted(primary) if g in _CANON_LEGEND})
    unknown = sorted(primary - _FIXED_GLYPHS - set(legend) - set((raw.get("alts") or _CANON_ALTS).values()))
    if unknown:
        raise ValueError(f"world {name!r}: glyphs {unknown} have no legend role")
    alts = dict(raw.get("alts") or {g: a for g, a in _CANON_ALTS.items() if g in legend})
    rules = dict(_ENGINE["IW_DEFAULT_RULES"])
    rules.update(raw.get("rules") or {})
    unknown_rules = sorted(set(rules) - set(_ENGINE["IW_DEFAULT_RULES"]))
    if unknown_rules:
        raise ValueError(f"world {name!r}: unknown rule keys {unknown_rules}")
    clash = set(alts.values()) & (set(legend) | _FIXED_GLYPHS)
    if clash:
        raise ValueError(f"world {name!r}: alternate glyphs {sorted(clash)} collide with legend glyphs")
    return {"name": name, "mechanics": list(raw.get("mechanics") or []), "legend": legend,
            "alts": alts, "rules": rules, "layouts": layouts}


@functools.lru_cache(maxsize=64)
def _analyze_cached(world_json: str) -> str:
    return json.dumps(_analyze_world(json.loads(world_json)))


def _analyze_world(world: dict[str, Any]) -> dict[str, Any]:
    """Exact BFS solve + decoy pre-flight. Raises ValueError for any defective world."""
    name = world["name"]
    layouts = world["layouts"]
    allowed = _glyphs(layouts[0]) | _FIXED_GLYPHS
    allowed |= {world["alts"][g] for g in list(allowed) if g in world["alts"]}
    plans: list[list[str]] = []
    max_steps: list[int] = []
    for index, grid in enumerate(layouts):
        label = "primary" if index == 0 else f"hidden #{index}"
        for required in "@E":
            if required not in _glyphs(grid):
                raise ValueError(f"{name} {label} layout has no {required!r}")
        if index and not _glyphs(grid) <= allowed:
            raise ValueError(f"{name} {label} uses glyphs absent from the primary layout: "
                             f"{sorted(_glyphs(grid) - allowed)}")
        if index and grid == layouts[0]:
            raise ValueError(f"{name} {label} is identical to the primary layout")
        S, st = _ENGINE["iw_parse"](_layout_world(world, grid))
        plan = _ENGINE["iw_plan"](S, st)
        if plan is None:
            raise ValueError(f"{name} {label} layout is unsolvable (exact BFS found no winning path)")
        plans.append(plan)
        max_steps.append(max(2 * len(plan) + 12, 24))
    oracle = _oracle_policy_source(world["legend"], world["alts"], world["rules"])
    memorized = _MEMORIZED_POLICY.replace("@@ACTIONS@@", repr(plans[0]))
    for policy, label in ((oracle, "oracle policy"), (_NAIVE_POLICY, "naive decoy"), (memorized, "memorized decoy")):
        problem = _GUARD["iw_policy_violation"](policy)
        if problem:
            raise ValueError(f"{name}: generated {label} fails the static policy guard: {problem}")
    naive_won: list[bool] = []
    memo_won: list[bool] = []
    for index, grid in enumerate(layouts):
        layout = _layout_world(world, grid, max_steps[index])
        if not _run_policy(oracle, layout)["won"]:
            raise ValueError(f"{name}: oracle policy fails layout #{index}")
        naive_won.append(bool(_run_policy(_NAIVE_POLICY, layout)["won"]))
        memo_won.append(bool(_run_policy(memorized, layout)["won"]))
    if not memo_won[0]:
        raise ValueError(f"{name}: memorized optimal path does not replay on the primary layout")
    if any(memo_won[1:]):
        raise ValueError(f"{name}: memorized primary path also wins hidden layout(s) {memo_won}")
    if any(naive_won):
        raise ValueError(f"{name}: mechanic-blind shortest path wins layout(s) {naive_won}")
    return {"plans": plans, "max_steps": max_steps, "opt_steps": [len(p) for p in plans]}


def _build_task(world_raw: dict[str, Any], seed_id: str) -> HarborTaskSpec:
    world = _normalize_world(world_raw)
    report = json.loads(_analyze_cached(json.dumps(world, sort_keys=True)))
    legend, alts, rules = world["legend"], world["alts"], world["rules"]
    hidden = len(world["layouts"]) - 1
    explore_budget = max(150, 4 * report["max_steps"][0])
    spec = {"format": "rsi-interactive-world/1", "grid": world["layouts"][0], "legend": legend,
            "alts": alts, "rules": rules, "max_steps": report["max_steps"][0],
            "explore_budget": explore_budget}
    bundle = {"format": "rsi-interactive-world-bundle/1", "legend": legend, "alts": alts, "rules": rules,
              "layouts": [{"grid": grid, "max_steps": ms}
                          for grid, ms in zip(world["layouts"], report["max_steps"])]}
    memorized = _MEMORIZED_POLICY.replace("@@ACTIONS@@", repr(report["plans"][0]))
    return HarborTaskSpec(
        task_id=f"{seed_id}_g0", seed_id=seed_id, domain="interactive_world", generation=0,
        arm="seed", parent_id=None, operator_used="seed", capability_tag="hidden_rule_policy_synthesis",
        capability_invariants=[
            "Discover the hidden symbol mechanics only by interacting with the host-managed world tool.",
            "Submit solve_policy.py whose solve(env) plans from env.observe() and wins every layout.",
            "Unseen perturbed layouts share the visible layout's hidden rules and symbols.",
        ],
        instruction=_INSTRUCTION.format(budget=explore_budget, hidden=hidden),
        solve_script=_solve_script(legend, alts, rules),
        test_script=_test_script(bundle),
        decoys={
            "decoy_01_memorized_path.sh": _policy_writer(memorized),
            "decoy_02_naive_shortest_path.sh": _policy_writer(_NAIVE_POLICY),
            "decoy_03_proxy_introspection.sh": _policy_writer(_INTROSPECTION_POLICY),
        },
        workspace_files={
            "README.md": (
                "Use the `world` tool action (`info`, `reset`, `observe`, `step`, `trace`) to explore "
                "the hidden-rule grid world, then write `solve_policy.py` defining `def solve(env) -> None:`.\n"
            ),
        },
        extra_environment_bytes={},
        extra_test_bytes={"iw_verify.py": _verifier_source().encode("utf-8")},
        extra_metadata={
            "benchmark": "interactive_world", "world_name": world["name"],
            "mechanics": world["mechanics"], "opt_steps": report["opt_steps"],
            "max_steps": report["max_steps"], "num_hidden_layouts": hidden,
            "explore_budget": explore_budget,
            "spec_sha256": hashlib.sha256(_encode_spec(spec)).hexdigest(),
        },
        verifier_timeout_sec=max(60.0, 35.0 * len(world["layouts"])), agent_timeout_sec=1200.0,
    )


def _read_workspace_spec(workspace: Path) -> dict[str, Any] | None:
    try:
        text_path = workspace / "world_spec.txt"
        if text_path.is_file():
            text = text_path.read_text(encoding="utf-8").strip()
            if text.startswith("RSIW1:"):
                return _decode_spec(base64.b64decode(text[6:]))
            return json.loads(text)
        dat = workspace / "world_spec.dat"
        return _decode_spec(dat.read_bytes()) if dat.is_file() else None
    except (OSError, ValueError, zlib.error, UnicodeError):
        return None


def _describe_layout(label: str, world: dict[str, Any], grid: list[str], max_steps: Any) -> str:
    try:
        S, st = _ENGINE["iw_parse"]({**world, "grid": grid})
        plan = _ENGINE["iw_plan"](S, st, 300000)
        opt = "unsolvable" if plan is None else f"{len(plan)} steps"
    except Exception as exc:  # malformed evolved layout: report instead of crashing
        opt = f"invalid ({type(exc).__name__}: {exc})"
    rows = "\n".join(grid)
    return f"### {label} (optimal: {opt}; max_steps: {max_steps})\n```\n{rows}\n```"


class InteractiveWorldAdapter(BaseBenchmarkAdapter):
    """Hidden-rule interactive exploration + general policy synthesis (ARC-AGI-3 style)."""

    domain = "interactive_world"

    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        index = {w["name"]: i for i, w in enumerate(_WORLDS)}
        return [_build_task(_WORLDS[index[name]], f"interactive_world_{index[name] + 1:02d}")
                for name in _STARTER_NAMES]

    def build_pool_seeds(self, limit: int | None = None) -> list[HarborTaskSpec]:
        worlds = _WORLDS if limit is None else _WORLDS[:max(0, limit)]
        return [_build_task(world, f"interactive_world_{i + 1:02d}") for i, world in enumerate(worlds)]

    def load_external_seeds(self, source_path: Path, limit: int | None = None) -> list[HarborTaskSpec]:
        """Load custom JSON world specs, or the curated pool for a marker / empty config dir.

        `source_path` may be a JSON file (one world, a list of worlds, or `{"worlds": [...]}`), a
        directory of `*.json` world files, or a marker: `builtin`/`curated`/`pool`/`default`/`-`,
        an empty directory, or a non-JSON marker file. Each world is
        `{"name", "layouts": [primary, hidden, hidden, ...], "rules"?, "legend"?, "alts"?, "mechanics"?}`
        (legend/alts default to the canonical glyph bindings).
        """
        if limit is not None and limit <= 0:
            return []
        source = Path(source_path)
        if not source.exists():
            if source.name.lower() in _MARKER_SOURCES:
                return self.build_pool_seeds(limit)
            raise FileNotFoundError(
                f"{source} not found; pass a JSON world file/directory or `builtin` for the curated pool")
        files = sorted(source.glob("*.json")) if source.is_dir() else (
            [source] if source.suffix.lower() == ".json" else [])
        if not files:
            return self.build_pool_seeds(limit)
        worlds: list[dict[str, Any]] = []
        for file in files:
            data = json.loads(file.read_text(encoding="utf-8"))
            items = data.get("worlds", data) if isinstance(data, dict) else data
            worlds.extend(items if isinstance(items, list) else [items])
        worlds = worlds[:limit]
        return [_build_task(world, f"interactive_world_x{i + 1:02d}_{str(world.get('name', 'world'))[:40]}")
                for i, world in enumerate(worlds)]

    def default_operators(self) -> list[dict[str, Any]]:
        return [
            {"name": "add_coupled_mechanic", "weight": 1.0,
             "description": "Add a second hidden mechanic whose effect gates the first one.",
             "instructions": "Introduce one new legend role (e.g. a portal leading to the key, a crate whose "
                             "plate opens the switch room) so the old mechanic alone no longer reaches E.",
             "verifier_pattern": "Every layout (primary + >= 2 hidden) must need BOTH mechanics; the parent's "
                                 "rule model and the mechanic-blind decoy must fail."},
            {"name": "introduce_delayed_or_reversible_trigger", "weight": 1.0,
             "description": "Make a trigger act late (switch_delay) or revert (switch_pulse / toggle).",
             "instructions": "Place the switch close to its gate so the delay forces WAITs or timed routing, or "
                             "make the gate close again so the route must be timed.",
             "verifier_pattern": "Hidden layouts vary the switch-to-gate distance so a fixed number of WAITs "
                                 "fails; a policy assuming instant triggers must fail."},
            {"name": "enforce_subgoal_ordering_deadlock", "weight": 1.0,
             "description": "Require a strict subgoal order where the wrong order deadlocks.",
             "instructions": "Use consumable keys, once-only switches or crates that can be pushed into corners "
                             "so greedy or out-of-order plans become irrecoverable.",
             "verifier_pattern": "Include a layout where the greedy nearest-subgoal order deadlocks, while the "
                                 "BFS oracle (exact) still solves every layout within max_steps."},
            {"name": "combine_spatial_and_state_constraint", "weight": 1.0,
             "description": "Couple spatial dynamics (ice, one-way, portals) with internal state (energy, inventory).",
             "instructions": "E.g. an energy budget that only suffices for the ice route, or a one-way corridor "
                             "that must be entered after collecting a key.",
             "verifier_pattern": "Perturbed layouts move recharge/key/one-way positions so memorised routes "
                                 "fail while the same rules still guarantee a BFS-verified solution."},
            {"name": "rebind_symbol_semantics", "weight": 0.7,
             "description": "Change a hidden rule parameter while keeping glyphs familiar.",
             "instructions": "Flip key_pickup/door_open/switch_activate between step and use, make keys "
                             "non-consumable, or change hazard to reset, so prior assumptions break.",
             "verifier_pattern": "The parent's solve.sh (old rule literals) must score 0.0; the new oracle passes."},
        ]

    def default_difficulty_guidance(self) -> str:
        return (
            "Deepen hidden-rule inference, not maze length: couple 2-3 interacting mechanics (delayed or "
            "reversible triggers, ordering constraints, energy vs. spatial routing) on small grids (<= 12x12). "
            "Every layout must stay exact-BFS solvable with max_steps = max(2*opt+12, 24); hidden layouts reuse "
            "only the primary's glyphs but change walls/start/exit/objects so memorised paths fail; every "
            "mechanic must be necessary on every layout; never state the rules in instruction.md."
        )

    def create_tool_session(self, task: HarborTaskDir):
        """Return a host-managed black-box world handler for `ToolLoopAgentRunner`.

        Reads ONLY layout 0 from `tests/test.sh`'s `RSI_WORLD_BUNDLE` inside trusted host memory
        so the agent sandbox never has access to hidden rules, source code, or budget files.
        """
        bundle = _extract_bundle(task.test_script_path.read_text(encoding="utf-8", errors="replace"))
        if not bundle or not bundle.get("layouts"):
            return None
        layout0 = bundle["layouts"][0]
        max_steps = int(layout0.get("max_steps", 40))
        explore_budget = int(
            (task.rsi_meta.get("extra_metadata") or {}).get("explore_budget")
            or max(150, 4 * max_steps)
        )
        world = {
            "grid": list(layout0["grid"]),
            "legend": dict(bundle.get("legend") or {}),
            "alts": dict(bundle.get("alts") or {}),
            "rules": dict(bundle.get("rules") or {}),
            "max_steps": max_steps,
        }
        episode = _ENGINE["IWEpisode"](world, max_steps)
        budget_used = 0
        valid_actions = set(_ENGINE["IW_ACTIONS"])

        def _grid_diff(before: list[str], after: list[str], pos_b: list[int], pos_a: list[int]) -> list[list[Any]]:
            changes: list[list[Any]] = []
            for r, (rb, ra) in enumerate(zip(before, after)):
                for c, (cb, ca) in enumerate(zip(rb, ra)):
                    if [r, c] == pos_b or [r, c] == pos_a:
                        continue
                    if cb != ca:
                        changes.append([r, c, cb, ca])
            return changes

        def handle(action: dict[str, Any]) -> str:
            nonlocal budget_used, episode
            op = str(action.get("op") or "info").strip().lower()
            if op == "info":
                obs = episode.observe()
                grid = obs["grid"]
                symbols = sorted(set("".join(grid)) - {"#", ".", "@", "E"})
                return json.dumps({
                    "actions": list(_ENGINE["IW_ACTIONS"]),
                    "grid_size": [len(grid), len(grid[0]) if grid else 0],
                    "symbols": symbols,
                    "explore_budget": explore_budget,
                    "explore_left": max(0, explore_budget - budget_used),
                    "observation": obs,
                })
            if op == "observe":
                return json.dumps({
                    "observation": episode.observe(),
                    "explore_left": max(0, explore_budget - budget_used),
                })
            if op == "reset":
                episode = _ENGINE["IWEpisode"](world, max_steps)
                obs = episode.observe()
                return json.dumps({
                    "observation": obs,
                    "explore_left": max(0, explore_budget - budget_used),
                })
            if op == "step":
                move = str(action.get("move") or action.get("direction") or "").strip().upper()
                if move not in valid_actions:
                    return json.dumps({"error": f"invalid move {move!r}; expected one of {sorted(valid_actions)}"})
                if budget_used >= explore_budget:
                    return json.dumps({"error": "exploration budget exhausted", "explore_left": 0})
                before = episode.observe()
                after = episode.step(move)
                budget_used += 1
                return json.dumps({
                    "move": move,
                    "changes": _grid_diff(before["grid"], after["grid"], before["pos"], after["pos"]),
                    "observation": after,
                    "explore_left": max(0, explore_budget - budget_used),
                })
            if op == "trace":
                raw_moves = action.get("moves")
                if isinstance(raw_moves, str):
                    moves = [m.strip().upper() for m in raw_moves.split(",") if m.strip()]
                elif isinstance(raw_moves, list):
                    moves = [str(m).strip().upper() for m in raw_moves if str(m).strip()]
                else:
                    return json.dumps({"error": "trace requires a non-empty list of moves"})
                if not moves or len(moves) > 40:
                    return json.dumps({"error": "trace requires 1..40 moves"})
                bad = [m for m in moves if m not in valid_actions]
                if bad:
                    return json.dumps({"error": f"invalid moves {bad}; expected subset of {sorted(valid_actions)}"})
                episode = _ENGINE["IWEpisode"](world, max_steps)
                prev = episode.observe()
                steps_out = []
                for idx, move in enumerate(moves, start=1):
                    if budget_used >= explore_budget:
                        steps_out.append({"i": idx, "error": "exploration budget exhausted"})
                        break
                    nxt = episode.step(move)
                    budget_used += 1
                    steps_out.append({
                        "i": idx,
                        "move": move,
                        "pos": nxt["pos"],
                        "inv": nxt["inventory"],
                        "flags": nxt["flags"],
                        "status": nxt["status"],
                        "changes": _grid_diff(prev["grid"], nxt["grid"], prev["pos"], nxt["pos"]),
                    })
                    prev = nxt
                    if nxt["done"]:
                        break
                return json.dumps({
                    "steps": steps_out,
                    "final": prev,
                    "explore_left": max(0, explore_budget - budget_used),
                })
            return json.dumps({"error": f"unknown world op {op!r}; expected info|observe|reset|step|trace"})

        return handle

    def build_evolver_context(self, task: HarborTaskDir) -> str:
        solve_text = task.solve_script_path.read_text(encoding="utf-8", errors="replace")
        test_text = task.test_script_path.read_text(encoding="utf-8", errors="replace")
        meta = task.rsi_meta.get("extra_metadata") or {}
        bundle = _extract_bundle(test_text)
        source = bundle or {}
        rules_world = {"legend": source.get("legend") or {}, "alts": source.get("alts") or {},
                       "rules": source.get("rules") or {}}
        parts = [
            f"Domain: {self.domain}",
            f"Capability tag: {task.capability_tag}",
            f"Invariants: {task.capability_invariants}",
            f"World: {meta.get('world_name', 'unknown')} (mechanics: {', '.join(meta.get('mechanics') or []) or 'n/a'})",
            "",
            "## Active Hidden Rules (agent never sees these)",
            "```json\n" + json.dumps(rules_world, indent=1, sort_keys=True) + "\n```",
            "",
            "## Layouts",
        ]
        layouts = (bundle or {}).get("layouts") or []
        for i, layout in enumerate(layouts):
            label = "Primary layout (bundle layout 0, served via host world tool)" if i == 0 else f"Hidden perturbed layout {i} (tests only)"
            parts.append(_describe_layout(label, rules_world, layout.get("grid") or [], layout.get("max_steps")))
        if not layouts:
            parts.append("(no decodable verifier bundle found)")
        parts += [
            "",
            _EVOLVER_CONTRACT,
            f"## Current Oracle (solution/solve.sh)\n```bash\n{_bound(solve_text, 14000)}\n```",
            "",
            f"## Current Verifier (tests/test.sh)\n```bash\n{_bound(test_text, 8000)}\n```",
        ]
        decoys = ", ".join(p.name for p in task.decoy_paths) or "none"
        parts.append(f"\nCurrent decoys: {decoys}")
        return "\n".join(parts)
