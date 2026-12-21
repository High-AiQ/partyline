"""On-demand process supervisor for local loopback OpenAI-compatible Realtime STT models."""

import asyncio
import json
import os
import shlex
import signal
import time
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

from .desktop_drive_log import elapsed_ms, log_realtime
from .desktop_drive_realtime_stt import RealtimeSTTError

IDLE_STOP_S = 30.0
STARTUP_TIMEOUT_S = 120.0
STOP_GRACE_S = 5.0
LAUNCHER_ENV_MAP = "PARTYLINE_REALTIME_STT_LAUNCHERS"
MODEL_ENV_VARS = {
    "mistralai/Voxtral-Mini-4B-Realtime-2602": "PARTYLINE_VOXTRAL_REALTIME_CMD",
    "nvidia/nemotron-speech-streaming-en-0.6b": "PARTYLINE_NEMOTRON_REALTIME_CMD",
}
DEFAULT_LAUNCHER_PATHS = {
    "mistralai/Voxtral-Mini-4B-Realtime-2602": "/mnt/ai/run-voxtral-realtime.sh",
    "nvidia/nemotron-speech-streaming-en-0.6b": "/mnt/ai/run-nemotron-realtime.sh",
}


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


def _parse_cmd(raw) -> list[str] | None:
    if isinstance(raw, str) and raw.strip():
        return shlex.split(raw)
    if isinstance(raw, list) and raw and all(isinstance(item, str) and item for item in raw):
        return list(raw)
    return None


def resolve_launcher(model: str) -> list[str] | None:
    """Resolve an optional local launcher command for a compatible realtime STT model."""
    bare = model.split(":", 1)[1] if ":" in model else model
    if raw_map := os.getenv(LAUNCHER_ENV_MAP):
        with suppress(ValueError, TypeError):
            mapping = json.loads(raw_map)
            if isinstance(mapping, dict):
                for key in (bare, f"openai-compatible:{bare}"):
                    if cmd := _parse_cmd(mapping.get(key)):
                        return cmd
    if env_name := MODEL_ENV_VARS.get(bare):
        if cmd := _parse_cmd(os.getenv(env_name)):
            return cmd
    path = DEFAULT_LAUNCHER_PATHS.get(bare)
    return [path] if path and os.path.isfile(path) and os.access(path, os.X_OK) else None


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


@dataclass
class _Entry:
    model: str
    host: str = "127.0.0.1"
    port: int = 0
    state: str = "not_loaded"
    detail: str | None = None
    proc: asyncio.subprocess.Process | None = None
    external: bool = False
    leases: int = 0
    idle_timer: asyncio.TimerHandle | None = None
    start_task: asyncio.Task | None = None
    stop_task: asyncio.Task | None = None

    def view(self) -> dict[str, str | None]:
        return {"state": self.state, "detail": self.detail}


