"""Evaluate held-out frontier models (Codex, Claude & Gemini) via headless CLI."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Semaphore, local
from time import perf_counter, sleep
from datetime import datetime
from typing import Any

from .evaluator import extract_candidate
from .sandbox import run_verifier
from .schema import Task, write_json


REPO_ROOT = Path(__file__).resolve().parents[1]

NO_TOOL_PREFIX = (
    "Answer purely from your own reasoning without invoking any tools, shell commands, "
    "file reads, or code execution. Follow the exact output format requested below.\n\n"
)
_AGY_NO_BUILTIN_TOOLS_PREFIX = (
    "IMPORTANT: Do NOT invoke any Antigravity built-in tools (read_file, write_file, "
    "run_command, etc.) directly. Instead, reply ONLY with the plain text or single JSON "
    "action object requested by the harness below.\n\n"
)


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


# Per-provider CLI concurrency caps shared by held-out evaluation and evolvers.
CODEX_CONCURRENCY = _env_int("RSI_CODEX_CONCURRENCY", 6)
CLAUDE_CONCURRENCY = _env_int("RSI_CLAUDE_CONCURRENCY", 4)
GEMINI_CONCURRENCY = _env_int("RSI_GEMINI_CONCURRENCY", 2)
_CODEX_SEMAPHORE = Semaphore(CODEX_CONCURRENCY)
_CLAUDE_SEMAPHORE = Semaphore(CLAUDE_CONCURRENCY)
_GEMINI_SEMAPHORE = Semaphore(GEMINI_CONCURRENCY)

CLAUDE_QUOTA_PREFIX = "claude_quota_exhausted:"
CLAUDE_AGY_FALLBACK_MODEL = "claude-opus-5-5-high"
CLAUDE_AGY_FALLBACK_LABEL = f"agy/{CLAUDE_AGY_FALLBACK_MODEL}"
CLAUDE_EVOLVER_RESULT = "evolver_result.json"
_CLAUDE_QUOTA_BACKOFFS = (3.0, 8.0)
_CLAUDE_QUOTA_LOCK = Lock()
_NATIVE_CLAUDE_QUOTA_STOPPED: bool = False
_NATIVE_CLAUDE_QUOTA_REASON: str = ""
_CLAUDE_QUOTA_STOPPED: bool = False
_CLAUDE_QUOTA_REASON: str = ""
_LAST_PROVIDER_FALLBACK = local()
_CLAUDE_QUOTA_SIGNALS = (
    "rate limit", "rate_limit", "usage limit", "quota exceeded", "credit balance",
    "credit exhausted", "out of extra usage", "limit reached", "hit your limit",
    "too many requests", "insufficient_quota", "overloaded_error",
)


def is_claude_quota_error(text: str) -> bool:
    text = text.casefold()
    # e.g. "You've hit your weekly limit · resets 11pm" / "hit your session limit"
    if re.search(r"\b429\b|hit your (?:\w+ )?limit|(?:weekly|daily|session|5-hour) limit", text):
        return True
    return any(s in text for s in _CLAUDE_QUOTA_SIGNALS)


def get_last_provider_fallback() -> str:
    """Return the fallback provider label used by this thread's last Claude call, or ''."""
    return str(getattr(_LAST_PROVIDER_FALLBACK, "provider", "") or "")


def is_native_claude_quota_stopped() -> tuple[bool, str]:
    with _CLAUDE_QUOTA_LOCK:
        return _NATIVE_CLAUDE_QUOTA_STOPPED, _NATIVE_CLAUDE_QUOTA_REASON


def mark_native_claude_quota_stopped(reason: str) -> None:
    global _NATIVE_CLAUDE_QUOTA_STOPPED, _NATIVE_CLAUDE_QUOTA_REASON
    with _CLAUDE_QUOTA_LOCK:
        if not _NATIVE_CLAUDE_QUOTA_STOPPED:
            _NATIVE_CLAUDE_QUOTA_STOPPED = True
            _NATIVE_CLAUDE_QUOTA_REASON = reason


def is_claude_quota_stopped() -> tuple[bool, str]:
    with _CLAUDE_QUOTA_LOCK:
        return _CLAUDE_QUOTA_STOPPED, _CLAUDE_QUOTA_REASON


def mark_claude_quota_stopped(reason: str) -> None:
    global _CLAUDE_QUOTA_STOPPED, _CLAUDE_QUOTA_REASON
    with _CLAUDE_QUOTA_LOCK:
        if not _CLAUDE_QUOTA_STOPPED:
            _CLAUDE_QUOTA_STOPPED = True
            _CLAUDE_QUOTA_REASON = reason


