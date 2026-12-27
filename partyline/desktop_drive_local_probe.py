"""Loopback readiness, HTTP model-identity probing, and stop coordination for local model servers."""

from __future__ import annotations

import asyncio
import os
import signal
from collections import Counter
from contextlib import suppress
from urllib.parse import urlsplit, urlunsplit

import httpx

from .desktop_drive_settings import LOCAL_REALTIME_DEFAULTS


def loopback_target(base_url: str | None) -> tuple[str, int] | None:
    """Return (host, port) if base_url targets loopback, else None."""
    if not base_url:
        return None
    parsed = urlsplit(base_url.strip())
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "::1", "localhost"):
        return None
    return ("127.0.0.1" if host == "localhost" else host), (
        parsed.port or (443 if parsed.scheme in ("https", "wss") else 80)
    )


def _bare_model(model: str) -> str:
    return model.split(":", 1)[1] if ":" in model else model


_TARGET_COUNTS = Counter(
    target for url in LOCAL_REALTIME_DEFAULTS.values() if (target := loopback_target(url)) is not None
)
SHARED_IDENTITY_MODELS = frozenset(
    _bare_model(model)
    for model, url in LOCAL_REALTIME_DEFAULTS.items()
    if (target := loopback_target(url)) is not None and _TARGET_COUNTS[target] > 1
)


def requires_model_identity(model: str, target: tuple[str, int],
                            shared_targets: set[tuple[str, int]] | None = None,
                            entries: dict | None = None) -> bool:
    """Return True when positive /models identity is required before reusing a listener."""
    if _bare_model(model) in SHARED_IDENTITY_MODELS or (
        shared_targets is not None and target in shared_targets
    ):
        return True
    return entries is not None and any(
        other.model != model and (other.host, other.port) == target for other in entries.values()
    )


async def port_ready(host: str, port: int, timeout: float = 0.2) -> bool:
    """Probe whether a loopback TCP port is accepting connections."""
    try:
        async with asyncio.timeout(timeout):
            _reader, writer = await asyncio.open_connection(host, port)
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()
        return True
    except (OSError, TimeoutError):
        return False


def models_url(base_url: str | None) -> str | None:
    """Return the OpenAI-compatible sibling /models URL matching chat_completions_url."""
    if not base_url:
        return None
    parsed = urlsplit(base_url.strip())
    scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme.lower(), parsed.scheme.lower())
    if scheme not in ("http", "https") or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/")
    if not path:
        path = "/v1/models"
    elif path.endswith("/chat/completions"):
        path = path.removesuffix("/chat/completions") + "/models"
    elif not path.endswith("/models"):
        path += "/models"
    return urlunsplit((scheme, parsed.netloc, path, "", ""))


async def probe_served_models(base_url: str | None, timeout: float = 0.5) -> tuple[str, ...] | None:
    """Probe /v1/models on a loopback server; return None when non-HTTP or unparseable."""
    url = models_url(base_url)
    if url is None:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.get(url)
        if response.status_code != 200:
            return None
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return None
    return tuple(item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str))


def served_model_matches(model: str, served: tuple[str, ...] | None) -> bool | None:
    """Return True if served lists model, False on definite mismatch, or None if unknown."""
    if served is None:
        return None
    bare = _bare_model(model)
    if bare == "local":
        return True
    target = bare.casefold()
    return any(item.casefold() == target for item in served)


def other_live_on_target(entries: dict, model: str, target: tuple[str, int]) -> bool:
    """Return True if another supervisor-managed entry holds a live or stopping process on target."""
    return any(
        other.model != model and (other.host, other.port) == target and (
            (other.proc is not None and other.proc.returncode is None)
            or (other.stop_task is not None and not other.stop_task.done())
            or (other.start_task is not None and not other.start_task.done())
        )
        for other in entries.values()
    )


