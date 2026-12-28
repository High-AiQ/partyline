"""Owner-scoped Desktop Drive metering. Cached tokens are a subset of input."""

import json
import logging
import sqlite3
import time
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

LOCAL = ("openai-compatible", "local", "fake")
ROLES = ("planner", "decision", "stt")
Price = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False, le=1e100)]
ModelKey = Annotated[str, Field(max_length=160, pattern=r"^[a-z-]+:[\w.-]+(?:[/:][\w.-]+)*$")]


class Rate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_per_1m: Price = 0
    cached_per_1m: Price = 0
    output_per_1m: Price = 0
    audio_per_min: Price = 0


class RateTable(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rates: dict[ModelKey, Rate] = Field(max_length=100)


def _rate(prompt=0., cached=0., output=0., audio=0.):
    return dict(input_per_1m=prompt, cached_per_1m=cached, output_per_1m=output, audio_per_min=audio)


# Standard USD estimates. Transcription uses the audio estimate alone to avoid double billing.
# https://developers.openai.com/api/docs/pricing
# https://platform.claude.com/docs/en/build-with-claude/prompt-caching
# https://ai.google.dev/gemini-api/docs/pricing
DEFAULT_RATES = {
    "openai:gpt-4o-mini": _rate(.15, .075, .60),
    "openai:gpt-4o": _rate(2.50, 1.25, 10),
    "openai:gpt-4.1": _rate(2, .50, 8),
    "openai:gpt-4.1-mini": _rate(.40, .10, 1.60),
    "openai:gpt-5.4-mini": _rate(.75, .075, 4.50),
    "openai:gpt-6-luna": _rate(.10, .01, .50),
    "openai:gpt-6.1-terra": _rate(1.00, .05, 5.00),
    "openai:gpt-6.2-sol": _rate(2.00, .10, 10.00),
    "openai:gpt-6.3-astra": _rate(8.00, .40, 40.00),
    "openai:gpt-4o-transcribe": _rate(audio=.006),
    "openai:gpt-4o-mini-transcribe": _rate(audio=.003),
    "openai:gpt-transcribe": _rate(audio=.0045),
    "openai:whisper-1": _rate(audio=.006),
    "anthropic:claude-haiku-4-5": _rate(1, .10, 5),
    "anthropic:claude-haiku-5-5": _rate(.10, .005, .50),
    "anthropic:claude-sonnet-4-5": _rate(3, .30, 15),
    "anthropic:claude-sonnet-4-6": _rate(3, .30, 15),
    "anthropic:claude-sonnet-5-5": _rate(2, .10, 10),
    "anthropic:claude-opus-5-5": _rate(4, .20, 20),
    "gemini:gemini-2.5-flash-lite": _rate(.10, .01, .40),
    "gemini:gemini-4-hydrogen": _rate(1.50, .075, 7.50),
    "gemini:gemini-helium": _rate(1.50, .075, 7.50),
    "gemini:gemini-4-neon": _rate(3.00, .15, 15.00),
    "openrouter:qwen/qwen4-35b-a3b": _rate(.02, .002, .15),
    "openrouter:deepseek/deepseek-v4.1-flash-1214": _rate(.02, .002, .10),
    "openrouter:google/gemini-4-hydrogen": _rate(1.50, .075, 7.50),
    "openrouter:google/gemini-helium": _rate(1.50, .075, 7.50),
}


def _number(value, fallback=0.):
    try:
        n = float(value)
        if not isinstance(value, bool) and 0 <= n <= 1e100:
            return n
    except (ValueError, TypeError, OverflowError):
        pass
    return fallback


def _tokens(value):
    return int(min(_number(value), 10**10))


def _dict(value):
    return value if isinstance(value, dict) else {}


def extract_provider_usage(vendor, event):
    """Normalize partial cumulative SSE counters as well as completed responses."""
    event = _dict(event)
    nested = _dict(event.get("response")) or _dict(event.get("message"))
    u = _dict(event.get("usage") or event.get("usageMetadata") or nested.get("usage")
              or nested.get("usageMetadata"))
    if not u and event.get("type") == "usage":
        u = event
    if not u:
        return {}
    details = _dict(u.get("input_tokens_details") or u.get("prompt_tokens_details")
                    or u.get("input_token_details"))
    result = {}
    prompt = u.get("input_tokens", u.get("prompt_tokens", u.get("promptTokenCount")))
    cached = u.get("cache_read_input_tokens", u.get("cachedContentTokenCount",
                   u.get("cached_tokens", u.get("cached_input_tokens", details.get("cached_tokens")))))
    output = u.get("output_tokens", u.get("completion_tokens", u.get("candidatesTokenCount")))
    if prompt is not None:
        total = _tokens(prompt)
        if vendor == "anthropic":
            total += _tokens(cached) + _tokens(u.get("cache_creation_input_tokens"))
        result["input_tokens"] = total
    if cached is not None:
        result["cached_tokens"] = _tokens(cached)
    if output is not None or "thoughtsTokenCount" in u:
        result["output_tokens"] = _tokens(output) + _tokens(u.get("thoughtsTokenCount"))
    if (cost := _number(u.get("cost", u.get("cost_usd")), None)) is not None:
        result["provider_cost_usd"] = cost
    if seconds := _number(u.get("audio_seconds", u.get("seconds"))):
        result["audio_seconds"] = seconds
    return result


def _custom(db, owner):
    return json.loads(db.get_setting(f"desktop_drive_rates:{owner}") or "{}")


def _estimate(rate, prompt, cached, output, seconds):
    if rate is None or not (prompt or output or seconds):
        return None
    return (((prompt - cached) * rate["input_per_1m"] + cached * rate["cached_per_1m"]
             + output * rate["output_per_1m"]) / 1e6 + seconds * rate["audio_per_min"] / 60)


_COST_SQL = ("((input_tokens-cached_tokens)*? + cached_tokens*? + output_tokens*?)/1e6"
             " + audio_seconds*?/60")


def _rate_args(rate):
    return (rate["input_per_1m"], rate["cached_per_1m"], rate["output_per_1m"], rate["audio_per_min"])


def _backfill_conn(conn, owner_id=None, *, session_id=None, since=None):
    clauses = ["base_cost_usd IS NULL", "(input_tokens>0 OR output_tokens>0 OR audio_seconds>0)"]
    params = []
    for col, val in (("owner_id=?", owner_id), ("session_id=?", session_id), ("ts>=?", since)):
        if val is not None:
            clauses.append(col)
            params.append(val)
    where = " AND ".join(clauses)
    rows = conn.execute(
        f"SELECT DISTINCT owner_id, vendor, model FROM desktop_drive_usage WHERE {where}", params
    ).fetchall()
    custom_by_owner = {}
    for oid, vendor, model in rows:
        key = f"{vendor}:{model}"
        rate = DEFAULT_RATES.get(key)
        if rate is None or vendor in LOCAL:
            continue
        if oid not in custom_by_owner:
            setting = conn.execute("SELECT value FROM settings WHERE key=?",
                                   (f"desktop_drive_rates:{oid}",)).fetchone()
            custom_by_owner[oid] = json.loads(setting[0]) if setting else {}
        effective = custom_by_owner[oid].get(key, rate)
        conn.execute(
            f"UPDATE desktop_drive_usage SET base_cost_usd={_COST_SQL},"
            f"cost_usd=CASE WHEN priced=0 THEN {_COST_SQL} ELSE cost_usd END,"
            f"priced=CASE WHEN priced=0 THEN 1 ELSE priced END"
            f" WHERE {where} AND owner_id=? AND vendor=? AND model=?",
            (*_rate_args(rate), *_rate_args(effective), *params, oid, vendor, model),
        )


def backfill_default_rates(db, owner_id=None, *, session_id=None, since=None):
    """Populate built-in default pricing for previously unpriced rows now in DEFAULT_RATES."""
    if not isinstance(getattr(db, "conn", None), sqlite3.Connection):
        return
    with db.lock, db.conn as conn:
        _backfill_conn(conn, owner_id, session_id=session_id, since=since)


def save_rates(db, owner_id, table: RateTable):
    """Reprice only changed models in the same transaction as the setting."""
    key = f"desktop_drive_rates:{owner_id}"
    rates = table.model_dump()["rates"]
    with db.lock, db.conn as conn:
        old = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        previous = json.loads(old[0]) if old else {}
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, json.dumps(rates)))
        for name in rates.keys() | previous.keys():
            vendor, model = name.split(":", 1)
            if vendor in LOCAL or previous.get(name) == rates.get(name):
                continue
            params = (owner_id, vendor, model)
            where = " WHERE owner_id=? AND vendor=? AND model=?"
            if name not in rates:
                conn.execute("UPDATE desktop_drive_usage SET cost_usd=base_cost_usd,"
                             "priced=base_cost_usd IS NOT NULL" + where, params)
            else:
                conn.execute(f"UPDATE desktop_drive_usage SET priced=1, cost_usd={_COST_SQL}" + where
                             + " AND (input_tokens>0 OR output_tokens>0 OR audio_seconds>0)",
                             (*_rate_args(rates[name]), *params))
        _backfill_conn(conn, owner_id)


