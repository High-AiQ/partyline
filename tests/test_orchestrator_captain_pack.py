"""Captain instructions follow the effective per-line policy."""

import unittest

from partyline.orchestrator_captain_pack import DEFAULT_POLICY, build_orchestrator_pack
from partyline.pack_blocks import ORCHESTRATOR


class CaptainPackTest(unittest.TestCase):
    def test_default_pack_preserves_coordination_only_policy(self):
        pack = build_orchestrator_pack(DEFAULT_POLICY)
        self.assertIn('can_implement=false', pack)
        self.assertIn('Create tasks, read their structured results, merge and push. Do not implement.', pack)
        self.assertIn('default_verification=full_integration', pack)
        self.assertIn('no automatic requirement to author new tests', pack)
        for phrase in ('review=captain', 'review_verdict(approve|changes, findings)',
                       'override=true', 'Full tasks run affected checks only',
                       'repository batches', 'whole base_sha..accepted ranges',
                       'batch version numbers', 'sequential reattachment finished',
                       'staffing_role=emitter', 'share_ref', 'Retire finished tasks',
                       'Do not promise future work'):
            self.assertIn(phrase, pack)
        self.assertEqual(ORCHESTRATOR, pack)

    def test_only_the_root_delegates_directly_to_depth_one(self):
        self.assertIn('direct children at depth 1', ORCHESTRATOR)
        self.assertIn('Delegate directly via create_task', ORCHESTRATOR)
        self.assertNotIn('create_child', ORCHESTRATOR)
        self.assertNotIn('sub-captain', ORCHESTRATOR)
        pack = build_orchestrator_pack({'parent_id': 'root'})
        self.assertNotIn('create_task', pack)
        self.assertIn('Manage existing children', pack)
        self.assertIn('reopen_task', pack)

    def test_legacy_review_floor_and_targeted_follow_up_fit_in_pack(self):
        pack = build_orchestrator_pack({
            'min_review_policy': 'former-reviewer', 'default_review_policy': 'reviewer' * 15,
            'captain_can_implement': True, 'default_verification_scope': 'visual_manual',
            'min_verification_scope': 'visual_manual',
        })
        self.assertIn('min_review=preset', pack)
        self.assertIn('Rerun only previously failing tests and tests affected by the fixes', pack)
        self.assertIn('broad/high-risk fixes or when a person requests it', pack)
        self.assertLessEqual(len(pack), 4000)

    def test_pack_honors_configured_default_review_instead_of_overriding(self):
        pack = build_orchestrator_pack(DEFAULT_POLICY)
        self.assertIn('honor the configured default_review: omit review in create_task', pack)
        self.assertIn('unless a person asks for a different reviewer', pack)
        self.assertNotIn('use a different model for review', pack)

    def test_hands_on_policy_allows_direct_edits_and_delegation_without_contradiction(self):
        pack = build_orchestrator_pack({
            **DEFAULT_POLICY, 'captain_can_implement': True,
            'default_verification_scope': 'affected_checks',
            'min_verification_scope': 'visual_manual', 'require_new_tests': True,
        })
        self.assertIn('can_implement=true', pack)
        self.assertIn('You may edit directly on this line', pack)
        self.assertIn('delegate independent tasks via create_task', pack)
        self.assertNotIn('Do not implement.', pack)
        self.assertIn('Require new tests where applicable.', pack)
        self.assertIn('reserve mode="suite" for multi-task batches', pack)


if __name__ == '__main__':
    unittest.main()
