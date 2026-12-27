"""On-demand process supervisor for local loopback OpenAI-compatible Realtime STT models."""

import asyncio
import json
import os
import shlex
import time
from contextlib import suppress
from dataclasses import dataclass

from .desktop_drive_local_probe import (
    ensure_identity_ok, live_other_on_target, loopback_target, other_live_on_target, port_ready,
    prepare_target_stops, probe_external_state, probe_served_models, requires_model_identity,
    served_model_matches, shared_targets_map, spawn_local_proc, terminate_proc)
from .desktop_drive_log import elapsed_ms, log_realtime
from .desktop_drive_realtime_stt import RealtimeSTTError

IDLE_STOP_S = 150.0
STARTUP_TIMEOUT_S = 120.0
STOP_GRACE_S = 5.0
LAUNCHER_ENV_MAP = "PARTYLINE_REALTIME_STT_LAUNCHERS"
MODEL_ENV_VARS = {
    "nvidia/nemotron-speech-streaming-en-0.6b": "PARTYLINE_NEMOTRON_REALTIME_CMD",
    "Qwen/Qwen3-VL-8B-Instruct-FP8": "PARTYLINE_LOCAL_PLANNER_8B_CMD",
}
DEFAULT_LAUNCHER_PATHS = {
    "nvidia/nemotron-speech-streaming-en-0.6b": "/mnt/ai/run-nemotron-realtime.sh",
    "Qwen/Qwen3-VL-8B-Instruct-FP8": "/mnt/ai/run-qwen3-vl-8b-planner.sh",
}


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
        self._shared_targets: set[tuple[str, int]] = set()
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
        probed: dict[tuple[str, int], tuple[str, ...] | None] = {}
        self._shared_targets = shared = shared_targets_map(targets)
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
                free_other = not other_live_on_target(self._entries, model, target)
                if free_other and await port_ready(*target, timeout=0.1):
                    ready = await probe_external_state(model, base_url, target, shared, probed)
                    entry.external = ready
                    self._set_state(entry, "loaded" if ready else "not_loaded", None)
                elif entry.state != "error":
                    entry.external = False
                    self._set_state(entry, "not_loaded", None)
            result[model] = entry.view()
        return result

    async def acquire(self, model: str, base_url: str | None, *, on_status=None) -> str | None:
        target = loopback_target(base_url) if model.startswith("openai-compatible:") else None
        if target is None:
            return None
        need_id = requires_model_identity(model, target, self._shared_targets, self._entries)
        wait_task, lease_key = None, model
        while True:
            stop_tasks: list[asyncio.Task] = []
            async with self._lock:
                entry = self._entries.setdefault(model, _Entry(model=model))
                if entry.idle_timer:
                    entry.idle_timer.cancel()
                    entry.idle_timer = None
                if entry.stop_task is not None and not entry.stop_task.done():
                    stop_tasks.append(entry.stop_task)
                else:
                    if entry.proc and entry.proc.returncode is not None:
                        entry.proc = None
                    if entry.proc and (entry.host, entry.port) == target:
                        entry.leases += 1
                        if entry.start_task and not entry.start_task.done():
                            wait_task = entry.start_task
                        elif entry.state == "loaded":
                            return model
                        break
                    stop_tasks = prepare_target_stops(
                        self._entries, model, target, stop_entry=self._stop_entry,
                        conflict_exc=RealtimeSTTError, evict=False)
                    if not stop_tasks:
                        other = live_other_on_target(self._entries, model, target)
                        if other is not None:
                            matched = served_model_matches(model, await probe_served_models(base_url, 0.5))
                            if matched is True and other.state == "loaded":
                                if other.idle_timer is not None:
                                    other.idle_timer.cancel()
                                    other.idle_timer = None
                                other.leases += 1
                                return other.model
                            if (other.start_task and not other.start_task.done()) or other.leases > 0:
                                raise RealtimeSTTError("Another local model is currently using this port.")
                            if not resolve_launcher(model):
                                ensure_identity_ok(matched, need_id, RealtimeSTTError)
                                return None
                            stop_tasks = prepare_target_stops(
                                self._entries, model, target, stop_entry=self._stop_entry,
                                conflict_exc=RealtimeSTTError, evict=True)
                        elif await port_ready(*target):
                            if need_id:
                                matched = served_model_matches(model, await probe_served_models(base_url))
                                ensure_identity_ok(matched, True, RealtimeSTTError)
                            entry.host, entry.port, entry.external = target[0], target[1], True
                            entry.leases += 1
                            self._set_state(entry, "loaded", None)
                            self._log("ready", model, target, external=True)
                            return model
                        elif not (argv := resolve_launcher(model)):
                            return None
                        else:
                            started = time.monotonic()
                            await spawn_local_proc(
                                argv, target, entry=entry, set_state=self._set_state, log=self._log,
                                on_status=on_status, conflict_exc=RealtimeSTTError)
                            wait_task = entry.start_task = asyncio.create_task(
                                self._wait_ready(entry, entry.proc, target, started, base_url))
                            break
            await asyncio.gather(*(asyncio.shield(task) for task in stop_tasks))
        if wait_task is not None:
            try:
                await asyncio.shield(wait_task)
            except BaseException:
                await self.release(lease_key)
                raise
        return lease_key

    async def _wait_ready(self, entry: _Entry, proc: asyncio.subprocess.Process,
                          target: tuple[str, int], started: float, base_url: str | None = None) -> None:
        delay = 0.05
        need_id = requires_model_identity(entry.model, target, self._shared_targets, self._entries)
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
                        served = await probe_served_models(base_url, 0.5) if need_id else None
                        matched = served_model_matches(entry.model, served)
                        if matched is False:
                            await self._terminate_proc(proc)
                            entry.proc = None
                            self._set_state(entry, "error", "Local model server reported a different model")
                            raise RealtimeSTTError("Local model server reported a different model.")
                        if not need_id or matched is True:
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
            if (entry.leases == 0 and entry.proc is not None and not entry.external
                    and (entry.stop_task is None or entry.stop_task.done())):
                entry.stop_task = asyncio.create_task(self._stop_entry(entry))

    async def _stop_entry(self, entry: _Entry) -> None:
        async with self._lock:
            if entry.leases > 0 or entry.proc is None or entry.external:
                if entry.stop_task is asyncio.current_task():
                    entry.stop_task = None
                return
            proc = entry.proc
        try:
            await self._terminate_proc(proc)
        finally:
            async with self._lock:
                if entry.proc is proc and proc.returncode is not None:
                    entry.proc = None
                if entry.stop_task is asyncio.current_task():
                    entry.stop_task = None
                if entry.proc is None:
                    self._set_state(entry, "not_loaded", None)

    async def _terminate_proc(self, proc: asyncio.subprocess.Process) -> None:
        await terminate_proc(proc, self.stop_grace_s)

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