def record_usage(db, owner_id, session_id, *, role, vendor, model, input_tokens=0, cached_tokens=0,
                 output_tokens=0, audio_seconds=0.0, provider_cost_usd=None):
    try:
        prompt, output = _tokens(input_tokens), _tokens(output_tokens)
        cached = min(prompt, _tokens(cached_tokens))
        seconds = min(_number(audio_seconds), 86400.)
        vendor, model = str(vendor).strip()[:64], str(model).strip()[:200]
        key = f"{vendor}:{model}"
        base = _number(provider_cost_usd, None)
        if base is None:
            base = _estimate(DEFAULT_RATES.get(key), prompt, cached, output, seconds)
        override = _custom(db, owner_id).get(key)
        # A stream closed before usage arrived has no units to reprice, even with an override.
        cost = _estimate(override, prompt, cached, output, seconds)
        if cost is None:
            cost = base
        if vendor in LOCAL:
            cost = base = 0.
        db._exec("""INSERT INTO desktop_drive_usage
            (ts, owner_id, session_id, role, vendor, model, input_tokens, cached_tokens, output_tokens,
             audio_seconds, cost_usd, priced, base_cost_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (time.time(), owner_id, session_id, role, vendor, model, prompt, cached, output,
             seconds, cost, int(cost is not None), base))
    except Exception:
        logging.getLogger(__name__).warning("Could not record desktop usage")


def _totals(rows):
    result = {key: sum(row[key] for row in rows) for key in (
        "calls", "input_tokens", "cached_tokens", "output_tokens", "audio_seconds", "cost_usd",
        "priced_calls", "unpriced_calls",
    )}
    result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    result["is_local"] = bool(rows) and all(row["is_local"] for row in rows)
    return result


def _groups(db, owner, condition, bound):
    for row in db._exec(f"""SELECT vendor, model, role, COUNT(*) calls,
            SUM(input_tokens) input_tokens, SUM(cached_tokens) cached_tokens,
            SUM(output_tokens) output_tokens, SUM(audio_seconds) audio_seconds,
            TOTAL(cost_usd) cost_usd, SUM(priced) priced_calls, COUNT(*)-SUM(priced) unpriced_calls
        FROM desktop_drive_usage WHERE owner_id=? AND {condition} GROUP BY vendor, model, role
        ORDER BY TOTAL(cost_usd) DESC, SUM(input_tokens + output_tokens) DESC""", (owner, bound)):
        yield dict(row, total_tokens=row["input_tokens"] + row["output_tokens"],
                   is_local=row["vendor"] in LOCAL)


def session_usage(db, owner_id, session_id):
    try:
        backfill_default_rates(db, owner_id, session_id=session_id)
        return _totals(list(_groups(db, owner_id, "session_id=?", session_id)))
    except Exception:
        return _totals([])


def usage_summary(db, owner_id, window="7d"):
    now = time.time()
    since = (datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
             if window == "today" else now - {"7d": 7, "30d": 30}[window] * 86400)
    backfill_default_rates(db, owner_id, since=since)
    rates = _custom(db, owner_id)
    rows = list(_groups(db, owner_id, "ts>=?", since))
    for row in rows:
        key = f"{row['vendor']}:{row['model']}"
        row["effective_rate"] = _rate() if row["is_local"] else rates.get(key, DEFAULT_RATES.get(key))
    roles = {role: _totals([r for r in rows if r["role"] == role]) for role in ROLES}
    return dict(window=window, since=since, totals=_totals(rows), by_role=roles, by_model=rows,
                custom_rates=rates, default_rates=DEFAULT_RATES)


def clear_usage(db, owner_id):
    db._exec("DELETE FROM desktop_drive_usage WHERE owner_id=?", (owner_id,))


class SessionMeter:
    def record_usage(self, *, role, vendor, model, input_tokens=0, cached_tokens=0,
                     output_tokens=0, audio_seconds=0.0, provider_cost_usd=None):
        owner = self.device["owner_id"]
        record_usage(self.db, owner, self.id, role=role, vendor=vendor, model=model,
                     input_tokens=input_tokens, cached_tokens=cached_tokens, output_tokens=output_tokens,
                     audio_seconds=audio_seconds, provider_cost_usd=provider_cost_usd)
        self.hub.changed(owner)
