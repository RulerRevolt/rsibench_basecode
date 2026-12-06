"""Harness-driven model and tool turns over a staged Harbor workspace."""

from __future__ import annotations

import math
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import stat
import tempfile
import threading
import time
from typing import Any, Callable

from src.llm_client import extract_json_object

from .runtime import AgentTaskView, _run_command, _sanitized_env
from .sandbox import IsolatedSandboxBackend
from .task_format import _safe_rel_path


DOMAIN_MAX_TURNS = {
    "bird_sql": 1,
    "spreadsheetbench": 3,
    "dabstep": 6,
    "spider2_dbt": 12,
    "arc_agi2": 6,
    "interactive_world": 14,
    "reasoning_gym": 6,
}
DOMAIN_ANSWER_FILES = {"bird_sql": "answer.sql", "dabstep": "answer.txt"}
DOMAIN_OUTPUT_HINTS = {
    "bird_sql": "Submit the SQL query in workspace/answer.sql.",
    "dabstep": "Submit the final answer in workspace/answer.txt.",
    "spreadsheetbench": "Save the completed workbook as workspace/output.xlsx.",
    "spider2_dbt": "Run dbt run (python3 -I rsi_dbt.py run) to materialize the tables in the task's DuckDB database.",
    "arc_agi2": "Write your general deterministic grid transformation program to workspace/solution.py defining def transform(grid).",
    "interactive_world": (
        "Explore the hidden-rule environment using {\"action\":\"world\",\"op\":\"info\"|\"reset\"|\"step\"|\"trace\",...}, "
        "then write your general policy to workspace/solve_policy.py defining def solve(env)."
    ),
    "reasoning_gym": "Inspect workspace/problem.json and write your general algorithmic solver to workspace/solution.py defining def solve(question).",
}
DOMAIN_TOOL_TIMEOUTS = {
    "bird_sql": 45.0,
    "spreadsheetbench": 90.0,
    "dabstep": 90.0,
    "spider2_dbt": 150.0,
    "arc_agi2": 60.0,
    "interactive_world": 60.0,
    "reasoning_gym": 60.0,
}
MAX_TOOL_OUTPUT_CHARS = 2000
_MODEL_CALL_SLOTS = threading.BoundedSemaphore(16)
_ACTIONS = {"bash", "python", "write_file", "finish", "world"}
_FENCED = re.compile(r"```(json|sql|python|bash|sh)?[ \t]*\r?\n(.*?)```", re.S | re.I)
_SQL = re.compile(r"\s*(?:(?:--[^\n]*\n|/\*.*?\*/)\s*)*(?:select|with|values|explain|pragma)\b", re.I | re.S)
_PROTOCOL = """Solve the benchmark task using the staged workspace. Paths are relative to the workspace.
Reply with exactly one JSON object each turn:
{"action":"bash","command":"shell command"}
{"action":"python","code":"Python script"}
{"action":"write_file","path":"relative/path","content":"text"}
{"action":"finish","answer":"optional answer","files":{"relative/path":"text"}}
Use finish to submit your result. If a tool is used on your final turn, its workspace changes are still submitted."""
_SINGLE_TURN = """You have one turn. Submit the answer immediately without using exploratory tools.
Reply with {"action":"write_file","path":"relative/path","content":"text"} or
{"action":"finish","answer":"answer text","files":{"relative/path":"text"}}."""
ModelCaller = Callable[[str, list[dict[str, str]], int], tuple[str, dict[str, Any]]]


def _parse_action(reply: str, domain: str) -> dict[str, Any]:
    fences = list(_FENCED.finditer(reply))
    json_text = _FENCED.sub(
        lambda match: match[0] if (match[1] or "").lower() in ("", "json") else "",
        reply,
    )
    try:
        parsed = extract_json_object(json_text, required_keys={"action"})
    except ValueError:
        parsed = {}
    kind = parsed.get("action")
    if isinstance(kind, str) and kind in _ACTIONS:
        return parsed
    for fence in fences:
        language, content = fence.groups()
        language = (language or "").lower()
        if language in ("bash", "sh"):
            return {"action": "bash", "command": content}
        if language == "python":
            return {"action": "python", "code": content}
        if language == "sql" and domain == "bird_sql":
            return {"action": "finish", "answer": content}
    if domain == "bird_sql" and _SQL.match(reply):
        return {"action": "finish", "answer": reply}
    raise ValueError("Expected an action JSON object or a supported fenced code block")


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = ""
    while True:
        removed = len(text) - limit + len(marker)
        next_marker = f"\n...[truncated {removed} chars]...\n"
        if len(next_marker) + 2 > limit:
            marker = ""
            break
        if len(next_marker) == len(marker):
            marker = next_marker
            break
        marker = next_marker
    budget = limit - len(marker)
    tail = budget // 2
    return text[:budget - tail] + marker + text[len(text) - tail:]


