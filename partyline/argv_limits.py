"""Per-element and aggregate execve argv byte limits (stdlib-only, cycle-free)."""

from __future__ import annotations

import os

# Linux MAX_ARG_STRLEN is 131,072 bytes (128 KiB) per argv element.
# 64 KiB per element and 128 KiB aggregate stay well below MAX_ARG_STRLEN and
# ARG_MAX across Linux and macOS, leaving room for environment variables.
MAX_ARGV_ELEMENT_BYTES = 64 * 1024
MAX_ARGV_TOTAL_BYTES = 128 * 1024
SCOPE_ARGV_HEADROOM_BYTES = 2 * 1024


class ArgvTooLargeError(ValueError):
    """An execve argv violates the per-element or aggregate byte budget."""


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
