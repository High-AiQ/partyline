"""Secrets only the server may read: ``PARTYLINE_SECRET_*``.

An attached process inherits the server's environment on purpose, so its CLI finds
its own API keys. A broker password or webhook token is different: the server uses it
on a captain's behalf and no process may see it. Every environment handed to code a
process controls goes through ``scrub_server_secrets``; configuration stores only the
variable's name, never its value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from fastapi import HTTPException

PREFIX = "PARTYLINE_SECRET_"


def scrub_server_secrets(env: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``env`` without any server-only secret."""
    return {key: value for key, value in env.items() if not key.startswith(PREFIX)}


def server_child_env(**extra: str) -> dict[str, str]:
    """The environment of the server's own git calls, which can run a repository's hooks and filters."""
    return scrub_server_secrets(os.environ) | extra


def available_secret_envs() -> list[str]:
    """The names, never the values, of the secrets this server was started with."""
    return sorted(key for key in os.environ if key.startswith(PREFIX))


def resolve_server_secret(env_name: str | None) -> str | None:
    """The secret stored under ``env_name``; None when no name is given or it is unset.

    The refusal does not repeat the name: what was typed there may be the secret itself.
    """
    if not env_name:
        return None
    if not env_name.startswith(PREFIX):
        raise HTTPException(422, f"a secret is named by an environment variable starting with {PREFIX}")
    return os.environ.get(env_name)
