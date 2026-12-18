"""A captain is reminded to detach finished workers and retire finished lines."""

import json
from unittest.mock import patch

from partyline.captain_cleanup import MAX_LISTED, cleanup_items, cleanup_rider
from partyline.presence import Presence
from partyline.role_delivery import bind_role_delivery
from tests.orchestrator_fixture import TaskFixture


class CaptainCleanupBase(TaskFixture):
    async def setup_tree(self):
        await self.create()
        self.presence = Presence(self.runtime)
        self.implementer = self.worker.attachment_id
        self.reviewer = self.row()['reviewer_id']

    def items(self, **kwargs):
        kwargs.setdefault('runtime', self.runtime)
        kwargs.setdefault('presence', self.presence)
        return cleanup_items(self.db, 'root', **kwargs)

    def keys(self, **kwargs):
        return [key for key, _ in self.items(**kwargs)]

    def status(self, status, merged=0, conv_id=None):
        self.db._exec('UPDATE task_reviews SET status=?,merged=? WHERE conv_id=?',
                      (status, merged, conv_id or self.conv_id))

    def child(self, name, *, parent='root', accepted='abc123', worker=True):
        self.db.create_conversation(name, name)
        self.db._exec('UPDATE conversations SET parent_id=?,accepted_sha=? WHERE id=?',
                      (parent, accepted, name))
        if worker:
            self.db.add_attachment(f'w-{name}', name, f'w-{name}', 'fake', ['fake'], self.repo, 'owner')
            self.db.set_attachment_status(f'w-{name}', 'running', 'owner')
        return name


class DetachTest(CaptainCleanupBase):
    async def test_idle_workers_on_a_finished_task_are_listed(self):
        await self.setup_tree()
        self.assertEqual(self.items(), [])  # still implementing
        for status in ('approved', 'done'):
            self.status(status)
            keys = self.keys()
            self.assertIn(f'detach:{self.implementer}', keys)
            self.assertNotIn('detach:captain', keys)
            self.assertTrue(all(key.startswith(('detach:', 'retire:')) for key in keys))
            self.assertEqual(keys, sorted(keys))

    async def test_an_idle_worker_on_an_accepted_child_line_is_listed(self):
        await self.setup_tree()
        self.child('accepted')
        self.child('unaccepted', accepted=None)
        self.assertEqual(self.keys(), ['detach:w-accepted', 'retire:accepted'])
        label = dict(self.items())['detach:w-accepted']
        self.assertEqual(label, 'w-accepted «accepted»')

    async def test_unfinished_tasks_are_not_flagged(self):
        await self.setup_tree()
        for status in ('implementing', 'in_review', 'blocked', 'idle'):
            self.status(status)
            self.assertEqual(self.items(), [], status)

    async def test_busy_workers_are_not_flagged(self):
        await self.setup_tree()
        self.status('approved')
        worker = self.implementer
        await self.presence.started(self.conv_id, worker)
        self.assertNotIn(f'detach:{worker}', self.keys())
        await self.presence.finished(self.conv_id, worker)
        self.assertIn(f'detach:{worker}', self.keys())
        self.presence.queue.hold(worker, [{'id': 1}])
        self.assertNotIn(f'detach:{worker}', self.keys())
        self.presence.queue.release(worker, [{'id': 1}])
        self.presence.returns.pending[worker] = object()
        self.assertNotIn(f'detach:{worker}', self.keys())
        self.presence.returns.pending.clear()
        self.runtime.reattaching.add(worker)
        self.assertNotIn(f'detach:{worker}', self.keys())
        self.runtime.reattaching.clear()
        leased = patch('partyline.captain_cleanup.holds_any_lease',
                       side_effect=lambda _db, ident: ident == worker)
        with leased:
            self.assertNotIn(f'detach:{worker}', self.keys())
        self.assertIn(f'detach:{worker}', self.keys())

    async def test_emitters_and_detached_processes_are_not_flagged(self):
        await self.setup_tree()
        self.child('accepted')
        self.db._exec("UPDATE attachments SET adapter='raw' WHERE id='w-accepted'")
        self.assertEqual(self.keys(), [])  # an emitter is not idle; it also keeps the line open
        self.db._exec("UPDATE attachments SET adapter='fake',status='detached' WHERE id='w-accepted'")
        self.assertEqual(self.keys(), ['retire:accepted'])

    async def test_the_captains_own_line_never_lists_the_captain(self):
        await self.setup_tree()
        self.db._exec("UPDATE conversations SET accepted_sha='abc' WHERE id='root'")
        self.db.archive_conversation(self.conv_id)  # the captain's line waits on its open children
        self.db.add_attachment('helper', 'root', 'helper', 'fake', ['fake'], self.repo, 'owner')
        self.db.set_attachment_status('helper', 'running', 'owner')
        self.assertEqual(self.keys(), ['detach:helper'])

    async def test_without_a_runtime_or_presence_idleness_is_by_status_alone(self):
        await self.setup_tree()
        self.status('done')
        self.assertIn(f'detach:{self.implementer}', self.keys(runtime=None, presence=None))


