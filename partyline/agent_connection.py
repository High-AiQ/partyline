"""Private, per-attachment API coordinates for tools that filter their environment."""

import json
import logging
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile

from .adapters.briefing import child_env
from .storage_removal import is_link

logger = logging.getLogger(__name__)


def connection_directory(db_path: str) -> Path:
    return Path(str(db_path) + ".agent-connections")


def provision_connection(db_path: str, att: dict) -> None:
    """Publish atomically; never include a credential in a prompt or command.

    Both spawn paths come through here, so this is also where the
    attachment's private temp directory is (re-)ensured (5.12): idempotent
    per id, the same id always resumes into the same directory.
    """
    from .attachment_tmp import ensure_tmp_dir

    att["tmp_dir"] = ensure_tmp_dir(att)
    if not att.get("api_token"):
        raise ValueError("attachment has no machine credential")
    directory = connection_directory(db_path)
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if os.name == 'nt':
        from .windows_private import secure_directory
        secure_directory(directory)
    elif not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("unsafe agent connection directory")
    if os.name != 'nt' and stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("agent connection directory must have mode 0700")
    coordinates = child_env({}, att)
    payload = {"api": coordinates["PARTYLINE_API"], "token": att["api_token"],
               "conversation_id": att["conv_id"], "attachment_id": att["id"],
               "handle": att["name"]}
    # Attachment IDs originate in the server, but reject path traversal at this boundary.
    ident = str(att["id"])
    if not ident or Path(ident).name != ident or ident in (".", ".."):
        raise ValueError("invalid attachment ID")
    target = directory / (ident + ".json")
    fd, scratch = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(payload, stream)
        if os.name == 'nt':
            secure_directory(scratch, directory=False)
        os.replace(scratch, target)
    finally:
        if os.path.exists(scratch):
            os.unlink(scratch)
    client = Path(__file__).with_name("agent_client.py")
    att['_agent_connection_file'] = str(target)
    arguments = [sys.executable, str(client), '--connection', str(target)]
    if os.name == 'nt':
        from .windows_shell import quote
        att['agent_command'] = '& ' + ' '.join(quote(argument) for argument in arguments)
        att['agent_shell'] = 'PowerShell'
    else:
        att['agent_command'] = shlex.join(arguments)
    from .mcp_attach import write_config  # lazy: mcp_attach imports this module

    write_config(db_path, att)


def remove_connection(db_path: str, att_id: str) -> None:
    if Path(att_id).name != att_id or att_id in (".", ".."):
        raise ValueError("invalid attachment ID")
    directory = connection_directory(db_path)
    if is_link(directory):  # provisioning refuses a linked root, so nothing behind it is ours
        logger.warning("kept the connection of %s: %s is a link", att_id, directory)
        return
    (directory / (att_id + ".json")).unlink(missing_ok=True)
    from .mcp_attach import remove_config

    remove_config(db_path, att_id)


def connection_hint(att: dict) -> str:
    """Resumed contexts did not receive a new joining briefing."""
    shell = f" Run in {att['agent_shell']}." if att.get('agent_shell') else ''
    return ("Partyline API helper (works without inherited environment): `"
            + att["agent_command"] + "`; use `context` or `request METHOD /api/... --json-file PATH`."
            + shell)


def bind_connection_hint(att: dict) -> None:
    """Deliver resumed connection instructions once, alongside the existing rider."""
    original = att["digest_rider"]
    pending = True

    def rider() -> str:
        nonlocal pending
        text = original()
        if pending:
            pending = False
            return "\n".join(part for part in (text, connection_hint(att)) if part)
        return text

    def reset() -> None:
        nonlocal pending
        pending = True
        if callable(reset_original := getattr(original, "reset_one_shot", None)):
            reset_original()

    rider.reset_one_shot = reset  # type: ignore[attr-defined]
    att["digest_rider"] = rider
