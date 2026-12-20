"""Paired helper and authenticated line clients."""
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from partyline import auth_store, auth_tokens
from partyline.auth_guard import install_auth_guard
from partyline.db import Db
from partyline.media import MediaStore
from partyline.runtime import ChatRuntime
from partyline.screen_routes import register_screen_routes


class DeviceFixture:
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.open_server()
        self.owner = auth_store.create_user(self.db, "owner@example.test", "owner", "unused")
        self.other_user = auth_store.create_user(self.db, "other@example.test", "other", "unused")
        for line in ("paired", "alpha", "beta", "empty"):
            self.db.create_conversation(line, line.title())
        for ident, line in (("a", "alpha"), ("b", "beta"), ("peer", "alpha"), ("ended", "empty")):
            self.db.add_attachment(ident, line, ident, "raw", ["shell"], "/tmp", "activation-" + ident)
        self.db.set_attachment_status("ended", "detached", "activation-ended")
        code = self.hub.issue_pair_code(self.owner["id"], "alpha")
        device_id, _, _, _ = self.hub.claim_pair_code(code, "Computer", "test")
        self.sent = []
        self.device = {"id": device_id, "owner_id": self.owner["id"], "conv_id": "alpha",
                       "name": "Computer", "monitors": [], "helper_version": "1.2.0",
                       "socket": SimpleNamespace(send_json=self.receive)}
        self.hub.devices[device_id] = self.device

    def open_server(self):
        self.db = Db(str(Path(self.tmp.name) / "test.db"))
        self.runtime = ChatRuntime(self.db)
        app = FastAPI()
        install_auth_guard(app, self.db)
        self.store = MediaStore(self.db, Path(self.tmp.name) / "media")
        self.hub = register_screen_routes(app, self.runtime, self.store)
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    async def restart_server(self):
        await self.client.aclose()
        self.db.close()
        self.open_server()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.db.close()
        self.tmp.cleanup()

    async def receive(self, message):
        self.sent.append(message)

    def machine(self, ident):
        return {"Authorization": "Bearer " + auth_store.ensure_api_token(self.db, ident)}

    def human(self, user):
        return {"Authorization": "Bearer " + auth_tokens.create_access_token(
            auth_tokens.signing_secret(self.db), user["id"])}
