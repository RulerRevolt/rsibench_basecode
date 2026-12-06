"""Rootless Linux subprocess jail for the Harbor runtime."""

from __future__ import annotations

import argparse
import ctypes as ct
import errno
import os
from pathlib import Path
import platform
import pwd
import re
import resource
import socket
import stat
import subprocess
import sys


_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_PR_SET_NO_NEW_PRIVS = 38
_WRITE_FILE = 1 << 1
_RO_FS = 1 << 0 | 1 << 2 | 1 << 3  # Execute, read file, read directory
_FILE_FS = 1 << 0 | 1 << 1 | 1 << 2 | 1 << 14 | 1 << 15
_SYSTEM_RO = tuple(Path(p) for p in (
    "/usr", "/lib", "/lib64", "/bin", "/sbin",
    "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/alternatives",
    "/etc/ssl", "/etc/localtime", "/etc/fonts", "/etc/mime.types",
    "/dev/null", "/dev/urandom", "/dev/zero", "/dev/fd", "/proc/self",
))
_CHILD_ENV = {
    "PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "TMP", "TEMP",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
    "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE", "PYTHONSAFEPATH", "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS", "MKL_NUM_THREADS", "MALLOC_ARENA_MAX", "WORKSPACE_DIR", "RSI_TASK_ID",
    "RSI_DOMAIN", "TESTS_DIR", "VERIFIER_LOG_DIR", "RSI_SOFFICE_BIN",
}
_JAIL_ERROR_PREFIX = "rsi jail setup: "
_PRIVATE_HOME_NAMES = (".bashrc", ".codex", ".claude", ".gemini", ".ssh")
_SECRET_ENV_SUBSTRINGS = ("SECRET", "PASSWORD", "CREDENTIAL", "COOKIE", "KEY", "TOKEN")


def _safe_path(path: Path, repo_root: Path) -> bool:
    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    real = path.resolve()
    secrets = [repo_root / ".env", Path(__file__).resolve().parents[1] / ".env"]
    secrets += [home / name for name in _PRIVATE_HOME_NAMES]
    secrets += [secret.resolve() for secret in secrets]
    return not any(real.is_relative_to(secret) or secret.is_relative_to(real) for secret in secrets)


def _safe_extra_env(key: str) -> bool:
    return (
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) is not None
        and not any(secret in key.upper() for secret in _SECRET_ENV_SUBSTRINGS)
        and not key.startswith(("LD_", "PYTHON", "BASH_"))
        and key not in ("ENV", "BASHOPTS", "SHELLOPTS", "GCONV_PATH", "GLIBC_TUNABLES")
    )


class _Ruleset(ct.Structure):
    _fields_ = [("fs", ct.c_uint64), ("net", ct.c_uint64), ("scoped", ct.c_uint64)]


class _PathRule(ct.Structure):
    _pack_ = 1
    _fields_ = [("access", ct.c_uint64), ("parent_fd", ct.c_int32)]


def _checked(result: int, operation: str) -> int:
    if result < 0:
        error = ct.get_errno()
        raise OSError(error, f"{operation}: {os.strerror(error)}")
    return result


def _no_new_privs(libc: ct.CDLL) -> None:
    _checked(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "PR_SET_NO_NEW_PRIVS")


