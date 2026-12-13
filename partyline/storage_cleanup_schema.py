"""Durable cleanup failures and explicit automatic-retry suppression."""

MIGRATIONS = ["""CREATE TABLE IF NOT EXISTS storage_cleanup_kept(
    path TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    suppress_retry INTEGER NOT NULL DEFAULT 0
)"""]

LIVE_ATTACHMENTS = ["CREATE INDEX IF NOT EXISTS idx_attachments_live ON attachments(status, conv_id) "
                    "WHERE status IN ('starting','running')"]