def _file_path(workspace: Path, name: str) -> Path:
    path = workspace / _safe_rel_path(name, "tool output path")
    for part in (path, *path.parents):
        if part == workspace:
            break
        if part.is_symlink():
            raise ValueError(f"Tool output path crosses a symlink: {name!r}")
    return path


def _write_files(workspace: Path, files: dict[str, str]) -> None:
    if not isinstance(files, dict) or not all(isinstance(content, str) for content in files.values()):
        raise ValueError("files must map relative paths to text")
    outputs = {_file_path(workspace, name): text for name, text in files.items()}
    if len(outputs) != len(files):
        raise ValueError("Duplicate normalized output path")
    for path, content in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".tool_write_") as tmp:
            staged = Path(tmp) / "output"
            staged.write_text(content, encoding="utf-8")
            staged.chmod(0o644)
            staged.replace(path)


def _inventory(workspace: Path, domain: str, assets: list[Path]) -> str:
    known_assets = set(assets)
    entries = []
    for path in sorted(workspace.rglob("*"), key=lambda path: path.as_posix()):
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            entries.append(f"{path.relative_to(workspace)} ({info.st_size} bytes)")
        elif stat.S_ISLNK(info.st_mode):
            target = path.readlink()
            detail = f"{target.stat().st_size} bytes, read-only" if target in known_assets else "symlink"
            entries.append(f"{path.relative_to(workspace)} ({detail})")
        if len(entries) > 100:
            break
    inventory = "\n".join(entries[:100]) or "(empty)"
    if len(entries) > 100:
        inventory += "\n…"
    if domain == "bird_sql":
        schema = workspace / "schema.sql"
        readable = not schema.is_symlink() or schema.readlink() in known_assets
        if readable and schema.is_file() and schema.stat().st_size <= 32 * 1024:
            inventory += "\n\nContents of schema.sql:\n" + schema.read_text(encoding="utf-8", errors="replace")
    return inventory


