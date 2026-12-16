"""A machine posting to its parent or an ancestor line is refused, and told what works."""

import tempfile
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from partyline import auth_store
from partyline.auth_guard import install_auth_guard
from partyline.db import Db
from partyline.media import MediaStore
from partyline.message_routes import message_router
from partyline.runtime import ChatRuntime

GENERIC = 'this credential cannot act on that line'


class ParentPostRefusalTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Db(f'{self.directory.name}/partyline.db')
        self.addCleanup(self.db.close)
        runtime = ChatRuntime(self.db)
        app = FastAPI()
        install_auth_guard(app, self.db)
        app.include_router(message_router(runtime, MediaStore(self.db, f'{self.directory.name}/media')))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        # root -> {alpha, beta}; alpha -> grand; root -> task line with implementer and reviewer.
        for conv, parent in (('root', None), ('alpha', 'root'), ('beta', 'root'),
                             ('grand', 'alpha'), ('task', 'root'), ('other', None)):
            self.db.create_conversation(conv, conv.title(), captain_mode='orchestrator')
            if parent:
                self.db._exec('UPDATE conversations SET parent_id=? WHERE id=?', (parent, conv))
        for att_id, conv in (('root-cap', 'root'), ('alpha-cap', 'alpha'), ('alpha-worker', 'alpha'),
                             ('beta-cap', 'beta'), ('grand-cap', 'grand'), ('impl', 'task'),
                             ('rev', 'task'), ('stray', 'other')):
            self.db.add_attachment(att_id, conv, att_id, 'raw', ['raw'], '/tmp', att_id)
            self.db._exec("UPDATE attachments SET status='running' WHERE id=?", (att_id,))
        self.db._exec("UPDATE attachments SET is_lead=1 "
                      "WHERE id IN ('root-cap','alpha-cap','beta-cap','grand-cap')")
        self.db._exec("INSERT INTO task_reviews(conv_id,root_id,implementer_id,implementer_preset,"
                      "reviewer_id,policy,status,created_at) "
                      "VALUES('task','root','impl','builder','rev','captain','implementing',0)")

    def post(self, conv, att_id):
        headers = {'Authorization': 'Bearer ' + auth_store.ensure_api_token(self.db, att_id)}
        return self.client.post(f'/api/conversations/{conv}/messages', json={'body': 'hi'},
                                headers=headers)

    def refused(self, conv, att_id):
        response = self.post(conv, att_id)
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.db.list_messages(conv), [])
        return response.json()['detail']

    def test_task_implementer_is_pointed_at_the_task_tools(self):
        detail = self.refused('root', 'impl')
        for word in ('implementer', 'request_review', 'deliver', 'blocked', 'env_gap', 'waiting',
                     '@<captain>'):
            self.assertIn(word, detail)

    def test_task_reviewer_is_pointed_at_review_verdict(self):
        detail = self.refused('root', 'rev')
        for word in ('reviewer', 'review_verdict', 'env_gap', '@<captain>'):
            self.assertIn(word, detail)

    def test_child_captain_is_pointed_at_report_and_notify(self):
        detail = self.refused('root', 'alpha-cap')
        for word in ('captain', 'report', 'notify', '@mention'):
            self.assertIn(word, detail)

    def test_child_worker_is_pointed_at_its_own_line(self):
        detail = self.refused('root', 'alpha-worker')
        self.assertIn('worker', detail)
        self.assertIn('own line', detail)

    def test_any_ancestor_gets_the_same_guidance(self):
        self.assertIn('report', self.refused('root', 'grand-cap'))
        self.assertIn('report', self.refused('alpha', 'grand-cap'))

    def test_unrelated_lines_keep_the_generic_refusal(self):
        for conv, att in (('other', 'alpha-cap'), ('beta', 'alpha-worker'), ('beta', 'grand-cap'),
                          ('root', 'stray'), ('grand', 'beta-cap'), ('task', 'alpha-worker')):
            with self.subTest(conv=conv, att=att):
                self.assertEqual(self.refused(conv, att), GENERIC)

    def test_own_sibling_and_descendant_posts_still_work(self):
        for conv, att in (('alpha', 'alpha-worker'), ('beta', 'alpha-cap'), ('grand', 'alpha-cap'),
                          ('task', 'impl')):
            with self.subTest(conv=conv, att=att):
                self.assertEqual(self.post(conv, att).status_code, 200)
