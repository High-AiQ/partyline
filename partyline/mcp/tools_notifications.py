"""``notify``: a captain's push notification to the people who follow its line."""

from urllib.parse import quote

from .client import ApiError
from .validation import validate_arguments

NAME = "notify"
DESCRIPTION = (
    "Send a push notification to people away from the chat: a decision only they can make, a "
    "failure, or finished work they wait for. It leaves through the provider a person set up for "
    "your line. Nothing is sent, and it is not an error, when the answer says skipped: disabled, "
    "no_provider, deduped or rate_limited. Repeats of a dedupe_key within its cooldown are dropped "
    "unless the severity rises. Never put a secret in it.")


def _text(limit: int, description: str) -> dict:
    return {"type": "string", "minLength": 1, "maxLength": limit, "description": description}


SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["title", "message"],
    "properties": {
        "title": _text(200, "Short headline."),
        "message": _text(4000, "What happened and what is needed."),
        "severity": {"type": "string", "enum": ["info", "warning", "error"],
                     "description": "Default info."},
        "topic": _text(512, "Override the line's topic (MQTT providers)."),
        "group": _text(200, "Group related notifications on the device."),
        "data": {"type": "object", "description": "Extra JSON for the receiver."},
        "dedupe_key": _text(200, "Same subject, same key. Needs cooldown_minutes to drop repeats."),
        "idempotency_key": _text(
            200, "Retry key: repeats within 5 minutes are dropped. Unused with dedupe_key."),
        "cooldown_minutes": {"type": "integer", "minimum": 0, "maximum": 10080,
                             "description": "How long repeats of the key are dropped."}}}


def tool_list(state):
    if "push_notify" not in state.get("actions", []):
        return []
    return [{"name": NAME, "description": DESCRIPTION, "inputSchema": SCHEMA}]


def call(client, name, args, state):
    if not tool_list(state):
        raise ApiError("notify is for the captain of a line, on its own line")
    validate_arguments(SCHEMA, args)
    return client.request(
        "POST", f"/api/conversations/{quote(client.home, safe='')}/notifications/push", dict(args))
