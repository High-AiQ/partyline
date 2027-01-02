"""Dispatch rules, the webhook provider and the REST surface of push notifications."""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from partyline import notification_store as store
from partyline.auth_guard import install_auth_guard
from partyline.auth_store import create_user, ensure_api_token
from partyline.auth_tokens import create_access_token, hash_password, signing_secret
from partyline.feature_wiring import register_features
from partyline.hierarchy import set_lead
from partyline.line_rows import erase_line_rows
from partyline.notification_providers import NotificationEvent
from partyline.notification_types import PAYLOAD_FIELDS
from partyline.notifications import dispatch_notification
from partyline.runtime import ChatRuntime
from tests.notification_fixture import HOOK, SECRET, NotificationFixture

SETTINGS = "/api/settings/notification-providers"
LINE = "/api/conversations/line/notifications"


class DispatchTest(NotificationFixture):
    def send(self, now=10_000.0, **event):
        values = {"title": "t", "message": "m", "conv_id": "line", "line": "My Line"} | event
        enforce = values.pop("enforce", True)
        return asyncio.run(dispatch_notification(
            self.db, "line", NotificationEvent(**values), enforce_rate_limit=enforce, now=now))

    def test_an_unconfigured_line_is_an_ordinary_answer(self):
        self.add()
        self.assertEqual(self.send(), {"delivered": 0, "skipped": "disabled", "notified": False})
        self.configure(enabled=True, provider_id=self.add("off", enabled=False))
        self.assertEqual(self.send(), {"delivered": 0, "skipped": "no_provider", "notified": False})
        self.assertEqual((self.requests, self.statuses()), ([], []))

    def test_the_oldest_enabled_provider_is_the_default(self):
        self.add("off", enabled=False)
        self.add("first")
        self.add("second")
        self.configure(enabled=True, topic="team/alerts")
        sent = self.send()
        self.assertEqual((sent["delivered"], sent["notified"], sent["provider"]), (1, True, "first"))
        self.assertEqual(sent["target"], "https://hooks.example.com:8443")
        self.assertEqual(self.statuses(), ["delivered"])

    def test_a_repeat_is_dropped_until_its_cooldown_ends_or_severity_rises(self):
        self.add()
        self.configure(enabled=True)
        outcomes = [self.send(now, dedupe_key="build", severity=severity, cooldown_minutes=10)["notified"]
                    for now, severity in ((0, "warning"), (1, "warning"), (2, "info"), (3, "error"),
                                          (4, "warning"), (5, "error"), (604, "error"))]
        self.assertEqual(outcomes, [True, False, False, True, False, False, True])
        self.assertEqual(self.statuses()[1], "deduped")
        self.assertTrue(self.send(6, dedupe_key="other")["notified"])
        self.assertTrue(self.send(7, dedupe_key="other")["notified"])  # no cooldown: nothing is a repeat

    def test_the_hourly_limit_counts_deliveries_only(self):
        self.add()
        self.configure(enabled=True, rate_limit_per_hour=2)
        self.reply = lambda request: httpx.Response(500)
        self.assertFalse(self.send(0)["notified"])
        self.reply = lambda request: httpx.Response(200)
        self.assertEqual([self.send(now)["notified"] for now in (1, 2)], [True, True])
        self.assertEqual(self.send(3), {"delivered": 0, "skipped": "rate_limited", "notified": False})
        self.assertTrue(self.send(4, enforce=False)["notified"])
        self.assertTrue(self.send(3603)["notified"])
        self.assertEqual(self.statuses(), ["failed", "delivered", "delivered", "rate_limited",
                                           "delivered", "delivered"])

    def test_simultaneous_pushes_share_one_dedupe_decision(self):
        self.add()
        self.configure(enabled=True)
        event = NotificationEvent(title="t", message="m", dedupe_key="same", cooldown_minutes=1)

        async def both():
            return await asyncio.gather(*(dispatch_notification(self.db, "line", event) for _ in range(3)))
        self.assertEqual(sum(result["delivered"] for result in asyncio.run(both())), 1)
        self.assertEqual(len(self.requests), 1)

    def test_a_failed_send_is_recorded_and_can_be_retried(self):
        def broken(request):
            raise httpx.ConnectError(f"cannot reach {request.url}")
        self.add()
        self.configure(enabled=True)
        self.reply = broken
        failed = self.send(dedupe_key="k", cooldown_minutes=5)
        self.assertEqual((failed["delivered"], failed["notified"]), (0, False))
        self.assertEqual(failed["error"], "the request failed (ConnectError)")
        self.assertNotIn("token", json.dumps(store.recent_deliveries(self.db, "line")) + json.dumps(failed))
        self.reply = lambda request: httpx.Response(200)
        self.assertTrue(self.send(dedupe_key="k", cooldown_minutes=5)["notified"])

    def test_a_provider_that_breaks_never_raises(self):
        provider = self.add()
        self.configure(enabled=True)
        with patch("partyline.notifications.build_provider", side_effect=RuntimeError("hunter2")), \
                self.assertLogs("partyline.notifications", "ERROR"):
            self.assertEqual(self.send()["error"], "the provider failed (RuntimeError)")
        self.db._exec("UPDATE notification_providers SET config_json='{}' WHERE id=?", (provider,))
        self.assertIn("config.url", self.send()["error"])
        self.assertEqual(self.statuses(), ["failed", "failed"])

    def test_the_webhook_sends_the_payload_and_its_credential(self):
        self.add(secret_env=SECRET, headers={"X-Source": "partyline"})
        self.configure(enabled=True)
        self.send(data={"n": 1}, severity="warning")
        request = self.requests[0]
        self.assertEqual((request.method, str(request.url)), ("POST", HOOK["url"]))
        self.assertEqual(request.headers["authorization"], "Bearer hunter2")
        self.assertEqual(request.headers["x-source"], "partyline")
        body = json.loads(request.content)
        self.assertEqual((body["severity"], body["data"], body["line"]), ("warning", {"n": 1}, "My Line"))
        self.assertEqual(set(body), set(PAYLOAD_FIELDS))

    def test_a_custom_key_header_is_bare_and_an_unset_secret_sends_nothing(self):
        provider = self.add(secret_env=SECRET, auth_header="X-Api-Key")
        self.configure(enabled=True, provider_id=provider)
        self.send()
        self.assertEqual(self.requests[0].headers["x-api-key"], "hunter2")
        self.configure(provider_id=self.add("unset", secret_env="PARTYLINE_SECRET_UNSET"))
        self.assertIn("not set on the server", self.send()["error"])
        self.assertEqual(len(self.requests), 1)

    def test_erasing_a_line_removes_its_settings_and_log(self):
        self.add()
        self.configure(enabled=True)
        self.send()
        erase_line_rows(self.db, "line")
        self.assertFalse(store.line_config(self.db, "line")["enabled"])
        self.assertEqual(self.statuses(), [])

    def test_a_purge_during_a_send_leaves_nothing_behind(self):
        self.add()
        self.configure(enabled=True)

        def purge(request):
            erase_line_rows(self.db, "line")
            return httpx.Response(200)
        self.reply = purge
        self.assertTrue(self.send()["notified"])
        self.assertEqual(self.statuses(), [])
        # A row written between the purge's two steps goes with the conversation.
        self.db.create_conversation("line", "My Line")
        self.reply = lambda request: httpx.Response(200)
        self.configure(enabled=True)
        self.send()
        self.db.delete_conversation("line")
        self.assertEqual((self.statuses(), store.line_config(self.db, "line")["enabled"]), ([], False))

    def test_settings_never_name_a_provider_or_line_deleted_meanwhile(self):
        provider = self.add()
        store.delete_provider(self.db, provider)
        for conv_id, values, status in (("line", {"provider_id": provider}, 422),
                                        ("gone", {"enabled": True}, 404)):
            with self.subTest(conv_id=conv_id), self.assertRaises(HTTPException) as caught:
                store.save_line_config(self.db, conv_id, values)
            self.assertEqual(caught.exception.status_code, status)
            self.assertIsNone(store.line_config(self.db, conv_id)["updated_at"])


