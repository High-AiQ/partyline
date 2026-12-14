"""Preview and apply use the same ID-based comparison against a catalog snapshot."""

from .preset_contracts import ImportPreview, ImportSummary
from .preset_store import ordered
from .preset_toml import FIELDS, parse


def diff(current, incoming, mode):
    items = []
    summary = ImportSummary().model_dump()

    def add_item(row, action, fields):
        summary[action] += 1
        items.append(dict(id=row["id"], name=row["name"], title=row["title"],
                          action=action, changed_fields=fields))

    for key, row in incoming.items():
        old = current.get(key)
        changed = [field for field in FIELDS if old and old[field] != row[field]]
        action = "add" if not old else "update" if changed else "unchanged"
        add_item(row, action, changed)
    if mode == "replace":
        for key, row in current.items():
            if key not in incoming:
                add_item(row, "remove", [])
    return ImportPreview(valid=True, errors=[], mode=mode, items=items, summary=summary)


def preview(store, body, adapters):
    try:
        incoming = parse(body.toml, adapters)
    except ValueError as exc:
        return ImportPreview(valid=False, errors=str(exc).splitlines(), mode=body.mode,
                             items=[], summary=ImportSummary())
    return diff({row["id"]: row for row in store.list()}, incoming, body.mode)


def apply(store, body, adapters):
    with store.edit(imported=body.toml) as rows:
        incoming = parse(body.toml, adapters)
        plan = diff(rows, incoming, body.mode)
        for item in plan.items:
            if item.action == "remove":
                del rows[item.id]
            elif item.action != "unchanged":
                store.put(rows, item.id, incoming[item.id])
        return dict(presets=ordered(rows), summary=plan.summary)
