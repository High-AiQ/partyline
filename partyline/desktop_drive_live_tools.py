"""Live-session tool declarations and pure key-ownership helpers."""

from .desktop_drive_tools import gemini_tools, openai_tools

PLANNER_KEY_VERBS = frozenset({"hold", "release", "set_keys", "game_tick"})
LIVE_EXTRA_TOOLS = (
    ("steer", "Redirect the running action without stopping it, e.g. left, higher, shoot.",
     {"text": {"type": "string"}}, ["text"]),
)


def live_tools(provider: str) -> list[dict]:
    """The planner's tool list (one canonical realtime_mode, no zoom) plus the live-only extras."""
    if provider == "openai":
        return [t for t in openai_tools(include_realtime=True) if t["name"] != "zoom"] + [
            {"type": "function", "name": n, "description": d,
             "parameters": {"type": "object", "properties": p, "required": r}}
            for n, d, p, r in LIVE_EXTRA_TOOLS]
    decls = [d for d in gemini_tools(include_realtime=True)[0]["functionDeclarations"] if d["name"] != "zoom"]
    return [{"functionDeclarations": decls + [
        {"name": n, "description": d, "parameters": {"type": "object", "properties": p, "required": r}}
        for n, d, p, r in LIVE_EXTRA_TOOLS]}]


def key_set(verb: str, args: dict) -> set | None:
    """The exact key set a set_keys/game_tick command asks the helper to hold, else None."""
    return set(args["keys"]) if verb in ("set_keys", "game_tick") and "keys" in args else None


def claim_keys(session, owner_id: int, verb: str, args: dict) -> None:
    """Record live ownership before dispatch: DriveSession marks keys held before the helper ACKs."""
    ledger = session.__dict__.setdefault("_live_keys", {})
    if verb == "hold":
        ledger[args["key"]] = owner_id
    elif (keys := key_set(verb, args)) is not None:
        ledger.update(dict.fromkeys(keys, owner_id))


def settle_keys(session, verb: str, args: dict) -> None:
    """Drop ownership of keys the ACKed command released."""
    ledger = session.__dict__.setdefault("_live_keys", {})
    if verb == "release":
        ledger.pop(args["key"], None)
    elif (keys := key_set(verb, args)) is not None:
        for key in [k for k in ledger if k not in keys]:
            del ledger[key]
