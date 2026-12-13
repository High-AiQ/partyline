"""Inspect and explicitly change process memory budgets."""

from fastapi import HTTPException, Request

from .approval_bubble import broadcast_approval_change
from .auth_guard import request_principal
from .browser_snapshots import push_resources
from .machine_scope import deny_unless_attachment
from .memory_contracts import MemoryLimitRequest, MemoryRequestEvent, MemorySettings, MemoryUsageEvent
from .memory_live_raise import CAPTAIN_HINT
from .mention_relay import post_private
from .memory_override import apply_override
from .memory_requests import _pending
from .process_incidents import last_incident
from .process_memory import parse_size
from .request_outcomes import record_in_transaction
from .resource_budget import format_limit, memory_ceiling, settings
from .server_memory import host_memory_bytes
from .system_notice import post_system_notice


def maximum_bytes():
    from .resource_budget import Host
    return memory_ceiling(Host(cpus=1, ram_bytes=host_memory_bytes()))


def memory_settings(db, att, runtime=None, applied_live=None):
    default = format_limit(settings(db)['default_process_memory_bytes'])
    return MemorySettings(
        configured_limit=att.get('memory_limit'), effective_limit=att.get('memory_limit') or default,
        default_limit=default, maximum_bytes=maximum_bytes(),
        live=bool(runtime and (att['id'] in runtime.live or att['status'] in ('starting', 'running'))),
        applied_live=applied_live, last_incident=last_incident(db, att['id']),
    )


def register_memory_routes(app, runtime):
    @app.get('/api/attachments/{att_id}/memory', response_model=MemorySettings)
    async def get_memory(request: Request, att_id: str):
        deny_unless_attachment(runtime.db, request_principal(request), att_id, 'read')
        return memory_settings(runtime.db, runtime.db.get_attachment(att_id), runtime)

    @app.put('/api/attachments/{att_id}/memory', response_model=MemorySettings)
    async def set_memory(request: Request, att_id: str, body: MemoryLimitRequest):
        actor = request_principal(request)
        hint = (f'file a memory request: POST /api/attachments/{att_id}/memory-requests; '
                'the root captain can approve within the captain ceiling via POST '
                '/api/memory-requests/<request_id>/approve; above it a person decides')
        try:
            deny_unless_attachment(runtime.db, actor, att_id, 'attach')
        except HTTPException as exc:
            if actor.kind == 'machine' and exc.status_code == 403:
                raise HTTPException(403, hint) from exc
            raise
        if actor.kind == 'machine' and actor.attachment_id == att_id:
            raise HTTPException(403, f'a process cannot grant itself a memory budget; {hint}')
        if body.limit is not None and parse_size(body.limit) > maximum_bytes():
            raise HTTPException(400, f'memory limit exceeds the host ceiling of {maximum_bytes()} bytes')
        if (actor.kind == 'machine' and body.limit is not None and parse_size(body.limit)
                > settings(runtime.db)['memory_captain_ceiling_bytes']):
            raise HTTPException(403, CAPTAIN_HINT)
        cleared = []
        async with runtime.db._runtime_serialized_async():
            att = runtime.db.get_attachment(att_id)
            if att is None:
                raise HTTPException(404, 'attachment was removed')
            live = att_id in runtime.live or att['status'] in ('starting', 'running')
            target = body.limit or format_limit(settings(runtime.db)['default_process_memory_bytes'])
            if live:
                if actor.kind != 'user':
                    raise HTTPException(409, 'stop the attachment before changing its memory limit')
                await apply_override(runtime, att, target)
            runtime.db._exec('UPDATE attachments SET memory_limit=? WHERE id=?', (body.limit, att_id))
            if live and isinstance(getattr(runtime.live[att_id], 'att', None), dict):
                runtime.live[att_id].att['memory_limit'] = body.limit
            if actor.kind == 'user':
                pending = runtime.db._exec('SELECT id, requested_limit, requester_attachment_id '
                    'FROM memory_limit_requests '
                    'WHERE attachment_id=? AND expired_at IS NULL', (att_id,)).fetchall()
                for row in pending:
                    if parse_size(row['requested_limit']) <= parse_size(target):
                        with runtime.db.lock, runtime.db.conn:
                            runtime.db.conn.execute('DELETE FROM memory_limit_requests WHERE id=?',
                                                    (row['id'],))
                            record_in_transaction(runtime.db.conn, 'memory', row['id'], att['conv_id'],
                                                  'approved', actor=actor.name,
                                                  detail=f'cap {target} (override)')
                        cleared.append(dict(row))
        sample = runtime.memory_usage.get(att_id) if live else None
        if sample:
            sample['cap_bytes'] = parse_size(target)
            sample['percent'] = min(100, sample['usage_bytes'] * 100 // sample['cap_bytes'])
            await runtime.broadcast(att['conv_id'], MemoryUsageEvent(attachment_id=att_id, **sample))
        await runtime.broadcast_attachment(att['conv_id'], att_id)
        await push_resources(runtime)
        if cleared:
            await runtime.broadcast(att['conv_id'],
                                    MemoryRequestEvent(request=_pending(runtime.db, att['conv_id'])))
            await broadcast_approval_change(runtime, att['conv_id'])
            for row in cleared:
                requester = runtime.db.get_attachment(row['requester_attachment_id'])
                if requester:
                    await post_private(runtime, requester['conv_id'], 'system', 'system',
                        f"Memory request for @{att['name']} was approved by @{actor.name}; "
                        f"cap {target} {'applied live' if live else 'saved for next activation'}.",
                        audience=requester['id'], actor=actor)
        await post_system_notice(runtime, att['conv_id'],
            f"@{actor.name} changed @{att['name']}'s memory allowance to "
            f"{body.limit or 'the host default (' + target + ')'} "
            f"{'applied live' if live else 'for its next activation'}.", actor=actor)
        return memory_settings(runtime.db, runtime.db.get_attachment(att_id), runtime, live)
