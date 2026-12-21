"""Local input and retention events wake consumers without advancing a clock."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from partyline.file_events import Changes
from partyline import retention_events
from tests.adapter_event_clock import FixtureFiles
from tests.screen_helper_fakes import checkpoint


class HelperEventsTests(unittest.IsolatedAsyncioTestCase):
    async def test_retained_process_exit_notifies_maintenance(self):
        changes = Changes()
        exited = asyncio.Event()
        watching = asyncio.Event()

        async def process_exited(pid):
            self.assertEqual(pid, 123)
            watching.set()
            await exited.wait()

        class Files(FixtureFiles):
            async def wait(self, owner=None):
                await asyncio.Event().wait()

        with patch.object(retention_events, 'FileEvents', Files), \
                patch.object(retention_events, 'retained_jobs', side_effect=[{123}, set()]), \
                patch.object(retention_events, 'process_exited', process_exited):
            async with retention_events.retention_notifications(changes):
                await watching.wait()
                self.assertEqual(changes.version, 0)
                exited.set()
                await changes.wait()
                self.assertEqual(changes.version, 1)
                await checkpoint()

    def test_retention_only_observes_matching_process_identity(self):
        with TemporaryDirectory() as directory:
            registry = Path(directory) / '.pending-reaps'
            registry.mkdir()
            (registry / 'valid.json').write_text(json.dumps({
                'processes': {'1': 'same', '2': 'old', '3': None}}))
            (registry / 'bad.json').write_text('{')
            with patch.object(retention_events, 'base_dir', return_value=Path(directory)), \
                    patch.object(retention_events, 'process_identity', return_value='same'):
                self.assertEqual(retention_events.retained_jobs(), {1})
