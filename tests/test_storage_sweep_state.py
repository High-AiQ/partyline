"""Full sweeps share admission and publish progress across their whole lifetime."""

import asyncio
import threading
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

from partyline import startup_state, storage_cleanup, storage_sweep_state as sweeps
from tests.storage_cleanup_fixture import CleanupFixture


class StorageSweepTest(CleanupFixture):
    async def test_manual_duplicate_is_rejected_and_progress_reaches_the_wire(self):
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        status_events = []
        timestamp = 0.0
        finished = asyncio.Event()

        async def broadcast(event):
            status_events.append(event)
            if not event.status.running:
                finished.set()

        def clean(db, report, ident):
            nonlocal timestamp
            for item in sweeps.track(["old checkout", "protected checkout"], report):
                if item == "old checkout":
                    report["removed"].append(item)
                    report["freed_bytes"] += 4096
                    timestamp = 0.5
                else:
                    loop.call_soon_threadsafe(entered.set)
                    if not release.wait(10):
                        raise RuntimeError('test sweep was not released')
                    report["skipped"].append({"path": item, "reason": "protected"})

        self.runtime.broadcast_all = broadcast
        with (
            patch.object(storage_cleanup, 'clean_attachments', side_effect=clean),
            patch.object(sweeps, 'monotonic', side_effect=lambda: timestamp),
        ):
            async with AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test") as client:
                first = asyncio.create_task(client.post('/api/storage/cleanup'))
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    duplicate = await asyncio.wait_for(client.post('/api/storage/cleanup'), 2)
                    self.assertEqual(duplicate.status_code, 409)
                    self.assertIn('already running', duplicate.json()['detail'])
                    status = (await client.get('/api/storage/details')).json()['cleanup_status']
                    self.assertEqual((status['running'], status['trigger'], status['phase']),
                                     (True, 'manual', 'attachments'))
                    self.assertEqual((status['processed'], status['total'], status['freed_bytes']),
                                     (1, 2, 4096))
                finally:
                    release.set()
                    response = await first
                await asyncio.wait_for(finished.wait(), 5)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['freed_bytes'], 4096)
        self.assertTrue(status_events[0].status.running)
        self.assertTrue(all(event.type == 'storage_cleanup_status' for event in status_events))
        self.assertIn('worktrees', [event.status.phase for event in status_events])
        progress = [event.status.processed for event in status_events if event.status.phase == 'attachments']
        self.assertEqual(progress, [0, 1])
        final = status_events[-1].status
        self.assertFalse(final.running)
        self.assertIsNotNone(final.finished_at)
        self.assertEqual((final.removed_count, final.skipped_count, final.freed_bytes), (1, 1, 4096))

    async def test_startup_keeps_guard_through_auxiliary_cleanup(self):
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def blocked_auxiliary(db, root, *, report):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(10):
                raise RuntimeError('test sweep was not released')

        transport = ASGITransport(app=self.app)
        with (
            patch('partyline.review_worktrees.sweep_review_worktrees', side_effect=blocked_auxiliary),
            patch.object(startup_state, 'reap_legacy_temp'),
            patch.object(startup_state, 'reap_previous_tmp_root'),
            patch('partyline.retirement_evidence.pack_stored'),
            patch('partyline.scope_sweep.sweep_empty_scopes'),
        ):
            startup = asyncio.create_task(startup_state.engage_startup(self.runtime, prepared=True))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                async with AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await asyncio.wait_for(client.post('/api/storage/cleanup'), 2)
                self.assertEqual(response.status_code, 409)
                status = sweeps.status(self.db)
                self.assertEqual((status.running, status.trigger, status.phase),
                                 (True, 'startup', 'auxiliary'))
            finally:
                release.set()
                await startup
        self.assertFalse(sweeps.status(self.db).running)

    async def test_failure_publishes_finished_status_and_releases_admission(self):
        finished = asyncio.Event()

        async def broadcast(event):
            if not event.status.running:
                finished.set()

        self.runtime.broadcast_all = AsyncMock(side_effect=broadcast)

        def fail():
            raise OSError("unavailable")

        with self.assertRaises(OSError):
            await sweeps.run_async(self.runtime, 'manual', fail)
        await asyncio.wait_for(finished.wait(), 5)
        self.assertEqual(sweeps.status(self.db).error, 'Storage cleanup failed.')
        sweeps.run(self.db, 'manual', storage_cleanup.result)
        self.assertIsNone(sweeps.status(self.db).error)