def prepare_target_stops(entries: dict, model: str, target: tuple[str, int], *,
                         stop_entry, conflict_exc, evict: bool = True) -> list[asyncio.Task]:
    """Return active stop tasks on target, optionally scheduling stops for idle incompatible entries."""
    wait_stops: list[asyncio.Task] = []
    for other in entries.values():
        if other.model == model or (other.host, other.port) != target:
            continue
        if other.stop_task is not None and not other.stop_task.done():
            wait_stops.append(other.stop_task)
            continue
        if other.proc and other.proc.returncode is not None:
            other.proc = None
        if not evict:
            continue
        if (other.start_task and not other.start_task.done()) or (other.proc and other.leases > 0):
            raise conflict_exc("Another local model is currently using this port.")
        if other.proc is not None:
            if other.idle_timer is not None:
                other.idle_timer.cancel()
                other.idle_timer = None
            task = other.stop_task = asyncio.create_task(stop_entry(other))
            wait_stops.append(task)
    return wait_stops


def live_other_on_target(entries: dict, model: str, target: tuple[str, int]):
    """Return another managed entry with a live process on target, or None."""
    for other in entries.values():
        if other.model == model or (other.host, other.port) != target:
            continue
        if other.proc and other.proc.returncode is not None:
            other.proc = None
        if other.proc is not None:
            return other
    return None


def signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    """Send sig to a subprocess's process group when supported."""
    if proc.pid is not None:
        with suppress(ProcessLookupError, OSError):
            if hasattr(os, "killpg"):
                os.killpg(os.getpgid(proc.pid), sig)
            else:
                proc.terminate() if sig == signal.SIGTERM else proc.kill()


async def terminate_proc(proc: asyncio.subprocess.Process, stop_grace_s: float) -> None:
    """Terminate proc gracefully, escalating to SIGKILL after stop_grace_s."""
    if proc.returncode is not None:
        return
    signal_group(proc, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), stop_grace_s)
    except TimeoutError:
        signal_group(proc, signal.SIGKILL)
        with suppress(Exception):
            await asyncio.wait_for(proc.wait(), 2.0)


def shared_targets_map(targets: dict[str, str | None]) -> set[tuple[str, int]]:
    """Return loopback (host, port) targets referenced by more than one compatible model."""
    counts = Counter(
        t for m, u in targets.items()
        if m.startswith("openai-compatible:") and (t := loopback_target(u)) is not None)
    return {t for t, n in counts.items() if n > 1}


async def probe_external_state(model: str, base_url: str, target: tuple[str, int],
                               shared: set[tuple[str, int]], probed: dict) -> bool:
    """Return True if an external listener at target is verified ready for model."""
    if not requires_model_identity(model, target, shared):
        return True
    if target not in probed:
        probed[target] = await probe_served_models(base_url, timeout=0.3)
    return served_model_matches(model, probed[target]) is True


def ensure_identity_ok(matched: bool | None, need_id: bool, conflict_exc) -> None:
    """Raise conflict_exc when served model identity mismatches or is missing on a shared preset."""
    if matched is False:
        raise conflict_exc("Another local model is already running on this port.")
    if need_id and matched is not True:
        raise conflict_exc("Could not verify local model identity on this port.")


async def spawn_local_proc(argv: list[str], target: tuple[str, int], *, entry, set_state, log,
                           on_status, conflict_exc) -> float:
    """Spawn argv for target, update entry, and return the monotonic start timestamp."""
    entry.host, entry.port, entry.external = target[0], target[1], False
    entry.leases += 1
    set_state(entry, "loading", "Loading speech model…")
    if on_status is not None:
        with suppress(Exception):
            await on_status("Loading speech model…")
    env = {**os.environ, "HOST": target[0], "PORT": str(target[1])}
    try:
        entry.proc = await asyncio.create_subprocess_exec(
            *argv, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
    except OSError as exc:
        entry.leases = max(0, entry.leases - 1)
        set_state(entry, "error", "Could not launch local speech model")
        log("error", entry.model, target, error_type=type(exc).__name__)
        raise conflict_exc("Could not start local speech model.") from exc
    log("spawn", entry.model, target)
    return asyncio.get_running_loop().time()
