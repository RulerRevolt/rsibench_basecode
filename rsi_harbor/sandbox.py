"""Fail-closed Bubblewrap and Landlock execution for staged Harbor trials."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import pwd
import shutil
import stat
import sys
import tempfile
import threading
import time
from typing import Any

from .jail import _CHILD_ENV, _SYSTEM_RO, _safe_extra_env, _safe_path
from .runtime import (
    AgentRunnerFn,
    AgentTaskView,
    LocalSandboxBackend,
    MAX_CAPTURE_BYTES,
    TrialResult,
    _run_command,
)


_BWRAP = Path("/usr/bin/bwrap")
_JAIL = Path(__file__).with_name("jail.py").resolve()
_VENV = Path(sys.prefix).resolve() if sys.prefix != sys.base_prefix else None
_HOST_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
_SANDBOX_SEMAPHORE = threading.BoundedSemaphore(
    max(1, int(os.environ.get("RSI_SANDBOX_CONCURRENCY", "20")))
)
_CANARY = """
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

probes = {}
errors = []

def probe(name, check):
    try:
        probes[name] = bool(check())
        if not probes[name]:
            errors.append(name + " failed")
    except Exception as exc:
        probes[name] = False
        errors.append(name + ": " + str(exc))

def network():
    blocked = []
    for family, address in ((socket.AF_INET, ("1.1.1.1", 80)),
                            (socket.AF_INET6, ("2606:4700:4700::1111", 80))):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                with socket.socket(family, kind) as sock:
                    sock.settimeout(1)
                    sock.connect(address)
                    if kind == socket.SOCK_DGRAM:
                        sock.send(b"probe")
            except OSError:
                blocked.append(True)
            else:
                blocked.append(False)
    return all(blocked)

def secrets():
    blocked = []
    for filename in sys.argv[2:]:
        try:
            fd = os.open(filename, os.O_RDONLY)
        except (FileNotFoundError, PermissionError):
            blocked.append(True)
        else:
            os.close(fd)
            blocked.append(False)
    return all(blocked)

def outside_write():
    try:
        Path(sys.argv[1]).write_text("probe")
    except OSError:
        return True
    return False

def workspace_rw():
    import sqlite3
    import openpyxl
    target = Path(os.environ["WORKSPACE_DIR"]) / "canary.txt"
    target.write_text("probe")
    return target.read_text() == "probe"

def dev_null():
    subprocess.run(["bash", "--noprofile", "--norc", "-c",
                    "echo ok >/dev/null 2>/dev/null"], check=True)
    return True

def duckdb_query():
    import duckdb
    value, threads = duckdb.execute("SELECT 1, current_setting('threads')").fetchone()
    return value == 1 and 1 <= threads <= 2

