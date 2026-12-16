"""The 409 text for a `resume_work` that has nothing to resume, per caller role.

A refusal names the task's current status and the operation that applies to that
caller instead. An implementer cannot call the captain-only `message_task` or
`reopen_task`, so it is never pointed at them.
"""

from fastapi import HTTPException

from .orchestrator_wait import live as live_wait


def captain_refusal(row):
    """Why the root captain (or a person) cannot resume this non-blocked task."""
    status = row['status']
    if status in ('approved', 'done'):
        advice = 'to continue it with a new goal, call reopen_task(conv_id, goal)'
    elif status == 'in_review':
        advice = ('the reviewer holds it; to redirect the implementer, call '
                  'message_task(conv_id, text)')
    else:
        advice = 'to nudge the implementer, call message_task(conv_id, text)'
    detail = f"resume_work only clears a blocked task, and this task is {status}; {advice}"
    if live_wait(row):
        detail += f"; the implementer is waiting on «{row['wait_reason']}»"
    return HTTPException(409, detail)


def implementer_refusal(row):
    """Why the implementer cannot resume work from a state that is neither blocked nor active."""
    status = row['status']
    if status == 'in_review':
        advice = ('wait for the reviewer\'s verdict; call nudge_reviewer if it stalls, '
                  'request_review with a newer SHA to update the review, or @mention the root '
                  'captain on this task line')
    elif status in ('approved', 'done'):
        advice = ('there is nothing left to resume; wait for the root captain to reopen it '
                  'with a new goal, or @mention the root captain on this task line')
    else:
        advice = 'no resume applies; @mention the root captain on this task line if you need help'
    return HTTPException(409, f'resume_work cannot apply: this task is {status}; {advice}')
