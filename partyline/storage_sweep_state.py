"""Single-flight admission and event-driven observation of full storage sweeps."""

import asyncio
import logging
import threading
from contextvars import ContextVar
from time import monotonic, time
from weakref import WeakKeyDictionary

from .storage_cleanup_contracts import StorageCleanupStatus, StorageCleanupStatusEvent

logger = logging.getLogger(__name__)
_active = ContextVar("storage_sweep", default=None)
_states = WeakKeyDictionary()
_states_lock = threading.Lock()


class SweepAlreadyRunning(Exception):
    def __init__(self):
        super().__init__("storage cleanup is already running")


class SweepState:
    def __init__(self):
        self.guard = threading.Lock()
        self.status = StorageCleanupStatus()
        self.publish = None
        self.last_sent = 0.0

    def begin(self, trigger, publish=None):
        if not self.guard.acquire(blocking=False):
            raise SweepAlreadyRunning()
        self.publish = publish
        self.status = StorageCleanupStatus(running=True, trigger=trigger, started_at=time())
        self.update(force=True)

    def update(self, *, force=False, **changes):
        self.status = self.status.model_copy(update=changes)
        now = monotonic()
        if self.publish and (force or now - self.last_sent >= 0.5):
            self.last_sent = now
            try:
                self.publish(StorageCleanupStatusEvent(status=self.status))
            except Exception:
                logger.exception("could not publish storage sweep progress")

    def counts(self, report):
        return dict(removed_count=len(report["removed"]), skipped_count=len(report["skipped"]),
                    freed_bytes=report["freed_bytes"])

    def finish(self, **outcome):
        try:
            self.update(force=True, running=False, finished_at=time(), **outcome)
        finally:
            self.publish = None
            self.guard.release()

    def run(self, action):
        token = _active.set(self)
        outcome = {}
        try:
            report = action()
            outcome = self.counts(report)
            return report
        except BaseException:
            outcome = {"error": "Storage cleanup failed."}
            raise
        finally:
            _active.reset(token)
            self.finish(**outcome)


def _state(db):
    with _states_lock:
        state = _states.get(db)
        if state is None:
            state = _states[db] = SweepState()
        return state


def status(db):
    return _state(db).status


def run(db, trigger, action):
    state = _state(db)
    state.begin(trigger)
    return state.run(action)


async def run_async(runtime, trigger, action):
    loop = asyncio.get_running_loop()
    send_lock = asyncio.Lock()

    async def send(event):
        async with send_lock:
            try:
                await runtime.broadcast_all(event)
            except Exception:
                logger.exception("could not broadcast storage sweep progress")

    def publish(event):
        loop.call_soon_threadsafe(lambda: loop.create_task(send(event)))

    state = _state(runtime.db)
    state.begin(trigger, publish)
    # Reserve before dispatch, and let the worker release the guard even if the
    # HTTP request or startup task is cancelled while the worker is still running.
    try:
        worker = loop.run_in_executor(None, state.run, action)
    except RuntimeError:
        state.finish(error="Storage cleanup could not start.")
        raise
    return await asyncio.shield(worker)


def phase(name, report):
    if state := _active.get():
        state.update(force=True, phase=name, processed=0, total=0, **state.counts(report))


def failed(message):
    if state := _active.get():
        state.update(error=message)


def track(entries, report):
    """Count each visited entry, including kept candidates and filtered entries."""
    state = _active.get()
    if state is None:
        yield from entries
        return
    if entries:
        state.update(total=state.status.total + len(entries))
    for entry in entries:
        yield entry
        state.update(processed=state.status.processed + 1, **state.counts(report))
