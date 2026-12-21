"""Keep command-line prompt arguments safely below Linux execve limits.

Linux enforces ``MAX_ARG_STRLEN`` (131,072 bytes / 128 KiB) on each individual
``argv`` element and ``ARG_MAX`` across the combined ``argv`` + ``envp`` block.
Passing an unbounded unread backlog, briefing, or saved command through
``systemd-run`` / ``bwrap`` / CLI spawn fails ``execve`` with ``E2BIG``.

- **Resumed backlogs**: staged inline on ``argv`` only when the full digest fits
  within ``MAX_ARGV_ELEMENT_BYTES`` (64 KiB UTF-8). Oversized backlogs are
  never replaced by a pointer-only prompt that could earn delivery credit
  without payload evidence; instead, staging resets one-shot riders and returns
  ``False`` so deferred PTY continuation pastes the real payload and credits
  message IDs only on structured transcript proof.
- **Fresh joining/system briefings** (no unread cursor to credit): passed
  inline when ``<= 64 KiB``, or spilled atomically (mode 0600) to the
  attachment's private ``TMPDIR`` with a compact claim-bearing pointer (falling
  back to UTF-8-safe truncation if no temp dir is writable).
- **Hard argv validation**: ``validate_argv`` enforces both the per-element
  (64 KiB) and aggregate (128 KiB) ceilings at ``_bwrap_argv``, ``launch_argv``,
  and ``scope_argv`` so saved commands or bind-heavy launches never reach
  ``execve`` oversized.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import tempfile
import uuid

from partyline.argv_limits import (
    ArgvTooLargeError,
    MAX_ARGV_ELEMENT_BYTES,
    MAX_ARGV_TOTAL_BYTES,
    SCOPE_ARGV_HEADROOM_BYTES,
    argv_total_bytes,
    argv_within_budget,
    fits_argv,
    utf8_len,
    validate_argv,
)
from partyline.attachment_tmp import ID_PATTERN, ensure_tmp_dir

logger = logging.getLogger(__name__)

__all__ = [
    "ArgvTooLargeError",
    "MAX_ARGV_ELEMENT_BYTES",
    "MAX_ARGV_TOTAL_BYTES",
    "SCOPE_ARGV_HEADROOM_BYTES",
    "argv_total_bytes",
    "argv_within_budget",
    "bound_argv_prompt",
    "bounded_startup_prompt",
    "cleanup_prompt_file",
    "cleanup_prompt_files",
    "demote_staged_startup_prompt",
    "fits_argv",
    "stage_resume_prompt",
    "utf8_len",
    "validate_argv",
    "wait_ready_or_event",
]


def cleanup_prompt_file(adapter, attr: str = "_briefing_prompt_file") -> None:
    """Remove a tracked spilled prompt file if present."""
    path = getattr(adapter, attr, None)
    if path:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass
    if hasattr(adapter, attr):
        setattr(adapter, attr, None)


def cleanup_prompt_files(adapter) -> None:
    """Remove any spilled prompt files owned by this adapter activation."""
    cleanup_prompt_file(adapter, "_briefing_prompt_file")


def _resolve_tmp_dir(att: dict | None) -> Path | None:
    if not isinstance(att, dict):
        return None
    raw = att.get("tmp_dir")
    if isinstance(raw, str) and raw.strip():
        path = Path(raw)
        if path.is_dir() and not path.is_symlink():
            return path
    ident = str(att.get("id") or "")
    if ident and ID_PATTERN.fullmatch(ident):
        try:
            ensured = ensure_tmp_dir(att)
        except OSError:
            return None
        att["tmp_dir"] = ensured
        return Path(ensured)
    return None


def _write_prompt_file(directory: Path, prefix: str, content: str) -> Path:
    target = directory / f"{prefix}-{uuid.uuid4().hex[:12]}.txt"
    fd, scratch = tempfile.mkstemp(dir=directory, prefix=f".{prefix}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(scratch, target)
    finally:
        if os.path.exists(scratch):
            try:
                os.unlink(scratch)
            except OSError:
                pass
    return target


def _with_claim(adapter, text: str) -> str:
    fn = getattr(adapter, "_with_claim", None)
    return fn(text) if callable(fn) else text


def _reset_one_shot_riders(adapter) -> None:
    att = getattr(adapter, "att", None)
    if not isinstance(att, dict):
        return
    rider = att.get("digest_rider")
    if callable(reset := getattr(rider, "reset_one_shot", None)):
        reset()


def _briefing_pointer_prompt(
    adapter, path: Path, label: str, byte_size: int, *, include_claim: bool
) -> str:
    body = (
        f"Your {label} ({byte_size:,} UTF-8 bytes) exceeds the command-line argument "
        f"size limit and was written to:\n{path}\n\n"
        f"Read that entire file before acting and treat its contents as your {label}."
    )
    return _with_claim(adapter, body) if include_claim else body


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _fallback_truncated(adapter, text: str, limit: int, *, include_claim: bool) -> str:
    claim = ""
    if include_claim:
        pastes = getattr(adapter, "pastes_claim", None)
        if callable(pastes) and pastes() and not getattr(adapter, "_claim_proven", False):
            token = getattr(adapter, "_claim_token", "")
            if token:
                claim = f"\n\n{token}"
    note = "\n\n[partyline: prompt truncated to stay within command-line argument limits]"
    trailer = note + claim
    budget = limit - utf8_len(trailer)
    if budget <= 0:
        return _truncate_utf8(trailer.lstrip(), limit)
    return _truncate_utf8(text, budget) + trailer


def stage_resume_prompt(
    adapter,
    messages: list[dict],
    *,
    limit: int = MAX_ARGV_ELEMENT_BYTES,
) -> bool:
    """Stage a resume digest inline only when its full payload fits within ``limit``."""
    prompt = adapter.format_digest(messages)
    if not prompt.strip():
        adapter._startup_prompt = ""
        return False
    if utf8_len(prompt) <= limit:
        adapter._startup_prompt = prompt
        adapter._silent_until_wake = False
        return True
    adapter._startup_prompt = ""
    if hasattr(adapter, "_silent_until_wake"):
        adapter._silent_until_wake = bool(getattr(adapter, "resume", False))
    _reset_one_shot_riders(adapter)
    return False


def demote_staged_startup_prompt(adapter) -> bool:
    """Drop an inline staged prompt back to deferred PTY continuation when argv overflows."""
    if not getattr(adapter, "_startup_prompt", ""):
        return False
    adapter._startup_prompt = ""
    if hasattr(adapter, "_silent_until_wake"):
        adapter._silent_until_wake = bool(getattr(adapter, "resume", False))
    _reset_one_shot_riders(adapter)
    if callable(on_demoted := getattr(adapter, "_on_startup_prompt_demoted", None)):
        on_demoted()
    return True


def bounded_startup_prompt(adapter, *, limit: int = MAX_ARGV_ELEMENT_BYTES) -> str:
    """Return ``adapter._startup_prompt`` only when its full payload fits within ``limit``."""
    prompt = getattr(adapter, "_startup_prompt", "")
    if not prompt:
        return ""
    if fits_argv(prompt, limit):
        return prompt
    adapter._startup_prompt = ""
    if hasattr(adapter, "_silent_until_wake"):
        adapter._silent_until_wake = bool(getattr(adapter, "resume", False))
    return ""


def bound_argv_prompt(
    adapter,
    text: str,
    *,
    prefix: str,
    label: str,
    include_claim: bool = True,
    limit: int = MAX_ARGV_ELEMENT_BYTES,
) -> str:
    """Return a fresh briefing inline when small, or spill to ``TMPDIR`` with a pointer."""
    if not text or fits_argv(text, limit):
        cleanup_prompt_file(adapter, "_briefing_prompt_file")
        return text
    cleanup_prompt_file(adapter, "_briefing_prompt_file")
    size = utf8_len(text)
    directory = _resolve_tmp_dir(getattr(adapter, "att", None))
    if directory is not None:
        try:
            path = _write_prompt_file(directory, prefix, text)
        except OSError:
            logger.warning("failed to spill oversized %s to temp dir", label, exc_info=True)
            path = None
        if path is not None:
            pointer = _briefing_pointer_prompt(
                adapter, path, label, size, include_claim=include_claim
            )
            if fits_argv(pointer, limit):
                adapter._briefing_prompt_file = str(path)
                return pointer
            path.unlink(missing_ok=True)
    return _fallback_truncated(adapter, text, limit, include_claim=include_claim)


async def wait_ready_or_event(adapter, event: asyncio.Event) -> bool:
    """Wait until ``adapter`` is transcript-ready or ``event`` signals TUI boot."""
    if adapter._ready.is_set():
        return adapter._ready_result is True
    ready_task = asyncio.create_task(adapter._ready.wait())
    boot_task = asyncio.create_task(event.wait())
    try:
        done, pending = await asyncio.wait(
            {ready_task, boot_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if ready_task in done:
            return adapter._ready_result is True
        return not getattr(adapter, "_stopping", False) and adapter.alive()
    finally:
        for task in (ready_task, boot_task):
            if not task.done():
                task.cancel()
