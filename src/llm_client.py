"""OpenAI-compatible completions with bounded retries and usage accounting."""

from collections import deque
from dataclasses import dataclass
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
from threading import Lock, Semaphore
from time import perf_counter, sleep
from typing import Any

import requests


EVAL_TOKENS = 8192
EVOLUTION_TOKENS = 8192
TRANSIENT_HTTP = {408, 409, 425, 429, 500, 502, 503, 504}


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


_EVOLVER_CONCURRENCY = _env_int("RSI_EVOLVER_CONCURRENCY", 4)
_EVOLVER_CLI_SEMAPHORE = Semaphore(_EVOLVER_CONCURRENCY)
_CLAUDE_EVOLVER_CLI_SEMAPHORE = Semaphore(_EVOLVER_CONCURRENCY)
PAI_CONCURRENCY = _env_int("RSI_PAI_CONCURRENCY", 24)
_PAI_SEMAPHORE = Semaphore(PAI_CONCURRENCY)
_OUTCOME_WINDOW = 200


class LLMError(RuntimeError):
    pass


class ClaudeQuotaExhausted(LLMError):
    pass


@dataclass(frozen=True)
class Completion:
    content: str
    reasoning_content: str
    finish_reason: str | None


def _pai_settings(path: Path) -> tuple[str, str]:
    keys = ("PAI_BASE_URL", "PAI_API_KEY")
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().removeprefix("export ").partition("=")
            if separator and key.strip() in keys:
                value = value.strip()
                if value and value[0] in {"'", '"'}:
                    closing = value.find(value[0], 1)
                    if closing != -1:
                        value = value[1:closing]
                else:
                    value = re.split(r"\s+#", value, maxsplit=1)[0]
                values[key.strip()] = value
    return tuple(os.environ.get(key, values.get(key, "")).strip() for key in keys)


def _empty_usage() -> dict:
    return dict(requests=0, responses=0, prompt_tokens=0, completion_tokens=0,
                total_tokens=0, reasoning_tokens=0, latency_seconds=0.0)


def parse_model_spec(spec: str) -> tuple[str, dict[str, Any]]:
    """Parse optional 'pai/' prefix and ':nothink' / ':high' / ':budget=<N>' suffix."""
    if spec.startswith("pai/"):
        spec = spec[len("pai/"):]
    if ":" not in spec:
        return spec, {}
    model, _, mode = spec.partition(":")
    if mode == "nothink":
        return model, {"enable_thinking": False}
    if mode == "high":
        return model, {"enable_thinking": True}
    if mode.startswith("budget="):
        budget = int(mode.split("=", 1)[1])
        return model, {"enable_thinking": True, "thinking_budget": budget}
    return spec, {}


