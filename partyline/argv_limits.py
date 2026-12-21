"""Per-element and aggregate execve argv + envp byte limits (stdlib-only, cycle-free)."""

from __future__ import annotations

from collections.abc import Mapping
import os

# Linux MAX_ARG_STRLEN is 131,072 bytes (128 KiB) per single argv or envp entry.
# 64 KiB per entry, 128 KiB aggregate argv, and 192 KiB combined argv + envp
# stay safely below Linux MAX_ARG_STRLEN and Linux/macOS ARG_MAX.
MAX_ARGV_ELEMENT_BYTES = 64 * 1024
MAX_ARGV_TOTAL_BYTES = 128 * 1024
MAX_EXECVE_TOTAL_BYTES = 192 * 1024
SCOPE_ARGV_HEADROOM_BYTES = 2 * 1024
POINTER_SIZE_BYTES = 8
EXECVE_STACK_SAFETY_MARGIN = 8 * 1024


class ArgvTooLargeError(ValueError):
    """An execve argv or envp violates the per-element or aggregate byte budget."""


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _arg_bytes(arg) -> int:
    if arg is None:
        return 0
    if isinstance(arg, str):
        return len(arg.encode("utf-8"))
    if isinstance(arg, bytes):
        return len(arg)
    return len(os.fsencode(arg))


def argv_total_bytes(argv: list[str]) -> int:
    """Total UTF-8 bytes of all argv strings including trailing NUL bytes."""
    return sum(_arg_bytes(arg) + 1 for arg in argv)


def env_total_bytes(env: Mapping[str, str] | None) -> int:
    """Total UTF-8 bytes of all ``KEY=VALUE\\0`` entries in ``env``."""
    if not env:
        return 0
    return sum(_arg_bytes(k) + 1 + _arg_bytes(v) + 1 for k, v in env.items())


def execve_total_bytes(argv: list[str], env: Mapping[str, str] | None = None) -> int:
    """Combined ``argv`` + ``envp`` byte footprint including pointer tables."""
    env_count = len(env) if env else 0
    return (
        argv_total_bytes(argv)
        + env_total_bytes(env)
        + (len(argv) + env_count + 2) * POINTER_SIZE_BYTES
    )


def effective_execve_total_limit(default: int = MAX_EXECVE_TOTAL_BYTES) -> int:
    """Clamp the combined ``argv`` + ``envp`` ceiling to live ``RLIMIT_STACK / 4`` when finite."""
    try:
        import resource
    except ImportError:  # pragma: no cover - Windows
        return default
    rlimit_stack = getattr(resource, "RLIMIT_STACK", None)
    getrlimit = getattr(resource, "getrlimit", None)
    if rlimit_stack is None or not callable(getrlimit):
        return default
    try:
        soft, _hard = getrlimit(rlimit_stack)
    except (OSError, ValueError, TypeError):
        return default
    rlim_infinity = getattr(resource, "RLIM_INFINITY", -1)
    if soft in (rlim_infinity, -1) or soft <= 0:
        return default
    kernel_budget = max(128 * 1024, soft // 4) - EXECVE_STACK_SAFETY_MARGIN
    return min(default, max(32 * 1024, kernel_budget))


def fits_argv(text: str, limit: int = MAX_ARGV_ELEMENT_BYTES) -> bool:
    return utf8_len(text) <= limit


def argv_within_budget(
    argv: list[str],
    *,
    element_limit: int = MAX_ARGV_ELEMENT_BYTES,
    total_limit: int = MAX_ARGV_TOTAL_BYTES,
) -> bool:
    total = 0
    for arg in argv:
        size = _arg_bytes(arg)
        if size > element_limit:
            return False
        total += size + 1
    return total <= total_limit


def validate_argv(
    argv: list[str],
    *,
    element_limit: int = MAX_ARGV_ELEMENT_BYTES,
    total_limit: int = MAX_ARGV_TOTAL_BYTES,
) -> list[str]:
    """Ensure every element and the aggregate byte count stay within safe execve bounds."""
    total = 0
    for index, arg in enumerate(argv):
        size = _arg_bytes(arg)
        if size > element_limit:
            raise ArgvTooLargeError(
                f"argv element {index} is {size:,} UTF-8 bytes "
                f"(limit {element_limit:,} bytes)"
            )
        total += size + 1
    if total > total_limit:
        raise ArgvTooLargeError(
            f"total argv size is {total:,} bytes (limit {total_limit:,} bytes)"
        )
    return argv


def validate_spawn(
    argv: list[str],
    env: Mapping[str, str] | None = None,
    *,
    element_limit: int = MAX_ARGV_ELEMENT_BYTES,
    argv_total_limit: int = MAX_ARGV_TOTAL_BYTES,
    execve_total_limit: int | None = None,
) -> tuple[list[str], Mapping[str, str] | None]:
    """Validate actual ``execve`` spawn data (``argv`` + ``envp``) before ``Popen``."""
    if None in argv:
        index = argv.index(None)
        prev = argv[index - 1] if index > 0 else None
        raise ValueError(f"spawn argv element {index} is None (after {prev!r})")
    validate_argv(argv, element_limit=element_limit, total_limit=argv_total_limit)
    if env:
        for key, value in env.items():
            entry_bytes = _arg_bytes(key) + 1 + _arg_bytes(value)
            if entry_bytes > element_limit:
                raise ArgvTooLargeError(
                    f"env entry {key!r} is {entry_bytes:,} UTF-8 bytes "
                    f"(limit {element_limit:,} bytes)"
                )
    limit = effective_execve_total_limit() if execve_total_limit is None else execve_total_limit
    combined = execve_total_bytes(argv, env)
    if combined > limit:
        raise ArgvTooLargeError(
            f"total execve argv+env size is {combined:,} bytes (limit {limit:,} bytes)"
        )
    return argv, env