class RealFlowTest(CaptainCleanupBase):
    async def test_a_task_approved_through_the_real_flow_is_cleanable(self):
        """Approval raises an unread report for the captain; it must not hide the cleanup."""
        from partyline.orchestrator_contracts import ReviewRequestIn, VerdictIn
        from partyline.orchestrator_service import request_review, review_verdict
        await self.setup_tree()
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(what='feature', where='code'))
        await review_verdict(self.runtime, self.principal(self.row()['reviewer_id']), self.conv_id,
                             VerdictIn(verdict='approve', findings='verified'))
        self.assertEqual(self.row()['status'], 'approved')
        unread = self.db._exec('SELECT COUNT(*) FROM line_reports WHERE child_conv_id=? AND notify=1 '
                               'AND acknowledged_at IS NULL', (self.conv_id,)).fetchone()[0]
        self.assertGreater(unread, 0)
        self.assertIn(f'detach:{self.implementer}', self.keys())
        self.assertNotIn(f'retire:{self.conv_id}', self.keys())  # approved, not yet merged
        self.status('approved', merged=1)
        self.assertIn(f'retire:{self.conv_id}', self.keys())


class RetireTest(CaptainCleanupBase):
    async def test_done_and_merged_tasks_are_retirable_only_when_finished(self):
        await self.setup_tree()
        for status, merged, retirable in (('done', 0, True), ('approved', 1, True),
                                          ('approved', 0, False), ('implementing', 0, False),
                                          ('in_review', 0, False), ('blocked', 0, False)):
            self.status(status, merged)
            self.assertEqual(f'retire:{self.conv_id}' in self.keys(), retirable, (status, merged))

    async def test_an_accepted_non_task_line_is_retirable(self):
        await self.setup_tree()
        self.child('accepted', worker=False)
        self.child('open', accepted=None, worker=False)
        self.assertEqual(self.keys(), ['retire:accepted'])
        self.child('busy')
        await self.presence.started('busy', 'w-busy')
        self.assertNotIn('retire:busy', self.keys())
        await self.presence.finished('busy', 'w-busy')
        self.assertIn('retire:busy', self.keys())  # only a finished idle worker remains

    async def test_archived_lines_are_not_listed(self):
        await self.setup_tree()
        self.status('done')
        self.db.archive_conversation(self.conv_id)
        self.assertEqual(self.items(), [])

    async def test_a_parent_waits_for_its_open_children(self):
        await self.setup_tree()
        self.child('parent', worker=False)
        self.child('open-kid', parent='parent', accepted=None, worker=False)
        self.assertEqual(self.keys(), [])
        self.child('done-kid', parent='parent', worker=False)
        self.assertEqual(self.keys(), ['retire:done-kid'])
        self.db.archive_conversation('open-kid')
        self.assertEqual(self.keys(), ['retire:done-kid', 'retire:parent'])

    async def test_an_unread_report_keeps_an_accepted_line_open(self):
        await self.setup_tree()
        self.child('accepted')
        self.db._exec("INSERT INTO line_reports(parent_conv_id,child_conv_id,author,body,notify,created_at) "
                      "VALUES('root','accepted','worker','ready',1,1)")
        self.assertEqual(self.items(), [])
        self.db._exec('UPDATE line_reports SET acknowledged_at=2')
        self.assertEqual(self.keys(), ['detach:w-accepted', 'retire:accepted'])


