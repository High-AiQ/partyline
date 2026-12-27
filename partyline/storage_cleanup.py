"""Event-driven storage reclamation. All callers run this work in a thread."""

import logging
import os
from pathlib import Path

from . import storage_survey as survey
from .agent_connection import connection_directory
from .mcp_attach import ANTIGRAVITY_DIR_SUFFIX, CONFIG_SUFFIX
from .storage_removal import RetainedEntries, remove_contents
from .storage_recovery_accounting import RecoveryAccounting
from .storage_recovery_space import RecoverySpaceError
from .purge_timing import purge_step
from . import storage_kept, storage_sweep_state as sweeps, turn_usage

logger = logging.getLogger(__name__)


def result():
    return {"removed": [], "freed_bytes": 0, "skipped": [], "retained_mirrors": []}


def kept(report, path, reason):
    report["skipped"].append({"path": str(path), "reason": str(reason)[:2400]})


def attempt(report, path, action):
    """One failed candidate never prevents reclaiming the next one."""
    size = 0
    try:
        size = survey.Budget(seconds=float('inf')).size(path)
        reason = action()
        if reason:
            kept(report, path, reason)
        if not os.path.lexists(path):
            report["removed"].append(str(path))
    except (RetainedEntries, RecoverySpaceError) as exc:
        logger.warning('storage cleanup kept %s: %s', path, exc)
        kept(report, path, exc)
    except Exception as exc:
        logger.exception("storage cleanup failed for %s; continuing", path)
        kept(report, path, getattr(exc, 'detail', None) or str(exc))
    finally:
        remaining = survey.Budget(seconds=float('inf')).size(path) if os.path.lexists(path) else 0
        report['freed_bytes'] += max(0, size - remaining)


def attachment_reason(db, ident):
    return survey._in_use(db, ident, survey.planned_ids(db))


def remove_path(path, *, excluded=()):
    if Path(path).is_symlink():
        raise ValueError("symbolic link retained")
    if Path(path).is_dir():
        remove_contents(path, excluded=excluded)
        Path(path).rmdir()
    else:
        Path(path).unlink(missing_ok=True)


def clean_attachments(db, report, ident=None, *, purging=False):
    homes = []
    for kind in survey.SESSION_HOME_KINDS:
        base = Path(survey.SESSIONS_ROOT) / kind
        if base.is_dir() and not base.is_symlink():
            homes.extend((kind, home) for home in ([base / ident] if ident else sorted(base.iterdir())))
    base = connection_directory(db.path)
    paths = []
    if not base.is_symlink() and base.is_dir():
        paths = ([base / (ident + suffix) for suffix in ('.json', CONFIG_SUFFIX, ANTIGRAVITY_DIR_SUFFIX)]
                 if ident else sorted(base.iterdir()))
    for kind, home in sweeps.track(homes + [(None, path) for path in paths], report):
        if kind is None:
            clean_connection(db, report, home, ident)
            continue
        if home.is_symlink() or not home.is_dir():
            continue
        if reason := attachment_reason(db, home.name):
            kept(report, home, reason)
            continue

        def clean(home=home, kind=kind):
            with db._runtime_serialized():
                reason = attachment_reason(db, home.name)
                if reason:
                    return reason
                # Reclassify after sizing: a restored line must keep its session.
                att = db.get_attachment(home.name)
                conv = db.get_conversation(att['conv_id']) if att else None
                resumable = not purging and survey.resumable(att, conv, kind)
                target = home / 'cache' if resumable else home
                if target.exists():
                    remove_path(target)
                return 'it can still be resumed (cache cleared)' if resumable else None

        attempt(report, home, clean)


def clean_connection(db, report, path, ident):
    suffix = next((item for item in (ANTIGRAVITY_DIR_SUFFIX, CONFIG_SUFFIX, '.json')
                   if path.name.endswith(item)), None)
    if suffix is None or path.is_symlink():
        return
    if not (path.is_dir() if suffix == ANTIGRAVITY_DIR_SUFFIX else path.is_file()):
        return
    owner = path.name[:-len(suffix)]
    if ident and owner != ident:
        return

    def clean():
        with db._runtime_serialized():
            reason = attachment_reason(db, owner)
            if reason:
                return reason
            remove_path(path)
            return None

    attempt(report, path, clean)


def cleanup(db, *, attachment_id=None, line=None, **options):
    """Lifecycle cleanup bypasses full-sweep admission."""
    if attachment_id is None and line is None:
        return sweeps.run(db, "manual", lambda: collect(db, **options))
    return collect(db, attachment_id=attachment_id, line=line, **options)


def collect(db, *, attachment_id=None, line=None, purging=False, retry_failed=False, remove_anyway=(),
            remove_unavailable_mirrors=False):
    full_sweep = attachment_id is None and line is None
    report = result()
    recovery = RecoveryAccounting()
    if full_sweep:
        storage_kept.prune(db)
        turn_usage.prune(db)  # model usage records expire after about 30 days
    ids = ([attachment_id] if attachment_id else
           [att['id'] for att in db.list_attachments(line['id'])] if line else [None])
    steps = []
    purge_args = {'purging': True} if purging else {}  # a stand-in cleanup keeps its old signature
    if not purging:  # a purge leaves the shared telemetry expiry to its background sweep
        from .tool_telemetry import prune
        steps.append(('telemetry', lambda: prune(db)))
    steps += [('attachments', lambda ident=ident: clean_attachments(db, report, ident, **purge_args))
              for ident in ids]
    if attachment_id is None:
        from .storage_worktrees import clean_worktrees
        from .storage_fences import clean_fences
        steps.append(('worktrees', lambda: clean_worktrees(db, report, line, purging=purging,
                                                           retry_failed=retry_failed, recovery=recovery,
                                                           remove_anyway=remove_anyway)))
        if line is None or purging or line.get('archived_at'):  # retired lines free their mirrors
            bulk = {'remove_unavailable_mirrors': True} if remove_unavailable_mirrors else {}
            steps.append(('fences', lambda: clean_fences(db, report, line, retry_failed=retry_failed,
                                                         recovery=recovery, discard=purging, **bulk)))
    for name, step in steps:
        if full_sweep:
            sweeps.phase(name, report)
        try:
            with purge_step('storage ' + name, line['id'] if line else ''):
                step()
        except Exception:
            if full_sweep:
                sweeps.failed(f"Some storage cleanup steps failed ({name}).")
            logger.exception('storage cleanup step failed; continuing')
    report['freed_bytes'] = max(0, report['freed_bytes'] - recovery.growth())
    if full_sweep:
        storage_kept.prune(db)
    return report


async def automatic(db, **kwargs):
    import asyncio

    try:
        return await asyncio.to_thread(cleanup, db, **kwargs)
    except sweeps.SweepAlreadyRunning:
        return result()
    except Exception:
        logger.exception('automatic storage cleanup failed; continuing')
        return result()
