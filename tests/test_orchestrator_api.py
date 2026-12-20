"""HTTP boundaries use live identities, and human settings default to retention."""

import sqlite3
from unittest.mock import AsyncMock, patch

from partyline.auth_guard import Principal
from partyline.attachment_lifecycle import FreshAttachmentRequest, create_fresh_record
from partyline.conversation_routes import register_conversation_routes
from partyline.hierarchy_routes import hierarchy_router
from partyline.media import MediaStore
from partyline.orchestrator_cleanup import tick
from partyline.orchestrator_contracts import ReviewRequestIn, TaskIn
from partyline.orchestrator_service import create_task, request_review
from partyline.settings_routes import settings_router
from tests.orchestrator_fixture import TaskFixture, git


class ApiTest(TaskFixture):
    def setUp(self):
        super().setUp()
        self.app.include_router(settings_router(self.runtime))
        self.app.include_router(hierarchy_router(self.runtime))
        register_conversation_routes(self.app, self.runtime,
                                     MediaStore(self.db, self.directory.name + '/media'),
                                     None, {}, {}, self.start)

    async def test_new_root_defaults_and_existing_style_can_switch(self):
        from partyline.role_delivery import current_role, _instructions

        self.db.create_conversation('new-root', 'New root')
        self.db.add_attachment('new-captain', 'new-root', 'new-captain', 'fake',
                               ['fake'], self.repo, 'owner')
        self.db._exec("UPDATE attachments SET is_lead=1,status='running' WHERE id='new-captain'")
        self.assertEqual(self.db.get_conversation('new-root')['captain_mode'], 'orchestrator')
        self.assertIn('approval IS acceptance', _instructions(current_role(self.db, 'new-captain'), self.db))
        self.db._exec("UPDATE conversations SET captain_mode='manager_tree' WHERE id='root'")
        self.db.create_conversation('another', 'Another')
        self.assertEqual(self.db.get_conversation('root')['captain_mode'], 'manager_tree')
        route = '/api/conversations/root/captain-style'
        self.assertIn('approval IS acceptance', _instructions(current_role(self.db, 'new-captain'), self.db))
        self.assertEqual(self.client.put(route, json={'captain_mode': 'manager_tree'}).status_code, 422)
        response = self.client.put(route, json={'captain_mode': 'orchestrator'})
        self.assertEqual(response.status_code, 200, response.text)

    async def test_style_and_setting_human_only_root_only_default_captain(self):
        route = '/api/conversations/root/captain-style'
        self.actor = self.captain
        self.assertEqual(self.client.put(route, json={'captain_mode': 'orchestrator'}).status_code, 403)
        self.actor = self.human
        response = self.client.put(route, json={'captain_mode': 'orchestrator'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['default_review_policy'], 'captain')
        self.assertEqual(response.json()['min_verification_scope'], 'affected_checks')
        setting = '/api/settings/auto_clean_task_history'
        self.assertEqual(self.client.get(setting).json(), {'enabled': False})
        self.assertEqual(self.client.put(setting, json={'enabled': True}).json(), {'enabled': True})
        self.assertEqual(self.db.get_setting('auto_clean_task_history'), 'true')
        self.actor = self.captain
        self.assertEqual(self.client.put(setting, json={'enabled': False}).status_code, 403)
        self.assertEqual(self.client.get(setting).status_code, 403)
        row = await self.create()
        self.actor = self.human
        self.assertEqual(self.client.put('/api/conversations/' + row['conv_id'] + '/captain-style',
                                         json={'captain_mode': 'orchestrator'}).status_code, 409)
        self.assertEqual(self.client.put(route, json={'captain_mode': 'manager_tree'}).status_code, 422)
        self.assertEqual(self.client.put(route, json={'captain_mode': 'orchestrator',
                                                      'default_review_policy': 'missing'}).status_code, 400)

    async def test_policy_change_rebriefs_live_captain_and_machine_cannot_change_policy(self):
        route = '/api/conversations/root/captain-style'
        self.actor = self.captain
        denied = self.client.put(route, json={
            'captain_mode': 'orchestrator', 'captain_can_implement': True,
        })
        self.assertEqual(denied.status_code, 403)
        self.actor = self.human
        response = self.client.put(route, json={
            'captain_mode': 'orchestrator', 'default_review_policy': 'captain',
            'captain_can_implement': True, 'default_verification_scope': 'affected_checks',
            'min_verification_scope': 'visual_manual', 'min_review_policy': 'none',
            'require_new_tests': True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        messages = self.db._exec(
            "SELECT body FROM messages WHERE audience_attachment_id='captain' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertIn('Captain policy changed', messages['body'])
        self.assertIn('can_implement=true', messages['body'])

    async def test_appointment_applies_policy_sent_with_the_lead(self):
        self.actor = self.human
        response = self.client.post('/api/conversations/root/lead', json={
            'attachment_id': 'captain', 'captain_mode': 'orchestrator',
            'default_review_policy': 'captain', 'captain_can_implement': True,
            'default_verification_scope': 'full_integration',
            'min_verification_scope': 'affected_checks', 'min_review_policy': 'captain',
            'require_new_tests': True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        root = self.db.get_conversation('root')
        self.assertTrue(root['captain_can_implement'])
        self.assertEqual(root['min_review_policy'], 'captain')
        self.assertTrue(root['require_new_tests'])

    async def test_policy_floors_reject_invalid_defaults_and_full_task_downgrades(self):
        route = '/api/conversations/root/captain-style'
        self.actor = self.human
        invalid = self.client.put(route, json={
            'captain_mode': 'orchestrator', 'default_review_policy': 'none',
            'min_review_policy': 'captain',
        })
        self.assertEqual(invalid.status_code, 422)
        changed = self.client.put(route, json={
            'captain_mode': 'orchestrator', 'default_review_policy': 'captain',
            'default_verification_scope': 'full_integration',
            'min_verification_scope': 'affected_checks', 'min_review_policy': 'captain',
        })
        self.assertEqual(changed.status_code, 200, changed.text)
        self.actor = self.captain
        denied = self.client.post('/api/conversations/root/tasks', json={
            'name': 'below floor', 'goal': 'Do scoped work', 'implementer': 'builder',
            'review': 'none', 'verification_scope': 'visual_manual',
        })
        self.assertEqual(denied.status_code, 403, denied.text)
        accepted = self.client.post('/api/conversations/root/tasks', json={
            'name': 'at floor', 'goal': 'Do scoped work', 'implementer': 'builder',
            'review': 'captain', 'verification_scope': 'affected_checks',
        })
        self.assertEqual(accepted.status_code, 201, accepted.text)
        detail = self.client.get(f"/api/conversations/{accepted.json()['conv_id']}/task")
        self.assertEqual(detail.json()['verification_scope'], 'affected_checks')

    async def test_separate_review_floor_validates_writes_and_normalizes_legacy_rows(self):
        route = '/api/conversations/root/captain-style'
        for default, floor in [('inspector', 'inspector'), ('captain', 'preset'), ('none', 'preset')]:
            with self.subTest(default=default, floor=floor):
                response = self.client.put(route, json={
                    'captain_mode': 'orchestrator', 'default_review_policy': default,
                    'min_review_policy': floor,
                })
                self.assertEqual(response.status_code, 422, response.text)
        changed = self.client.put(route, json={
            'captain_mode': 'orchestrator', 'default_review_policy': 'inspector',
            'min_review_policy': 'preset',
        })
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()['min_review_policy'], 'preset')
        self.db._exec("UPDATE conversations SET min_review_policy='deleted-reviewer' WHERE id='root'")
        detail = self.client.get('/api/conversations/root')
        self.assertEqual(detail.json()['conversation']['min_review_policy'], 'preset')

        self.actor = self.captain
        body = {'name': 'check floor', 'goal': 'Do scoped work', 'implementer': 'builder'}
        for policy in ('none', 'captain'):
            with self.subTest(policy=policy):
                denied = self.client.post('/api/conversations/root/tasks', json={**body, 'review': policy})
                self.assertEqual(denied.status_code, 403, denied.text)
                self.assertIn('a separate reviewer preset is required', denied.json()['detail'])
        allowed = self.client.post('/api/conversations/root/tasks', json=body)
        self.assertEqual(allowed.status_code, 201, allowed.text)
        self.assertEqual(allowed.json()['policy'], 'inspector')

        self.actor = self.human
        appointment = self.client.post('/api/conversations/root/lead', json={
            'attachment_id': 'captain', 'captain_can_implement': True,
        })
        self.assertEqual(appointment.status_code, 200, appointment.text)
        self.assertEqual(self.db.get_conversation('root')['min_review_policy'], 'preset')

    async def test_express_promotion_keeps_the_committed_sha_and_worktree(self):
        from partyline.orchestrator_contracts import TaskIn
        from partyline.orchestrator_service import create_task
        row = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name='prototype', goal='Build a prototype', implementer='builder',
            mode='express', review='none'))
        self.conv_id = row['conv_id']
        sha = self.commit()
        workspace = self.db.get_conversation(self.conv_id)['cwd']
        self.actor = self.captain
        response = self.client.post(f"/api/conversations/{self.conv_id}/task/promote", json={
            'sha': sha, 'review': 'none', 'verification_scope': 'affected_checks',
            'evidence': 'Prototype checked at the committed revision.',
        })
        self.assertEqual(response.status_code, 200, response.text)
        promoted = response.json()
        self.assertEqual(promoted['mode'], 'full')
        self.assertEqual(promoted['sha'], sha)
        self.assertEqual(promoted['status'], 'approved')
        self.assertEqual(self.db.get_conversation(self.conv_id)['cwd'], workspace)
        self.assertEqual(self.db.get_conversation(self.conv_id)['accepted_sha'], sha)

    async def _promotable_express(self, name='prototype'):
        row = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name=name, goal='Build a prototype', implementer='builder', mode='express', review='none'))
        self.conv_id = row['conv_id']
        return row, self.commit()

    async def test_express_promotion_to_captain_review_uses_exact_sha(self):
        row, sha = await self._promotable_express()
        self.actor = self.captain
        response = self.client.post(f"/api/conversations/{row['conv_id']}/task/promote", json={
            'review': 'captain', 'verification_scope': 'affected_checks', 'evidence': 'targeted check passed',
        })
        self.assertEqual(response.status_code, 200, response.text)
        promoted = response.json()
        reviewed = self.row()
        self.assertEqual(promoted['mode'], 'full')
        self.assertEqual(promoted['status'], 'in_review')
        self.assertEqual(promoted['sha'], sha)
        self.assertEqual(git(reviewed['review_worktree'], 'rev-parse', 'HEAD'), sha)
        self.assertIn('targeted check passed', self.row()['what'])

    async def test_express_promotion_to_preset_review_staffs_exact_sha(self):
        row, sha = await self._promotable_express()
        self.db._exec("UPDATE conversations SET min_review_policy='preset' WHERE id='root'")
        self.actor = self.captain
        route = f"/api/conversations/{row['conv_id']}/task/promote"
        for policy in ('none', 'captain'):
            with self.subTest(policy=policy):
                denied = self.client.post(route, json={'review': policy})
                self.assertEqual(denied.status_code, 403, denied.text)
                self.assertIn('a separate reviewer preset is required', denied.json()['detail'])
                self.assertEqual(self.row()['mode'], 'express')
        response = self.client.post(route, json={
            'review': 'inspector', 'verification_scope': 'affected_checks', 'evidence': 'prototype checks',
        })
        self.assertEqual(response.status_code, 200, response.text)
        promoted = response.json()
        reviewed = self.row()
        self.assertEqual(promoted['status'], 'in_review')
        self.assertEqual(promoted['sha'], sha)
        self.assertEqual(git(reviewed['review_worktree'], 'rev-parse', 'HEAD'), sha)
        self.assertEqual(self.db.get_attachment(promoted['reviewer_id'])['preset'], 'inspector')

    async def test_failed_express_promotion_rolls_back_for_retry(self):
        from fastapi import HTTPException

        row, sha = await self._promotable_express()
        self.actor = self.captain
        with patch('partyline.orchestrator_service.ensure_reviewer',
                   side_effect=HTTPException(503, 'staffing unavailable')):
            response = self.client.post(f"/api/conversations/{row['conv_id']}/task/promote", json={
                'review': 'inspector', 'verification_scope': 'affected_checks',
            })
        self.assertEqual(response.status_code, 503, response.text)
        restored = self.client.get(f"/api/conversations/{row['conv_id']}/task").json()
        self.assertEqual(restored['mode'], 'express')
        self.assertNotEqual(restored['sha'], sha)
        self.assertEqual(restored['status'], row['status'])

    async def test_task_endpoints_authorized_for_exact_implementer_and_reviewer(self):
        self.actor = self.captain
        response = self.client.post('/api/conversations/root/tasks', json={
            'name': 'http slice', 'goal': 'test HTTP', 'implementer': 'builder', 'review': 'inspector'})
        self.assertEqual(response.status_code, 201, response.text)
        row = response.json()
        listed = self.client.get('/api/conversations/root/tasks').json()
        self.assertEqual([item['conv_id'] for item in listed], [row['conv_id']])
        conv = row['conv_id']
        self.conv_id = conv
        worker = self.principal(row['implementer_id'])
        # create_task's repositories are a creation-time view of the workspaces
        # (not persisted, so request_review's primary guard still sees none yet).
        self.assertTrue(row['repositories'])
        detail = self.client.get(f'/api/conversations/{conv}/task').json()
        shared = [key for key in row if key in detail and key != 'repositories']
        self.assertEqual({key: detail[key] for key in shared}, {key: row[key] for key in shared})
        self.assertEqual(self.client.get('/api/conversations/root/task').status_code, 404)
        request = f'/api/conversations/{conv}/request-review'
        data = {'what': 'feature', 'where': 'code'}
        self.assertEqual(self.client.post(request, json=data).status_code, 403)
        self.actor = worker
        self.assertEqual(self.client.get('/api/conversations/root/tasks').status_code, 403)
        response = self.client.post(request, json=data)
        self.assertEqual(response.status_code, 200, response.text)
        verdict = f'/api/conversations/{conv}/review-verdict'
        data = {'verdict': 'approve', 'findings': 'verified'}
        self.assertEqual(self.client.post(verdict, json=data).status_code, 403)
        self.actor = self.principal(response.json()['reviewer_id'])
        self.assertEqual(self.client.post(verdict, json=data).json()['status'], 'approved')

    async def shipped(self):
        row = await self.create('none')
        sha = self.commit()
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(sha=sha, what='done', where='code'))
        return row

    async def test_root_captain_archives_an_approved_merged_task_line(self):
        row = await self.shipped()
        git(self.repo, 'merge', '--ff-only', self.row()['sha'])
        await tick(self.runtime)
        self.actor = self.captain
        response = self.client.delete(f'/api/conversations/{row["conv_id"]}?clear_goal=true')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(self.db.get_conversation(row['conv_id'])['archived_at'])

    async def test_root_captain_still_meets_the_normal_blockers(self):
        row = await self.shipped()
        self.actor = self.captain
        response = self.client.delete(f'/api/conversations/{row["conv_id"]}')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('unmerged_commits', [b['code'] for b in response.json()['blockers']])
        self.assertIsNone(self.db.get_conversation(row['conv_id'])['archived_at'])

    async def test_participants_and_foreign_captains_cannot_retire_a_task_line(self):
        row = await self.shipped()
        git(self.repo, 'merge', '--ff-only', self.row()['sha'])
        self.db.create_conversation('other', 'Other')
        self.db._exec("UPDATE conversations SET captain_mode='orchestrator' WHERE id='other'")
        self.db.add_attachment('rival', 'other', 'rival', 'fake', ['fake'], self.repo, 'owner')
        self.db._exec("UPDATE attachments SET is_lead=1,status='running' WHERE id='rival'")
        rival = Principal(kind='machine', name='rival', conv_id='other',
                          attachment_id='rival', is_lead=True)
        for actor in (self.worker, rival):
            self.actor = actor
            for query in ('', '?force_discard=true&stop_processes=true'):
                response = self.client.delete(f'/api/conversations/{row["conv_id"]}{query}')
                self.assertEqual(response.status_code, 403, response.text)
        self.assertIsNone(self.db.get_conversation(row['conv_id'])['archived_at'])

    async def test_orchestrator_pack_spreads_implementers_and_the_rider_lists_free_workers(self):
        from partyline.pack_blocks import ORCHESTRATOR
        from partyline.staffing import staffing_line
        for phrase in ("free implementers", "list_presets", "do not default to your own",
                       "which preset took which task", "honor the configured default_review"):
            self.assertIn(phrase, ORCHESTRATOR)
        self.assertIn('free implementers: ', staffing_line(self.db, 'root'))
        self.assertIn('builder', staffing_line(self.db, 'root'))

    async def test_shared_branch_override_stays_refused_on_task_lines(self):
        row = await self.create()
        conv = row['conv_id']
        self.actor = self.captain
        response = self.client.post(f'/api/conversations/{conv}/attachments', json={
            'name': 'extra', 'adapter': 'fake', 'command': 'fake', 'allow_shared_branch': True})
        self.assertEqual(response.status_code, 403)
        self.actor = self.human
        response = self.client.post(f'/api/conversations/{conv}/attachments', json={
            'name': 'extra', 'adapter': 'fake', 'command': 'fake', 'allow_shared_branch': True})
        self.assertEqual(response.status_code, 409)
        response = self.client.post(f'/api/conversations/{conv}/children', json={'name': 'nested'})
        self.assertEqual(response.status_code, 409)
        response = self.client.post('/api/conversations/root/children', json={'name': 'unmanaged'})
        self.assertEqual(response.status_code, 201)
        with self.assertRaises(Exception) as refused:
            await create_fresh_record(self.db, self.db.get_attachment(row['implementer_id']),
                                      FreshAttachmentRequest())
        self.assertEqual(refused.exception.status_code, 409)

    async def test_only_people_can_create_tasks_below_depth_one(self):
        from partyline.hierarchy import create_child_conversation

        parent = 'root'
        for depth in (1, 2):
            with self.subTest(depth=depth):
                line = f'level-{depth}'
                create_child_conversation(self.db, parent, line, line)
                lead = f'lead-{depth}'
                self.db.add_attachment(lead, line, lead, 'fake', ['fake'], self.repo, 'owner')
                self.db._exec("UPDATE attachments SET is_lead=1,status='running' WHERE id=?", (lead,))
                path = f'/api/conversations/{line}/tasks'
                body = {'name': f'task-{depth}', 'goal': 'implement', 'implementer': 'builder'}
                self.actor = self.principal(lead)
                refused = self.client.post(path, json=body)
                self.assertEqual(refused.status_code, 403, refused.text)
                self.assertEqual(self.client.get(path).json(), [])
                self.actor = self.human
                created = self.client.post(path, json=body)
                self.assertEqual(created.status_code, 201, created.text)
                self.assertEqual(created.json()['root_id'], line)
                self.actor = self.principal(lead)
                retry = self.client.post(path, json=body)
                self.assertEqual(retry.status_code, 403, retry.text)
                parent = line

    async def test_depth_one_captain_can_finish_an_existing_task(self):
        await self.finish_nested_task(1)

    async def test_depth_two_captain_can_finish_an_existing_task(self):
        await self.finish_nested_task(2)

    async def finish_nested_task(self, level):
        from partyline.accept_sha import register_accept_route
        from partyline.hierarchy import set_parent
        from partyline.line_depth import depth

        register_accept_route(self.app, self.runtime)
        await self.shipped()
        self.assertEqual(depth(self.db, self.conv_id), 1)
        # Move the whole running tree below the creation limit.
        child = 'root'
        for index in range(level):
            parent = f'above-{index}'
            self.db.create_conversation(parent, parent)
            set_parent(self.db, child, parent)
            child = parent

        self.actor = self.captain
        path = f'/api/conversations/{self.conv_id}'
        caps = self.client.get('/api/capabilities').json()
        self.assertEqual(caps['depth'], level)
        self.assertTrue({'tasks', 'message_task', 'reopen_task', 'restart_implementer',
                         'restart_reviewer', 'set_task_goal', 'resume_work', 'read_reports'}
                        <= set(caps['actions']))
        listed = self.client.get('/api/conversations/root/tasks')
        self.assertEqual([item['conv_id'] for item in listed.json()], [self.conv_id])
        reopened = self.client.post(path + '/task/reopen', json={'goal': 'follow up'})
        self.assertEqual(reopened.status_code, 200, reopened.text)
        sent = self.client.post(path + '/task/message', json={'text': 'check progress'})
        self.assertEqual(sent.status_code, 200, sent.text)
        sha = self.commit('follow up')
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(sha=sha, what='done', where='code'))
        accepted = self.client.post(path + '/accept', json={'sha': sha})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertIn('archive', self.client.get('/api/capabilities', params={
            'conv_id': self.conv_id}).json()['actions'])
        git(self.repo, 'merge', '--ff-only', sha)
        await tick(self.runtime)
        archived = self.client.delete(path + '?clear_goal=true')
        self.assertEqual(archived.status_code, 200, archived.text)

    async def test_implementer_spawn_refusal_is_loud(self):
        self.actor = self.captain
        with patch('partyline.orchestrator_service.spawn', AsyncMock(side_effect=ValueError('missing CLI'))):
            refused = await create_task(self.runtime, self.captain, 'root', TaskIn(
                name='failed', goal='goal', implementer='builder'))
            self.assertIn('missing CLI', refused['creation_error'])
        pending = self.db._exec('SELECT conv_id FROM task_reviews').fetchone()['conv_id']
        result = await create_task(self.runtime, self.captain, 'root', TaskIn(
            name='failed', goal='goal', implementer='builder'))
        self.assertEqual(result['conv_id'], pending)
        self.assertEqual(len(self.db.list_attachments(pending)), 1)
        root_messages, _ = self.db.message_page('root', limit=100)
        self.assertTrue(any('missing CLI' in m['body'] for m in root_messages))

    async def test_reparenting_preserves_hierarchy_and_task_parent_is_immutable(self):
        self.db.create_conversation('other', 'Other')
        self.actor = self.human
        response = self.client.put('/api/conversations/other/parent', json={'parent_id': 'root'})
        self.assertEqual(response.status_code, 200, response.text)
        row = await self.create()
        response = self.client.put(f"/api/conversations/{row['conv_id']}/parent",
                                   json={'parent_id': 'other'})
        self.assertEqual(response.status_code, 409)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db._exec("UPDATE conversations SET parent_id='other' WHERE id=?", (row['conv_id'],))

    async def test_accept_requires_exact_full_approved_sha(self):
        from partyline.accept_sha import register_accept_route
        from partyline.orchestrator_contracts import ReviewRequestIn
        from partyline.orchestrator_service import request_review
        register_accept_route(self.app, self.runtime)
        await self.create('none')
        sha = self.commit()
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(sha=sha, what='done', where='code'))
        self.actor = self.captain
        endpoint = f'/api/conversations/{self.conv_id}/accept'
        for candidate in ('', sha[:1], sha[:4], sha[:39], '0' * 40):
            with self.subTest(candidate=candidate):
                response = self.client.post(endpoint, json={'sha': candidate})
                self.assertIn(response.status_code, (409, 422), response.text)
        response = self.client.post(endpoint, json={'sha': sha})
        self.assertEqual(response.status_code, 200, response.text)

    async def test_line_metadata_tracks_status_round_and_assigned_names(self):
        from partyline.orchestrator_contracts import ReviewRequestIn, VerdictIn
        from partyline.orchestrator_service import request_review, review_verdict
        row = await self.create()
        line = self.db.get_conversation(self.conv_id)
        self.assertEqual(line['task_status'], 'implementing')
        self.assertEqual(line['task_root_name'], 'Root')
        self.assertEqual(line['task_implementer_name'], row['implementer_handle'])
        self.assertEqual(line['task_implementer_name'], f"impl-{row['tag']}")
        await request_review(self.runtime, self.worker, self.conv_id,
                             ReviewRequestIn(what='feature', where='code'))
        row = self.row()
        await review_verdict(self.runtime, self.principal(row['reviewer_id']), self.conv_id,
                             VerdictIn(verdict='approve', findings='verified'))
        line = next(c for c in self.db.list_conversations() if c['id'] == self.conv_id)
        self.assertEqual(line['task_status'], 'approved')
        self.assertEqual(line['task_round'], 1)
        self.assertEqual(line['task_reviewer_name'], self.db.get_attachment(row['reviewer_id'])['name'])
        self.assertEqual(line['live_count'], 2)
        await self.create('captain')
        self.assertEqual(self.db.get_conversation(self.conv_id)['task_reviewer_name'], 'captain')
        await self.create('none')
        self.assertEqual(self.db.get_conversation(self.conv_id)['task_reviewer_name'], 'none')

    async def test_task_goal_update_and_rider(self):
        from partyline.role_delivery import bind_role_delivery

        row = await self.create()
        conv = row['conv_id']
        self.app.include_router(self._goal_router())
        self.actor = self.captain
        response = self.client.put(f'/api/conversations/{conv}/goal', json={'goal': 'wrong'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('set_task_goal', response.text)
        att = {'id': row['implementer_id'], 'digest_rider': lambda: ''}
        bind_role_delivery(self.db, att)
        self.assertIn('(task goal: Build the feature)', att['digest_rider']())
        self.assertIn('(task goal: Build the feature)', att['digest_rider']())
        await request_review(self.runtime, self.worker, conv, ReviewRequestIn(what='ready', where='code'))
        reviewer_id = self.row()['reviewer_id']
        reviewer = {'id': reviewer_id, 'digest_rider': lambda: ''}
        bind_role_delivery(self.db, reviewer)
        self.assertIn('(task goal: Build the feature)', reviewer['digest_rider']())
        response = self.client.post(f'/api/conversations/{conv}/task/goal', json={'goal': 'new goal'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.db.get_conversation(conv)['goal'], 'new goal')
        self.assertIn('(task goal: new goal)', att['digest_rider']())
        self.assertIn('(task goal: new goal)', reviewer['digest_rider']())
        messages = [msg for msg in self.db.list_messages(conv) if 'Task goal updated' in msg['body']]
        self.assertEqual({msg['audience_attachment_id'] for msg in messages},
                         {row['implementer_id'], reviewer_id})
        restarted = {'id': row['implementer_id'], 'digest_rider': lambda: ''}
        bind_role_delivery(self.db, restarted)
        self.assertIn('(task goal: new goal)', restarted['digest_rider']())
        self.actor = self.worker
        self.assertEqual(self.client.post(f'/api/conversations/{conv}/task/goal',
                                          json={'goal': 'bad'}).status_code, 403)

    def _goal_router(self):
        from fastapi import FastAPI
        from partyline.goal import register_goal_route
        app = FastAPI()
        register_goal_route(app, self.runtime)
        return app.router

    async def test_create_task_goal_reaches_implementer_without_set_task_goal(self):
        from partyline.role_delivery import bind_role_delivery

        row = await self.create()
        att = {'id': row['implementer_id'], 'digest_rider': lambda: ''}
        bind_role_delivery(self.db, att)
        self.assertIn('(task goal: Build the feature)', att['digest_rider']())
        assigned = [m for m in self.db.list_messages(row['conv_id']) if 'Implement this task' in m['body']]
        self.assertIn('Build the feature', assigned[0]['body'])

    async def test_set_task_goal_on_root_id_hints_create_task(self):
        self.actor = self.captain
        response = self.client.post('/api/conversations/root/task/goal', json={'goal': 'x'})
        self.assertEqual(response.status_code, 404)
        self.assertIn('create_task', response.text)
