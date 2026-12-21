"""Keep the original estimate or provider charge for reversible rate edits."""

MIGRATIONS = [
    """CREATE TABLE IF NOT EXISTS desktop_drive_usage(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        owner_id INTEGER NOT NULL,
        session_id TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL CHECK(role IN ('planner','decision','stt')),
        vendor TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        cached_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        audio_seconds REAL NOT NULL DEFAULT 0.0,
        cost_usd REAL,
        priced INTEGER NOT NULL DEFAULT 0,
        base_cost_usd REAL
    )""",
    "CREATE INDEX IF NOT EXISTS drive_usage_time ON desktop_drive_usage(owner_id,ts)",
    "CREATE INDEX IF NOT EXISTS drive_usage_session ON desktop_drive_usage(owner_id,session_id)",
]
