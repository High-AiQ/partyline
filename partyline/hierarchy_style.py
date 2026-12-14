"""Preserve effective policy when appointing a captain with a style change."""

from .orchestrator_policy_contracts import CaptainStyleIn, normalize_review_floor
from .orchestrator_store import write_captain_style


def apply_appointment_style(db, actor, conv_id, requested, prior):
    style = CaptainStyleIn(
        captain_mode=requested.captain_mode or 'orchestrator',
        default_review_policy=requested.default_review_policy or prior['default_review_policy'],
        captain_can_implement=(prior.get('captain_can_implement', False)
                               if requested.captain_can_implement is None
                               else requested.captain_can_implement),
        default_verification_scope=(requested.default_verification_scope
                                    or prior['default_verification_scope']),
        min_verification_scope=(requested.min_verification_scope
                                or prior['min_verification_scope']),
        min_review_policy=requested.min_review_policy or normalize_review_floor(prior['min_review_policy']),
        require_new_tests=(prior.get('require_new_tests', False)
                           if requested.require_new_tests is None else requested.require_new_tests))
    write_captain_style(db, actor, conv_id, style)


def restore_appointment_style(db, conv_id, prior):
    db._exec('UPDATE conversations SET captain_mode=?,default_review_policy=?,captain_can_implement=?, '
             'default_verification_scope=?,min_verification_scope=?,min_review_policy=?,require_new_tests=? '
             'WHERE id=?',
             tuple(prior[key] for key in ('captain_mode', 'default_review_policy',
                                          'captain_can_implement', 'default_verification_scope',
                                          'min_verification_scope', 'min_review_policy',
                                          'require_new_tests')) + (conv_id,))