class LLMClient:
    def __init__(self, env_file: Path | str = ".env", *, timeout: float = 300,
                 max_retries: int = 3, initial_usage: dict | None = None):
        base_url, self._api_key = _pai_settings(Path(env_file))
        if not base_url or not self._api_key:
            raise LLMError("PAI_BASE_URL and PAI_API_KEY are required")
        base_url = base_url.rstrip("/")
        self._url = (base_url if base_url.endswith("/chat/completions")
                     else f"{base_url}/chat/completions")
        self._timeout = timeout
        self._max_retries = max_retries
        self._lock = Lock()
        self._usage = deepcopy(initial_usage) if initial_usage is not None else {
            "total": _empty_usage(), "by_model": {},
        }
        # Error telemetry lives outside `_usage` so resumed usage dicts keep their schema.
        self._pai_outcomes: deque[tuple[str, bool]] = deque(maxlen=_OUTCOME_WINDOW)
        self._model_outcomes: dict[str, list[int]] = {}

    @property
    def usage_stats(self) -> dict:
        with self._lock:
            return deepcopy(self._usage)

    def _record(self, model: str, elapsed: float, usage: dict | None) -> None:
        """Accumulate per-attempt request, latency, and token counts (no outcome telemetry)."""
        counts = _empty_usage()
        counts.update(requests=1, latency_seconds=elapsed)
        if usage is not None:
            counts["responses"] = 1
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                count = usage.get(key)
                if type(count) is int and count >= 0:
                    counts[key] = count
            if "total_tokens" not in usage:
                counts["total_tokens"] = counts["prompt_tokens"] + counts["completion_tokens"]
            details = usage.get("completion_tokens_details") or {}
            reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if type(reasoning) is int and reasoning >= 0:
                counts["reasoning_tokens"] = reasoning
        with self._lock:
            per_model = self._usage["by_model"].setdefault(model, _empty_usage())
            for key, count in counts.items():
                per_model[key] += count
                self._usage["total"][key] += count

    def _record_outcome(self, provider: str, model: str, ok: bool) -> None:
        """Record one logical request's final outcome (after all retries)."""
        with self._lock:
            outcome = self._model_outcomes.setdefault(model, [0, 0])
            outcome[0] += 1
            outcome[1] += int(not ok)
            if provider == "pai":
                self._pai_outcomes.append((model, ok))

    def recent_pai_error_rate(self, window: int = 50) -> tuple[int, float]:
        """`(n_samples, error_rate)` over the last `window` logical PAI requests (all models).

        A request whose transient failures were retried successfully counts as one success.
        """
        with self._lock:
            recent = list(self._pai_outcomes)[-max(1, window):]
        errors = sum(1 for _, ok in recent if not ok)
        return len(recent), (errors / len(recent) if recent else 0.0)

    def model_error_rate(self, model: str) -> tuple[int, int, float]:
        """`(requests, errors, error_rate)` over logical requests to `model` and its `:<suffix>` variants."""
        with self._lock:
            rows = [v for k, v in self._model_outcomes.items()
                    if k == model or k.startswith(f"{model}:")]
        requests_, errors = sum(r[0] for r in rows), sum(r[1] for r in rows)
        return requests_, errors, (errors / requests_ if requests_ else 0.0)

    def get_total_tokens(self) -> int:
        with self._lock:
            return int(self._usage["total"]["total_tokens"])

    def _request(self, model: str, messages: list[dict[str, str]], max_tokens: int,
                 temperature: float, *, json_mode: bool = False) -> Completion:
        api_model, extra = parse_model_spec(model)
        payload: dict[str, Any] = dict(model=api_model, messages=messages, max_tokens=max_tokens,
                                       temperature=temperature, **extra)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        for attempt in range(self._max_retries + 1):
            started = perf_counter()
            usage = None
            ok = False
            try:
                with _PAI_SEMAPHORE:
                    response = requests.post(
                        self._url,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        json=payload, timeout=self._timeout, allow_redirects=False,
                    )
                if 200 <= response.status_code < 300:
                    try:
                        body = response.json()
                        choice = body["choices"][0]
                        message = choice["message"]
                        usage = body.get("usage")
                        if not isinstance(usage, dict):
                            usage = {}
                        content = message.get("content") or ""
                        reasoning = message.get("reasoning_content") or ""
                        if not isinstance(content, str) or not isinstance(reasoning, str):
                            raise TypeError
                        finish_reason = choice.get("finish_reason")
                        if finish_reason is not None and not isinstance(finish_reason, str):
                            raise TypeError
                        ok = True
                        return Completion(
                            content.replace(self._api_key, "[redacted]"),
                            reasoning.replace(self._api_key, "[redacted]"),
                            finish_reason,
                        )
                    except (ValueError, TypeError, AttributeError, KeyError, IndexError):
                        raise LLMError("PAI returned an invalid completion") from None
                error = f"PAI HTTP {response.status_code}"
                if response.status_code not in TRANSIENT_HTTP:
                    raise LLMError(error)
            except requests.Timeout as exc:
                error = f"PAI request failed ({type(exc).__name__})"
                if attempt >= 1:
                    raise LLMError(error) from None
            except requests.ConnectionError as exc:
                error = f"PAI request failed ({type(exc).__name__})"
            except requests.RequestException:
                raise LLMError("PAI request failed") from None
            finally:
                self._record(model, perf_counter() - started, usage)
            if attempt < self._max_retries:
                sleep(min(2 ** attempt, 16))
        raise LLMError(error)

    def complete(self, model: str, messages: list[dict[str, str]], *,
                 max_tokens: int = EVAL_TOKENS, temperature: float = 0.0,
                 json_mode: bool = False, scratch_seed_dir: Path | None = None) -> Completion:
        """Route `codex-evolver/` and `claude-evolver/` to CLI evolvers, else PAI HTTP.

        `scratch_seed_dir` (a parent Harbor task dir) is staged into the evolver's scratch
        dir for Solve-First verification; it is ignored by PAI models.
        """
        for prefix, caller, floor in (("codex-evolver/", "_call_codex_evolver", 300.0),
                                      ("claude-evolver/", "_call_claude_evolver", 300.0)):
            if model.startswith(prefix):
                return self._complete_cli_evolver(model, prefix, caller, floor, messages,
                                                  scratch_seed_dir, json_mode=json_mode)
        try:
            completion = self._request(model, messages, max_tokens, temperature, json_mode=json_mode)
            if not completion.content.strip() and completion.finish_reason == "length":
                retry_tokens = max(max_tokens, EVOLUTION_TOKENS, min(max_tokens + 4096, 12288))
                completion = self._request(model, messages, retry_tokens, temperature,
                                           json_mode=json_mode)
        except Exception:
            self._record_outcome("pai", model, False)
            raise
        self._record_outcome("pai", model, True)
        return completion

    def _complete_cli_evolver(self, model: str, prefix: str, caller: str, floor: float,
                              messages: list[dict[str, str]],
                              scratch_seed_dir: Path | None, *, json_mode: bool) -> Completion:
        from . import frontier_eval

        submodel, _, effort = model[len(prefix):].partition(":")
        rendered = "\n\n".join(
            f"[{m['role'].upper()}]\n{m['content']}" for m in messages
        ) + _sandbox_tip(scratch_seed_dir)
        if json_mode and prefix == "claude-evolver/":
            rendered += (
                f"\n\n[FINAL OUTPUT]\nWrite the complete requested JSON object to "
                f"`{frontier_eval.CLAUDE_EVOLVER_RESULT}` in the scratch root. "
                "Include the full contents of every requested script and file as JSON values. "
                "The harness reads this file directly. If you cannot write it, return the complete "
                "JSON object as your final message."
            )
        capture = {"capture_events": True} if caller == "_call_codex_evolver" else {}
        started = perf_counter()
        semaphore = _EVOLVER_CLI_SEMAPHORE if capture else _CLAUDE_EVOLVER_CLI_SEMAPHORE
        with semaphore:
            content, err = getattr(frontier_eval, caller)(
                rendered, submodel, effort=effort or "medium",
                timeout=max(floor, self._timeout), seed_dir=scratch_seed_dir, **capture,
            )
            usage = _codex_usage(frontier_eval) if capture else {}
        self._record(model, perf_counter() - started, usage if usage or not err else None)
        self._record_outcome("cli", model, not err)
        if prefix == "claude-evolver/" and err.startswith(frontier_eval.CLAUDE_QUOTA_PREFIX):
            raise ClaudeQuotaExhausted(err)
        if err:
            raise LLMError(err)
        return Completion(content, "", "stop")


