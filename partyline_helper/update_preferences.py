"""Persist the helper update preference alongside its pairing credentials."""
import json

from .config import config_path, save_config


def read(path=None):
    try:
        data = json.loads((path or config_path()).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def enabled():
    return read().get("auto_update") is True


def set_enabled(value):
    data = read()
    value = bool(value)
    if data.get("auto_update", False) != value:
        data["auto_update"] = value
        save_config(data, config_path())
    return value


def failed_version(version):
    data = read()
    data["failed_update"] = version
    save_config(data, config_path())
