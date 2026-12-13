"""Captain and worker instructions, selected from live capabilities."""

from collections.abc import Collection

from .pack_blocks import ORCHESTRATOR
from .worker_pack import WORKER_REMINDER, worker_instructions  # noqa: F401


def role_instructions(
    actions: Collection[str], conv_id: str, parent_id: str | None, depth: int = 0,
    staffed: bool = False, policy=None,
) -> str:
    """Give every appointed captain the effective orchestrator pack."""
    if 'assign' not in actions:
        return ''
    from .orchestrator_captain_pack import orchestrator_pack_for
    return '\n\n' + orchestrator_pack_for(policy) if policy is not None else '\n\n' + ORCHESTRATOR
