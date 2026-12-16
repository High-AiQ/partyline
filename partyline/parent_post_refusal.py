"""An actionable 403 when a machine posts straight to its parent or an ancestor line.

A direct post up the tree stays refused: a child reaches its parent through
structured tools or an @mention on its own line. The generic refusal, "this
credential cannot act on that line", reads as a lost message, so a refusal to a
line the caller descends from names the route that does work for its role.
Every other line keeps the generic text, which leaks nothing about lines the
caller has no relation to.
"""

from fastapi import HTTPException

from .hierarchy import ancestors


def _role_guidance(db, principal) -> str:
    from .orchestrator_store import task
    row = task(db, principal.conv_id)
    attachment = principal.attachment_id
    if row and attachment and attachment == row['reviewer_id']:
        return ('a task reviewer cannot post directly to the parent line; use review_verdict '
                '(or env_gap), or speak on your own task line with @<captain> to reach the parent')
    if row and attachment and attachment == row['implementer_id']:
        return ('a task implementer cannot post directly to the parent line; use the task tools '
                '(request_review, deliver, blocked, env_gap, waiting), or speak on your own task '
                'line with @<captain> (or another @mention) to reach the parent')
    if principal.is_lead:
        return ('a child captain cannot post directly to the parent line; use report or notify, '
                'or @mention the parent captain on your own line')
    return ('a child worker cannot post directly to the parent line; speak on your own line '
            'with an @mention so it reaches the parent')


def deny_parent_post(db, principal, conv_id: str) -> None:
    """Raise the role-specific 403 when `conv_id` is an ancestor of the caller's own line."""
    if principal.kind != 'machine' or not principal.conv_id or principal.conv_id == conv_id:
        return
    if conv_id in ancestors(db, principal.conv_id):
        raise HTTPException(403, _role_guidance(db, principal))
