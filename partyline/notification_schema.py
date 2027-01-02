"""Push notifications: providers, each line's settings, and the delivery log."""

MIGRATIONS = [
    """CREATE TABLE IF NOT EXISTS notification_providers(
        id TEXT PRIMARY KEY,
        name TEXT UNIQUE NOT NULL,
        kind TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        config_json TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS line_notifications(
        conv_id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL DEFAULT 0,
        provider_id TEXT,
        topic TEXT,
        rate_limit_per_hour INTEGER NOT NULL DEFAULT 10,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS notification_deliveries(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conv_id TEXT,
        provider_id TEXT,
        dedupe_key TEXT,
        severity TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT,
        created_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_notification_deliveries_line "
    "ON notification_deliveries(conv_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_notification_deliveries_dedupe "
    "ON notification_deliveries(conv_id, dedupe_key, created_at)",
    # Settings or an attempt written while a purge runs go with the line itself.
    """CREATE TRIGGER IF NOT EXISTS delete_line_notifications AFTER DELETE ON conversations
        BEGIN DELETE FROM line_notifications WHERE conv_id=OLD.id;
              DELETE FROM notification_deliveries WHERE conv_id=OLD.id; END""",
]
