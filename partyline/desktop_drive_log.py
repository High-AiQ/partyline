"""Privacy-safe structured diagnostic logging for Desktop Drive."""

import logging
import time

logger = logging.getLogger(__name__)


def session_tag(session_id: str | None) -> str:
    """Return a short non-sensitive session prefix for log correlation."""
    cleaned = (session_id or "").strip()
    return cleaned[:8] if cleaned else "-"


def text_stats(text: str | None) -> tuple[int, int]:
    """Return (char_count, word_count) without exposing raw speech or text."""
    cleaned = (text or "").strip()
    return len(cleaned), (len(cleaned.split()) if cleaned else 0)


def elapsed_ms(started: float) -> int:
    """Return elapsed monotonic milliseconds rounded to an integer."""
    return max(0, round((time.monotonic() - started) * 1000))


def error_meta(exc: BaseException) -> tuple[str, int | None]:
    """Extract exception class name and optional HTTP status without message text."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is None:
        raw_status = getattr(exc, "status_code", None)
        status = raw_status if isinstance(raw_status, int) else None
    return type(exc).__name__, status


def _safe_token(value: str) -> str:
    token = "_".join(value.replace("\r", " ").replace("\n", " ").split())
    return (token[:64] or "-") if token else "-"


def _format_fields(**fields: object) -> str:
    parts = []
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, bool):
            formatted = "true" if value else "false"
        elif isinstance(value, float):
            formatted = f"{value:.2f}"
        elif isinstance(value, int):
            formatted = str(value)
        else:
            formatted = _safe_token(str(value))
        parts.append(f"{key}={formatted}")
    return " ".join(parts)


def _emit(prefix: str, level: int | None, error_type: str | None, status_code: int | None,
          exc: BaseException | None, **fields: object) -> None:
    if exc is not None:
        exc_type, exc_status = error_meta(exc)
        error_type = error_type or exc_type
        status_code = exc_status if status_code is None else status_code
    chosen = (logging.WARNING if error_type else logging.INFO) if level is None else level
    logger.log(chosen, "%s %s", prefix,
               _format_fields(**fields, error_type=error_type, status_code=status_code))


def log_stt(
    *, event: str, provider: str | None = None, model: str | None = None,
    reason: str | None = None, server_eot: bool | None = None, dead_air: bool | None = None,
    audio_s: float | None = None, chars: int | None = None, words: int | None = None,
    proactive: bool | None = None, error_type: str | None = None, status_code: int | None = None,
    exc: BaseException | None = None, level: int | None = None,
) -> None:
    """Log one privacy-safe Realtime STT lifecycle line."""
    _emit("desktop_drive_stt", level, error_type, status_code, exc,
          event=event, provider=provider, model=model, reason=reason,
          server_eot=server_eot, dead_air=dead_air, audio_s=audio_s,
          chars=chars, words=words, proactive=proactive)


def log_gate(
    *, event: str, session: str | None = None, model: str | None = None,
    chars: int | None = None, words: int | None = None, addressed: bool | None = None,
    barge_in: bool | None = None, awaiting_input: bool | None = None, ms: int | None = None,
    reason: str | None = None, error_type: str | None = None, status_code: int | None = None,
    exc: BaseException | None = None, level: int | None = None,
) -> None:
    """Log one privacy-safe audio bridge / hands-free gate line."""
    _emit("desktop_drive_gate", level, error_type, status_code, exc,
          event=event, session=session, model=model, chars=chars, words=words,
          addressed=addressed, barge_in=barge_in, awaiting_input=awaiting_input,
          ms=ms, reason=reason)


def log_decision(
    *, event: str, model: str | None = None, addressed: bool | None = None,
    step_done: bool | None = None, replan: bool | None = None, conf: float | None = None,
    ms: int | None = None, fallback: bool | None = None, error_type: str | None = None,
    status_code: int | None = None, exc: BaseException | None = None, level: int | None = None,
) -> None:
    """Log one privacy-safe decision outcome line."""
    _emit("desktop_drive_decision", level, error_type, status_code, exc,
          event=event, model=model, addressed=addressed, step_done=step_done,
          replan=replan, conf=conf, ms=ms, fallback=fallback)


def log_realtime(
    *, event: str, model: str | None = None, target: str | None = None,
    ms: int | None = None, external: bool | None = None, error_type: str | None = None,
    exc: BaseException | None = None, level: int | None = None,
) -> None:
    """Log one privacy-safe local realtime supervisor lifecycle line."""
    _emit("desktop_drive_realtime", level, error_type, None, exc,
          event=event, model=model, target=target, ms=ms, external=external)