def reset_claude_quota_state() -> None:
    global _NATIVE_CLAUDE_QUOTA_STOPPED, _NATIVE_CLAUDE_QUOTA_REASON
    global _CLAUDE_QUOTA_STOPPED, _CLAUDE_QUOTA_REASON
    with _CLAUDE_QUOTA_LOCK:
        _NATIVE_CLAUDE_QUOTA_STOPPED = False
        _NATIVE_CLAUDE_QUOTA_REASON = ""
        _CLAUDE_QUOTA_STOPPED = False
        _CLAUDE_QUOTA_REASON = ""
    _LAST_PROVIDER_FALLBACK.provider = ""

# Linux caps a single argv string at 128 KiB (MAX_ARG_STRLEN); larger prompts go via stdin.
_ARGV_PROMPT_LIMIT = 100_000
# Seeded scratch files above this size are symlinked when read-only, else copied.
_SCRATCH_LINK_BYTES = 10 * 1024 * 1024
_SCRATCH_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".assets"}

# Held-out and evolver CLIs must not load the operator's personal setup (P0-4/P1-4):
# Codex skips `$CODEX_HOME/config.toml` (MCP servers, AGENTS overrides) and `.rules`
# files while auth still comes from CODEX_HOME; Claude `--safe-mode` disables CLAUDE.md,
# rules, skills, plugins, hooks, MCP servers and output styles while keeping auth.
# Freeze these before Stage 0 canaries: changing them later makes baselines incomparable.
_CODEX_ISOLATION_FLAGS = ["--ignore-user-config", "--ignore-rules"]

_CODEX_FAST_FLAGS = [
    "-c", "service_tier=fast",
    "-c", 'web_search="disabled"',
    "-c", "project_doc_max_bytes=0",
    "--disable", "remote_plugin",
    "--enable", "skip_host_skill_discovery",
]

_CLAUDE_ISOLATION_FLAGS = [
    "--safe-mode",
    "--no-session-persistence",
    "--disable-slash-commands",
    "--strict-mcp-config",
    "--output-format", "text",
]

_EVOLVER_EVENTS = local()


# Informational CLI notices that are not errors; never let them mask the real failure.
_BENIGN_CLI_NOTICES = ("this sign-in can end at any time",)
# Non-quota native `claude` failures (e.g. undetected usage caps, auth refresh races) are
# retried with these backoffs before falling back to the agy-hosted Claude.
_CLAUDE_TRANSIENT_BACKOFFS = (20.0, 60.0, 180.0)
_CLAUDE_DIAG_LOG = REPO_ROOT / "runs" / "claude_cli_errors.jsonl"
_CLAUDE_DIAG_LOCK = Lock()


def _meaningful_lines(text: str | None) -> list[str]:
    return [
        line for line in (text or "").strip().splitlines()
        if line.strip() and not any(n in line.casefold() for n in _BENIGN_CLI_NOTICES)
    ]


def _last_err_line(proc: subprocess.CompletedProcess) -> str:
    lines = _meaningful_lines(proc.stderr) or _meaningful_lines(proc.stdout)
    return lines[-1][:200] if lines else "no error output"


def _log_claude_failure(caller: str, proc: subprocess.CompletedProcess, attempt: int) -> None:
    """Append the full (truncated) native claude failure to a diagnostics log."""
    try:
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "caller": caller, "attempt": attempt, "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-1500:], "stderr": (proc.stderr or "")[-1500:],
        }
        with _CLAUDE_DIAG_LOCK:
            _CLAUDE_DIAG_LOG.parent.mkdir(parents=True, exist_ok=True)
            with _CLAUDE_DIAG_LOG.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _codex_prompt_io(cmd: list[str], prompt: str) -> tuple[list[str], str | None]:
    """Pass short prompts as argv and long ones on stdin (`-`) to avoid E2BIG."""
    if len(prompt.encode("utf-8")) > _ARGV_PROMPT_LIMIT:
        return [*cmd, "-"], prompt
    return [*cmd, prompt], None


def _run_cli(cmd: list[str], *, cwd: str, timeout: float,
             stdin_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=cwd, input=stdin_text,
        stdin=subprocess.DEVNULL if stdin_text is None else None,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )


def _call_codex(prompt: str, model: str, effort: str, timeout: float, *,
                no_tool_prefix: bool = True) -> tuple[str, str]:
    full_prompt = (NO_TOOL_PREFIX + prompt) if no_tool_prefix else prompt
    with _CODEX_SEMAPHORE, TemporaryDirectory(prefix="rsi-codex-") as tmpdir:
        out_path = Path(tmpdir) / "final.txt"
        cmd, stdin_text = _codex_prompt_io([
            "codex", "exec",
            "-m", model,
            "-s", "read-only",
            "--ephemeral",
            "--skip-git-repo-check",
            "--disable", "shell_tool",
            *_CODEX_ISOLATION_FLAGS,
            *_CODEX_FAST_FLAGS,
            "-c", f'model_reasoning_effort="{effort}"',
            "-o", str(out_path),
        ], full_prompt)
        try:
            proc = _run_cli(cmd, cwd=tmpdir, timeout=timeout, stdin_text=stdin_text)
        except subprocess.TimeoutExpired:
            return "", f"codex timed out after {timeout:g}s"
        if out_path.is_file():
            text = out_path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                return text, ""
        if proc.returncode != 0:
            return "", f"codex exit {proc.returncode}: {_last_err_line(proc)}"
        return proc.stdout.strip(), ""


def _extract_quota_error(proc: subprocess.CompletedProcess) -> tuple[bool, str]:
    stdout = proc.stdout.strip()
    error_output = proc.stderr or ""
    if proc.returncode or stdout.casefold().startswith(
        ("error:", "api error:", "http 429", "you've hit your limit", "you have hit your limit",
         "usage limit reached", "rate limit exceeded", "quota exceeded", "credit exhausted",
         "out of extra usage", "too many requests")
    ):
        error_output += "\n" + stdout
    if not is_claude_quota_error(error_output):
        return False, ""
    detail = next(line.strip() for line in error_output.splitlines() if is_claude_quota_error(line))
    return True, detail[:200]


def _claude_evolver_result(scratch: str, stdout: str) -> str:
    path = Path(scratch) / CLAUDE_EVOLVER_RESULT
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return stdout
            limit = 4 * 1024 * 1024
            data = stream.read(limit + 1)
        if len(data) <= limit:
            content = data.decode("utf-8").strip()
            if isinstance(json.loads(content), dict):
                return content
    except (OSError, ValueError, RecursionError):
        pass
    return stdout


def _call_agy_claude_fallback(
    prompt: str, timeout: float, *, caller: str, seed_dir: Path | None = None,
) -> tuple[str, str]:
    """Fallback to `agy --model claude-opus-5-5-high` when native `claude` hits quota."""
    stopped, reason = is_claude_quota_stopped()
    if stopped:
        return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"
    effective_prompt = (
        (_AGY_NO_BUILTIN_TOOLS_PREFIX + prompt)
        if caller != "claude-evolver" and not prompt.startswith(NO_TOOL_PREFIX)
        else prompt
    )
    size = len(effective_prompt.encode("utf-8"))
    if size > _ARGV_PROMPT_LIMIT:
        return "", (
            f"{caller} fallback ({CLAUDE_AGY_FALLBACK_LABEL}) prompt too large for argv "
            f"({size} bytes > {_ARGV_PROMPT_LIMIT})"
        )
    cmd = [
        "agy",
        "--model", CLAUDE_AGY_FALLBACK_MODEL,
        "--sandbox",
        "--disable-slash-commands",
        "--print-timeout", f"{int(timeout)}s",
    ]
    if caller == "claude-evolver":
        cmd.extend(["--mode", "auto"])
    cmd.extend(["-p", effective_prompt])
    with _GEMINI_SEMAPHORE:
        stopped, reason = is_claude_quota_stopped()
        if stopped:
            return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"
        with TemporaryDirectory(prefix=f"rsi-{caller}-agy-") as tmpdir:
            if seed_dir is not None:
                _seed_evolver_scratch(Path(tmpdir), seed_dir)
                stopped, reason = is_claude_quota_stopped()
                if stopped:
                    return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"
            try:
                proc = _run_cli(cmd, cwd=tmpdir, timeout=timeout + 15)
            except subprocess.TimeoutExpired:
                return "", f"{caller} fallback ({CLAUDE_AGY_FALLBACK_LABEL}) timed out after {timeout:g}s"

            is_quota, detail = _extract_quota_error(proc)
            if is_quota:
                reason = f"{caller} fallback ({CLAUDE_AGY_FALLBACK_LABEL}) exit {proc.returncode}: {detail}"
                mark_claude_quota_stopped(reason)
                _, reason = is_claude_quota_stopped()
                return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"
            if proc.returncode:
                return "", f"{caller} fallback ({CLAUDE_AGY_FALLBACK_LABEL}) exit {proc.returncode}: {_last_err_line(proc)}"
            stdout = proc.stdout.strip()
            if caller == "claude-evolver":
                stdout = _claude_evolver_result(tmpdir, stdout)
        _LAST_PROVIDER_FALLBACK.provider = CLAUDE_AGY_FALLBACK_LABEL
        return stdout, ""


