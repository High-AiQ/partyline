"""Update announcements pause real HTTP tools, preserve grants and resume without polling."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from partyline_helper import __version__
from partyline.screen_protocol import HelperHello
from tests.device_fixture import DeviceFixture


class HelperUpdatesTests(DeviceFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        self.hub.updates.close()
        await super().asyncTearDown()

    async def pause(self):
        await self.hub.updates.receive(self.device, {"type": "helper_updating", "version": __version__})

    async def test_update_recovers_and_acknowledges_existing_helpers(self):
        await self.pause()
        self.assertEqual(self.sent[-1]["type"], "helper_update_paused")
        self.device["helper_version"] = __version__
        hello = HelperHello(type="hello", protocol=1, helper_version=__version__, device_name="Computer",
                            os="test", monitors=[], update_recovery=True)
        await self.hub.updates.connected(self.device, hello)
        self.assertEqual(self.sent[-1], {"type": "helper_update_restore", "grants": []})
        await self.hub.updates.receive(self.device, {"type": "helper_update_restored", "grants": []})
        self.assertEqual(self.sent[-1]["type"], "helper_update_finished")
        self.assertIsNone(self.hub.updates.paused(self.device["id"]))

    async def test_deadline_is_one_event_and_failure_has_no_retry(self):
        await self.pause()
        self.hub.updates.close()
        loop = asyncio.get_running_loop()
        scheduled = []
        with patch.object(loop, "call_later", side_effect=lambda delay, callback:
                          scheduled.append((delay, callback)) or SimpleNamespace(cancel=lambda: None)):
            self.hub.updates.arm(self.device["id"], 0)
        self.assertEqual(len(scheduled), 1)
        task = scheduled[0][1]()
        await task
        self.assertIsNone(self.hub.updates.paused(self.device["id"]))
        self.assertEqual(len(scheduled), 1)

    async def test_published_push_is_authorized_versioned_and_reaches_connected_helpers(self):
        url = "/api/screen/helper-release-published"
        self.assertEqual((await self.client.post(url, json={"version": __version__},
                          headers=self.machine("a"))).status_code, 403)
        self.assertEqual((await self.client.post(url, json={"version": "0.0.1"},
                          headers=self.human(self.owner))).status_code, 409)
        result = await self.client.post(url, json={"version": __version__}, headers=self.human(self.owner))
        self.assertEqual(result.json(), {"sent": 1})
        event = self.sent[-1]
        self.assertEqual(event["type"], "helper_release_published")
        self.assertTrue(event["helper_update"]["available"])
        self.assertIn(f"helper-v{__version__}", event["helper_update"]["url"])

    async def test_person_only_setting_persists_offline_and_pending_wins_on_reconnect(self):
        url = f"/api/screen/devices/{self.device['id']}/auto-update"
        for headers in (self.machine("a"), self.human(self.other_user)):
            self.assertIn((await self.client.put(url, json={"enabled": True}, headers=headers)).status_code,
                          (403, 404))
        self.hub.devices.pop(self.device["id"])
        self.assertEqual((await self.client.put(url, json={"enabled": True},
                         headers=self.human(self.owner))).json(), {"ok": True})
        listing = await self.client.get("/api/screen/devices", headers=self.human(self.owner))
        self.assertTrue(listing.json()["devices"][0]["auto_update"])
        self.hub.devices[self.device["id"]] = self.device
        hello = HelperHello(type="hello", protocol=1, helper_version="1.5.0", device_name="Computer",
                            os="test", monitors=[], auto_update=False, update_check=True)
        await self.hub.updates.connected(self.device, hello)
        self.assertEqual(self.sent[-1], {"type": "set_auto_update", "enabled": True})
        await self.hub.updates.receive(self.device, {"type": "auto_update_changed", "enabled": False})
        self.assertEqual(self.sent[-1], {"type": "set_auto_update", "enabled": True})
        await self.hub.updates.receive(self.device, {"type": "auto_update_changed", "enabled": True})
        row = self.db._exec("SELECT * FROM screen_helper_preferences").fetchone()
        self.assertEqual((row["enabled"], row["pending"]), (1, 0))

    async def test_connect_mirrors_local_preference_and_rejects_downgrade_announcements(self):
        hello = HelperHello(type="hello", protocol=1, helper_version="1.5.0", device_name="Computer",
                            os="test", monitors=[], auto_update=True, update_check=True)
        await self.hub.updates.connected(self.device, hello)
        self.assertTrue(self.sent[-1]["helper_update"]["available"])
        self.device["helper_version"] = __version__
        with self.assertRaises(ValueError):
            await self.hub.updates.receive(self.device, {"type": "helper_updating", "version": __version__})

    async def test_server_deadline_covers_the_supervisor_rollback_and_final_reconnect(self):
        from partyline_helper.update_timing import SERVER_DEADLINE, SUPERVISOR_BUDGET, RECONNECT
        self.assertGreater(SERVER_DEADLINE, SUPERVISOR_BUDGET + RECONNECT)

    async def test_unchanged_reconnect_and_setting_ack_do_not_duplicate_the_change_audit(self):
        hello = HelperHello(type="hello", protocol=1, helper_version="1.5.0", device_name="Computer",
                            os="test", monitors=[], auto_update=True)
        for _ in range(3):
            await self.hub.updates.connected(self.device, hello)
        rows = self.db._exec("SELECT id FROM screen_helper_update_audit").fetchall()
        self.assertEqual(len(rows), 1)
        await self.client.put(f"/api/screen/devices/{self.device['id']}/auto-update",
                             json={"enabled": False}, headers=self.human(self.owner))
        await self.hub.updates.receive(self.device, {"type": "auto_update_changed", "enabled": False})
        rows = self.db._exec("SELECT id FROM screen_helper_update_audit").fetchall()
        self.assertEqual(len(rows), 2)

    async def test_offline_expiry_pushes_a_final_snapshot_with_the_pause_lifted(self):
        from unittest.mock import AsyncMock
        await self.pause()
        self.hub.devices.pop(self.device["id"])
        states = []
        async def changed(device, online):
            states.append((online, bool(self.hub.updates.paused(device["id"]))))
        with patch.object(self.hub, "_device_event", AsyncMock(side_effect=changed)):
            await self.hub.updates.finish(self.device["id"], failed=True)
        self.assertEqual(states[-1], (False, False))