class LocalRealtimeSupervisor:
    """Spawns local realtime STT servers on demand and unloads them when idle."""

    def __init__(self, *, on_change=None, idle_stop_s: float = IDLE_STOP_S,
                 startup_timeout_s: float = STARTUP_TIMEOUT_S, stop_grace_s: float = STOP_GRACE_S):
        self.on_change, self.idle_stop_s = on_change, idle_stop_s
        self.startup_timeout_s, self.stop_grace_s = startup_timeout_s, stop_grace_s
        self._entries: dict[str, _Entry] = {}
        self._lock = asyncio.Lock()

    def _log(self, event: str, model: str, target: tuple[str, int], **kw) -> None:
        log_realtime(event=event, model=model, target=f"{target[0]}:{target[1]}", **kw)

    def _emit(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def _set_state(self, entry: _Entry, state: str, detail: str | None = None) -> None:
        if entry.state != state or entry.detail != detail:
            entry.state, entry.detail = state, detail
            self._emit()

    def states(self) -> dict[str, dict[str, str | None]]:
        return {model: entry.view() for model, entry in self._entries.items()}

    def state_for(self, model: str) -> dict[str, str | None] | None:
        if not model.startswith("openai-compatible:"):
            return None
        entry = self._entries.get(model)
        return entry.view() if entry else {"state": "not_loaded", "detail": None}

    async def refresh_states(self, targets: dict[str, str | None]) -> dict[str, dict[str, str | None]]:
        result: dict[str, dict[str, str | None]] = {}
        for model, base_url in targets.items():
            if not model.startswith("openai-compatible:"):
                continue
            entry = self._entries.setdefault(model, _Entry(model=model))
            if (entry.start_task and not entry.start_task.done()) or (
                    entry.proc and entry.proc.returncode is None):
                result[model] = entry.view()
                continue
            entry.proc = None
            if target := loopback_target(base_url):
                entry.host, entry.port = target
                if await port_ready(*target, timeout=0.1):
                    entry.external = True
                    self._set_state(entry, "loaded", None)
                elif entry.state != "error":
                    entry.external = False
                    self._set_state(entry, "not_loaded", None)
            result[model] = entry.view()
        return result

    async def acquire(self, model: str, base_url: str | None, *, on_status=None) -> str | None:
        target = loopback_target(base_url) if model.startswith("openai-compatible:") else None
        if target is None:
            return None
        wait_task = None
        async with self._lock:
            entry = self._entries.setdefault(model, _Entry(model=model))
            if entry.idle_timer:
                entry.idle_timer.cancel()
                entry.idle_timer = None
            if entry.proc and entry.proc.returncode is not None:
                entry.proc = None
            if entry.proc and (entry.host, entry.port) == target:
                entry.leases += 1
                if entry.start_task and not entry.start_task.done():
                    wait_task = entry.start_task
                elif entry.state == "loaded":
                    return model
            else:
                if await port_ready(*target):
                    entry.host, entry.port, entry.external = target[0], target[1], True
                    entry.leases += 1
                    self._set_state(entry, "loaded", None)
                    self._log("ready", model, target, external=True)
                    return model
                if not (argv := resolve_launcher(model)):
                    return None
                entry.host, entry.port, entry.external = target[0], target[1], False
                entry.leases += 1
                self._set_state(entry, "loading", "Loading speech model…")
                if on_status is not None:
                    with suppress(Exception):
                        await on_status("Loading speech model…")
                env = {**os.environ, "HOST": target[0], "PORT": str(target[1])}
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *argv, env=env, stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                        start_new_session=True)
                except OSError as exc:
                    entry.leases = max(0, entry.leases - 1)
                    self._set_state(entry, "error", "Could not launch local speech model")
                    self._log("error", model, target, error_type=type(exc).__name__)
                    raise RealtimeSTTError("Could not start local speech model.") from exc
                started = time.monotonic()
                self._log("spawn", model, target)
                entry.proc = proc
                wait_task = entry.start_task = asyncio.create_task(
                    self._wait_ready(entry, proc, target, started))
        if wait_task is not None:
            try:
                await asyncio.shield(wait_task)
            except BaseException:
                await self.release(model)
                raise
        return model

    async def _wait_ready(self, entry: _Entry, proc: asyncio.subprocess.Process,
                          target: tuple[str, int], started: float) -> None:
        delay = 0.05
        try:
            async with asyncio.timeout(self.startup_timeout_s):
                while True:
                    if proc.returncode is not None:
                        entry.proc = None
                        self._set_state(entry, "error", "Local speech model exited before becoming ready")
                        self._log("error", entry.model, target, ms=elapsed_ms(started),
                                  error_type="ProcessExited")
                        raise RealtimeSTTError("Local speech model exited before becoming ready.")
                    if await port_ready(*target):
                        self._set_state(entry, "loaded", None)
                        self._log("ready", entry.model, target, ms=elapsed_ms(started), external=False)
                        return
                    # no-poll (e): bounded backoff waiting for newly spawned local speech server socket
                    await asyncio.sleep(delay)
                    delay = min(0.5, delay * 1.5)
        except TimeoutError as exc:
            await self._terminate_proc(proc)
            entry.proc = None
            self._set_state(entry, "error", "Timed out loading speech model")
            self._log("error", entry.model, target, ms=elapsed_ms(started), error_type="TimeoutError")
            raise RealtimeSTTError("Timed out loading local speech model.") from exc

    async def release(self, lease_key: str | None) -> None:
        async with self._lock:
            if lease_key and (entry := self._entries.get(lease_key)) is not None:
                entry.leases = max(0, entry.leases - 1)
                if entry.leases == 0 and entry.proc is not None and not entry.external:
                    if entry.idle_timer is not None:
                        entry.idle_timer.cancel()
                    entry.idle_timer = asyncio.get_running_loop().call_later(
                        self.idle_stop_s, self._schedule_idle_stop, lease_key)

    def _schedule_idle_stop(self, key: str) -> None:
        if (entry := self._entries.get(key)) is not None:
            entry.idle_timer = None
            if entry.leases == 0 and entry.proc is not None and not entry.external:
                entry.stop_task = asyncio.create_task(self._idle_stop(entry))

    async def _idle_stop(self, entry: _Entry) -> None:
        async with self._lock:
            if entry.leases > 0 or entry.proc is None or entry.external:
                return
            proc, entry.proc = entry.proc, None
        await self._terminate_proc(proc)
        self._set_state(entry, "not_loaded", None)

    async def _terminate_proc(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        self._signal_group(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), self.stop_grace_s)
        except TimeoutError:
            self._signal_group(proc, signal.SIGKILL)
            with suppress(Exception):
                await asyncio.wait_for(proc.wait(), 2.0)

    @staticmethod
    def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
        if proc.pid is not None:
            with suppress(ProcessLookupError, OSError):
                if hasattr(os, "killpg"):
                    os.killpg(os.getpgid(proc.pid), sig)
                else:
                    proc.terminate() if sig == signal.SIGTERM else proc.kill()

    async def close(self) -> None:
        procs, tasks = [], []
        async with self._lock:
            for entry in self._entries.values():
                if entry.idle_timer is not None:
                    entry.idle_timer.cancel()
                    entry.idle_timer = None
                entry.leases = 0
                for task in (entry.start_task, entry.stop_task):
                    if task is not None and not task.done():
                        task.cancel()
                        tasks.append(task)
                if entry.proc is not None and not entry.external:
                    procs.append((entry, entry.proc))
                    entry.proc = None
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for entry, proc in procs:
            await self._terminate_proc(proc)
            entry.state, entry.detail = "not_loaded", None
