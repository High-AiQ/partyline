"""Model failures on the line: structured assistant-row errors and provider-log errors.

A model call that fails can store ``error`` on its assistant row and no text
part at all; without this the line only ever saw silence. A user abort or
interruption is the person's own doing, so it is never reported as a failure.

Provider text can carry credentials, so only ``safe_cause``'s fixed failure
class ever leaves the adapter, whichever source reported it. Both sources
share one per-turn record of what was already announced.
"""

from partyline.adapters.bundled.opencode.provider_log import safe_cause

# Known names of a person stopping the turn: exact, so ConnectionAbortedError still alerts.
_USER_ABORTS = frozenset(("messageabortederror", "aborterror", "abortederror",
                          "aborted", "interrupted", "step interrupted"))


def _is_abort(token: object) -> bool:
    return isinstance(token, str) and token.strip(" .!").lower() in _USER_ABORTS


def error_cause(data: dict) -> str | None:
    """The redacted failure class of a non-abort structured error, else None."""
    error = data.get("error")
    if isinstance(error, dict):
        inner = error.get("data") if isinstance(error.get("data"), dict) else {}
        labels = (error.get("name"), error.get("type"), inner.get("name"), inner.get("type"))
        if any(_is_abort(label) for label in labels):
            return None
        candidates = (inner.get("message"), error.get("message"), *labels)
        error = next((s for s in candidates if isinstance(s, str) and s.strip()), None)
    if not isinstance(error, str) or not error.strip() or _is_abort(error):
        return None
    return safe_cause(error)


async def announce(adapter, cause: str, fresh: bool, noun: str) -> None:
    """Report one failure class once per turn, however many sources saw it.

    Only a notice actually given suppresses a later one: a log repeat says an
    earlier turn was already told, not that this one was.
    """
    fresh = fresh and cause not in adapter._failure_causes
    if fresh:
        adapter._failure_causes.add(cause)
    adapter.provider_failed = True
    if noted := adapter.att.get("on_provider_error"):
        await noted(cause, fresh)
    elif fresh:
        await adapter.post("system", "system", f"⚠ @{adapter.att['name']}: {noun} — {cause}")
