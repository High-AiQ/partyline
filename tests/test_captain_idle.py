"""Turn receipts report stranded work once, after one grace, without a wake loop."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from partyline.presence import Presence
from tests.orchestrator_fixture import TaskFixture


class CaptainIdleTest(TaskFixture):
    async def setup_tree(self):
        await self.create()
        self.presence = Presence(self.runtime)
        self.captain_row = self.db.get_attachment('captain')

    async def end(self):
        """A receipt, then the grace that lets the turn's closing message post first."""
        returns = self.presence.returns
        returns.sleep = AsyncMock()
        await returns.turn_ended('captain')
        await returns.idle.drain()

    async def test_the_alert_follows_the_closing_message_onto_the_line(self):
        """The receipt beats the transcript tail; the alert used to post above the last words."""
        await self.setup_tree()
        returns = self.presence.returns
        grace = asyncio.Event()
        waited = []

        async def sleep(seconds):
            waited.append(seconds)
            await grace.wait()

        returns.sleep = sleep
        await returns.turn_ended('captain')
        await asyncio.sleep(0)
        self.assertEqual((self.notices(), waited), ([], [returns.grace]))
        closing = self.db.add_message('root', 'captain', 'agent', 'Done for now.')
        grace.set()
        await returns.idle.drain()
        self.assertEqual(len(self.notices()), 2)
        self.assertTrue(all(row['id'] > closing['id'] for row in self.notices()))
        self.assertEqual(returns.idle.tasks, {})

    async def test_a_receipt_just_before_a_shutdown_is_not_stranded_work(self):
        await self.setup_tree()
        self.runtime.stopping = True  # every worker is stopped first; nothing is "running"
        await self.end()
        self.assertEqual(self.notices(), [])
        self.runtime.stopping = False
        await self.end()
        self.assertEqual(len(self.notices()), 2)

    async def test_a_delivery_during_the_grace_replaces_the_check(self):
        await self.setup_tree()
        returns = self.presence.returns
        grace = asyncio.Event()
        returns.sleep = lambda _seconds: grace.wait()
        await returns.turn_ended('captain')
        await asyncio.sleep(0)
        returns.note_delivered('captain', [{'id': 5, 'body': 'new work', 'sender': 'greg',
                                           'sender_type': 'human'}])
        grace.set()
        await returns.idle.drain()
        self.assertEqual(self.notices(), [])
        self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
        await returns.turn_ended(self.worker.attachment_id)
        self.assertIn(self.worker.attachment_id, returns.idle.workers)
        await returns.idle.drain()
        self.assertEqual(len(self.notices()), 2)

    def notices(self):
        return [row for row in self.db.messages_after('root', 0)
                if 'Nothing is running or scheduled' in row['body']]

    async def test_idle_once_then_changed_and_notice_wake_does_not_loop(self):
        await self.setup_tree()
        with patch('asyncio.sleep', side_effect=AssertionError('timer')), \
             patch.object(asyncio.get_running_loop(), 'call_later', side_effect=AssertionError('timer')):
            await self.end()
            self.assertEqual(len(self.notices()), 2)
            private = self.notices()[1]
            self.assertEqual(private['audience_attachment_id'], 'captain')
            self.presence = Presence(self.runtime)  # a server restart keeps the verdict
            self.presence.returns.note_delivered('captain', [private])
            await self.end()
            self.assertEqual(len(self.notices()), 2)
            self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
            await self.end()
            self.assertEqual(len(self.notices()), 4)

    async def test_busy_wait_and_reattach_suppress(self):
        await self.setup_tree()
        worker = self.worker.attachment_id
        await self.presence.started(self.conv_id, worker)
        await self.end()
        self.assertEqual(self.notices(), [])
        await self.presence.finished(self.conv_id, worker)
        self.db._exec('UPDATE task_reviews SET wait_until=? WHERE conv_id=?',
                      (time.time() + 100, self.conv_id))
        await self.end()
        self.assertEqual(self.notices(), [])
        self.db._exec('UPDATE task_reviews SET wait_until=NULL WHERE conv_id=?', (self.conv_id,))
        self.presence.queue.hold(worker, [{"id": 1}])
        await self.end()
        self.assertEqual(self.notices(), [])
        self.presence.queue.release(worker, [{"id": 1}])
        self.presence.returns.pending[worker] = object()
        await self.end()
        self.assertEqual(self.notices(), [])
        self.presence.returns.pending.clear()
        self.runtime.reattaching.add(worker)
        await self.end()
        self.assertEqual(self.notices(), [])
        self.runtime.reattaching.clear()
        await self.end()
        self.assertEqual(len(self.notices()), 2)

    async def test_last_worker_receipt_checks_ancestors_once(self):
        await self.setup_tree()
        returns = self.presence.returns
        returns.sleep = AsyncMock()
        worker = self.worker.attachment_id
        self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
        self.presence.queue.hold('captain', [{'id': 10}])
        with patch('partyline.goal_stall.wait_until_quiet', AsyncMock(return_value=True)):
            await returns.turn_ended(worker)
            await returns.idle.drain()
            self.assertEqual(self.notices(), [])
            self.presence.queue.release('captain', [{'id': 10}])
            self.db.create_conversation('other-line', 'Other')
            self.db._exec("UPDATE conversations SET parent_id='root' WHERE id='other-line'")
            self.db.add_attachment('other', 'other-line', 'other', 'fake', ['fake'], self.repo, 'owner')
            self.db.set_attachment_status('other', 'running', 'owner')
            self.presence.queue.hold('other', [{'id': 11}])
            await returns.turn_ended(worker)
            await returns.idle.drain()
            self.assertEqual(self.notices(), [])
            self.presence.queue.release('other', [{'id': 11}])
            await self.presence.started(self.conv_id, worker)
            await returns.turn_ended(worker)
            await returns.idle.drain()
            self.assertEqual(self.notices(), [])
            await self.presence.finished(self.conv_id, worker)
            await returns.turn_ended(worker)
            await returns.idle.drain()
            self.assertEqual(len(self.notices()), 2)
            await returns.turn_ended(worker)
            await returns.idle.drain()
            await self.end()
            self.assertEqual(len(self.notices()), 2)

    async def test_failed_provider_receipt_checks_ancestor_after_settle(self):
        await self.setup_tree()
        worker = self.worker.attachment_id
        self.runtime.live[worker].provider_failed = True
        returns = self.presence.returns
        returns.sleep = AsyncMock()
        with patch('partyline.return_path.wait_until_quiet', AsyncMock(return_value=True)), \
             patch('partyline.goal_stall.wait_until_quiet', AsyncMock(return_value=True)):
            await returns.turn_ended(worker)
            await returns.drain()
        self.assertEqual(len(self.notices()), 2)
        self.assertEqual(self.db._exec('SELECT stall_stage FROM task_reviews WHERE conv_id=?',
                                       (self.conv_id,)).fetchone()[0], 0)

    async def test_empty_and_integrated_board_are_silent(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='approved',merged=1 WHERE conv_id=?", (self.conv_id,))
        await self.end()
        self.assertEqual(self.notices(), [])

    async def test_report_and_approval_are_open_without_tasks(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        self.db._exec("INSERT INTO line_reports(parent_conv_id,child_conv_id,author,body,notify,created_at) "
                      "VALUES('root',?,'worker','ready',1,1)", (self.conv_id,))
        self.db._exec("INSERT INTO conversation_write_grant_requests"
                      "(conv_id,id,path,requester,created_at) VALUES(?, 'request', '/work', 'worker', 1)",
                      (self.conv_id,))
        await self.end()
        self.assertEqual(len(self.notices()), 2)
        self.assertIn('pending report', self.notices()[0]['body'])
        self.assertIn('write-set approval', self.notices()[0]['body'])

    async def test_a_retired_lines_report_and_task_are_history_not_open_work(self):
        """62 unread reports from long-closed lines were recited to the room after a restart."""
        await self.setup_tree()
        self.db._exec("INSERT INTO line_reports(parent_conv_id,child_conv_id,author,body,notify,created_at) "
                      "VALUES('root',?,'worker','ready',1,1)", (self.conv_id,))
        self.db.archive_conversation(self.conv_id)
        await self.end()
        self.assertEqual(self.notices(), [])

    async def test_an_approval_only_a_person_can_give_is_not_stranded_work(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        self.db._exec("INSERT INTO conversation_write_grant_requests(conv_id,id,path,requester,"
                      "created_at,human_only) VALUES(?, 'request', '/work', 'worker', 1, 1)",
                      (self.conv_id,))
        self.runtime.restart_request = SimpleNamespace(
            conversation_id='root', id='r1', requester='captain', reason='deploy', created_at=2)
        await self.end()
        self.assertEqual(self.notices(), [])
        self.db._exec('UPDATE conversation_write_grant_requests SET human_only=0')
        await self.end()  # one the captain can decide is its own open work
        self.assertIn('write-set approval', self.notices()[0]['body'])
        self.assertNotIn('restart', self.notices()[0]['body'])

    async def test_a_long_board_is_counted_not_recited(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        for number in range(9):
            child = f'line{number}'
            self.db.create_conversation(child, child)
            self.db._exec("UPDATE conversations SET parent_id='root',captain_mode='orchestrator' "
                          "WHERE id=?", (child,))
            self.db._exec("INSERT INTO line_reports(parent_conv_id,child_conv_id,author,body,notify,"
                          "created_at) VALUES('root',?,'worker','ready',1,1)", (child,))
        await self.end()
        public, private = self.notices()
        self.assertEqual(public['body'].count('pending report'), 5)
        self.assertIn('; and 4 more. Nothing is running', public['body'])
        self.assertIn('; and 4 more. Nothing is running', private['body'])
        self.db._exec('UPDATE line_reports SET acknowledged_at=1 WHERE id=(SELECT max(id) FROM line_reports)')
        await self.end()  # the uncounted tail still tells one board from the next
        self.assertEqual(len(self.notices()), 4)
        self.assertIn('; and 3 more.', self.notices()[2]['body'])

    async def test_worker_activity_resets_verdict_even_if_already_finished(self):
        await self.setup_tree()
        await self.end()
        worker = self.worker.attachment_id
        await self.presence.started(self.conv_id, worker)
        await self.presence.finished(self.conv_id, worker)
        await self.end()
        self.assertEqual(len(self.notices()), 4)

    async def test_worker_queue_resets_verdict(self):
        await self.setup_tree()
        await self.end()
        worker = self.worker.attachment_id
        self.presence.queue.hold(worker, [{'id': 1}])
        await self.end()
        self.presence.queue.release(worker, [{'id': 1}])
        await self.end()
        self.assertEqual(len(self.notices()), 4)

    async def test_captain_queue_suppresses_without_resetting_verdict(self):
        await self.setup_tree()
        await self.end()
        self.presence.queue.hold('captain', [{'id': 2}])
        await self.end()
        self.presence.queue.release('captain', [{'id': 2}])
        await self.end()
        self.assertEqual(len(self.notices()), 2)

    async def test_repeated_captain_turns_while_blocked_alert_once(self):
        """Each answer to the alert is a captain turn; it must not make the same alert new again."""
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        self.assertEqual(len(self.notices()), 2)
        for _ in range(3):
            await self.presence.started(self.conv_id, 'captain')
            self.assertTrue(self.presence.is_working('captain'))
            await self.end()
            await self.presence.finished(self.conv_id, 'captain')
            await self.end()
        self.assertEqual(len(self.notices()), 2)

    async def test_changed_item_set_alerts_again_while_blocked(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        self.db._exec("INSERT INTO line_reports(parent_conv_id,child_conv_id,author,body,notify,created_at) "
                      "VALUES('root',?,'worker','ready',1,1)", (self.conv_id,))
        await self.end()
        self.assertEqual(len(self.notices()), 4)
        self.assertIn('pending report', self.notices()[2]['body'])

    async def test_worker_activity_resets_blocked_alert(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        worker = self.worker.attachment_id
        await self.presence.started(self.conv_id, worker)
        await self.presence.finished(self.conv_id, worker)
        await self.end()
        self.assertEqual(len(self.notices()), 4)

    async def test_stranded_implementing_work_still_alerts(self):
        await self.setup_tree()
        await self.end()
        self.assertEqual(len(self.notices()), 2)
        self.assertIn('(implementing)', self.notices()[0]['body'])

    async def test_empty_board_without_task_rows(self):
        self.presence = Presence(self.runtime)
        await self.end()
        self.assertEqual(self.notices(), [])

    async def test_check_failure_does_not_break_return_path(self):
        await self.setup_tree()
        with patch('partyline.captain_idle.check', side_effect=RuntimeError('broken')):
            with self.assertLogs('partyline.captain_idle', level='ERROR'):
                await self.end()
        self.assertIn('captain', self.presence.returns.ended_at)

    async def test_heartbeat_that_will_wake_suppresses_alert(self):
        from partyline import heartbeat

        await self.setup_tree()
        heartbeat.enable(self.db, 'root', 'captain', quiet_if_unchanged=False)
        with patch('partyline.captain_idle.features.enabled', return_value=True), \
             patch('partyline.heartbeat_scheduler.deliverable_owner', return_value=self.captain_row):
            await self.end()
        self.assertEqual(self.notices(), [])
        await self.end()
        self.assertEqual(len(self.notices()), 2)

    async def test_quiet_heartbeat_is_only_a_wake_when_actionable(self):
        from partyline import heartbeat

        await self.setup_tree()
        heartbeat.enable(self.db, 'root', 'captain', quiet_if_unchanged=True)
        with patch('partyline.captain_idle.features.enabled', return_value=True), \
             patch('partyline.heartbeat_scheduler.deliverable_owner', return_value=self.captain_row), \
             patch('partyline.heartbeat_snapshot.build', return_value={}), \
             patch('partyline.heartbeat_snapshot.is_actionable', return_value=True):
            await self.end()
        self.assertEqual(self.notices(), [])
        with patch('partyline.captain_idle.features.enabled', return_value=True), \
             patch('partyline.heartbeat_scheduler.deliverable_owner', return_value=self.captain_row), \
             patch('partyline.heartbeat_snapshot.build', return_value={}), \
             patch('partyline.heartbeat_snapshot.is_actionable', return_value=False):
            await self.end()
        self.assertEqual(len(self.notices()), 2)

    async def test_failed_delivery_can_be_retried(self):
        await self.setup_tree()
        with patch('partyline.captain_idle.post_private', side_effect=RuntimeError('broken')):
            with self.assertLogs('partyline.captain_idle', level='ERROR'):
                await self.end()
        await self.end()
        self.assertEqual(len(self.notices()), 3)

    async def test_deferred_return_to_captain_suppresses_alert(self):
        await self.setup_tree()
        self.presence.returns.deferred['captain'] = [
            ('root', '↩ @captain worker finished', self.worker.attachment_id),
        ]
        await self.end()
        self.assertEqual(self.notices(), [])
        self.assertTrue(any('worker finished' in row['body']
                            for row in self.db.messages_after('root', 0)))

    async def test_agent_wake_with_owed_return_still_alerts_immediately(self):
        await self.setup_tree()
        returns = self.presence.returns
        worker = self.db.get_attachment(self.worker.attachment_id)
        returns.note_delivered('captain', [{'id': 999, 'body': '@captain done',
                                           'sender': worker['name'], 'sender_type': 'agent',
                                           'source_conv_id': self.conv_id}])
        self.db._exec("UPDATE attachments SET status='detached' WHERE id=?", (worker['id'],))
        returns.sleep = AsyncMock()
        with patch('partyline.return_path.wait_until_quiet', new=AsyncMock(return_value=True)), \
             patch('asyncio.sleep', side_effect=AssertionError('timer')), \
             patch.object(asyncio.get_running_loop(), 'call_later', side_effect=AssertionError('timer')):
            await self.end()
            self.assertEqual(len(self.notices()), 2)
            await returns.drain()
            self.assertEqual(len(self.notices()), 2)

    async def test_existing_pending_return_does_not_hide_idle_verdict(self):
        await self.setup_tree()
        pending = asyncio.get_running_loop().create_future()
        self.presence.returns.pending['captain'] = pending
        await self.end()
        self.assertEqual(len(self.notices()), 2)
        self.presence.returns.pending.pop('captain')
        pending.cancel()

    async def test_detached_captain_verdict_is_pruned(self):
        await self.setup_tree()
        await self.end()
        self.db._exec("UPDATE attachments SET status='detached' WHERE id='captain'")
        row = self.db._exec("SELECT * FROM captain_idle_verdicts WHERE attachment_id='captain'").fetchone()
        self.assertIsNone(row)

    async def test_pending_return_to_descendant_captain_is_a_scheduled_wake(self):
        await self.setup_tree()
        self.db.create_conversation('sub', 'Sub')
        self.db._exec("UPDATE conversations SET parent_id='root',captain_mode='orchestrator' WHERE id='sub'")
        self.db.add_attachment('subcaptain', 'sub', 'subcaptain', 'fake', ['fake'], self.repo, 'owner')
        self.db._exec("UPDATE attachments SET is_lead=1,status='running' WHERE id='subcaptain'")
        self.runtime.live['subcaptain'] = self.runtime.live['captain']
        pending = asyncio.get_running_loop().create_future()
        self.presence.returns.pending['captain'] = pending
        self.presence.returns.requesters['captain'] = {'subcaptain': self.db.get_attachment('subcaptain')}
        await self.end()
        self.assertEqual(self.notices(), [])
        self.presence.returns.pending.pop('captain')
        pending.cancel()

    def cleanups(self):
        return [row for row in self.db.messages_after('root', 0) if 'Cleanup:' in row['body']]

    async def test_cleanup_is_one_quiet_private_reminder_once(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        (nudge,) = self.cleanups()
        self.assertEqual(nudge['audience_attachment_id'], 'captain')
        self.assertIn('detach_worker', nudge['body'])
        self.assertIn('retire_child', nudge['body'])
        self.assertIn('«slice»', nudge['body'])
        self.assertEqual([row for row in self.db.messages_after('root', 0) if '⚠' in row['body']], [])
        self.presence = Presence(self.runtime)  # a restart keeps the verdict
        await self.end()
        self.assertEqual(len(self.cleanups()), 1)

    async def test_cleanup_reminds_again_only_when_the_set_changes(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        self.db.create_conversation('accepted', 'Accepted')
        self.db._exec("UPDATE conversations SET parent_id='root',accepted_sha='abc' WHERE id='accepted'")
        await self.end()
        self.assertEqual(len(self.cleanups()), 2)
        self.assertIn('«Accepted»', self.cleanups()[1]['body'])
        await self.end()
        self.assertEqual(len(self.cleanups()), 2)

    async def test_cleanup_clears_when_cleaned_up_and_when_activity_resumes(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        row = self.db._exec('SELECT items FROM captain_idle_verdicts').fetchone()
        self.assertTrue(row['items'].startswith('cleanup:'))
        worker = self.worker.attachment_id
        await self.presence.started(self.conv_id, worker)
        self.assertIsNone(self.db._exec('SELECT items FROM captain_idle_verdicts').fetchone())
        await self.presence.finished(self.conv_id, worker)
        await self.end()
        self.assertEqual(len(self.cleanups()), 2)
        self.db.archive_conversation(self.conv_id)
        await self.end()
        self.assertEqual(len(self.cleanups()), 2)
        self.assertEqual(self.db._exec('SELECT items FROM captain_idle_verdicts').fetchall(), [])

    async def test_cleanup_waits_while_anything_is_running(self):
        await self.setup_tree()
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        self.db.create_conversation('other', 'Other')
        self.db._exec("UPDATE conversations SET parent_id='root',accepted_sha='abc' WHERE id='other'")
        self.db.add_attachment('busy', 'other', 'busy', 'fake', ['fake'], self.repo, 'owner')
        self.db.set_attachment_status('busy', 'running', 'owner')
        await self.presence.started('other', 'busy')
        await self.end()
        self.assertEqual(self.cleanups(), [])
        await self.presence.finished('other', 'busy')
        self.presence.queue.hold('captain', [{'id': 3}])
        await self.end()  # the captain's own turn suppresses without resetting
        self.assertEqual(self.cleanups(), [])
        self.presence.queue.release('captain', [{'id': 3}])
        await self.end()
        self.assertEqual(len(self.cleanups()), 1)

    async def test_open_work_is_alerted_before_cleanup(self):
        await self.setup_tree()
        self.db.create_conversation('accepted', 'Accepted')
        self.db._exec("UPDATE conversations SET parent_id='root',accepted_sha='abc' WHERE id='accepted'")
        self.db._exec("UPDATE task_reviews SET status='blocked' WHERE conv_id=?", (self.conv_id,))
        await self.end()
        self.assertEqual((len(self.notices()), self.cleanups()), (2, []))
        self.db._exec("UPDATE task_reviews SET status='done' WHERE conv_id=?", (self.conv_id,))
        await self.end()  # the open work ended; the cleanup verdict never collides with its key
        self.assertEqual((len(self.notices()), len(self.cleanups())), (2, 1))