class RoutesTest(NotificationFixture):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        install_auth_guard(app, self.db)
        register_features(app, ChatRuntime(self.db))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        user = create_user(self.db, "test@example.com", "tester", hash_password("hunter2222"))
        self.human = {"Authorization": "Bearer " + create_access_token(signing_secret(self.db), user["id"])}
        for name in ("captain", "worker"):
            self.db.add_attachment(name, "line", name, "fake", ["run"], "/tmp")
        set_lead(self.db, "line", "captain")
        self.captain, self.worker = ({"Authorization": "Bearer " + ensure_api_token(self.db, name)}
                                     for name in ("captain", "worker"))

    def call(self, method, path, who=None, status=200, **body):
        response = self.client.request(method, path, headers=who or self.human,
                                       **({"json": body} if body else {}))
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def create(self, **values):
        return self.call("POST", SETTINGS, **{"name": "hook", "kind": "webhook", "config": HOOK} | values)

    def test_settings_belong_to_people(self):
        ident = self.create()["id"]
        for who in (self.captain, self.worker):
            self.call("GET", SETTINGS, who, 403)
            self.call("POST", SETTINGS, who, 403, name="x", kind="webhook", config=HOOK)
            self.call("PUT", f"{SETTINGS}/{ident}", who, 403, name="x")
            self.call("DELETE", f"{SETTINGS}/{ident}", who, 403)
            self.call("POST", f"{SETTINGS}/{ident}/test", who, 403)
            self.call("PUT", LINE, who, 403, enabled=True)

    def test_a_provider_shows_its_secret_by_name_only(self):
        created = self.create(config=HOOK | {"secret_env": SECRET})
        self.assertTrue(created["secret_set"])
        listing = self.call("GET", SETTINGS)
        self.assertEqual(listing["available_secret_envs"], [SECRET])
        self.assertEqual(listing["providers"], [created])
        self.assertNotIn("hunter2", json.dumps(listing))
        self.assertFalse(self.create(name="open")["secret_set"])

    def test_bad_configuration_is_refused_without_echoing_it(self):
        cases = [{"kind": "pigeon"}, {"config": {}}, {"config": {"url": "ftp://x"}},
                 {"config": HOOK | {"secret_env": "typed-secret"}},
                 {"config": HOOK | {"headers": {"Authorization": "typed-secret"}}},
                 {"kind": "mqtt", "config": {"host": "h", "username": "u", "password_env": "typed-secret"}}]
        for case in cases:
            with self.subTest(case=case):
                body = {"name": "x", "kind": "webhook", "config": HOOK} | case
                self.assertNotIn("typed-secret", json.dumps(self.call("POST", SETTINGS, status=422, **body)))
        self.create()
        self.call("POST", SETTINGS, status=409, name="hook", kind="webhook", config=HOOK)

    def test_update_test_and_delete(self):
        ident = self.create()["id"]
        self.call("PUT", LINE, enabled=True, provider_id=ident)
        updated = self.call("PUT", f"{SETTINGS}/{ident}", enabled=False)
        self.assertEqual((updated["name"], updated["enabled"], updated["config"]["url"]),
                         ("hook", False, HOOK["url"]))
        result = self.call("POST", f"{SETTINGS}/{ident}/test")
        self.assertEqual((result["ok"], result["provider_id"], result["kind"]), (True, ident, "webhook"))
        self.assertEqual(json.loads(self.requests[0].content)["source"], "test")
        self.call("DELETE", f"{SETTINGS}/{ident}")
        self.assertIsNone(self.call("GET", LINE)["config"]["provider_id"])
        for method, path in (("PUT", ident), ("DELETE", ident), ("POST", f"{ident}/test")):
            self.call(method, f"{SETTINGS}/{path}", status=404, **({"name": "x"} if method == "PUT" else {}))

    def test_line_settings_keep_what_a_change_leaves_out(self):
        self.call("PUT", LINE, topic="team/alerts/", rate_limit_per_hour=3)
        config = self.call("PUT", LINE, enabled=True)["config"]
        self.assertEqual((config["enabled"], config["topic"], config["rate_limit_per_hour"]),
                         (True, "team/alerts/", 3))
        self.assertIsNone(self.call("PUT", LINE, topic=None)["config"]["topic"])
        self.call("PUT", LINE, status=422, topic="a/+")
        self.call("PUT", LINE, status=422, provider_id="missing")
        self.call("PUT", "/api/conversations/nowhere/notifications", status=404, enabled=True)

    def test_captains_read_the_line_without_provider_addresses(self):
        self.create()
        view = self.call("GET", LINE, self.captain)
        self.assertEqual(view["default_topic"], "partyline/my-line/notify")
        self.assertEqual(set(view["providers"][0]), {"id", "name", "kind", "enabled"})
        self.assertNotIn("hooks.example.com", json.dumps(view))
        self.call("GET", LINE, self.worker, 403)

    def test_push_fills_in_the_line_and_maps_the_idempotency_key(self):
        self.create()
        self.call("PUT", LINE, enabled=True)
        push = {"title": "Ready", "message": "Review it", "idempotency_key": "r1"}
        self.assertTrue(self.call("POST", LINE + "/push", self.captain, **push)["notified"])
        self.assertEqual(self.call("POST", LINE + "/push", **push)["skipped"], "deduped")
        for _ in range(2):  # an explicit dedupe_key has only the cooldown it asks for
            sent = self.call("POST", LINE + "/push", title="t", message="m", dedupe_key="d")
            self.assertTrue(sent["notified"])
        first, second, _ = (json.loads(request.content) for request in self.requests)
        self.assertEqual((first["line"], first["conv_id"], first["deep_link"], first["source"]),
                         ("My Line", "line", "/#/c/line", "captain"))
        self.assertEqual(second["source"], "human")
        self.call("POST", LINE + "/push", self.worker, 403, title="t", message="m")
        self.call("POST", LINE + "/push", status=422, title="t", message="m", severity="loud")
        self.call("POST", LINE + "/push", status=422, title="t", message="m", data={"x": "y" * 20_000})


if __name__ == "__main__":
    unittest.main()
