"""Every row a line owns, removed in one transaction when the line is purged.

``Db.delete_conversation`` covers the conversation, its messages and attachments.
The tables here hang off the line (or one of its attachments) too: notes, task
records, write grants, bridges and the like. ``retirement_audit`` stays on
purpose: retirement evidence outlives the line it describes.
"""

from __future__ import annotations

# (table, column) keyed by the line id.
BY_LINE = (
    ("line_notes", "conv_id"), ("line_gates", "conv_id"), ("line_resources", "conv_id"),
    ("line_resource_claims", "conv_id"), ("task_reviews", "conv_id"),
    ("task_workspaces", "conv_id"), ("task_ghost_mentions", "conv_id"),
    ("task_review_repins", "conv_id"), ("captain_handovers", "conv_id"),
    ("accept_history", "conv_id"), ("lead_heartbeat", "conv_id"),
    ("conversation_write_grants", "conv_id"), ("conversation_write_grant_requests", "conv_id"),
    ("idempotent_posts", "conv_id"), ("request_outcomes", "conv_id"),
    ("conversation_stars", "conv_id"), ("memory_limit_requests", "conv_id"),
    ("screen_line_window_grants", "conv_id"), ("screen_device_window_lines", "conv_id"),
    ("review_worktrees", "conv_id"), ("scratch_worktrees", "conv_id"),
    ("line_bridges", "a_conv_id"), ("line_bridges", "b_conv_id"),
    ("line_reports", "parent_conv_id"), ("line_reports", "child_conv_id"),
    ("line_notifications", "conv_id"), ("notification_deliveries", "conv_id"),
    ("cron_jobs", "parent_conv_id"), ("cron_jobs", "subline_conv_id"),
    ("cron_runs", "parent_conv_id"), ("cron_runs", "subline_conv_id"),
    ("cron_approvals", "parent_conv_id"),
)
# Keyed by the line's attachment ids.
BY_ATTACHMENT = (
    "process_incidents", "memory_notice_refs", "compaction_events",
    "attachment_context_epochs", "compaction_context_events", "hook_turns",
    "captain_idle_verdicts", "line_notes",
)


def erase_line_rows(db, conv_id: str) -> None:
    """Drop the line's own rows, then the conversation itself. Callers stop its processes first."""
    with db.lock:
        existing = {row[0] for row in db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        owned = "(SELECT id FROM attachments WHERE conv_id=?)"
        for table in BY_ATTACHMENT:
            if table in existing:
                db.conn.execute(f"DELETE FROM {table} WHERE attachment_id IN {owned}", (conv_id,))
        if "cron_approvals" in existing:  # a change waiting for the job that goes with its subline
            db.conn.execute("DELETE FROM cron_approvals WHERE job_id IN "
                            "(SELECT id FROM cron_jobs WHERE subline_conv_id=?)", (conv_id,))
        for table, column in BY_LINE:
            if table in existing:
                db.conn.execute(f"DELETE FROM {table} WHERE {column}=?", (conv_id,))
        db.conn.commit()
    db.delete_conversation(conv_id)
