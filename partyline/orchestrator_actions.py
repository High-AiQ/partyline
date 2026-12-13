"""Each task role's structured calls, each with the exact request that stands in for it.

A client whose tool discovery is stale or absent shows a task worker none of
``review_verdict``, ``deliver`` or ``request_review``; the worker stalled, or
fell back to unstructured chat. The pack and the reviewer's round brief
therefore name the calls the role owns and, for each, the route and JSON body
that make the same call without the tool. Only that role's calls appear: a
reviewer once read "if blocked, call blocked(reason)", which is the
implementer's alone.
"""

FALLBACK = (
    'Missing a tool? Use captain(op="<tool>", args={...}) if listed (not extras), or the '
    'authenticated agent_client.py helper from your briefing: '
    '`<helper> request POST <path> --json-file body.json`. ')
_REVIEW = '{"sha":"<sha>","what":"...","where":"..."}'
_VERDICT = '{"verdict":"approve"|"changes","findings":"...","sha":"<reviewed SHA>"}'
_ENV_GAP = '{"repository":"...","subpath":".","what_failed":"...","tried":"..."}'
_WAITING = '{"reason":"...","seconds":900}'
_BLOCKED = '{"reason":"..."}'
_RESUME = '{"note":"..."}'
_EXPRESS = '{"what":"...","where":"..."}'
_SUITE = '{"what":"...","where":"...","repositories":[{"repository":"...","sha":"..."}]}'
_REPOS = ' (multi-repo: replace "sha" with "repositories":[{"repository":"...","sha":"..."}])'


def _waiting(conv_id) -> str:
    return (f"waiting(reason, seconds): POST /api/conversations/{conv_id}/waiting {_WAITING} "
            "while a long command runs (not stalled while live). ")


def _implementer_upkeep(conv_id) -> str:
    """The implementer's state calls, each beside the rule it serves."""
    return (
        f"blocked(reason): POST /api/conversations/{conv_id}/blocked {_BLOCKED}. "
        + _waiting(conv_id)
        + "If blocked and resuming, call resume_work(note): "
        + f"POST /api/conversations/{conv_id}/task/resume {_RESUME} — task state must reflect "
          "what you are doing. ")


def _no_recap(tools: str, plural: bool) -> str:
    verb, pronoun = ("deliver", "them") if plural else ("delivers", "it")
    return (f"{tools} already {verb} the compact terminal summary to the root captain: "
            f"never follow {pronoun} with a duplicate chat recap. ")


def block(conv_id, role, mode) -> str:
    """The ``Role actions & fallback`` paragraph for one participant of one task line."""
    base = f"POST /api/conversations/{conv_id}/"
    if role == 'reviewer':
        calls = (
            f"review_verdict(verdict, findings, sha): {base}review-verdict {_VERDICT}{_REPOS}. "
            f"env_gap(repository, subpath, what_failed, tried) when affected tests cannot run: "
            f"{base}env-gap {_ENV_GAP}. " + _waiting(conv_id))
        recap = _no_recap("review_verdict", plural=False)
    elif mode in ('express', 'suite'):
        arguments = 'what, where' if mode == 'express' else 'what, where, repositories'
        body = _EXPRESS if mode == 'express' else _SUITE
        calls = f"deliver({arguments}): {base}deliver {body}. " + _implementer_upkeep(conv_id)
        recap = _no_recap("deliver and blocked", plural=True)
    else:
        calls = (f"request_review(sha, what, where): {base}request-review {_REVIEW}{_REPOS}. "
                 + _implementer_upkeep(conv_id))
        recap = _no_recap("request_review and blocked", plural=True)
    return "Role actions & fallback. " + FALLBACK + calls + recap


def verdict_hint(conv_id, sha, many=False) -> str:
    """The reviewer's verdict and gap calls with the requests that stand in for the tools."""
    base = f"POST /api/conversations/{conv_id}/"
    body = _VERDICT.replace('<reviewed SHA>', sha or '<reviewed SHA>')
    several = _REPOS if many else ''
    return (
        f"Missing a tool? The same calls: review_verdict → {base}review-verdict {body}{several}; "
        f"env_gap → {base}env-gap {_ENV_GAP} "
        '(captain(op="<tool>", args={...}) if listed, or the authenticated agent_client.py '
        'helper from your briefing). ')
