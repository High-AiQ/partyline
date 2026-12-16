"""resume_work by role and task status: implementers recover, captains are told what applies."""

from partyline.orchestrator_contracts import BlockedIn, WaitingIn
from partyline.orchestrator_stall import blocked, ended
from partyline.orchestrator_wait import waiting as declare_wait
from tests.orchestrator_fixture import TaskFixture


class ResumeBase(TaskFixture):
    def url(self):
        return f'/api/conversations/{self.conv_id}/task/resume'

    def set_status(self, status):
        self.db._exec('UPDATE task_reviews SET status=? WHERE conv_id=?', (status, self.conv_id))

    def root_notices(self):
        return [m for m in self.db.message_page('root', limit=100)[0] if 'unblocked:' in m['body']
                or 'needs attention' in m['body']]


class ImplementerResumeTest(ResumeBase):
    async def test_blocked_resume_clears_the_block(self):
        await self.create('none')
        await blocked(self.runtime, self.worker, self.conv_id, BlockedIn(reason='dependency'))
        self.actor = self.worker
        response = self.client.post(self.url(), json={'note': 'dependency landed'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['status'], 'implementing')

    async def test_idle_resume_returns_to_implementing_and_clears_stall_and_wait(self):
        await self.create('captain')
        await declare_wait(self.runtime, self.worker, self.conv_id,
                           WaitingIn(reason='background build', seconds=600))
        await ended(self.runtime, self.db.get_attachment(self.worker.attachment_id))
        self.db._exec('UPDATE task_reviews SET stall_stage=2 WHERE conv_id=?', (self.conv_id,))
        self.assertEqual(self.row()['status'], 'idle')
        before = len(self.root_notices())
        self.runtime.broadcast_all.reset_mock()
        self.actor = self.worker
        response = self.client.post(self.url(), json={'note': 'back at it'})
        self.assertEqual(response.status_code, 200, response.text)
        row = self.row()
        self.assertEqual((row['status'], row['stall_stage'], row['wait_until']),
                         ('implementing', 0, None))
        self.assertEqual(row['wait_reason'], '')
        self.runtime.broadcast_all.assert_awaited()
        self.assertEqual(len(self.root_notices()), before)  # nothing was blocked

    async def test_implementing_resume_is_idempotent_and_quiet(self):
        await self.create('captain')
        self.actor = self.worker
        before = len(self.root_notices())
        for _ in range(2):
            response = self.client.post(self.url(), json={'note': 'still going'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['status'], 'implementing')
        self.assertEqual(len(self.root_notices()), before)

    async def test_implementer_refusals_name_the_status_and_never_captain_tools(self):
        await self.create('captain')
        self.actor = self.worker
        for status in ('in_review', 'approved', 'done'):
            with self.subTest(status=status):
                self.set_status(status)
                response = self.client.post(self.url(), json={})
                self.assertEqual(response.status_code, 409)
                detail = response.json()['detail']
                self.assertIn(f'this task is {status}', detail)
                self.assertNotIn('message_task', detail)
                self.assertNotIn('reopen_task', detail)
                self.assertNotIn('blocked(', detail)
                self.assertEqual(self.row()['status'], status)


class CaptainResumeRefusalTest(ResumeBase):
    async def test_captain_refusals_name_status_and_action(self):
        await self.create('captain')
        self.actor = self.captain
        expected = {'implementing': 'message_task(conv_id, text)', 'idle': 'message_task(conv_id, text)',
                    'in_review': 'message_task(conv_id, text)',
                    'approved': 'reopen_task(conv_id, goal)', 'done': 'reopen_task(conv_id, goal)'}
        for status, action in expected.items():
            with self.subTest(status=status):
                self.set_status(status)
                response = self.client.post(self.url(), json={'note': 'go'})
                self.assertEqual(response.status_code, 409)
                detail = response.json()['detail']
                self.assertIn(f'this task is {status}', detail)
                self.assertIn(action, detail)
                self.assertEqual(self.row()['status'], status)

    async def test_captain_refusal_keeps_the_live_wait_suffix(self):
        await self.create('captain')
        await declare_wait(self.runtime, self.worker, self.conv_id,
                           WaitingIn(reason='background build', seconds=600))
        self.actor = self.captain
        response = self.client.post(self.url(), json={'note': 'go'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('waiting on «background build»', response.json()['detail'])
