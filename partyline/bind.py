"""Bind-address configuration for the partyline server."""

import argparse
import logging
import os
import tomllib
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import uvicorn

from . import asr_presets, features
from .log_filter import AccessQueryFilter
from .screen_protocol import MAX_FRAME_BYTES


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8642
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BindConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT


def _bind_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="serve partyline")
    parser.add_argument("--host", help="address to bind")
    parser.add_argument("--port", type=int, help="port to bind")
    parser.add_argument("--instance-name", help="optional label shown by the client")
    parser.add_argument("--config", type=lambda value: Path(value).expanduser(),
                        help="TOML configuration file")
    return parser


def parse_bind_args(argv: Sequence[str]) -> argparse.Namespace:
    return _bind_parser().parse_args(list(argv))


def _valid_host(value: object, source: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source} host must be a non-empty string")
    host = value.strip()
    if host.startswith("[") or host.endswith("]"):
        if not (host.startswith("[") and host.endswith("]")):
            raise ValueError(f"{source} host must be a valid address")
        host = host[1:-1].strip()
    if not host or "[" in host or "]" in host:
        raise ValueError(f"{source} host must be a valid address")
    return host


def _valid_port(value: object, source: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{source} port must be an integer from 1 to 65535")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{source} port must be an integer from 1 to 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"{source} port must be an integer from 1 to 65535")
    return port


def resolve_bind(
    argv: Sequence[str] | argparse.Namespace,
    env: Mapping[str, str],
    config_dict: Mapping[str, object],
) -> tuple[str, int]:
    """Resolve bind settings with CLI, environment, config, and default precedence."""
    args = argv if isinstance(argv, argparse.Namespace) else parse_bind_args(argv)
    server = config_dict.get("server", {})
    if not isinstance(server, Mapping):
        raise ValueError("[server] configuration must be a table")

    host = server.get("host", DEFAULT_HOST)
    port = server.get("port", DEFAULT_PORT)
    if "PARTYLINE_HOST" in env:
        host = env["PARTYLINE_HOST"]
    if "PARTYLINE_PORT" in env:
        port = env["PARTYLINE_PORT"]
    if args.host is not None:
        host = args.host
    if args.port is not None:
        port = args.port
    return _valid_host(host, "bind"), _valid_port(port, "bind")


def resolve_instance_name(
    argv: Sequence[str] | argparse.Namespace,
    env: Mapping[str, str],
    config_dict: Mapping[str, object],
) -> str | None:
    """Resolve an optional, deployment-neutral instance label."""
    args = argv if isinstance(argv, argparse.Namespace) else parse_bind_args(argv)
    instance = config_dict.get("instance", {})
    if not isinstance(instance, Mapping):
        raise ValueError("[instance] configuration must be a table")
    name = instance.get("name")
    if "PARTYLINE_INSTANCE_NAME" in env:
        name = env["PARTYLINE_INSTANCE_NAME"]
    if args.instance_name is not None:
        name = args.instance_name
    if name is None:
        return None
    if not isinstance(name, str) or not name.strip():
        raise ValueError("instance name must be a non-empty string")
    return name.strip()


def apply_server_config(state, args, env, config_dict) -> tuple[str, int]:
    """Resolve configuration once and attach it to the ASGI application state."""
    host, port = resolve_bind(args, env, config_dict)
    state.bind = BindConfig(host, port)
    state.instance_name = resolve_instance_name(args, env, config_dict)
    features.install(features.resolve(env, config_dict))
    asr_presets.install(config_dict, env)
    return host, port


def load_bind_config(path: Path | None = None) -> dict:
    """Load an explicit config or the first existing default config file."""
    explicit = path is not None
    if path is not None:
        if not path.is_file():
            raise RuntimeError(f"config file does not exist: {path}")
        candidates = [path]
    else:
        candidates = [
            Path.cwd() / "partyline.toml",
            Path.home() / ".config" / "partyline" / "config.toml",
        ]
    for config_path in candidates:
        if not config_path.is_file():
            continue
        try:
            config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise RuntimeError(f"could not read config file {config_path}") from exc
        if "server" not in config and not explicit:
            continue
        logger.info("using bind config %s", config_path)
        return config
    logger.info("no bind config file found")
    return {}


def load_dotenv(path: str = ".env"):
    """Merge a local .env into the environment attached processes inherit.

    Credentials for an attached CLI have to reach it somehow, and the two bad
    answers are baking them into a stored command or exporting them from a shell
    profile. A gitignored .env next to the server is the third option. Variables
    already set in the real environment always win, so an inline
    `KEY=... uv run partyline` still overrides the file.
    """
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def forwarded_allow_ips(env: Mapping[str, str]) -> str:
    """Which upstream addresses are allowed to speak for the real client.

    A reverse proxy terminates TLS and forwards plain HTTP, so unless uvicorn
    trusts that proxy's `X-Forwarded-Proto` the server builds every absolute
    URL with the wrong scheme. That is not cosmetic: a media URL handed to a
    process as `http://…` answers `301` to the https origin, and a plain curl
    saves the seventeen-byte redirect body under the name of the file it was
    asked to fetch. Uvicorn's default trusts the loopback alone — right for a
    proxy on this host, silently wrong for one anywhere else.

    Naming an address here is a deliberate grant: whatever is trusted can lie
    about the scheme and about who the client is. That is why the default stays
    narrow and widening it is a thing someone has to write down.
    """
    return (env.get("PARTYLINE_FORWARDED_ALLOW_IPS") or "").strip() or DEFAULT_HOST


def uvicorn_config(app, host: str, port: int, env: Mapping[str, str] | None = None):
    """The server's uvicorn settings, proxy trust included."""
    log_config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["filters"] = {"strip_query": {"()": AccessQueryFilter}}
    for name in ("uvicorn.error", "uvicorn.access"):
        log_config["loggers"][name]["filters"] = ["strip_query"]
    # The app's loggers stay at WARNING; voice takes, process stop audits, and desktop drive diagnostics
    # must still reach the journal.
    for name in (
        "transcribe_routes", "line_process_routes", "attachment_stop_audit",
        "self_detach", "desktop_drive_log", "desktop_drive_loop",
        "desktop_drive_motor", "desktop_drive_openai_ws",
    ):
        log_config["loggers"][f"partyline.{name}"] = {
            "handlers": ["default"], "level": "INFO", "propagate": False}
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="info",
        ws_max_size=MAX_FRAME_BYTES,
        log_config=log_config,
        proxy_headers=True,
        forwarded_allow_ips=forwarded_allow_ips(os.environ if env is None else env),
    )


class StreamClosingServer(uvicorn.Server):
    """Ends the server's open response streams before uvicorn waits on its connections.

    uvicorn stops listening and then waits, with no limit, for every request to finish.
    A stream that only ends when the client leaves would hold each restart open.
    """

    def __init__(self, config, close_streams):
        super().__init__(config)
        self.close_streams = close_streams

    async def shutdown(self, sockets=None):
        self.close_streams()
        await super().shutdown(sockets)