def _landlock(ro: list[Path], rw: list[Path]) -> int:
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise OSError("Landlock launcher requires Linux x86_64")
    libc = ct.CDLL(None, use_errno=True)
    libc.syscall.restype = ct.c_long
    abi = _checked(libc.syscall(_CREATE_RULESET, None, 0, 1), "Landlock ABI probe")
    handled = (1 << (13 + (abi >= 2) + (abi >= 3) + (abi >= 5) + (abi >= 9))) - 1
    ruleset = _Ruleset(handled, 3 if abi >= 4 else 0, 3 if abi >= 6 else 0)
    size = 24 if abi >= 6 else 16 if abi >= 4 else 8
    fd = _checked(libc.syscall(_CREATE_RULESET, ct.byref(ruleset), size, 0), "Landlock create ruleset")
    try:
        read_rules = [(p, _RO_FS | (_WRITE_FILE if p == Path("/dev/null") else 0)) for p in ro]
        for path, access in read_rules + [(p, handled) for p in rw]:
            path_fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                if not stat.S_ISDIR(os.fstat(path_fd).st_mode):
                    access &= _FILE_FS
                rule = _PathRule(access, path_fd)
                _checked(libc.syscall(_ADD_RULE, fd, 1, ct.byref(rule), 0), f"Landlock add {path}")
            finally:
                os.close(path_fd)
        _no_new_privs(libc)
        _checked(libc.syscall(_RESTRICT_SELF, fd, 0), "Landlock restrict self")
    finally:
        os.close(fd)
    return abi


class _ArgCmp(ct.Structure):
    _fields_ = [
        ("arg", ct.c_uint), ("op", ct.c_int),
        ("datum_a", ct.c_uint64), ("datum_b", ct.c_uint64),
    ]


def _seccomp_library() -> ct.CDLL:
    lib = ct.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ct.c_uint32]
    lib.seccomp_init.restype = ct.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ct.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [ct.c_void_p, ct.c_uint32, ct.c_int, ct.c_uint, ct.POINTER(_ArgCmp)]
    lib.seccomp_load.argtypes = [ct.c_void_p]
    lib.seccomp_release.argtypes = [ct.c_void_p]
    lib.seccomp_release.restype = None
    return lib


def _seccomp(lib: ct.CDLL, landlock_abi: int | None) -> None:
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise OSError("seccomp_init failed")

    def deny(name: str, comparison: _ArgCmp | None = None, error: int = errno.EPERM) -> None:
        number = lib.seccomp_syscall_resolve_name(name.encode())
        if number == -1:
            return
        result = lib.seccomp_rule_add_array(
            ctx, 0x00050000 | error, number, int(comparison is not None),
            ct.byref(comparison) if comparison is not None else None,
        )
        if result:
            raise OSError(-result, f"seccomp rule for {name}: {os.strerror(-result)}")

    try:
        # Only local sockets are needed. This also excludes netlink and other protocol families.
        deny("socket", _ArgCmp(0, 1, socket.AF_UNIX, 0))  # SCMP_CMP_NE
        for name in (
            "io_uring_setup", "bpf", "ptrace", "process_vm_readv", "process_vm_writev",
            "pidfd_getfd", "unshare", "setns", "setsid", "setpgid",
            "mount", "umount2", "pivot_root", "fsopen", "fsconfig", "fsmount",
            "move_mount", "open_tree", "mount_setattr",
        ):
            deny(name)
        deny("clone3", error=errno.ENOSYS)
        for flag in (0x80, 0x00020000, 0x02000000, 0x04000000, 0x08000000, 0x10000000, 0x20000000, 0x40000000):
            deny("clone", _ArgCmp(0, 7, flag, flag))  # SCMP_CMP_MASKED_EQ
        if landlock_abi is not None:
            # Landlock does not mediate these host-side mutations or System V IPC.
            for name in (
                "chmod", "fchmod", "fchmodat", "fchmodat2", "chown", "lchown", "fchown", "fchownat",
                "setxattr", "lsetxattr", "fsetxattr", "setxattrat",
                "removexattr", "lremovexattr", "fremovexattr", "removexattrat",
                "utime", "utimes", "futimesat", "utimensat",
                "shmget", "shmat", "shmctl", "semget", "semop", "semtimedop", "semctl",
                "msgget", "msgsnd", "msgrcv", "msgctl", "mq_open", "mq_unlink",
                "pidfd_send_signal", "prlimit64",
            ):
                # prlimit64(pid=0) is used by Python and native libraries for self-inspection.
                deny(name, _ArgCmp(0, 1, 0, 0) if name == "prlimit64" else None)
            if landlock_abi < 3:
                deny("truncate")
            if landlock_abi < 6:
                for name in ("kill", "tkill", "tgkill", "rt_sigqueueinfo", "rt_tgsigqueueinfo"):
                    deny(name)
            if landlock_abi < 9:
                # Older kernels cannot confine pathname socket peers. Preserve socketpair IPC.
                for name in ("connect", "sendmsg", "sendmmsg"):
                    deny(name)
                deny("sendto", _ArgCmp(4, 1, 0, 0))
        result = lib.seccomp_load(ctx)
        if result:
            raise OSError(-result, f"seccomp_load: {os.strerror(-result)}")
    finally:
        lib.seccomp_release(ctx)


