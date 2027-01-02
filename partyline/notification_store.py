"""Rows behind push notifications: providers, a line's settings, and the delivery log."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid

from fastapi import HTTPException

from .notification_providers import secret_env_of

DEFAULT_RATE_LIMIT = 10
SHOWN_DELIVERIES = 25
PROVIDERS = "SELECT * FROM notification_providers"


def provider_rows(db) -> list[dict]:
    """Oldest first: the first enabled one serves lines that name no provider."""
    return [dict(row) for row in db._exec(f"{PROVIDERS} ORDER BY created_at, id").fetchall()]


def provider_row(db, provider_id: str) -> dict:
    row = db._exec(f"{PROVIDERS} WHERE id=?", (provider_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such notification provider")
    return dict(row)


def provider_view(row: dict) -> dict:
    """A provider as its settings page sees it: the secret's name and whether it is set."""
    config = json.loads(row["config_json"])
    env_name = secret_env_of(row["kind"], config)
    return {"id": row["id"], "name": row["name"], "kind": row["kind"], "enabled": bool(row["enabled"]),
            "config": config, "secret_set": bool(env_name and os.environ.get(env_name)),
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def save_provider(db, *, name: str, kind: str, enabled: bool, config: dict,
                  provider_id: str | None = None) -> dict:
    """Create, or update when ``provider_id`` names a row. ``config`` is already checked."""
    now = time.time()
    ident = provider_id or uuid.uuid4().hex
    try:
        with db.lock, db.conn:
            if provider_id:
                db.conn.execute(
                    "UPDATE notification_providers SET name=?, kind=?, enabled=?, config_json=?, "
                    "updated_at=? WHERE id=?", (name, kind, int(enabled), json.dumps(config), now, ident))
            else:
                db.conn.execute(
                    "INSERT INTO notification_providers VALUES(?,?,?,?,?,?,?)",
                    (ident, name, kind, int(enabled), json.dumps(config), now, now))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "a notification provider with this name already exists") from None
    return provider_row(db, ident)


def delete_provider(db, provider_id: str) -> None:
    provider_row(db, provider_id)
    with db.lock, db.conn:
        db.conn.execute("UPDATE line_notifications SET provider_id=NULL, updated_at=? WHERE provider_id=?",
                        (time.time(), provider_id))
        db.conn.execute("DELETE FROM notification_providers WHERE id=?", (provider_id,))


def line_config(db, conv_id: str) -> dict:
    """The line's settings; a line nobody configured sends nothing."""
    row = db._exec("SELECT * FROM line_notifications WHERE conv_id=?", (conv_id,)).fetchone()
    if row is None:
        return {"enabled": False, "provider_id": None, "topic": None,
                "rate_limit_per_hour": DEFAULT_RATE_LIMIT, "updated_at": None}
    return {"enabled": bool(row["enabled"]), "provider_id": row["provider_id"], "topic": row["topic"],
            "rate_limit_per_hour": row["rate_limit_per_hour"], "updated_at": row["updated_at"]}


def save_line_config(db, conv_id: str, config: dict) -> dict:
    db._exec(
        "INSERT INTO line_notifications(conv_id,enabled,provider_id,topic,rate_limit_per_hour,updated_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(conv_id) DO UPDATE SET enabled=excluded.enabled, "
        "provider_id=excluded.provider_id, topic=excluded.topic, "
        "rate_limit_per_hour=excluded.rate_limit_per_hour, updated_at=excluded.updated_at",
        (conv_id, int(config["enabled"]), config["provider_id"], config["topic"],
         config["rate_limit_per_hour"], time.time()))
    return line_config(db, conv_id)


def line_provider(db, config: dict) -> dict | None:
    """The enabled provider this line uses. A named one that is off is never replaced by another."""
    chosen = config["provider_id"]
    return next((row for row in provider_rows(db)
                 if row["enabled"] and chosen in (None, row["id"])), None)


def log_delivery(db, conv_id: str, event, status: str, *, provider_id: str | None, detail: str,
                 now: float) -> None:
    db._exec(
        "INSERT INTO notification_deliveries"
        "(conv_id,provider_id,dedupe_key,severity,title,status,detail,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (conv_id, provider_id, event.dedupe_key, event.severity, event.title, status, detail, now))


def delivered_severities(db, conv_id: str, dedupe_key: str, since: float) -> list[str]:
    return [row["severity"] for row in db._exec(
        "SELECT severity FROM notification_deliveries WHERE conv_id=? AND dedupe_key=? "
        "AND created_at>? AND status='delivered'", (conv_id, dedupe_key, since)).fetchall()]


def delivered_count(db, conv_id: str, since: float) -> int:
    return db._exec("SELECT COUNT(*) AS n FROM notification_deliveries WHERE conv_id=? "
                    "AND created_at>? AND status='delivered'", (conv_id, since)).fetchone()["n"]


def recent_deliveries(db, conv_id: str) -> list[dict]:
    return [dict(row) for row in db._exec(
        "SELECT * FROM notification_deliveries WHERE conv_id=? ORDER BY id DESC LIMIT ?",
        (conv_id, SHOWN_DELIVERIES)).fetchall()]
