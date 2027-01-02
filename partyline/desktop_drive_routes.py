"""Desktop control by the device owner or an explicitly approved attachment."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from .auth_guard import request_principal
from .cron_scope import deny_desktop
from .desktop_drive_agent_ops import ActIn, LookIn, act as agent_act, look as agent_look
from .desktop_drive_semantic import FindIn, find_controls
from .desktop_drive_loop import Result
from .desktop_drive_protocol import Utterance
from .desktop_drive_settings import DriveSettings, local_realtime_targets
from .desktop_drive_subgoal import SubGoal
from .desktop_drive_usage_routes import usage_router
from .transcribe_routes import bounded_body
from .transcriber import DEFAULT_MAX_BYTES


class Connect(BaseModel):
    device_id: str | None = None
    conv_id: str | None = None


class Ask(BaseModel):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    device_id: str | None = None


class Drive(BaseModel):
    instruction: str = Field(min_length=1, max_length=280, pattern=r"\S")
    timeout_s: float = Field(default=240, gt=0, le=600)
    # Single-step cap: action/write steps run the Decision Model (step_done + mid_batch_replan) by default.
    max_turns: int | None = Field(default=6, ge=1, le=12)
    read_only: bool = False
    skip_step_eval: bool | None = None
    include_final_elements: bool = True
    mid_batch_replan: bool = True

    @field_validator("instruction")
    @classmethod
    def _single_line_instruction(cls, value: str) -> str:
        stripped = value.strip()
        if "\n" in stripped or "\r" in stripped:
            raise ValueError(
                "Keep each desktop_drive instruction to one short single-line step (<=280 chars); "
                "split multi-step specs into sequential desktop_drive calls."
            )
        return value

    @model_validator(mode="after")
    def _resolve_defaults(self) -> "Drive":
        if self.max_turns is None:
            self.max_turns = 6
        if self.skip_step_eval is None:
            self.skip_step_eval = self.read_only
        return self

    def to_subgoal(self) -> SubGoal:
        return SubGoal(controls=True, **self.model_dump(exclude={"instruction", "timeout_s"}))


def human(request):
    principal = request_principal(request)
    if principal.kind != "user":
        raise HTTPException(403, "Only people can manage desktop access")
    return principal


def agent(request, conv_id):
    principal = request_principal(request)
    if principal.kind != "machine" or principal.conv_id != conv_id:
        raise HTTPException(403, "Only a process attached to this line can request or use a grant")
    return principal


def _desktop_agent(hub, request, conv_id):
    """The calling process, unless it is a cron run whose job was not given the desktop."""
    principal = agent(request, conv_id)
    deny_desktop(hub.runtime.db, conv_id)
    return principal


def desktop_router(hub, store=None):
    router = APIRouter()
    router.include_router(usage_router(hub, human))
    base = "/api/desktop"
    line = "/api/conversations/{conv_id}/desktop"

    @router.get(base + "/status")
    async def status(request: Request):
        owner = human(request).user_id
        settings = DriveSettings.load(hub.runtime.db, owner)
        states = await hub.realtime_supervisor.refresh_states(local_realtime_targets(settings))
        current_state = (
            states.get(settings.realtime_stt_model)
            if settings.realtime_stt_model.startswith("openai-compatible:")
            else None
        )
        return {
            **hub.status(owner).model_dump(),
            "settings": settings,
            "realtime_stt_states": states,
            "realtime_stt_state": current_state,
        }

    @router.post(base + "/connect")
    async def connect(request: Request, body: Connect | None = None):
        person = human(request)
        return (await hub.connect(person.user_id, person.name, **(body or Connect()).model_dump())).view()

    @router.post(base + "/resume")
    async def resume(request: Request):
        return await hub.resume(human(request).user_id)

    @router.post(base + "/disconnect")
    async def disconnect(request: Request):
        return await hub.stop(hub.session(request_principal(request)), "Disconnected")

    @router.post(base + "/utterance", response_model=Result)
    async def utterance(request: Request, session_id: str | None = None, hands_free: bool = False):
        session = hub.session(human(request))
        if session_id is not None and session.id != session_id:
            raise HTTPException(409, "Desktop session changed")
        mime = request.headers.get("content-type", "").strip()
        if mime.lower().startswith("audio/"):
            audio = await bounded_body(request, DEFAULT_MAX_BYTES)
            return await session.run(audio=audio, mime=mime, hands_free=hands_free,
                                     receive=request.receive)
        try:
            body = Utterance.model_validate_json(await bounded_body(request, 65536))
        except ValidationError as exc:
            raise HTTPException(422, "Send a JSON text directive or audio") from exc
        return await session.run(text=body.text, receive=request.receive)

    @router.post(line + "/request")
    async def ask(request: Request, conv_id: str, body: Ask):
        return await hub.request(_desktop_agent(hub, request, conv_id), body.reason, body.device_id)

    @router.post(base + "/requests/{req_id}/approve")
    async def approve(req_id: str, request: Request):
        return await hub.decide(human(request).user_id, req_id, True)

    @router.delete(base + "/requests/{req_id}")
    async def decline(req_id: str, request: Request):
        return await hub.decide(human(request).user_id, req_id, False)

    @router.post(line + "/drive", response_model=Result)
    async def drive(request: Request, conv_id: str, body: Drive):
        session = hub.session(_desktop_agent(hub, request, conv_id))
        return await session.run(text=body.instruction, timeout=body.timeout_s, goal=body.to_subgoal())

    @router.post(line + "/look")
    async def look(request: Request, conv_id: str, body: LookIn | None = None):
        session = hub.session(_desktop_agent(hub, request, conv_id))
        return await agent_look(session, store, body or LookIn())

    @router.post(line + "/find")
    async def find(request: Request, conv_id: str, body: FindIn):
        return await find_controls(hub.session(_desktop_agent(hub, request, conv_id)), body)

    @router.post(line + "/act")
    async def act(request: Request, conv_id: str, body: ActIn):
        session = hub.session(_desktop_agent(hub, request, conv_id))
        return await agent_act(session, store, body, request.receive)

    @router.post(line + "/release")
    async def release(request: Request, conv_id: str):
        return await hub.stop(hub.session(agent(request, conv_id)), "Released")

    return router
