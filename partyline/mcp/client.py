"""Bounded HTTP client for an attachment's existing Partyline credential."""

from __future__ import annotations

import http.client
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import threading
from urllib.parse import quote, urlsplit

from ..agent_client import load_connection

MAX_RESPONSE = 2 * 1024 * 1024
MAX_UPLOAD = 20 * 1024 * 1024
MAX_MODEL_UPLOAD = 64 * 1024 * 1024
MAX_DOWNLOAD = 20 * 1024 * 1024
CHUNK = 64 * 1024


class ApiError(Exception):
    """Short, safe error returned by the authenticated API."""


class PartylineClient:
    def __init__(self, connection_path: str | None = None):
        path = connection_path or os.environ.get("PARTYLINE_MCP_CONNECTION")
        if not path:
            raise ValueError("PARTYLINE_MCP_CONNECTION is required")
        self.connection = load_connection(path)
        self._active_lock = threading.Lock()
        self._active_connections = set()
        self._interrupted = False

    @property
    def home(self) -> str:
        return self.connection["conversation_id"]

    def request(self, method: str, path: str, payload=None, timeout: float = 30):
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if body is not None:
            headers["Content-Length"] = str(len(body))
        response = self._send(method, path, body, headers, MAX_RESPONSE, timeout)
        try:
            return json.loads(response.decode("utf-8")) if response else {}
        except (UnicodeError, ValueError) as exc:
            raise ApiError("Partyline returned an invalid JSON response") from exc

    # Set by the MCP server: revisions and live-stream state for the MCP capability cache.
    watch_version = None
    watch_live = None

    def capabilities(self, conv_id: str | None = None) -> dict:
        """Capabilities as the server states them; target reads are cached per target revision."""
        version = self.watch_version(conv_id) if conv_id and self.watch_version else None
        live = bool(self.watch_live and self.watch_live())
        kept = self.__dict__.setdefault("_line_states", {})
        if conv_id and (hit := kept.get(conv_id)) and (
                hit[0] == version if version is not None else live):
            return dict(hit[1])
        path = "/api/capabilities"
        if conv_id:
            path += "?conv_id=" + quote(conv_id, safe="")
        result = self.request("GET", path)
        result = result if isinstance(result, dict) else {}
        # Only an id is kept: a ref (tag, handle, name) can start naming another line unannounced.
        if live and result.get("capability_version") and result.get("target_conv_id") == conv_id \
                and (version is None or result["capability_version"] == version):
            if len(kept) > 64:
                kept.clear()
            kept[conv_id] = (result["capability_version"], result)
        return dict(result)

    def capability_stream(self):
        """Yield each capability revision the server pushes, the current one first.

        The read has no deadline: only a pushed line, the server closing the stream, or
        ``interrupt`` ends it. TCP keepalive notices a peer that vanished without closing.
        """
        connection = self._origin()
        with self._active_lock:
            if self._interrupted:
                raise OSError("MCP bridge is shutting down")
            self._active_connections.add(connection)
        try:
            connection.connect()
            connection.sock.settimeout(None)
            connection.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            connection.request("GET", "/api/capability-stream", headers={
                "Authorization": "Bearer " + self.connection["token"]})
            response = connection.getresponse()
            if response.status < 200 or response.status >= 300:
                raise self._error(response.status, response.read(32 * 1024))
            while line := response.readline(MAX_RESPONSE + 1):
                try:
                    update = json.loads(line)
                except (ValueError, AttributeError):
                    update = None
                if not isinstance(update, dict) or not isinstance(update.get("version"), str):
                    raise ApiError("Partyline returned an invalid capability version")
                targets = update.get("targets")
                if targets is None:
                    yield update["version"]  # older servers send home-only string revisions
                    continue
                if not isinstance(targets, dict) or any(
                        not isinstance(target, str) or not isinstance(token, str)
                        for target, token in targets.items()):
                    raise ApiError("Partyline returned invalid target capability versions")
                yield {"version": update["version"], "targets": targets}
        finally:
            with self._active_lock:
                self._active_connections.discard(connection)
            connection.close()

    def interrupt(self):
        """Interrupt outstanding HTTP reads when the stdio bridge shuts down."""
        with self._active_lock:
            self._interrupted = True
            connections = list(self._active_connections)
        for connection in connections:
            if connection.sock:
                try:
                    connection.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            connection.close()

    def _origin(self):
        base = urlsplit(self.connection["api"])
        port = base.port or (443 if base.scheme == "https" else 80)
        cls = http.client.HTTPSConnection if base.scheme == "https" else http.client.HTTPConnection
        return cls(base.hostname, port, timeout=30)

    def _send(self, method: str, path: str, body: bytes | None, headers: dict,
              limit: int, timeout: float = 30) -> bytes:
        if not path.startswith("/api/") or "\r" in path or "\n" in path:
            raise ValueError("request path must be a local /api/ path")
        connection = self._origin()
        connection.timeout = timeout  # http.client reads it when it connects
        with self._active_lock:
            if self._interrupted:
                connection.close()
                raise OSError("MCP bridge is shutting down")
            self._active_connections.add(connection)
        try:
            headers = {**headers, "Authorization": "Bearer " + self.connection["token"]}
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status < 200 or response.status >= 300:
                detail = response.read(32 * 1024)
                raise self._error(response.status, detail)
            length = response.getheader("Content-Length")
            if length and int(length) > limit:
                raise ApiError(f"response exceeds the {limit}-byte MCP limit")
            chunks = []
            total = 0
            while chunk := response.read(CHUNK):
                total += len(chunk)
                if total > limit:
                    raise ApiError(f"response exceeds the {limit}-byte MCP limit")
                chunks.append(chunk)
            return b"".join(chunks)
        except (OSError, http.client.HTTPException) as exc:
            exc.partyline_method = method  # a failed read is safe to repeat; a write may have landed
            raise
        finally:
            with self._active_lock:
                self._active_connections.discard(connection)
            connection.close()

    @staticmethod
    def _error(status: int, raw: bytes) -> ApiError:
        try:
            data = json.loads(raw.decode("utf-8"))
            detail = data.get("detail", "") if isinstance(data, dict) else ""
        except (UnicodeError, ValueError):
            detail = ""
        detail = detail if isinstance(detail, str) else ""
        lines = [" ".join(line.split()) for line in detail.splitlines() if line.strip()]
        if len(lines) > 1:
            # The server bounds structured notices at whole entries. Preserve
            # their instructions and entries instead of cutting mid-word.
            kept = []
            for line in lines:
                if sum(len(item) + 1 for item in kept) + len(line) > 3000:
                    kept.append(f"+{len(lines) - len(kept)} more lines")
                    break
                kept.append(line)
            detail = "\n".join(kept)
        else:
            detail = " ".join(detail.split())[:300]
        return ApiError(f"Partyline HTTP {status}" + (f": {detail}" if detail else ""))

    def upload(self, conv_id: str, file_path: str, *, client_key: str,
               title: str = "",
               description: str = "", body: str = "", max_upload: int | None = None) -> dict:
        max_upload = MAX_UPLOAD if max_upload is None else max_upload
        if not client_key or len(client_key) > 64:
            raise ValueError("upload requires a stable client_key of 1 to 64 characters")
        if len(title) > 200 or len(description) > 2000 or len(body) > 3000:
            raise ValueError("upload metadata exceeds Partyline's field limits")
        path = Path(file_path)
        stat = path.stat()
        if not path.is_file() or stat.st_size > max_upload:
            raise ValueError(f"upload must be a regular file no larger than {max_upload} bytes")
        boundary = "partyline-" + secrets.token_hex(16)
        filename = path.name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        prefix = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n"
        ).encode()
        fields = []
        for key, value in (("title", title), ("description", description), ("body", body),
                           ("client_key", client_key)):
            if value:
                fields.append((f"--{boundary}\r\nContent-Disposition: form-data; "
                               f"name=\"{key}\"\r\n\r\n{value}\r\n").encode())
        suffix = b"\r\n" + b"".join(fields) + f"--{boundary}--\r\n".encode()
        target = f"/api/conversations/{quote(conv_id, safe='')}/files"
        conn = self._origin()
        try:
            conn.putrequest("POST", target)
            conn.putheader("Authorization", "Bearer " + self.connection["token"])
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(len(prefix) + stat.st_size + len(suffix)))
            conn.endheaders()
            conn.send(prefix)
            sent = 0
            with path.open("rb") as stream:
                while chunk := stream.read(CHUNK):
                    sent += len(chunk)
                    if sent > max_upload or sent > stat.st_size:
                        raise ValueError("file changed while it was being uploaded")
                    conn.send(chunk)
            if sent != stat.st_size:
                raise ValueError("file changed while it was being uploaded")
            conn.send(suffix)
            response = conn.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ApiError("response exceeds the MCP limit")
            if response.status < 200 or response.status >= 300:
                raise self._error(response.status, raw)
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def upload_files(self, conv_id: str, paths: list[str], *, client_key: str,
                     title: str = "", description: str = "", body: str = "") -> dict:
        from .uploads import upload_files

        return upload_files(self, conv_id, paths, client_key=client_key,
                            title=title, description=description, body=body)

    def download(self, file_id: str, variant: str, destination: str) -> dict:
        if variant not in {"original", "thumb", "slim", "readable"}:
            raise ValueError("variant must be original, thumb, slim, or readable")
        target = Path(destination)
        path = f"/api/media/{quote(file_id, safe='')}/{variant}"
        conn = self._origin()
        created = False
        total = 0
        try:
            conn.request("GET", path, headers={
                "Authorization": "Bearer " + self.connection["token"]})
            response = conn.getresponse()
            if response.status < 200 or response.status >= 300:
                raise self._error(response.status, response.read(32 * 1024))
            length = response.getheader("Content-Length")
            if length and int(length) > MAX_DOWNLOAD:
                raise ApiError(f"download exceeds the {MAX_DOWNLOAD}-byte MCP limit")
            with target.open("xb") as output:
                created = True
                os.chmod(target, 0o600)
                while chunk := response.read(CHUNK):
                    total += len(chunk)
                    if total > MAX_DOWNLOAD:
                        raise ApiError(f"download exceeds the {MAX_DOWNLOAD}-byte MCP limit")
                    output.write(chunk)
            from .image_dimensions import image_dimensions
            return {**image_dimensions(target), "path": str(target), "bytes": total,
                    "content_type": response.getheader("Content-Type") or "application/octet-stream"}
        except Exception as exc:
            if created:
                target.unlink(missing_ok=True)
            if isinstance(exc, (OSError, http.client.HTTPException)):
                exc.partyline_method = "GET"
            raise
        finally:
            conn.close()
