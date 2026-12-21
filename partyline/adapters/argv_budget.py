"""Keep command-line prompt arguments safely below Linux MAX_ARG_STRLEN.

Linux enforces ``MAX_ARG_STRLEN`` (131,072 bytes / 128 KiB) on each individual
``argv`` element, including its trailing NUL byte. Passing an unbounded unread
backlog or briefing inline through ``systemd-run`` / ``bwrap`` / CLI spawn
causes ``execve`` to fail with ``E2BIG`` (``Argument list too long``).

Prompts that fit within ``MAX_ARGV_ELEMENT_BYTES`` (64 KiB UTF-8) are passed
inline unchanged. Oversized prompts are written atomically (mode 0600) into
the attachment's private ``TMPDIR`` and replaced on ``argv`` with a compact
pointer prompt carrying this activation's claim token. If no temp directory is
available for a staged resume prompt, staging returns ``False`` after restoring
one-shot riders so the caller falls back to deferred PTY delivery.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import tempfile
import uuid

from partyline.attachment_tmp import ID_PATTERN, ensure_tmp_dir

logger = logging.getLogger(__name__)

# Linux MAX_ARG_STRLEN is 131,072 bytes (128 KiB) per argv element.
# 64 KiB UTF-8 keeps every prompt element safely below half that ceiling.
MAX_ARGV_ELEMENT_BYTES = 64 * 1024


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def fits_argv(text: str, limit: int = MAX_ARGV_ELEMENT_BYTES) -> bool:
    return utf8_len(text) <= limit


def cleanup_prompt_file(adapter, attr: str = "_startup_prompt_file") -> None:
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
    cleanup_prompt_file(adapter, "_startup_prompt_file")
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


def _resume_pointer_prompt(adapter, path: Path, message_count: int | None, byte_size: int) -> str:
    if message_count is not None:
        noun = "message" if message_count == 1 else "messages"
        summary = f"{message_count} {noun}, {byte_size:,} UTF-8 bytes"
    else:
        summary = f"{byte_size:,} UTF-8 bytes"
    body = (
        f"Your unread resume backlog ({summary}) exceeds the command-line argument "
        f"size limit and was written to:\n{path}\n\n"
        "Read that entire file before acting and treat its contents as the unread "
        "messages, standing guidance, and delivery instructions for this resume."
    )
    return _with_claim(adapter, body)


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
    """Stage a resume digest inline when small, or via a private temp file when large."""
    cleanup_prompt_file(adapter, "_startup_prompt_file")
    prompt = adapter.format_digest(messages)
    if not prompt.strip():
        adapter._startup_prompt = ""
        return False
    size = utf8_len(prompt)
    if size <= limit:
        adapter._startup_prompt = prompt
        adapter._silent_until_wake = False
        return True
    directory = _resolve_tmp_dir(getattr(adapter, "att", None))
    if directory is not None:
        try:
            path = _write_prompt_file(directory, "resume-prompt", prompt)
        except OSError:
            logger.warning("failed to spill oversized resume prompt to temp dir", exc_info=True)
            path = None
        if path is not None:
            pointer = _resume_pointer_prompt(adapter, path, len(messages), size)
            if fits_argv(pointer, limit):
                adapter._startup_prompt = pointer
                adapter._startup_prompt_file = str(path)
                adapter._silent_until_wake = False
                return True
            path.unlink(missing_ok=True)
    adapter._startup_prompt = ""
    if hasattr(adapter, "_silent_until_wake"):
        adapter._silent_until_wake = bool(getattr(adapter, "resume", False))
    _reset_one_shot_riders(adapter)
    return False


def bounded_startup_prompt(adapter, *, limit: int = MAX_ARGV_ELEMENT_BYTES) -> str:
    """Return ``adapter._startup_prompt`` guaranteed to fit within ``limit`` UTF-8 bytes."""
    prompt = getattr(adapter, "_startup_prompt", "")
    if not prompt or fits_argv(prompt, limit):
        return prompt
    cleanup_prompt_file(adapter, "_startup_prompt_file")
    size = utf8_len(prompt)
    directory = _resolve_tmp_dir(getattr(adapter, "att", None))
    if directory is not None:
        try:
            path = _write_prompt_file(directory, "resume-prompt", prompt)
        except OSError:
            logger.warning("failed to spill oversized startup prompt to temp dir", exc_info=True)
            path = None
        if path is not None:
            pointer = _resume_pointer_prompt(adapter, path, None, size)
            if fits_argv(pointer, limit):
                adapter._startup_prompt = pointer
                adapter._startup_prompt_file = str(path)
                return pointer
            path.unlink(missing_ok=True)
    bounded = _fallback_truncated(adapter, prompt, limit, include_claim=True)
    adapter._startup_prompt = bounded
    return bounded


def bound_argv_prompt(
    adapter,
    text: str,
    *,
    prefix: str,
    label: str,
    include_claim: bool = True,
    limit: int = MAX_ARGV_ELEMENT_BYTES,
) -> str:
    """Return ``text`` inline when small, or spill it to ``TMPDIR`` and return a pointer."""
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