def _run_claude_cli(cmd: list[str], prompt: str, timeout: float, *,
                    caller: str, seed_dir: Path | None = None) -> tuple[str, str]:
    _LAST_PROVIDER_FALLBACK.provider = ""
    stopped, reason = is_claude_quota_stopped()
    if stopped:
        return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"

    native_stopped, _ = is_native_claude_quota_stopped()
    if native_stopped:
        return _call_agy_claude_fallback(prompt, timeout, caller=caller, seed_dir=seed_dir)

    backoffs = _CLAUDE_QUOTA_BACKOFFS[:2]
    quota_attempt = transient_attempt = 0
    native_error = ""
    with _CLAUDE_SEMAPHORE:
        while True:
            stopped, reason = is_claude_quota_stopped()
            if stopped:
                return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"
            native_stopped, _ = is_native_claude_quota_stopped()
            if native_stopped:
                break
            with TemporaryDirectory(prefix=f"rsi-{caller}-") as tmpdir:
                if seed_dir is not None:
                    _seed_evolver_scratch(Path(tmpdir), seed_dir)
                    stopped, reason = is_claude_quota_stopped()
                    if stopped:
                        return "", f"{CLAUDE_QUOTA_PREFIX} {reason}"
                try:
                    proc = _run_cli(cmd, cwd=tmpdir, timeout=timeout, stdin_text=prompt)
                except subprocess.TimeoutExpired:
                    return "", f"{caller} timed out after {timeout:g}s"

                is_quota, detail = _extract_quota_error(proc)
                if not is_quota and not proc.returncode:
                    stdout = proc.stdout.strip()
                    if caller == "claude-evolver":
                        stdout = _claude_evolver_result(tmpdir, stdout)
                    return stdout, ""
            if not is_quota:
                _log_claude_failure(caller, proc, transient_attempt)
                native_error = f"{caller} exit {proc.returncode}: {_last_err_line(proc)}"
                if transient_attempt < len(_CLAUDE_TRANSIENT_BACKOFFS):
                    sleep(_CLAUDE_TRANSIENT_BACKOFFS[transient_attempt])
                    transient_attempt += 1
                    continue
                break

            reason = f"{caller} exit {proc.returncode}: {detail}"
            if quota_attempt == len(backoffs):
                mark_native_claude_quota_stopped(reason)
                break
            sleep(backoffs[quota_attempt])
            quota_attempt += 1

    text, err = _call_agy_claude_fallback(prompt, timeout, caller=caller, seed_dir=seed_dir)
    if err and native_error and not err.startswith(CLAUDE_QUOTA_PREFIX):
        err = f"{native_error}; then {err}"
    return text, err


def _call_claude(prompt: str, model: str, effort: str = "medium",
                 timeout: float = 150.0, *, no_tool_prefix: bool = True) -> tuple[str, str]:
    """Text-only Claude Code call (all tools disabled), prompt passed on stdin."""
    full_prompt = (NO_TOOL_PREFIX + prompt) if no_tool_prefix else prompt
    cmd = [
        "claude", "-p",
        "--model", model,
        "--effort", effort,
        "--tools", "",
        *_CLAUDE_ISOLATION_FLAGS,
    ]
    return _run_claude_cli(cmd, full_prompt, timeout, caller="claude")


# ------------------------------------------------------------ evolver scratch


def asset_store_root() -> Path:
    """Content-addressed blob root, matching `rsi_harbor.asset_store.AssetStore`."""
    return (Path(os.environ.get("RSI_ASSET_STORE_DIR", REPO_ROOT / ".assets")) / "sha256").resolve()


def resolve_asset_blob(sha256: str) -> Path | None:
    """Return `<store>/<sha[:2]>/<sha>` for a valid present blob, else None."""
    if not isinstance(sha256, str):
        return None
    sha = sha256.lower().removeprefix("sha256:")
    if re.fullmatch(r"[0-9a-f]{64}", sha) is None:
        return None
    path = asset_store_root() / sha[:2] / sha
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    return path


