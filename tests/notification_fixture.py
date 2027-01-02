"""A line, an isolated database and a webhook endpoint that answers in process."""

import tempfile
import unittest
from unittest.mock import patch

import httpx

from partyline import notification_providers, notification_store as store
from partyline.db import Db

SECRET = "PARTYLINE_SECRET_HOOK"
HOOK = {"url": "https://hooks.example.com:8443/path-token?key=query-token"}


class NotificationFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Db(f"{directory.name}/partyline.db")
        self.addCleanup(self.db.close)
        self.db.create_conversation("line", "My Line")
        environment = patch.dict("os.environ", {SECRET: "hunter2"})
        environment.start()
        self.addCleanup(environment.stop)
        self.requests, self.reply = [], lambda request: httpx.Response(204)

        def answer(request):
            self.requests.append(request)
            return self.reply(request)

        real = httpx.AsyncClient
        client = patch.object(notification_providers.httpx, "AsyncClient",
                              lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs))
        client.start()
        self.addCleanup(client.stop)

    def add(self, name="hook", enabled=True, **config):
        return store.save_provider(self.db, name=name, kind="webhook", enabled=enabled,
                                   config=HOOK | config)["id"]

    def configure(self, **values):
        store.save_line_config(self.db, "line", values)

    def statuses(self):
        return [row["status"] for row in reversed(store.recent_deliveries(self.db, "line"))]
