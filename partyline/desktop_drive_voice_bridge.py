"""Deliver desktop speech to the agent holding the grant."""

import asyncio
import logging
from contextlib import suppress

from . import auth_store
from .contracts import MessageEvent, MessageResponse
from .desktop_drive_batch_stt import transcribe_drive_audio
from .desktop_drive_instant import wait_shielded
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import RealtimeSTTError, VoicePresetUnavailableError


def is_agent_owned(session):
    owner = getattr(session, "owner", None)
    try:
        return bool(owner and owner.attachment_id and owner.conv_id and owner.valid(session.db))
    except (AttributeError, TypeError):
        return False


def grant_current(session, owner):
    return session.owner is owner and not session.stopped and is_agent_owned(session)


def voice_stale(session, owner):
    return owner is not None and (session.owner is not owner or
                                  (owner.attachment_id and not grant_current(session, owner)))


async def voice_hud(session, owner, status, text, **kwargs):
    if grant_current(session, owner) and not session.busy:
        await session.hud(status, text, **kwargs)


async def deliver_voice_to_agent(session, text, *, stopped=False):
    cleaned = text.strip()
    if not cleaned or not is_agent_owned(session):
        return False
    owner, runtime = session.owner, session.hub.runtime
    session.record_chat("user", text, "message")
    db = runtime.db
    att = db.get_attachment(owner.attachment_id) if hasattr(db, "get_attachment") else None
    user = auth_store.user_by_id(db, owner.user_id) if hasattr(db, "conn") else None
    agent = att["name"] if att else owner.owner_label
    sender = user["handle"] if user else "human"
    body = f"@{agent} [desktop voice{' stop' if stopped else ''}] {cleaned}"
    if all(callable(getattr(obj, name, None)) for obj, name in (
        (db, "add_message"), (runtime, "broadcast"), (runtime, "route_mentions")
    )):
        msg = db.add_message(owner.conv_id, sender, "human", body)
        await runtime.broadcast(owner.conv_id, MessageEvent(message=MessageResponse.model_validate(msg)))
        await runtime.route_mentions(owner.conv_id, msg)
    summary = f"Stopped — told {agent}" if stopped else f"Sent to {agent}: {cleaned[:120]}"
    await voice_hud(session, owner, "idle", summary, caption="")
    return True


async def interrupt_for_voice(session):
    task = session.task
    session.queued = None
    session.interrupt("paused", "Interrupted by user voice")
    await session.hud("paused", "Interrupted by user voice")
    await wait_shielded(task, 4.0)


async def stop_for_voice(session):
    owner = session.owner
    # Match stop_driving's epoch invalidation and key release without transferring ownership.
    session.__dict__["_live_epoch"] = session.__dict__.get("_live_epoch", 0) + 1
    await interrupt_for_voice(session)
    if (grant_current(session, owner) and callable(release := getattr(session, "release_keys", None))
            and not session.__dict__.get("_live_failed")):
        with suppress(Exception):
            await release()


async def transcribe_for_agent(session, audio):
    owner = session.owner
    await voice_hud(session, owner, "listening", "Transcribing")
    if not grant_current(session, owner):
        return
    try:
        settings = DriveSettings.load(session.db, session.device["owner_id"])
        text = await transcribe_drive_audio(session, settings, audio, mime="audio/wav")
        if grant_current(session, owner):
            if not await deliver_voice_to_agent(session, text or "") and grant_current(session, owner):
                await voice_hud(session, owner, "idle", "No speech recognized", caption="")
    except (VoicePresetUnavailableError, RealtimeSTTError) as exc:
        if grant_current(session, owner):
            await voice_hud(session, owner, "idle", str(exc), caption="")
    except Exception:
        logging.getLogger(__name__).exception("Desktop voice transcription failed")
        if grant_current(session, owner):
            await voice_hud(session, owner, "idle", "Speech transcription failed", caption="")


def queue_voice(session, work):
    """Run voice work in order without blocking the helper's ACK reader."""
    bridge, owner = session.audio_stream, session.owner
    previous = getattr(bridge, "_voice_task", None)
    tasks = bridge.__dict__.setdefault("_voice_tasks", set())

    async def run():
        if previous is not None:
            try:
                await asyncio.shield(previous)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception:
                pass
        if grant_current(session, owner):
            await work()

    task = bridge._voice_task = asyncio.create_task(run())
    tasks.add(task)

    def done(finished):
        tasks.discard(finished)
        if bridge._voice_task is finished:
            bridge._voice_task = None
        if not finished.cancelled() and (exc := finished.exception()):
            logging.getLogger(__name__).error("Desktop voice task failed: %s", type(exc).__name__)
    task.add_done_callback(done)


async def utterance_for_agent(session, text):
    owner = session.owner
    if session.busy:
        await interrupt_for_voice(session)
    if grant_current(session, owner):
        await deliver_voice_to_agent(session, text)


def confirmed_voice_stop(session, text, owner):
    """Finish a confirmed stop even if a later utterance replaces its decision worker."""
    async def finish():
        if not grant_current(session, owner):
            return
        await stop_for_voice(session)
        if grant_current(session, owner):
            await deliver_voice_to_agent(session, text, stopped=True)

    task = asyncio.create_task(finish())

    def done(finished):
        if not finished.cancelled() and (exc := finished.exception()):
            logging.getLogger(__name__).error("Desktop voice stop failed: %s", type(exc).__name__)
    task.add_done_callback(done)
    return task


def reset_stale_stream(bridge):
    """Retire a stream after ownership changes, without blocking the helper reader."""
    if getattr(bridge, "_reset_task", None) is not None:
        return True
    if ((bridge.start_task is None and bridge.stream is None) or
            not voice_stale(bridge.session, getattr(bridge, "_stream_owner", None))):
        return False

    async def reset():
        try:
            await bridge.close(cancel_hands_free=False)
        finally:
            bridge._reset_task = None

    bridge._reset_task = asyncio.create_task(reset())
    return True