def task_asset_refs(task_dir: Path, section: str = "workspace",
                    rsi_meta: dict[str, Any] | None = None) -> dict[str, Path | None]:
    """Map `<section>/`-relative paths in rsi_meta `asset_refs` to resolved blob paths.

    Unresolvable blobs map to None; unsafe paths and other sections are skipped.
    """
    if rsi_meta is None:
        meta_path = Path(task_dir) / "rsi_meta.json"
        try:
            rsi_meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        except (OSError, ValueError):
            rsi_meta = {}
    refs = rsi_meta.get("asset_refs") if isinstance(rsi_meta, dict) else None
    out: dict[str, Path | None] = {}
    if not isinstance(refs, dict):
        return out
    for key, ref in refs.items():
        if not isinstance(key, str) or "\0" in key:
            continue
        prefix, _, rel = key.partition("/")
        parts = Path(rel).parts
        if prefix != section or not rel or Path(rel).is_absolute() or ".." in parts:
            continue
        sha = ref.get("sha256") if isinstance(ref, dict) else ref
        out[Path(*parts).as_posix()] = resolve_asset_blob(sha)
    return out


def _is_env_file(rel: Path) -> bool:
    return any(part == ".env" or part.startswith(".env.") for part in rel.parts)


def _stage_file(src: Path, dest: Path) -> None:
    """Copy into scratch; only symlink large files the caller cannot write through."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink():
        dest.unlink()
    if src.stat().st_size > _SCRATCH_LINK_BYTES and not os.access(src, os.W_OK):
        dest.symlink_to(src)
    else:
        shutil.copyfile(src, dest)
        dest.chmod(0o644)


def _copy_tree_safely(src_root: Path, dest_root: Path, allowed_roots: list[Path]) -> None:
    """Copy regular files under src_root; symlinks only if they resolve inside allowed_roots."""
    for path in sorted(src_root.rglob("*")):
        rel = path.relative_to(src_root)
        if _is_env_file(rel) or _SCRATCH_SKIP_DIRS.intersection(rel.parts):
            continue
        resolved = path.resolve()
        if not resolved.is_file() or not any(resolved.is_relative_to(r) for r in allowed_roots):
            continue
        _stage_file(resolved, dest_root / rel)


def _seed_evolver_scratch(tmpdir: Path, seed_dir: Path | None) -> None:
    """Stage a parent task into an evolver scratch dir for Solve-First verification.

    Layout written into `tmpdir`:
      workspace/        parent `environment/workspace/*` + resolved `workspace/` asset_refs
      parent_solve.sh   parent `solution/solve.sh`
      parent_test.sh    parent `tests/test.sh`
      parent_tests/     parent `tests/*` + resolved `tests/` asset_refs (for TESTS_DIR)
    A plain directory (no Harbor layout) is copied as the workspace. `.env*` files and
    anything resolving outside `seed_dir` or the asset store are never staged.
    """
    if seed_dir is None:
        return
    seed_dir = Path(seed_dir).resolve()
    if not seed_dir.is_dir():
        return
    tmpdir = Path(tmpdir)
    allowed = [seed_dir, asset_store_root()]
    workspace = tmpdir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    harbor_ws = seed_dir / "environment" / "workspace"
    is_harbor = harbor_ws.is_dir() or (seed_dir / "solution" / "solve.sh").is_file()
    if not is_harbor:
        _copy_tree_safely(seed_dir, workspace, allowed)
        return
    if harbor_ws.is_dir():
        _copy_tree_safely(harbor_ws, workspace, allowed)
    tests_dir = seed_dir / "tests"
    if tests_dir.is_dir():
        _copy_tree_safely(tests_dir, tmpdir / "parent_tests", allowed)
    for section, target in (("workspace", workspace), ("tests", tmpdir / "parent_tests")):
        for rel, blob in task_asset_refs(seed_dir, section).items():
            if blob is not None and not _is_env_file(Path(rel)):
                _stage_file(blob, target / rel)
    for src, name in ((seed_dir / "solution" / "solve.sh", "parent_solve.sh"),
                      (tests_dir / "test.sh", "parent_test.sh")):
        resolved = src.resolve()
        if src.is_file() and resolved.is_relative_to(seed_dir):
            shutil.copyfile(resolved, tmpdir / name)
            (tmpdir / name).chmod(0o755)


def get_last_evolver_events() -> list[dict[str, Any]]:
    """JSONL events from this thread's last `_call_codex_evolver` call ([] unless capture_events)."""
    return list(getattr(_EVOLVER_EVENTS, "events", []))


