"""When physical input takes the desktop from an agent, and how it is handed back."""

import time
from contextlib import contextmanager

from .desktop_drive_events import Owner


@contextmanager
def in_flight(session):
    """Mark a direct agent operation (`look`, `act`) as running for the whole call."""
    session.in_flight += 1
    try:
        yield
    finally:
        session.in_flight -= 1


def agent_active(session):
    """True while a click or key would interrupt the agent's own work."""
    return bool(session.busy or session.held or session.in_flight > 0)


def record_input(session, event):
    """Keep a breadcrumb of the person's input, collapsing runs of pointer moves."""
    point = event.model_dump(exclude={"session_id"}, exclude_none=True)
    point.setdefault("ts", time.time())
    if event.kind == "move" and session.clicks and session.clicks[-1][1]["kind"] == "move":
        session.clicks.pop()
    session.clicks.append((time.monotonic(), point))


def hand_to_human(session):
    """Transfer an agent's grant to the person, remembering whom to hand it back to."""
    if session.owner.attachment_id:
        session.previous_owner = session.owner
        session.owner = Owner(owner_label="Human", user_id=session.owner.user_id,
                              device_id=session.owner.device_id, conv_id=session.owner.conv_id)


def paused_owner_label(session):
    """The agent that may be handed the desktop back, while the person holds it."""
    previous = session.previous_owner
    if session.owner.attachment_id is None and previous is not None and previous.valid(session.db):
        return previous.owner_label
    return None