def _codex_usage(frontier_eval: Any) -> dict[str, Any]:
    """Map this thread's last Codex `turn.completed` usage onto PAI-style usage keys ({} if absent)."""
    raw = frontier_eval.summarize_evolver_events(frontier_eval.get_last_evolver_events()).get("usage") or {}
    usage: dict[str, Any] = {}
    for src, dest in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens"),
                      ("total_tokens", "total_tokens")):
        if type(raw.get(src)) is int:
            usage[dest] = raw[src]
    if type(raw.get("reasoning_output_tokens")) is int:
        usage["completion_tokens_details"] = {"reasoning_tokens": raw["reasoning_output_tokens"]}
    return usage


def _sandbox_tip(scratch_seed_dir: Path | None) -> str:
    tip = (
        "\n\n[SANDBOX TIP]\nYou are in an isolated scratch directory and MAY run "
        "python3 locally to verify your solver, worked examples, verifier, and decoys "
        "before returning ONLY the final JSON object."
    )
    if scratch_seed_dir is not None:
        tip += (
            " The parent task is staged here: `workspace/` holds its real input files "
            "(inspect/query any DB, xlsx, or csv directly), `parent_solve.sh` is its oracle, "
            "`parent_test.sh` its verifier, and `parent_tests/` the verifier's data. Solve First: "
            "copy `workspace/` to a fresh dir, run your new solve.sh there with "
            "`WORKSPACE_DIR=<dir>`, then run your test.sh with `WORKSPACE_DIR=<dir> "
            "TESTS_DIR=<tests dir> VERIFIER_LOG_DIR=<log dir>` and confirm reward 1 "
            "(and 0 for each decoy). `bash parent_solve.sh` / `bash parent_test.sh` show the "
            "parent's contract."
        )
    return tip


def _reject_nonfinite(value: str):
    raise ValueError("Completion contains a non-finite JSON number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _reject_nonfinite(value)
    return number


def _unwrap_dict(value: Any, required_keys: set[str] | None = None) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if (required_keys and isinstance(value, list) and len(value) == 1
            and isinstance(value[0], dict) and required_keys & value[0].keys()):
        return value[0]
    return None


def extract_json_object(content: str,
                        required_keys: set[str] | None = None) -> dict[str, Any]:
    """Read a JSON object from a bare response, Markdown fence, or surrounding prose."""
    fenced = re.findall(r"(?ms)^[ \t]*```(?:json)?[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*$", content)
    decoder = json.JSONDecoder(parse_constant=_reject_nonfinite, parse_float=_finite_float)
    candidates: list[dict[str, Any]] = []
    for i, block in enumerate([content.lstrip("\ufeff"), *reversed(fenced)]):
        try:
            result = decoder.decode(block.strip())
        except json.JSONDecodeError:
            continue
        obj = _unwrap_dict(result, required_keys)
        if obj is not None:
            if (required_keys is None and i == 0) or (required_keys and required_keys <= obj.keys()):
                return obj
            candidates.append(obj)
        elif i == 0 and not fenced:
            raise ValueError("Expected a JSON object")

    for match in re.finditer(r"\{", content):
        try:
            result, _ = decoder.raw_decode(content, match.start())
        except json.JSONDecodeError:
            continue
        obj = _unwrap_dict(result, required_keys)
        if obj is not None:
            candidates.append(obj)

    if not candidates:
        raise ValueError("No JSON object found in completion")
    if required_keys:
        return max(
            candidates,
            key=lambda obj: (len(required_keys & obj.keys()), len(obj), len(json.dumps(obj))),
        )
    return max(candidates, key=lambda obj: (len(obj), len(json.dumps(obj))))
