"""Server-authorized orchestrator and task HTTP boundary."""

from fastapi import APIRouter, HTTPException, Query, Request

from .auth_guard import request_principal
from .contracts import ConversationEvent, ConversationResponse, ConversationsChangedEvent
from .machine_scope import deny_unless
from .orchestrator_contracts import (
    BlockedIn, EnvGapIn, CaptainStyleIn, DeliverIn, MessageTaskIn, NudgeReviewerIn, ReopenIn, ResumeIn,
    ReviewRequestIn, ShareRefIn,
    ReviewHoldIn, ShareRefOut, SuiteReopenIn, TaskIn, TaskReview, TaskStatus, VerdictIn, WaitingIn,
    PromoteIn)
from .orchestrator_handles import message_task, review_hold, task_line
from .orchestrator_stall import blocked, resume_work
from .orchestrator_wait import waiting as declare_wait
from .orchestrator_reopen import reopen_task
from .orchestrator_reviewer import env_gap as report_env_gap, nudge_reviewer
from .orchestrator_revive import restart_implementer, restart_reviewer
from .orchestrator_service import create_task, request_review, review_verdict
from .orchestrator_share_ref import share_ref as publish_shared_ref
from .orchestrator_express import deliver as deliver_task
from .orchestrator_store import require_root, task, tasks, write_captain_style


def orchestrator_router(runtime):
    router = APIRouter()
    db = runtime.db

    @router.put('/api/conversations/{conv_id}/captain-style', response_model=ConversationResponse)
    async def captain_style(request: Request, conv_id: str, body: CaptainStyleIn):
        actor = request_principal(request)
        deny_unless(db, actor, conv_id, 'read')
        previous = db.get_conversation(conv_id)
        conv = write_captain_style(db, actor, conv_id, body)
        await runtime.broadcast(conv_id, ConversationEvent(conversation=conv))
        changed = any(previous.get(key) != conv.get(key) for key in (
            'captain_can_implement', 'default_review_policy', 'default_verification_scope',
            'min_verification_scope', 'min_review_policy', 'require_new_tests'))
        if changed:
            from .hierarchy import lead_attachment
            from .orchestrator_notices import tell
            from .orchestrator_captain_pack import orchestrator_pack_for
            captain = lead_attachment(db, conv_id)
            if captain:
                await tell(runtime, captain['id'], 'Captain policy changed. Updated active pack follows:\n\n'
                           + orchestrator_pack_for(conv))
        await runtime.broadcast_all(ConversationsChangedEvent())
        return conv

    @router.post('/api/conversations/{conv_id}/tasks', response_model=TaskStatus, status_code=201)
    async def create(request: Request, conv_id: str, body: TaskIn):
        return await create_task(runtime, request_principal(request), conv_id, body)

    @router.get('/api/conversations/{conv_id}/tasks', response_model=list[TaskReview])
    def listing(request: Request, conv_id: str, include_retired: bool = False,
                retired_only: bool = False, limit: int = Query(20, ge=1, le=100),
                offset: int = Query(0, ge=0)):
        """The board: tasks on live lines. A long-lived root has hundreds of retired ones,
        oldest first, and a bounded reader saw only those. ``retired_only`` lists just the
        retired ones, newest first, ``limit`` from ``offset``."""
        require_root(db, request_principal(request), conv_id)
        if retired_only:
            return tasks(db, conv_id, visibility=True, only_retired=(limit, offset))
        return tasks(db, conv_id, visibility=True, retired=include_retired)

    @router.get('/api/conversations/{conv_id}/task', response_model=TaskReview)
    def detail(request: Request, conv_id: str):
        deny_unless(db, request_principal(request), conv_id, 'read')
        row = task(db, conv_id, visibility=True)
        if row is None:
            raise HTTPException(404, 'task not found')
        return row

    @router.post('/api/conversations/{conv_id}/request-review', response_model=TaskStatus)
    async def review(request: Request, conv_id: str, body: ReviewRequestIn):
        return await request_review(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/task/promote', response_model=TaskStatus)
    async def promote(request: Request, conv_id: str, body: PromoteIn):
        from .orchestrator_promote import promote_task
        return await promote_task(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/deliver', response_model=TaskStatus)
    async def deliver(request: Request, conv_id: str, body: DeliverIn):
        return await deliver_task(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/task/reviewer', response_model=TaskStatus)
    async def reviewer(request: Request, conv_id: str):
        actor = request_principal(request)
        return await restart_reviewer(runtime, actor, task_line(db, actor, conv_id))

    @router.post('/api/conversations/{conv_id}/task/implementer', response_model=TaskStatus)
    async def implementer(request: Request, conv_id: str):
        actor = request_principal(request)
        return await restart_implementer(runtime, actor, task_line(db, actor, conv_id))

    @router.post('/api/conversations/{conv_id}/task/reopen', response_model=TaskStatus)
    async def reopen(request: Request, conv_id: str, body: SuiteReopenIn):
        actor = request_principal(request)
        row = await reopen_task(runtime, actor, task_line(db, actor, conv_id), body)
        return {**row, 'goal_chars': len(body.goal.strip())}

    @router.post('/api/conversations/{conv_id}/task/goal', response_model=TaskStatus)
    async def task_goal(request: Request, conv_id: str, body: ReopenIn):
        from .orchestrator_goal import set_task_goal
        actor = request_principal(request)
        row = await set_task_goal(runtime, actor, task_line(db, actor, conv_id), body.goal)
        return {**row, 'goal_chars': len(body.goal.strip())}

    @router.post('/api/conversations/{conv_id}/task/message', response_model=TaskStatus)
    async def message(request: Request, conv_id: str, body: MessageTaskIn):
        actor = request_principal(request)
        return await message_task(runtime, actor, task_line(db, actor, conv_id), body)

    @router.post('/api/conversations/{conv_id}/task/review-hold', response_model=TaskStatus)
    async def hold_review(request: Request, conv_id: str, body: ReviewHoldIn):
        actor = request_principal(request)
        return await review_hold(runtime, actor, task_line(db, actor, conv_id), body)

    @router.post('/api/conversations/{conv_id}/task/nudge-reviewer', response_model=TaskStatus)
    async def nudge(request: Request, conv_id: str, body: NudgeReviewerIn | None = None):
        return await nudge_reviewer(runtime, request_principal(request), conv_id)

    @router.post('/api/conversations/{conv_id}/task/share-ref', response_model=ShareRefOut)
    async def share_ref(request: Request, conv_id: str, body: ShareRefIn):
        actor = request_principal(request)
        return await publish_shared_ref(runtime, actor, task_line(db, actor, conv_id), body)

    @router.post('/api/conversations/{conv_id}/review-verdict', response_model=TaskStatus)
    async def verdict(request: Request, conv_id: str, body: VerdictIn):
        return await review_verdict(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/env-gap', response_model=TaskStatus)
    async def env_gap(request: Request, conv_id: str, body: EnvGapIn):
        return await report_env_gap(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/blocked', response_model=TaskStatus)
    async def block(request: Request, conv_id: str, body: BlockedIn):
        return await blocked(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/waiting', response_model=TaskStatus)
    async def waiting(request: Request, conv_id: str, body: WaitingIn):
        return await declare_wait(runtime, request_principal(request), conv_id, body)

    @router.post('/api/conversations/{conv_id}/task/resume', response_model=TaskStatus)
    async def resume(request: Request, conv_id: str, body: ResumeIn):
        actor = request_principal(request)
        return await resume_work(runtime, actor, task_line(db, actor, conv_id), body)

    return router
