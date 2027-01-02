"""Find the live captain above a finishing child captain."""

from .hierarchy import lead_attachment, parent_id_of
from .mention_relay import LIVE


def parent_captain(db, finisher):
    if not finisher.get('is_lead'):
        return None
    parent = parent_id_of(db.get_conversation(finisher['conv_id']))
    if not parent:
        return None
    manager = lead_attachment(db, parent)
    if manager and manager['status'] in LIVE and manager['id'] != finisher['id']:
        return manager
    return None


def available_parent(runtime, presence, finisher):
    """Return the parent only when the child captain has no work in flight."""
    from .captain_idle import _busy
    from .cron_scope import without_cron
    from .hierarchy import descendants
    from .orchestrator_store import task

    if task(runtime.db, finisher['conv_id']):
        return None
    parent = parent_captain(runtime.db, finisher)
    if not parent or presence is None:
        return parent
    lines = [finisher['conv_id'], *without_cron(runtime.db, descendants(
        runtime.db, finisher['conv_id'], include_archived=False))]
    return None if _busy(runtime, presence, finisher, lines) else parent


def defer_busy_parent(returns, finisher, requesters):
    """Carry a parent's request until its child captain's workers are quiet."""
    from .orchestrator_store import task

    if not finisher.get('is_lead') or task(returns.runtime.db, finisher['conv_id']):
        return
    parent = parent_captain(returns.runtime.db, finisher)
    if (parent and parent['id'] in requesters
            and not available_parent(returns.runtime, returns.presence, finisher)):
        returns.requesters.setdefault(finisher['id'], {})[parent['id']] = requesters.pop(parent['id'])
