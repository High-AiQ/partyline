"""Deliver desktop speech to the agent holding the grant."""

from contextlib import suppress

from .contracts import MessageEvent, MessageResponse
from .desktop_drive_batch_stt import transcribe_drive_audio
from .desktop_drive_instant import wait_shielded
from .desktop_drive_settings import DriveSettings
from .desktop_drive_stt import VoicePresetUnavailableError


def is_agent_owned(session):
    owner = getattr(session, "owner", None)
    return bool(owner and owner.attachment_id and owner.conv_id and owner.valid(session.db))


async def deliver_voice_to_agent(session, text, *, stopped=False):
    cleaned = text.strip()
    if not cleaned or not is_agent_owned(session):
        return False
    owner, runtime = session.owner, session.hub.runtime
    session.record_chat("user", text, "message")
    db = runtime.db
    att = db.get_attachment(owner.attachment_id) if hasattr(db, "get_attachment") else None
    user = db.get_user(owner.user_id) if hasattr(db, "get_user") else None
    agent = att["name"] if att else owner.owner_label
    sender = user["username"] if user else "human"
    body = f"@{agent} [desktop voice{' stop' if stopped else ''}] {cleaned}"
    if all(callable(getattr(obj, name, None)) for obj, name in (
        (db, "add_message"), (runtime, "broadcast"), (runtime, "route_mentions")
    )):
        msg = db.add_message(owner.conv_id, sender, "user", body)
        await runtime.broadcast(owner.conv_id, MessageEvent(message=MessageResponse.model_validate(msg)))
        await runtime.route_mentions(owner.conv_id, msg)
    summary = f"Stopped — told {agent}" if stopped else f"Sent to {agent}: {cleaned[:120]}"
    await session.hud("idle", summary, caption="")
    return True


async def interrupt_for_voice(session):
    task = session.task
    session.queued = None
    session.interrupt("paused", "Interrupted by user voice")
    await session.hud("paused", "Interrupted by user voice")
    await wait_shielded(task, 4.0)


async def stop_for_voice(session):
    # Match stop_driving's epoch invalidation and key release without transferring ownership.
    session.__dict__["_live_epoch"] = session.__dict__.get("_live_epoch", 0) + 1
    await interrupt_for_voice(session)
    if (callable(release := getattr(session, "release_keys", None))
            and not session.__dict__.get("_live_failed")):
        with suppress(Exception):
            await release()


async def transcribe_for_agent(session, audio):
    await session.hud("listening", "Transcribing")
    try:
        settings = DriveSettings.load(session.db, session.device["owner_id"])
        text = await transcribe_drive_audio(session, settings, audio, mime="audio/wav")
        if not await deliver_voice_to_agent(session, text or ""):
            await session.hud("idle", "No speech recognized", caption="")
    except VoicePresetUnavailableError as exc:
        await session.hud("idle", str(exc), caption="")
