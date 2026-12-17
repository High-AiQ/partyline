"""Redacted provider-error classification for Antigravity (`agy`) transcripts.

`agy` writes provider failures as ``SYSTEM``/``ERROR_MESSAGE`` records carrying
an ``error`` string (or ``content``). Raw vendor text can include account,
subscription, or quota details, so only fixed failure classes surface on the
line — the same allowlist discipline used by OpenCode v2's provider log.
"""

from __future__ import annotations

from partyline.adapters.bundled.antigravity import interrupt as interrupts

_CAUSES = (
    (("suspend",), "account suspended [details redacted]"),
    (
        ("api key", "unauthorized", "authentication", "invalid key", "unauthenticated", "401"),
        "authentication failed [details redacted]",
    ),
    (
        ("unknown model", "model not found", "does not exist", "not recognized as a known model"),
        "unknown model [details redacted]",
    ),
    (
        ("quota", "rate limit", "resource_exhausted", "429", "usage limit"),
        "quota or rate limit exceeded [details redacted]",
    ),
    (
        ("billing", "credit", "spending limit", "payment"),
        "billing refused [details redacted]",
    ),
)


_FALLBACK = "provider request failed [details redacted]"


def safe_cause(cause: str) -> str:
    """Map raw provider error text to a fixed redacted failure class."""
    first = cause.splitlines()[0].lower() if cause else ""
    for words, label in _CAUSES:
        if any(word in first for word in words):
            return label
    return _FALLBACK


def provider_error(record: object) -> str | None:
    """Return a redacted failure class for a non-interrupt ERROR_MESSAGE step."""
    if not isinstance(record, dict):
        return None
    if record.get("source") != "SYSTEM" or record.get("type") != "ERROR_MESSAGE":
        return None
    if interrupts.is_interrupt_record(record):
        return None
    raw = record.get("error") or record.get("content") or ""
    if not isinstance(raw, str) or not raw.strip():
        return None
    normalized = raw.strip().lower()
    if normalized.startswith("error:"):
        normalized = normalized[len("error:"):].lstrip()
    if normalized.startswith(("model output error:",
                              "model output must contain either output text or tool calls")):
        return None
    cause = safe_cause(raw)
    if (cause == _FALLBACK and normalized.startswith("api error (attempt 1):")
            and "transport error" in normalized):
        return None
    return cause


async def handle_provider_error(adapter, cause: str) -> bool:
    """Record a redacted provider error and notify once per class; return whether a turn closed."""
    adapter.provider_failed = True
    fresh = cause not in adapter._seen_provider_errors
    adapter._seen_provider_errors.add(cause)
    if noted := adapter.att.get("on_provider_error"):
        await noted(cause, fresh)
    elif fresh:
        await adapter.post(
            "system", "system",
            f"⚠ @{adapter.att['name']}: model provider error — {cause}",
        )
    if not adapter._turn_open:
        return False
    adapter._background_tasks.clear()
    adapter._turn_open = False
    adapter._schedule_settle()
    return True
