from .config import config_path


def path():
    return config_path().parent / "update-recovery.json"