def _limits(memory_mb: int, cpu_sec: int) -> None:
    for limit, value in (
        # Native tools can reserve large address ranges without committing RAM.
        (resource.RLIMIT_AS, memory_mb * 2 * 1024 * 1024),
        (resource.RLIMIT_CPU, cpu_sec),
        (resource.RLIMIT_FSIZE, 512 * 1024 * 1024),
        (resource.RLIMIT_CORE, 0),
    ):
        _, hard = resource.getrlimit(limit)
        maximum = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(limit, (maximum, maximum))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ro", action="append", type=Path, default=[])
    parser.add_argument("--rw", action="append", type=Path, default=[])
    parser.add_argument("--cwd", required=True, type=Path)
    parser.add_argument("--memory-mb", type=int, default=2048)
    parser.add_argument("--cpu-sec", type=int, default=120)
    parser.add_argument("--keep-env", action="append", default=[], help=argparse.SUPPRESS)
    parser.add_argument("--bwrap-filters", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--setup-err-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.memory_mb <= 0 or args.cpu_sec <= 0:
        parser.error("a command and positive resource limits are required")
    extra = {key for key in args.keep_env if _safe_extra_env(key)}
    env = {key: os.environ[key] for key in _CHILD_ENV | extra if key in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin")
    env.setdefault("MALLOC_ARENA_MAX", "2")
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("PYTHONSAFEPATH", "1")
    env["SLURM_MEM_PER_NODE"] = f"{args.memory_mb}M"
    env["SLURM_CPUS_PER_TASK"] = "2"
    env["SLURM_CPUS_ON_NODE"] = "2"
    setup_fd = args.setup_err_fd
    try:
        if setup_fd is not None:
            os.set_inheritable(setup_fd, False)
        if any(not _safe_path(path, Path(__file__).resolve().parents[1]) for path in args.ro + args.rw):
            raise PermissionError("sandbox allowlist overlaps protected files")
        if any(path.resolve() in (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm")) for path in args.rw):
            raise PermissionError("sandbox requires trial-specific writable directories")
        os.chdir(args.cwd)
        lib = _seccomp_library()
        _limits(args.memory_mb, args.cpu_sec)
        if args.bwrap_filters:
            _no_new_privs(ct.CDLL(None, use_errno=True))
            abi = None
        else:
            abi = _landlock(args.ro, args.rw)
        _seccomp(lib, abi)
        if setup_fd is not None:
            os.write(setup_fd, b"R")
        os.execvpe(command[0], command, env)
    except OSError as exc:
        if setup_fd is None:
            print(f"{_JAIL_ERROR_PREFIX}{exc}", file=sys.stderr)
        else:
            os.write(setup_fd, b"E" + str(exc).encode(errors="replace")[:4094])
        raise SystemExit(125) from exc


def is_jail_available() -> tuple[bool, str]:
    """Check that the kernel and libseccomp can actually run a jailed process."""
    cmd = [sys.executable, "-I", str(Path(__file__).resolve()), "--cwd", "/"]
    for path in _SYSTEM_RO:
        if path.exists():
            cmd.extend(("--ro", str(path)))
    try:
        result = subprocess.run(
            [*cmd, "--", "/usr/bin/true"], capture_output=True, text=True,
            timeout=5, env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return result.returncode == 0, result.stderr.strip()


if __name__ == "__main__":
    main()
