"""Versioned attach-preset documents. Keep formatting separate from wire metadata."""

import re
import tomllib
import uuid

import tomlkit
from pydantic import ConfigDict, ValidationError
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import InlineTable

from .preset_contracts import PresetIn
from .preset_traits import TRAIT_DEFAULTS, requested_traits

RESERVED = {"status", "export", "import"}
FIELDS = ("title", "name", "adapter", "command", *TRAIT_DEFAULTS,
          "max_instances", "auto_compact_tokens", "max_compactions")


class FilePreset(PresetIn):
    model_config = ConfigDict(strict=True, extra="forbid")


def check_id(key):
    if key.lower() in RESERVED or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", key):
        raise ValueError(f"invalid or reserved preset id {key!r}")


def legacy_id(key):
    if not isinstance(key, str):
        return None
    try:
        check_id(key)
    except ValueError:
        return None
    try:
        uuid.UUID(key)
    except ValueError:
        return key
    return None


def slug(name, taken):
    base = re.sub("[^a-z0-9]+", "-", name.lower()).strip("-") or "preset"
    key = base
    number = 1
    while key in taken or key in RESERVED:
        number += 1
        key = f"{base}-{number}"
    return key


def check_fields(title, name, adapter, adapters):
    from .runtime import NAME_RE, RESERVED_NAMES

    if not title.strip():
        raise ValueError("preset needs a title")
    if not NAME_RE.fullmatch(name):
        raise ValueError("name must be alphanumeric ([A-Za-z0-9_.-], max 32)")
    if name.lower() in RESERVED_NAMES:
        raise ValueError(f"name {name!r} is a reserved handle")
    if adapter not in adapters:
        raise ValueError(f"unknown adapter {adapter!r}, expected one of {sorted(adapters)}")


def parse_entry(key, values, adapters):
    check_id(key)
    body = FilePreset.model_validate(values)
    check_fields(body.title, body.name, body.adapter, adapters)
    flags = {k: values[k] for k in TRAIT_DEFAULTS if k in values}
    traits = requested_traits(body.adapter, flags)
    for field, flag in flags.items():
        if flag != traits[field]:
            raise ValueError(f"{field} must be {traits[field]} for adapter {body.adapter}")
    return {"id": key, **body.model_dump(), **traits}


def parse(source, adapters):
    try:
        data = tomllib.loads(source)
    except (ValueError, RecursionError) as exc:
        detail = str(exc)
        if "at end of document" in detail:
            line = source.count("\n") + 1
            col = len(source.rpartition("\n")[2]) + 1
            detail = detail.replace("at end of document", f"at line {line}, column {col}")
        raise ValueError(f"Invalid TOML: {detail}") from exc
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Expected version = 1")
    if extra := data.keys() - {"version", "presets"}:
        raise ValueError(f"Unknown top-level field: {sorted(extra)[0]}")
    tables = data.get("presets", {})
    if not isinstance(tables, dict):
        raise ValueError("Expected [presets.<id>] tables")
    errors = []
    rows = {}
    for key, values in tables.items():
        try:
            rows[key] = parse_entry(key, values, adapters)
        except ValidationError as exc:
            for issue in exc.errors():
                field = ".".join(map(str, issue["loc"]))
                errors.append(f"presets.{key}.{field}: {issue['msg']}")
        except ValueError as exc:
            errors.append(f"presets.{key}: {exc}")
    if errors:
        raise ValueError("\n".join(errors))
    return rows


def _value(field, value):
    if field == "command" and '"' in value and not re.search(r"['\x00-\x1f\x7f]", value):
        return tomlkit.string(value, literal=True)
    return value


def render(rows, *, source="", previous=None, imported=""):
    """Edit only changed tables and fields, then check the complete result independently."""
    try:
        # A fresh catalog has no local comments to reconcile. Retain the
        # imported preamble and table ordering as well as inline notes.
        if imported and source.strip() in ("", "version = 1"):
            source, imported = imported, ""
        doc = tomlkit.parse(source)
        if "version" not in doc:
            doc.add("version", 1)
        if "presets" not in doc and rows:
            doc.add("presets", tomlkit.table())
        # Dotted assignments can split the presets table into several
        # fragments. Insert new headers after all of them, never in the
        # middle where later dotted keys would belong to the new header.
        dotted = any(k and k.is_dotted() for k, _ in doc.body)
        incoming = tomlkit.parse(imported).get("presets", {}) if imported else {}
        for key in list(doc.get("presets", {})):
            if key not in rows:
                del doc["presets"][key]
        tables = doc.get("presets", {})
        additions = tomlkit.table(is_super_table=True) if dotted else tables
        for key, row in rows.items():
            old = (previous or {}).get(key)
            if old == row:
                continue
            if key in tables:
                table = tables[key]
            else:
                if isinstance(tables, InlineTable):
                    additions[key] = tomlkit.inline_table()
                else:
                    additions[key] = incoming.get(key, tomlkit.table())
                table = additions[key]
            # Avoid appending implicit defaults after a comment introducing
            # the next table. A change of emitter can change trait defaults.
            same_defaults = old and old["emitter"] == row["emitter"]
            for field in FIELDS:
                value = row[field]
                if same_defaults and old[field] == value:
                    continue
                if value is None:
                    if field in table:
                        del table[field]
                elif table.get(field) != value:
                    table[field] = _value(field, value)
        if dotted and additions:
            doc.append("presets", additions)
        result = tomlkit.dumps(doc)
    except (TOMLKitError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ValueError(f"Cannot edit preset TOML: {exc}") from exc
    verified = parse(result, {row["adapter"] for row in rows.values()})
    if verified != {key: {k: v for k, v in row.items() if k != "created_at"}
                    for key, row in rows.items()}:
        raise ValueError("Serialized TOML changed preset values")
    return result
