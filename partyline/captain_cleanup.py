"""Finished workers a captain should detach and finished lines it should retire.

A read-only view of the captain's unarchived subtree. The wake rider and the captain-idle
nudge both read it, so a captain is reminded of cleanup without any extra wake or timer.
"""

from .cron_scope import without_cron
from .hierarchy import descendants
from .lease_lifecycle import holds_any_lease
from .preset_traits import is_emitter

LIVE = ('starting', 'running')
FINISHED_TASK = ('approved', 'done')
# A long board is counted, not recited: the reminder is read by a person on a phone.
MAX_LISTED = 5


def _task(db, line):
    return db._exec('SELECT status,merged FROM task_reviews WHERE conv_id=?', (line,)).fetchone()


def _finished(conv, task):
    """Whether the line's own work is over: a task by status, else a recorded acceptance."""
    if task is not None:
        return task['status'] in FINISHED_TASK
    return bool(conv.get('accepted_sha'))


def _closed(task):
    """Whether the line itself may be retired: a task that is done, or approved and merged."""
    if task is not None:
        return task['status'] == 'done' or (task['status'] == 'approved' and bool(task['merged']))
    return True


def _open_report(db, line):
    return db._exec('SELECT 1 FROM line_reports WHERE child_conv_id=? AND notify=1 AND '
                    'acknowledged_at IS NULL', (line,)).fetchone() is not None


def _idle(db, att, runtime, presence):
    """A live process that is neither working nor owed a wake, a lease or a reattachment."""
    ident = att['id']
    if ident in getattr(runtime, 'reattaching', ()) or is_emitter(att) or att.get('is_successor'):
        return False
    if presence is not None:
        returns = getattr(presence, 'returns', None)
        if (presence.is_working(ident) or presence.queue.held_count(ident)
                or ident in getattr(returns, 'pending', ())):
            return False
    return not holds_any_lease(db, ident)


def _label(name):
    return f'«{name}»'.replace('@', '＠')


def cleanup_items(db, conv_id, *, runtime=None, presence=None):
    """Stable sorted ``(key, label)`` pairs: ``detach:<attachment>`` then ``retire:<line>``."""
    if not hasattr(db, '_exec'):
        return []  # a stand-in database has no lines to clean
    detach, retire, names = [], set(), {}
    # Children come after their parents, so walking back sees every child line first.
    lines = [*reversed(without_cron(db, descendants(db, conv_id, include_archived=False))), conv_id]
    for line in lines:
        conv = db.get_conversation(line)
        if conv is None or conv.get('archived_at'):
            continue
        task = _task(db, line)
        # A task's own report is the one its approval raised; only a plain line's is unfinished.
        if not _finished(conv, task) or (task is None and _open_report(db, line)):
            continue
        names[line] = name = conv.get('name') or line
        idle, busy = [], False
        for att in db.list_attachments(line):
            if att['status'] not in LIVE or (line == conv_id and att.get('is_lead')):
                continue  # the captain is never its own cleanup
            if _idle(db, att, runtime, presence):
                idle.append((f'detach:{att["id"]}', f'{att["name"]} {_label(name)}'))
            else:
                busy = True
        kids = db._exec('SELECT id FROM conversations WHERE parent_id=? AND archived_at IS NULL '
                        'AND cron_job_id IS NULL', (line,)).fetchall()
        settled = not busy and all(child['id'] in retire for child in kids)
        # An accepted plain line may still be run by a process or children: only a task's
        # status says its workers are done.
        if task is not None or settled:
            detach.extend(idle)
        if line != conv_id and _closed(task) and settled:
            retire.add(line)
    return sorted(detach + [(f'retire:{line}', _label(names[line])) for line in retire])


def _listing(labels):
    more = len(labels) - MAX_LISTED
    return ', '.join(labels[:MAX_LISTED]) + (f', and {more} more' if more > 0 else '')


def listing(items, prefix):
    """The labels of one kind of item, bounded and counted."""
    return _listing([label.replace('@', '＠') for key, label in items if key.startswith(prefix)])


def cleanup_rider(db, conv_id, *, runtime=None, presence=None) -> str:
    """One compact line for a captain's wake, empty when nothing is cleanable."""
    items = cleanup_items(db, conv_id, runtime=runtime, presence=presence)
    parts = []
    if workers := listing(items, 'detach:'):
        parts.append(f'detach idle/finished workers: {workers}')
    if lines := listing(items, 'retire:'):
        parts.append(f'retire finished lines: {lines}')
    if not parts:
        return ''
    return f'(cleanup: {"; ".join(parts)} — use detach_worker / retire_child)'