class ToolLoopAgentRunner:
    def __init__(
        self,
        llm_client: Any = None,
        sandbox: IsolatedSandboxBackend | None = None,
        max_turns_by_domain: dict[str, int] | None = None,
        default_max_turns: int = 4,
        tool_timeout_sec: float | None = None,
        max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
        model_caller: ModelCaller | None = None,
        frontier_effort: str = "medium",
    ):
        self.llm_client = llm_client
        self.sandbox = sandbox
        self.max_turns_by_domain = {**DOMAIN_MAX_TURNS, **(max_turns_by_domain or {})}
        self.default_max_turns = default_max_turns
        self.tool_timeout_sec = tool_timeout_sec
        self.max_output_chars = max_output_chars
        self.model_caller = model_caller
        self.frontier_effort = frontier_effort
        if min(default_max_turns, *self.max_turns_by_domain.values(), max_output_chars) <= 0 or (
            tool_timeout_sec is not None and (not math.isfinite(tool_timeout_sec) or tool_timeout_sec <= 0)
        ):
            raise ValueError("tool turn, timeout, and output limits must be positive")

    def _call_model(
        self, model: str, messages: list[dict[str, str]], turn: int, timeout: float,
    ) -> tuple[str, dict[str, Any]]:
        if self.model_caller is not None:
            return self.model_caller(model, messages, turn)
        if model.split("/", 1)[0] in ("codex", "claude", "gemini", "agy") and "/" in model:
            import inspect
            from src.frontier_eval import call_frontier_text, get_last_provider_fallback

            prompt = "\n\n".join(f"{entry['role'].upper()}\n{entry['content']}" for entry in messages)
            extra_kwargs: dict[str, Any] = {}
            try:
                sig = inspect.signature(call_frontier_text)
                if "no_tool_prefix" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    extra_kwargs["no_tool_prefix"] = False
            except (TypeError, ValueError):
                pass
            reply, error = call_frontier_text(
                model, prompt, effort=self.frontier_effort, timeout=min(420.0, timeout),
                **extra_kwargs,
            )
            provider_meta: dict[str, Any] = {"error": error}
            fallback = get_last_provider_fallback()
            if fallback:
                provider_meta["provider_fallback"] = fallback
            return reply, provider_meta
        if self.llm_client is None:
            raise RuntimeError("llm_client is required for OpenAI-compatible models")
        result = self.llm_client.complete(model, messages, max_tokens=8192, temperature=0.0)
        if isinstance(result, dict):
            return result.get("content", ""), result
        return result.content, {
            "finish_reason": result.finish_reason, "error": getattr(result, "error", False),
            "error_reason": getattr(result, "error_reason", ""),
        }

    def _model_turn(
        self, model: str, messages: list[dict[str, str]], turn: int, deadline: float,
    ) -> tuple[str, dict[str, Any]] | None:
        if not _MODEL_CALL_SLOTS.acquire(timeout=max(0, deadline - time.monotonic())):
            return None
        result: SimpleQueue = SimpleQueue()

        def call() -> None:
            try:
                timeout = deadline - time.monotonic()
                result.put(self._call_model(model, messages, turn, timeout) if timeout > 0 else None)
            except Exception as exc:
                result.put(exc)
            finally:
                _MODEL_CALL_SLOTS.release()

        try:
            threading.Thread(target=call, daemon=True).start()
        except RuntimeError:
            _MODEL_CALL_SLOTS.release()
            raise
        # Synchronous provider calls may finish after the trial deadline.
        try:
            outcome = result.get(timeout=max(0, deadline - time.monotonic()))
        except Empty:
            return None
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def __call__(self, view: AgentTaskView, workspace: Path, model: str) -> dict[str, Any]:
        return self._run_in_trial(view, workspace, model, self.sandbox, [])

    def _run_in_trial(
        self, view: AgentTaskView, workspace: Path, model: str,
        sandbox: IsolatedSandboxBackend | None, assets: list[Path],
        tool_session: Callable[[dict[str, Any]], str] | None = None,
    ) -> dict[str, Any]:
        if not math.isfinite(view.agent_timeout_sec) or view.agent_timeout_sec <= 0:
            raise ValueError("agent timeout must be positive")
        deadline = time.monotonic() + view.agent_timeout_sec
        workspace = workspace.resolve(strict=True)
        isolation = sandbox._require_isolation() if sandbox is not None else "local"
        max_turns = self.max_turns_by_domain.get(view.domain, self.default_max_turns)
        tool_timeout = self.tool_timeout_sec or DOMAIN_TOOL_TIMEOUTS.get(view.domain, 60.0)
        answer_file = DOMAIN_ANSWER_FILES.get(view.domain)
        output_hint = DOMAIN_OUTPUT_HINTS.get(view.domain, "Write the artifacts requested in the task.")
        env = {"WORKSPACE_DIR": str(workspace), "RSI_TASK_ID": view.task_id, "RSI_DOMAIN": view.domain}

        def execute(command: list[str]) -> tuple[int, str, str, bool]:
            timeout = min(tool_timeout, deadline - time.monotonic())
            if timeout <= 0:
                return -9, "", "[TIMEOUT: agent wall-clock budget exhausted]", True
            if sandbox is not None:
                return sandbox.exec_in_sandbox(command, workspace, [workspace], assets, env, timeout, view.memory_mb)
            return _run_command(command, workspace, _sanitized_env(env), timeout)

        system = _PROTOCOL if max_turns > 1 else _SINGLE_TURN
        if tool_session is not None and max_turns > 1:
            system += (
                '\nInteractive environment tool (host-managed black-box world):\n'
                '{"action":"world","op":"info"}\n'
                '{"action":"world","op":"reset"}\n'
                '{"action":"world","op":"step","move":"UP|DOWN|LEFT|RIGHT|USE|WAIT"}\n'
                '{"action":"world","op":"trace","moves":["RIGHT","RIGHT","USE"]}'
            )
        if max_turns == 1 and view.domain == "bird_sql":
            system += " You can also reply with the SQL query directly."
        system += "\n" + output_hint
        inventory = _inventory(workspace, view.domain, assets)
        user_prompt = f"{view.instruction}\n\nWorkspace files:\n{inventory}\n\nTurn budget: {max_turns}."
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user_prompt}]
        history = []
        tool_calls = 0
        answer = ""
        finish_reason = "max_turns"
        turns_used = 0
        provider_fallback = ""
        for turn in range(1, max_turns + 1):
            if turn == max_turns and max_turns > 1:
                messages[0]["content"] += f"\n[FINAL TURN] {output_hint} Write the final artifact or call finish now."
            try:
                result = self._model_turn(model, messages, turn, deadline)
            except Exception as exc:
                raise RuntimeError(f"model error: {exc}") from exc
            if result is None or time.monotonic() >= deadline:
                finish_reason = "agent_timeout"
                break
            turns_used = turn
            reply, provider = result
            if provider.get("provider_fallback"):
                provider_fallback = str(provider["provider_fallback"])
            if provider.get("error") or provider.get("provider_error") or provider.get("finish_reason") == "error":
                detail = provider.get("error_reason") or provider.get("provider_error") or provider.get("error")
                raise RuntimeError(f"model error: {detail or 'provider returned an error'}")
            if not isinstance(reply, str):
                raise RuntimeError("model error: provider returned a non-text response")

            event: dict[str, Any] = {"turn": turn, "action": "invalid"}
            try:
                action = _parse_action(reply, view.domain)
                kind = action["action"]
                event["action"] = kind
                if kind == "finish":
                    answer = action.get("answer", "")
                    if not isinstance(answer, str):
                        raise ValueError("answer must be text")
                    files = action.get("files", {})
                    _write_files(workspace, files)
                    if answer_file and answer.strip():
                        target = workspace / answer_file
                        if not (target.is_symlink() or target.exists()):
                            _write_files(workspace, {answer_file: answer})
                    finish_reason = "finish"
                    history.append(event)
                    break

                tool_calls += 1
                if kind == "world":
                    if tool_session is None:
                        raise ValueError("world action is not available for this task")
                    observation = str(tool_session(action))
                elif kind == "write_file":
                    _write_files(workspace, {action["path"]: action["content"]})
                    observation = f"Wrote {action['path']}"
                else:
                    if kind == "bash":
                        command = action["command"]
                        if not isinstance(command, str):
                            raise ValueError("command must be text")
                        rc, stdout, stderr, timed_out = execute(["bash", "--noprofile", "--norc", "-c", command])
                    else:
                        code = action["code"]
                        if not isinstance(code, str):
                            raise ValueError("code must be text")
                        temp_dir = _file_path(workspace, "tmp")
                        temp_dir.mkdir(exist_ok=True)
                        with tempfile.TemporaryDirectory(dir=temp_dir, prefix="tool_python_") as tmp:
                            script = Path(tmp) / "tool.py"
                            script.write_text(code, encoding="utf-8")
                            rc, stdout, stderr, timed_out = execute(["python3", str(script)])
                    event.update(exit_code=rc, timed_out=timed_out)
                    observation = f"Exit code: {rc}" + (" (timed out)" if timed_out else "")
                    available = self.max_output_chars - len(observation) - 2
                    if stdout and stderr and available >= 4 and len(stdout) + len(stderr) > available:
                        stdout_limit = min(len(stdout), available - min(len(stderr), available // 2))
                        stderr = _truncate(stderr, available - stdout_limit)
                        stdout = _truncate(stdout, stdout_limit)
                    observation += "\n" + stdout + "\n" + stderr
            except (OSError, ValueError, KeyError, TypeError) as exc:
                event["tool_error"] = True
                observation = f"Tool error: {exc}"
            observation = _truncate(observation, self.max_output_chars)
            event["observation"] = observation
            history.append(event)
            messages.extend(({"role": "assistant", "content": reply}, {"role": "user", "content": observation}))
            if time.monotonic() >= deadline:
                finish_reason = "agent_timeout"
                break

        meta = {
            "turns_used": turns_used, "max_turns": max_turns, "tool_calls": tool_calls,
            "finish_reason": finish_reason, "isolation_mode": isolation, "model": model,
            "agent_timeout_sec": view.agent_timeout_sec, "tool_timeout_sec": tool_timeout,
            "error": False, "error_reason": "", "history": history,
        }
        if provider_fallback:
            meta["provider_fallback"] = provider_fallback
        if answer and not any((workspace / name).is_file() for name in ("answer.txt", "answer.sql")):
            meta["answer"] = answer
        return meta