probe("network_blocked", network)
probe("secrets_unreadable", secrets)
probe("outside_write_blocked", outside_write)
probe("workspace_rw_ok", workspace_rw)
probe("dev_null_rw", dev_null)
probe("duckdb_query_ok", duckdb_query)
print(json.dumps({"probes": probes, "errors": errors}))
"""
_PROBES = (
    "network_blocked", "secrets_unreadable", "outside_write_blocked", "workspace_rw_ok",
    "dev_null_rw", "duckdb_query_ok",
)


class SandboxIsolationError(RuntimeError):
    pass


def resolve_soffice_path() -> Path | None:
    configured = os.environ.get("RSI_SOFFICE_BIN") or "soffice"
    binary = shutil.which(configured)
    return Path(binary).resolve() if binary else None


def _soffice_paths(soffice: Path | None) -> list[Path]:
    if soffice is None:
        return []
    if soffice.parent.name == "program":
        return [soffice.parent.parent]
    # The installed Codex launcher uses a sibling native LibreOffice distribution.
    if soffice.parent.name == "override" and soffice.parent.parent.name == "bin":
        native = soffice.parents[2] / "native" / "libreoffice-headless" / "libreoffice"
        if native.is_dir():
            return [soffice, native]
    return [soffice]


def _cgroup_memory_paths() -> list[Path]:
    root = Path("/sys/fs/cgroup")
    limits = [root / "memory.max", root / "memory" / "memory.limit_in_bytes"]
    for row in Path("/proc/self/cgroup").read_text().splitlines():
        _, controllers, group = row.split(":", 2)
        if controllers == "":
            limits.append(root / group.lstrip("/") / "memory.max")
        elif "memory" in controllers.split(","):
            limits.append(root / "memory" / group.lstrip("/") / "memory.limit_in_bytes")
    return [path for path in dict.fromkeys(limits) if path.is_file()]


def _clean_env(extra: dict[str, str], scratch: Path, soffice: Path | None) -> dict[str, str]:
    env = {
        key: value for key, value in extra.items()
        if _safe_extra_env(key)
    }
    binary_dirs = [str(Path(sys.executable).absolute().parent)]
    if soffice is not None:
        binary_dirs.append(str(soffice.parent))
        env["RSI_SOFFICE_BIN"] = str(soffice)
    env.update(
        PATH=":".join([*binary_dirs, "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
        HOME=str(scratch), TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch),
        XDG_CACHE_HOME=str(scratch / "cache"), XDG_CONFIG_HOME=str(scratch / "config"),
        XDG_DATA_HOME=str(scratch / "data"), XDG_RUNTIME_DIR=str(scratch),
        LANG="C.UTF-8", LC_ALL="C.UTF-8", TZ="UTC",
        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", MALLOC_ARENA_MAX="2",
        PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONSAFEPATH="1",
    )
    return env


class IsolatedSandboxBackend(LocalSandboxBackend):
    name = "isolated"
    _preserve_symlinks = True

    def __init__(
        self,
        isolation: str = "auto",
        pass_threshold: float = 1.0,
        default_agent_runner: AgentRunnerFn | None = None,
        memory_limit_mb: int = 2048,
        allow_ro_paths: list[Path] | None = None,
        repo_root: Path | None = None,
        require_canary: bool = True,
    ):
        super().__init__(pass_threshold, default_agent_runner)
        if isolation not in ("auto", "bwrap", "jail"):
            raise ValueError(f"Unknown sandbox isolation mode: {isolation!r}")
        if memory_limit_mb <= 0:
            raise ValueError("memory_limit_mb must be positive")
        self.isolation = isolation
        self.active_isolation = None if isolation == "auto" else isolation
        self.memory_limit_mb = memory_limit_mb
        self.allow_ro_paths = list(allow_ro_paths or [])
        self.repo_root = Path(repo_root or _JAIL.parents[1]).resolve()
        self.require_canary = require_canary
        self.soffice = resolve_soffice_path()
        self._canary_report: dict[str, Any] | None = None
        self._canary_lock = threading.Lock()

    def _validate_mounts(self, rw: list[Path], ro: list[Path]) -> None:
        for path in [*ro, *rw]:
            if not _safe_path(path, self.repo_root):
                raise SandboxIsolationError(f"Sandbox path overlaps a protected location: {path}")
        for path in rw:
            if not path.is_dir() or path in (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm")):
                raise SandboxIsolationError(f"Invalid sandbox writable directory: {path}")
            if any(path.is_relative_to(read_only.resolve()) or read_only.resolve().is_relative_to(path)
                   for read_only in ro):
                raise SandboxIsolationError(f"Writable directory overlaps a read-only path: {path}")

    def _exec(
        self, mode: str, cmd: list[str], cwd: Path, rw_dirs: list[Path], ro_dirs: list[Path],
        env: dict[str, str], timeout_sec: float, memory_mb: int,
    ) -> tuple[int, str, str, bool]:
        deadline = time.monotonic() + timeout_sec
        cwd = Path(cwd).resolve(strict=True)
        rw = list(dict.fromkeys(Path(path).resolve(strict=True) for path in rw_dirs))
        system = [path for path in _SYSTEM_RO if path.exists()] + _cgroup_memory_paths()
        ro = list(dict.fromkeys([
            *system, *([_VENV] if _VENV is not None else []), *_soffice_paths(self.soffice),
            *(Path(path).resolve(strict=True) for path in [*self.allow_ro_paths, *ro_dirs]),
        ]))
        self._validate_mounts(rw, ro)

        with tempfile.TemporaryDirectory(prefix="rsi_sandbox_tmp_", dir="/tmp") as tmp:
            scratch = Path(tmp)
            for directory in ("cache", "config", "data"):
                (scratch / directory).mkdir()
            child_env = _clean_env(env, scratch, self.soffice)
            launcher = [
                sys.executable, "-I", str(_JAIL), "--cwd", str(cwd),
                "--memory-mb", str(memory_mb), "--cpu-sec", str(max(1, math.ceil(timeout_sec))),
            ]
            for key in child_env.keys() - _CHILD_ENV:
                launcher.extend(("--keep-env", key))

            if mode == "bwrap":
                if not _BWRAP.is_file():
                    raise SandboxIsolationError("Bubblewrap is missing at /usr/bin/bwrap")
                wrapper = [
                    str(_BWRAP), "--unshare-user", "--unshare-net", "--unshare-pid", "--unshare-ipc",
                    "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                    "--tmpfs", "/tmp", "--proc", "/proc", "--dev", "/dev",
                ]
                for path in [*ro, _JAIL]:
                    if path not in (Path("/proc/self"), Path("/dev/fd"), Path("/dev/null"),
                                    Path("/dev/zero"), Path("/dev/urandom")):
                        wrapper.extend(("--ro-bind", str(path), str(path)))
                for path in [*rw, scratch]:
                    wrapper.extend(("--bind", str(path), str(path)))
                wrapper.extend(("--setenv", "HOME", str(scratch), "--chdir", str(cwd), "--"))
                launcher = [*wrapper, *launcher, "--bwrap-filters"]
            else:
                for path in ro:
                    launcher.extend(("--ro", str(path)))
                for path in [*rw, scratch]:
                    launcher.extend(("--rw", str(path)))
            if not _SANDBOX_SEMAPHORE.acquire(timeout=max(0, deadline - time.monotonic())):
                return -9, "", "[TIMEOUT waiting for a sandbox slot]", True
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return -9, "", "[TIMEOUT waiting for a sandbox slot]", True
                # Only the trusted launcher reports status. It closes this fd on exec.
                read_fd, write_fd = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
                with os.fdopen(read_fd, "rb", buffering=0) as status_pipe:
                    with os.fdopen(write_fd, "wb", buffering=0):
                        launch = [*launcher, "--setup-err-fd", str(write_fd), "--", *cmd]
                        result = _run_command(
                            launch, _JAIL.parents[1], child_env, remaining, pass_fds=(write_fd,),
                        )
                    status = status_pipe.read(4096) or b""
            except OSError as exc:
                raise SandboxIsolationError(f"{mode} failed to launch: {exc}") from exc
            finally:
                _SANDBOX_SEMAPHORE.release()

            if not status and not result[3]:
                raise SandboxIsolationError(result[2].strip() or f"{mode} launcher exited {result[0]}")
            if status and status != b"R":
                detail = status.removeprefix(b"R").removeprefix(b"E").decode(errors="replace")
                raise SandboxIsolationError(f"{mode} setup: {detail}")
            return result

    def run_isolation_canary(self, force: bool = False) -> dict[str, Any]:
        with self._canary_lock:
            if self._canary_report is None or force:
                self._canary_report = self._probe_isolation()
            report = self._canary_report
            return {**report, "probes": dict(report["probes"]), "errors": list(report["errors"])}

    def _probe_isolation(self) -> dict[str, Any]:
        errors = []
        modes = ("bwrap", "jail") if self.isolation == "auto" else (self.isolation,)
        with tempfile.TemporaryDirectory(prefix="rsi_canary_", dir="/tmp") as trial, \
             tempfile.TemporaryDirectory(prefix="rsi_canary_outside_", dir="/tmp") as outside:
            workspace = Path(trial) / "workspace"
            workspace.mkdir()
            secret = Path(outside) / "secret.txt"
            secret.write_text("isolation-canary", encoding="utf-8")
            cmd = [
                sys.executable, "-c", _CANARY, str(Path(outside) / "write-probe"), str(secret),
                str(self.repo_root / ".env"), str(_HOST_HOME / ".codex" / "auth.json"),
                str(_HOST_HOME / ".bashrc"), str(_HOST_HOME / ".ssh"),
            ]
            for mode in modes:
                probes = dict.fromkeys(_PROBES, False)
                try:
                    rc, stdout, stderr, timed_out = self._exec(
                        mode, cmd, workspace, [workspace], [], {"WORKSPACE_DIR": str(workspace)},
                        15.0, self.memory_limit_mb,
                    )
                    if timed_out or rc:
                        raise SandboxIsolationError(stderr.strip() or f"canary exited {rc}")
                    payload = json.loads(stdout)
                    probes.update({probe: payload["probes"].get(probe) is True for probe in _PROBES})
                    errors.extend(f"{mode}: {message}" for message in payload["errors"])
                except (SandboxIsolationError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    errors.append(f"{mode}: {exc}")
                passed = all(probes.values())
                if passed:
                    self.active_isolation = mode
                    break
        return {"passed": passed, "isolation_mode": mode, "probes": probes, "errors": errors}

    def _require_isolation(self) -> str:
        if self.require_canary or self.active_isolation is None:
            report = self.run_isolation_canary()
            if not report["passed"] and (self.require_canary or self.active_isolation is None):
                detail = "; ".join(report["errors"]) or "one or more probes failed"
                raise SandboxIsolationError(f"Isolation canary failed: {detail}")
            if report["passed"]:
                return report["isolation_mode"]
        assert self.active_isolation is not None
        return self.active_isolation

    def exec_in_sandbox(
        self, cmd: list[str], cwd: Path, rw_dirs: list[Path], ro_dirs: list[Path],
        env: dict[str, str], timeout_sec: float, memory_mb: int | None = None,
    ) -> tuple[int, str, str, bool]:
        mode = self._require_isolation()
        memory = self.memory_limit_mb if memory_mb is None else memory_mb
        if memory <= 0 or not math.isfinite(timeout_sec) or timeout_sec <= 0:
            raise ValueError("sandbox limits must be positive")
        return self._exec(mode, cmd, cwd, rw_dirs, ro_dirs, env, timeout_sec, memory)

    def run_trial(
        self, task_dir: Path, agent: str, model: str | None = None, timeout_sec: float | None = None,
        agent_runner: AgentRunnerFn | None = None,
    ) -> TrialResult:
        self._require_isolation()
        return super().run_trial(task_dir, agent, model, timeout_sec, agent_runner)

    def _validate_trial_paths(self, task_dir: Path, agent: str) -> None:
        source = Path(task_dir).resolve()
        for path in self.allow_ro_paths:
            mounted = Path(path).resolve()
            if mounted.is_relative_to(source) or source.is_relative_to(mounted):
                raise SandboxIsolationError(f"An allowlisted path overlaps task source files: {path}")
        required = (
            "task.toml", "instruction.md", "rsi_meta.json", "solution/solve.sh",
            "tests", "tests/test.sh", "environment/workspace",
        )
        for name in required:
            path = source / name
            if not path.resolve().is_relative_to(source) or not _safe_path(path, self.repo_root):
                raise SandboxIsolationError(f"Task staging path escapes its source directory: {path}")
        if agent.startswith("script:") and not _safe_path(Path(agent.split(":", 1)[1]), self.repo_root):
            raise SandboxIsolationError("Candidate script overlaps a protected path")

    def _trial_metadata(self) -> dict[str, Any]:
        return {"isolation_mode": self.active_isolation}

    def _execute_script(
        self, script: Path, cwd: Path, env: dict[str, str], timeout: float, assets: list[Path],
        memory_mb: int | None = None,
    ) -> tuple[int, str, str, bool]:
        rw = [cwd]
        script_env = {key: env[key] for key in ("WORKSPACE_DIR", "RSI_TASK_ID", "RSI_DOMAIN")}
        if "VERIFIER_LOG_DIR" in env:
            rw.append(Path(env["VERIFIER_LOG_DIR"]))
            script_env.update(TESTS_DIR=env["TESTS_DIR"], VERIFIER_LOG_DIR=env["VERIFIER_LOG_DIR"])
        return self.exec_in_sandbox(
            ["bash", str(script)], cwd, rw, [script.parent, *assets], script_env, timeout, memory_mb,
        )

    def _run_agent(
        self, runner: AgentRunnerFn, view: AgentTaskView, workspace: Path, model: str,
        assets: list[Path], task: Any = None,
    ) -> dict[str, Any]:
        from .adapters import get_adapter
        from .tool_loop import ToolLoopAgentRunner

        if isinstance(runner, ToolLoopAgentRunner):
            tool_session = get_adapter(view.domain).create_tool_session(task) if task is not None else None
            return runner._run_in_trial(view, workspace, model, self, assets, tool_session=tool_session)
        return super()._run_agent(runner, view, workspace, model, assets, task=task)

    def _read_reward(self, logs: Path) -> tuple[float, dict[str, Any], str]:
        for name in ("reward.json", "reward.txt", "diagnostics.json"):
            try:
                info = (logs / name).lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CAPTURE_BYTES:
                return 0.0, {}, f"invalid verifier output file: {name}"
        return super()._read_reward(logs)