def _parse_jsonl_events(stdout: str) -> list[dict[str, Any]]:
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _add_token_counts(total: dict[str, int], usage: Any) -> bool:
    """Add the non-negative integer token counts in `usage` to `total`; True if any were added."""
    if not isinstance(usage, dict):
        return False
    added = False
    for key, value in usage.items():
        if type(value) is int and value >= 0:
            total[key] = total.get(key, 0) + value
            added = True
    return added


def _normalize_usage(usage: dict[str, int]) -> dict[str, int]:
    if "total_tokens" not in usage and ("input_tokens" in usage or "output_tokens" in usage):
        usage["total_tokens"] = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
    return usage


def summarize_evolver_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Count shell/python executions in Codex `--json` events (current and legacy schemas).

    `usage` sums every `turn.completed` usage block (`input_tokens`, `cached_input_tokens`,
    `output_tokens`, `reasoning_output_tokens`, ...) and adds `total_tokens` = input + output
    when Codex omits it. Legacy `token_count` events (cumulative) are used only when no
    `turn.completed` usage exists. `usage` is None when no token counts were reported.
    """
    commands: list[str] = []
    seen_ids: set[str] = set()
    file_changes = 0
    messages: list[str] = []
    turn_usage: dict[str, int] = {}
    has_turn_usage = False
    legacy_usage: dict[str, int] | None = None
    for event in events:
        etype = event.get("type")
        item = event.get("item") if isinstance(event.get("item"), dict) else None
        msg = event.get("msg") if isinstance(event.get("msg"), dict) else None
        if item is not None and etype in ("item.started", "item.completed"):
            itype, item_id = item.get("type"), str(item.get("id", ""))
            if itype == "command_execution":
                if item_id not in seen_ids:
                    seen_ids.add(item_id)
                    commands.append(str(item.get("command", "")))
            elif itype == "file_change" and etype == "item.completed":
                file_changes += 1
            elif itype == "agent_message" and etype == "item.completed":
                messages.append(str(item.get("text", "")))
        elif msg is not None:
            mtype = msg.get("type")
            if mtype == "exec_command_begin":
                cmd = msg.get("command")
                commands.append(" ".join(cmd) if isinstance(cmd, list) else str(cmd))
            elif mtype == "patch_apply_begin":
                file_changes += 1
            elif mtype == "agent_message":
                messages.append(str(msg.get("message", "")))
            elif mtype == "token_count":
                info = msg.get("info") if isinstance(msg.get("info"), dict) else msg
                candidate: dict[str, int] = {}
                if _add_token_counts(candidate, info.get("total_token_usage", info)):
                    legacy_usage = candidate
        if etype == "turn.completed":
            has_turn_usage |= _add_token_counts(turn_usage, event.get("usage"))
    usage = turn_usage if has_turn_usage else legacy_usage
    if usage is not None:
        usage = _normalize_usage(usage)
    python_runs = sum(1 for c in commands if re.search(r"\bpython[0-9.]*\b", c))
    return {
        "command_executions": len(commands),
        "python_executions": python_runs,
        "commands": commands,
        "file_changes": file_changes,
        "final_message": messages[-1] if messages else "",
        "usage": usage,
    }


def _call_codex_evolver(prompt: str, model: str, effort: str = "medium",
                        timeout: float = 180.0, *, seed_dir: Path | None = None,
                        capture_events: bool = False) -> tuple[str, str]:
    """Run Codex as a Solve-First benchmark evolver in an isolated, optionally seeded, scratch dir.

    With `capture_events=True`, `--json` JSONL events are parsed and exposed via
    `get_last_evolver_events()`; `-o` still captures the final message independently.
    """
    _EVOLVER_EVENTS.events = []
    with _CODEX_SEMAPHORE, TemporaryDirectory(prefix="rsi-codex-evolver-") as tmpdir:
        _seed_evolver_scratch(Path(tmpdir), seed_dir)
        out_path = Path(tmpdir) / "final.txt"
        cmd, stdin_text = _codex_prompt_io([
            "codex", "exec",
            "-m", model,
            "-s", "workspace-write",
            "--ephemeral",
            "--skip-git-repo-check",
            *_CODEX_ISOLATION_FLAGS,
            *_CODEX_FAST_FLAGS,
            "-c", f'model_reasoning_effort="{effort}"',
            *(["--json"] if capture_events else []),
            "-o", str(out_path),
        ], prompt)
        try:
            proc = _run_cli(cmd, cwd=tmpdir, timeout=timeout, stdin_text=stdin_text)
        except subprocess.TimeoutExpired as exc:
            if capture_events:
                partial = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout
                _EVOLVER_EVENTS.events = _parse_jsonl_events(partial or "")
            return "", f"codex-evolver timed out after {timeout:g}s"
        events = _parse_jsonl_events(proc.stdout) if capture_events else []
        _EVOLVER_EVENTS.events = events
        if out_path.is_file():
            text = out_path.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                return text, ""
        if proc.returncode != 0:
            return "", f"codex-evolver exit {proc.returncode}: {_last_err_line(proc)}"
        if capture_events:
            return summarize_evolver_events(events)["final_message"].strip(), ""
        return proc.stdout.strip(), ""


def _call_claude_evolver(prompt: str, model: str, effort: str = "high",
                         timeout: float = 240.0, *, seed_dir: Path | None = None) -> tuple[str, str]:
    """Run Claude Code as a Solve-First evolver (Bash/Read/Edit/Write) in a seeded scratch dir."""
    cmd = [
        "claude", "-p",
        "--model", model,
        "--effort", effort,
        "--tools", "Bash,Read,Edit,Write",
        "--permission-mode", "bypassPermissions",
        *_CLAUDE_ISOLATION_FLAGS,
    ]
    return _run_claude_cli(cmd, prompt, timeout, caller="claude-evolver", seed_dir=seed_dir)


def _call_gemini(prompt: str, model: str, effort: str, timeout: float, *,
                 no_tool_prefix: bool = True) -> tuple[str, str]:
    full_prompt = (NO_TOOL_PREFIX + prompt) if no_tool_prefix else (_AGY_NO_BUILTIN_TOOLS_PREFIX + prompt)
    size = len(full_prompt.encode("utf-8"))
    if size > _ARGV_PROMPT_LIMIT:
        # `agy -p` only takes the prompt from argv (stdin needs --input-format stream-json,
        # which changes the output protocol), and argv strings over 128 KiB fail with E2BIG.
        return "", (f"agy prompt too large for argv ({size} bytes > {_ARGV_PROMPT_LIMIT}); "
                    "agy has no plain-text stdin prompt mode")
    with _GEMINI_SEMAPHORE, TemporaryDirectory(prefix="rsi-gemini-") as tmpdir:
        cmd = [
            "agy",
            "--model", model,
            "--effort", effort,
            "--sandbox",
            "--disable-slash-commands",
            "--print-timeout", f"{int(timeout)}s",
            "-p", full_prompt,
        ]
        try:
            proc = _run_cli(cmd, cwd=tmpdir, timeout=timeout + 15)
        except subprocess.TimeoutExpired:
            return "", f"agy timed out after {timeout:g}s"
        if proc.returncode != 0:
            return "", f"agy exit {proc.returncode}: {_last_err_line(proc)}"
        return proc.stdout.strip(), ""


_TEXT_CALLERS = {
    "codex": "_call_codex",
    "claude": "_call_claude",
    "gemini": "_call_gemini",
    "agy": "_call_gemini",
}


def parse_frontier_spec(model_spec: str, effort: str = "medium") -> tuple[str, str, str]:
    """Split `<provider>/<model>[:<effort>]` into (provider, model, effort)."""
    provider, sep, rest = model_spec.partition("/")
    if not sep or provider not in _TEXT_CALLERS:
        raise ValueError(
            f"Unknown frontier model spec {model_spec!r}; expected one of "
            f"{', '.join(p + '/<model>[:<effort>]' for p in _TEXT_CALLERS)}"
        )
    model, _, suffix = rest.partition(":")
    if not model.strip():
        raise ValueError(f"Missing model name in frontier spec {model_spec!r}")
    return provider, model, suffix or effort


def call_frontier_text(model_spec: str, prompt: str, *, effort: str = "medium",
                       timeout: float = 150.0, no_tool_prefix: bool = True) -> tuple[str, str]:
    """Unified text-only frontier call: `codex/`, `claude/`, `gemini/` or `agy/` specs.

    A `:<effort>` suffix on the spec overrides `effort`. Returns `(reply, error)`.
    """
    provider, model, effort = parse_frontier_spec(model_spec, effort)
    call = globals()[_TEXT_CALLERS[provider]]
    return call(prompt, model, effort=effort, timeout=timeout, no_tool_prefix=no_tool_prefix)


def _load_tasks(path: Path) -> list[Task]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [Task.from_dict(item) for item in raw]
    if isinstance(raw, dict) and "tasks" in raw:
        items = raw["tasks"]
        return [Task.from_dict(item["task"] if "task" in item else item) for item in items]
    raise ValueError(f"Unsupported task file format: {path}")


def _eval_one(task: Task, provider: str, model: str, effort: str, timeout: float) -> dict:
    label = f"{provider}/{model}"
    t0 = perf_counter()
    if provider == "codex":
        reply, err = _call_codex(task.prompt, model, effort, timeout)
    elif provider == "claude":
        reply, err = _call_claude(task.prompt, model, effort, timeout)
    elif provider == "gemini":
        reply, err = _call_gemini(task.prompt, model, effort, timeout)
    else:
        raise ValueError(f"Unknown provider: {provider}")
    latency = round(perf_counter() - t0, 2)
    if err:
        return {
            "task_id": task.task_id,
            "seed_id": task.seed_id,
            "track": task.track,
            "model": label,
            "passed": False,
            "reason": err,
            "candidate": "",
            "error": True,
            "latency_seconds": latency,
        }
    candidate = extract_candidate(reply, task.response_format)
    if not candidate:
        return {
            "task_id": task.task_id,
            "seed_id": task.seed_id,
            "track": task.track,
            "model": label,
            "passed": False,
            "reason": "No candidate answer extracted",
            "candidate": "",
            "error": False,
            "latency_seconds": latency,
        }
    passed, reason = run_verifier(task.verifier_code, candidate, task.track)
    return {
        "task_id": task.task_id,
        "seed_id": task.seed_id,
        "track": task.track,
        "model": label,
        "passed": passed,
        "reason": reason,
        "candidate": candidate[:2000],
        "error": False,
        "latency_seconds": latency,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=("g0", "rsi_g3", "static_g3"))
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--codex-model", default="gpt-6.2-sol")
    parser.add_argument("--gemini-model", default="gemini-4-neon")
    parser.add_argument("--claude-model", default="claude-opus-5-5")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--timeout", type=float, default=150.0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--providers", nargs="+", choices=("codex", "claude", "gemini"),
                        default=["codex", "gemini"])
    args = parser.parse_args(argv)

    tasks = _load_tasks(args.tasks)
    if args.out.is_file():
        store = json.loads(args.out.read_text(encoding="utf-8"))
    else:
        store = {"models": [], "g0": [], "rsi_g3": []}

    provider_specs = []
    if "codex" in args.providers:
        provider_specs.append(("codex", args.codex_model))
    if "claude" in args.providers:
        provider_specs.append(("claude", args.claude_model))
    if "gemini" in args.providers:
        provider_specs.append(("gemini", args.gemini_model))

    for p, m in provider_specs:
        lbl = f"{p}/{m}"
        if lbl not in store["models"]:
            store["models"].append(lbl)

    existing = {
        (row["task_id"], row["model"]): row
        for row in store.get(args.stage, [])
        if not row.get("error")
    }

    jobs = [
        (task, provider, model)
        for task in tasks
        for provider, model in provider_specs
        if (task.task_id, f"{provider}/{model}") not in existing
    ]
    print(f"[frontier {args.stage}] {len(jobs)} jobs to run ({len(existing)} cached)...", flush=True)

    def _run_job(job):
        task, provider, model = job
        res = _eval_one(task, provider, model, args.effort, args.timeout)
        mark = "PASS" if res["passed"] else ("ERR" if res["error"] else "FAIL")
        print(
            f"  [{args.stage}] {res['model']:22s} {task.task_id:20s} ({task.track:9s}): "
            f"{mark} ({res['latency_seconds']}s)",
            flush=True,
        )
        return res

    if jobs:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for res in pool.map(_run_job, jobs):
                existing[(res["task_id"], res["model"])] = res

    ordered = []
    seen = set()
    for task in tasks:
        for provider, model in provider_specs:
            key = (task.task_id, f"{provider}/{model}")
            if key in existing:
                ordered.append(existing[key])
                seen.add(key)
    for key, row in existing.items():
        if key not in seen:
            ordered.append(row)
    store[args.stage] = ordered
    write_json(args.out, store)

    # Print summary
    for provider, model in provider_specs:
        lbl = f"{provider}/{model}"
        rows = [r for r in ordered if r["model"] == lbl]
        acc = sum(r["passed"] for r in rows) / max(1, len(rows))
        print(f"SUMMARY [{args.stage}] {lbl}: {sum(r['passed'] for r in rows)}/{len(rows)} ({acc:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