class AcceptedLineTest(CaptainCleanupBase):
    async def test_an_accepted_line_still_run_by_a_process_keeps_its_idle_ones_attached(self):
        await self.setup_tree()
        self.child('accepted')
        self.db.add_attachment('co', 'accepted', 'co', 'fake', ['fake'], self.repo, 'owner')
        self.db.set_attachment_status('co', 'running', 'owner')
        await self.presence.started('accepted', 'co')
        self.assertEqual(self.keys(), [])
        await self.presence.finished('accepted', 'co')
        self.assertEqual(self.keys(), ['detach:co', 'detach:w-accepted', 'retire:accepted'])

    async def test_a_pending_successor_is_not_an_idle_worker(self):
        await self.setup_tree()
        self.child('accepted')
        self.db._exec("UPDATE attachments SET is_successor=1 WHERE id='w-accepted'")
        self.assertEqual(self.keys(), [])

    async def test_an_accepted_line_with_open_children_keeps_its_workers_attached(self):
        await self.setup_tree()
        self.child('accepted')
        self.child('open-kid', parent='accepted', accepted=None, worker=False)
        self.assertEqual(self.keys(), [])
        self.db.archive_conversation('open-kid')
        self.assertEqual(self.keys(), ['detach:w-accepted', 'retire:accepted'])


class RiderTest(CaptainCleanupBase):
    async def test_the_rider_is_one_compact_line_or_empty(self):
        await self.setup_tree()
        self.assertEqual(cleanup_rider(self.db, 'root', runtime=self.runtime, presence=self.presence), '')
        self.status('done')
        rider = cleanup_rider(self.db, 'root', runtime=self.runtime, presence=self.presence)
        self.assertTrue(rider.startswith('(cleanup: detach idle/finished workers: '), rider)
        self.assertIn('«slice»', rider)
        self.assertIn('retire finished lines: «slice»', rider)
        self.assertTrue(rider.endswith('— use detach_worker / retire_child)'))
        self.assertNotIn('\n', rider)

    async def test_a_long_board_is_counted_not_recited(self):
        await self.setup_tree()
        for number in range(MAX_LISTED + 3):
            self.child(f'line{number}', worker=False)
        rider = cleanup_rider(self.db, 'root', runtime=self.runtime, presence=self.presence)
        self.assertEqual(rider.count('«line'), MAX_LISTED)
        self.assertIn('and 3 more', rider)

    async def test_names_cannot_mention_anyone(self):
        await self.setup_tree()
        self.child('line', worker=False)
        self.db._exec("UPDATE conversations SET name='@someone' WHERE id='line'")
        self.assertNotIn('@', cleanup_rider(self.db, 'root'))

    async def test_a_captain_gets_it_on_a_wake_once_per_change(self):
        await self.setup_tree()
        att = self.db.get_attachment('captain')
        att['digest_rider'] = lambda: ''
        bind_role_delivery(self.db, att, self.runtime)
        self.assertNotIn('(cleanup', att['digest_rider']())
        self.status('done')
        first = att['digest_rider']()
        self.assertIn('(cleanup: ', first)
        self.assertNotIn('(cleanup', att['digest_rider']())  # unchanged: no repeat
        self.child('accepted', worker=False)
        self.assertIn('«accepted»', att['digest_rider']())
        self.db.archive_conversation(self.conv_id)
        self.db.archive_conversation('accepted')
        for line in (self.conv_id, 'accepted'):
            self.db._exec("UPDATE attachments SET status='detached' WHERE conv_id=?", (line,))
        self.assertIn('(cleanup cleared)', att['digest_rider']())
        self.assertNotIn('cleanup', att['digest_rider']())

    async def test_a_worker_is_never_given_the_captains_rider(self):
        await self.setup_tree()
        self.status('done')
        att = self.db.get_attachment(self.implementer)
        att['digest_rider'] = lambda: ''
        bind_role_delivery(self.db, att, self.runtime)
        self.assertNotIn('(cleanup', att['digest_rider']())

    async def test_keys_are_json_safe(self):
        await self.setup_tree()
        self.status('done')
        json.dumps(self.keys())
