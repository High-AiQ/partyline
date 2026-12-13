"""Append-only orchestrator mode and durable task review state."""

from .line_resource_schema import MIGRATIONS as LINE_RESOURCES
from .restart_schema import MIGRATIONS as RESTART
from .raw_count_schema import MIGRATIONS as RAW_COUNT

MIGRATIONS = [
    "ALTER TABLE conversations ADD COLUMN captain_mode TEXT NOT NULL DEFAULT 'manager_tree'",
    "ALTER TABLE conversations ADD COLUMN default_review_policy TEXT NOT NULL DEFAULT 'captain'",
    """CREATE TABLE IF NOT EXISTS task_reviews(
        conv_id TEXT PRIMARY KEY REFERENCES conversations(id),
        root_id TEXT NOT NULL REFERENCES conversations(id),
        implementer_id TEXT NOT NULL UNIQUE,
        implementer_preset TEXT NOT NULL,
        policy TEXT NOT NULL,
        reviewer_id TEXT UNIQUE,
        status TEXT NOT NULL DEFAULT 'implementing'
            CHECK(status IN ('implementing','in_review','approved','done')),
        round INTEGER NOT NULL DEFAULT 0,
        sha TEXT,
        review_worktree TEXT,
        what TEXT NOT NULL DEFAULT '',
        location TEXT NOT NULL DEFAULT '',
        findings TEXT NOT NULL DEFAULT '',
        report_id INTEGER,
        merged INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS orchestrator_root_insert BEFORE INSERT ON conversations
        WHEN NEW.captain_mode NOT IN ('manager_tree','orchestrator')
          OR (NEW.captain_mode='orchestrator' AND NEW.parent_id IS NOT NULL)
        BEGIN SELECT RAISE(ABORT, 'orchestrator mode requires a root line'); END""",
    """CREATE TRIGGER IF NOT EXISTS orchestrator_root_update BEFORE UPDATE ON conversations
        WHEN NEW.captain_mode NOT IN ('manager_tree','orchestrator')
          OR (NEW.captain_mode='orchestrator' AND NEW.parent_id IS NOT NULL)
        BEGIN SELECT RAISE(ABORT, 'orchestrator mode requires a root line'); END""",
    """CREATE TRIGGER IF NOT EXISTS task_attachment_insert BEFORE INSERT ON attachments
        WHEN EXISTS(SELECT 1 FROM task_reviews t WHERE t.conv_id=NEW.conv_id
            AND NEW.id!=t.implementer_id AND NEW.id IS NOT t.reviewer_id)
        BEGIN SELECT RAISE(ABORT, 'task lines have exactly one implementer'); END""",
    """CREATE TRIGGER IF NOT EXISTS task_attachment_update BEFORE UPDATE OF conv_id,id,is_lead
        ON attachments WHEN EXISTS(SELECT 1 FROM task_reviews t WHERE t.conv_id=NEW.conv_id
            AND (NEW.is_lead!=0 OR (NEW.id!=t.implementer_id AND NEW.id IS NOT t.reviewer_id)))
        BEGIN SELECT RAISE(ABORT, 'task attachment identity is server-owned'); END""",
    """CREATE TRIGGER IF NOT EXISTS task_parent_update BEFORE UPDATE OF parent_id ON conversations
        WHEN EXISTS(SELECT 1 FROM task_reviews t WHERE t.conv_id=NEW.id AND t.root_id IS NOT NEW.parent_id)
        BEGIN SELECT RAISE(ABORT, 'task parent is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS delete_task_reviews AFTER DELETE ON conversations
        BEGIN DELETE FROM task_reviews WHERE conv_id=OLD.id OR root_id=OLD.id; END""",
]

# Preserve the original constrained column as migration history. A one-time copy
# widens the public status constraint without rebuilding a table referenced by
# staffing triggers. The marker prevents a restart from restoring stale state.
MIGRATIONS += [
    "ALTER TABLE task_reviews RENAME COLUMN status TO initial_status",
    "ALTER TABLE task_reviews ADD COLUMN status TEXT NOT NULL DEFAULT 'implementing' "
    "CHECK(status IN ('implementing','in_review','approved','done','blocked'))",
    "CREATE TABLE IF NOT EXISTS orchestrator_state_migrations(name TEXT PRIMARY KEY)",
    "UPDATE task_reviews SET status=initial_status WHERE NOT EXISTS "
    "(SELECT 1 FROM orchestrator_state_migrations WHERE name='blocked-status')",
    "INSERT OR IGNORE INTO orchestrator_state_migrations VALUES('blocked-status')",
    "ALTER TABLE task_reviews ADD COLUMN stall_stage INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE task_reviews ADD COLUMN stall_notice_id INTEGER",
    "ALTER TABLE task_reviews ADD COLUMN reviewer_restarts INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE task_reviews ADD COLUMN repositories TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE task_reviews ADD COLUMN blocked_at REAL",
    "ALTER TABLE task_reviews ADD COLUMN settled_at REAL",
    "ALTER TABLE task_reviews ADD COLUMN reopen_noticed INTEGER NOT NULL DEFAULT 0",
    # Highest message id whose in-flight-work notices a reopen has consumed (settled_mail).
    "ALTER TABLE task_reviews ADD COLUMN consumed_through INTEGER NOT NULL DEFAULT 0",
    "UPDATE task_reviews SET settled_at=CAST(strftime('%s','now') AS REAL) "
    "WHERE status IN ('approved','done') AND settled_at IS NULL",
    # Task processes are named impl-<tag>/review-<tag>; the preset they run is recorded apart
    # from the handle so cards and staffing still show it.
    "ALTER TABLE task_reviews ADD COLUMN tag TEXT",
    "ALTER TABLE attachments ADD COLUMN preset TEXT",
    # The same widening again for `idle`: an implementer between turns with nothing pending.
    "ALTER TABLE task_reviews RENAME COLUMN status TO status_pre_idle",
    "ALTER TABLE task_reviews ADD COLUMN status TEXT NOT NULL DEFAULT 'implementing' "
    "CHECK(status IN ('implementing','idle','in_review','approved','done','blocked'))",
    "UPDATE task_reviews SET status=status_pre_idle WHERE NOT EXISTS "
    "(SELECT 1 FROM orchestrator_state_migrations WHERE name='idle-status')",
    "INSERT OR IGNORE INTO orchestrator_state_migrations VALUES('idle-status')",
    # A task process's mention to its root captain: the root's digest carries it, people read
    # the exchange on the task line only.
    "ALTER TABLE messages ADD COLUMN task_private INTEGER NOT NULL DEFAULT 0",
    # One row per repository a task has a worktree in (task_workspaces.py).
    "CREATE TABLE IF NOT EXISTS task_workspaces(conv_id TEXT NOT NULL, repository TEXT NOT NULL, "
    "path TEXT NOT NULL, branch TEXT NOT NULL, base_sha TEXT NOT NULL, "
    "PRIMARY KEY(conv_id, repository))",
    # The verdict a new round replaces: `findings` is the current verdict only.
    "ALTER TABLE task_reviews ADD COLUMN previous_findings TEXT NOT NULL DEFAULT ''",
    # A declared wait: what the implementer is waiting for, and until when. The
    # stall heuristic honours it instead of calling a waiting implementer stuck.
    "ALTER TABLE task_reviews ADD COLUMN wait_reason TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE task_reviews ADD COLUMN wait_until REAL",
    # One row per ghost-mention incident already reported to the root captain;
    # the (task, sender, handle) key keeps repeats of one incident quiet.
    """CREATE TABLE IF NOT EXISTS task_ghost_mentions(
        conv_id TEXT NOT NULL,
        sender_id TEXT NOT NULL,
        name TEXT NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY(conv_id, sender_id, name)
    )""",
    # The captain handle that recorded the current verdict by override, superseding
    # the reviewer of record for that round. NULL for an ordinary reviewer verdict;
    # cleared wherever `findings` is rewritten, so it always describes the verdict
    # actually stored.
    "ALTER TABLE task_reviews ADD COLUMN overridden_by TEXT",
    # Undo the over-broad task-only hiding: a root lead's own message that does not open with
    # an @mention was written for people. The lead is matched by its stamped attachment id, or
    # for unstamped adapter speech by handle; relay copies (audience set, or a task process's
    # stamp/handle) never match, and the pattern cannot hide a row again, so it is idempotent.
    """UPDATE messages SET task_private=0 WHERE task_private=1 AND sender_type='agent'
        AND bridge_id IS NULL AND audience_attachment_id IS NULL
        AND ltrim(body, ' ' || char(9, 10, 13)) NOT LIKE '@%'
        AND conv_id IN (SELECT id FROM conversations WHERE captain_mode='orchestrator')
        AND EXISTS(SELECT 1 FROM attachments a WHERE a.conv_id=messages.conv_id AND a.is_lead=1
            AND ((messages.source_attachment_id IS NOT NULL AND a.id=messages.source_attachment_id)
              OR (messages.source_attachment_id IS NULL AND lower(a.name)=lower(messages.sender))))""",
]

MIGRATIONS += LINE_RESOURCES

MIGRATIONS += RESTART

MIGRATIONS += RAW_COUNT

# A task's mode, chosen once at creation: `full`, `light` (scaled gates) or `express` (no review).
MIGRATIONS += ["ALTER TABLE task_reviews ADD COLUMN mode TEXT NOT NULL DEFAULT 'full'"]

# Require explicit commit identification after an open review is re-pinned.
MIGRATIONS += [
    "ALTER TABLE task_reviews ADD COLUMN repin_required INTEGER NOT NULL DEFAULT 0",
    "CREATE TABLE IF NOT EXISTS task_review_repins(conv_id TEXT NOT NULL, old TEXT NOT NULL, "
    "new TEXT NOT NULL, created_at REAL NOT NULL)",
]

# Effective captain policy lives on the root; each task snapshots the verification
# choices that were in force when it was created.
MIGRATIONS += [
    "ALTER TABLE conversations ADD COLUMN captain_can_implement INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE conversations ADD COLUMN default_verification_scope TEXT NOT NULL "
    "DEFAULT 'full_integration'",
    "ALTER TABLE conversations ADD COLUMN min_verification_scope TEXT NOT NULL DEFAULT 'affected_checks'",
    "ALTER TABLE conversations ADD COLUMN min_review_policy TEXT NOT NULL DEFAULT 'none'",
    "ALTER TABLE conversations ADD COLUMN require_new_tests INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE task_reviews ADD COLUMN verification_scope TEXT NOT NULL DEFAULT 'affected_checks'",
    "ALTER TABLE task_reviews ADD COLUMN require_new_tests INTEGER NOT NULL DEFAULT 0",
]

_EMITTER = "(NEW.adapter='raw' OR COALESCE(json_extract(NEW.process_traits, '$.emitter'), 0)=1)"
_INVALID_TASK_PROCESS = f"""EXISTS(SELECT 1 FROM task_reviews t WHERE t.conv_id=NEW.conv_id
    AND (NEW.is_lead!=0 OR NEW.is_successor!=0
         OR (NEW.id!=t.implementer_id AND NEW.id IS NOT t.reviewer_id)!={_EMITTER}))"""

PROCESS_TRAIT_MIGRATIONS = [
    "ALTER TABLE presets ADD COLUMN emitter INTEGER NOT NULL DEFAULT 0",
    "UPDATE presets SET emitter=1, reads_images=0, can_manage=0, implements=0 WHERE adapter='raw'",
    "ALTER TABLE attachments ADD COLUMN process_traits TEXT",
    "DROP TRIGGER IF EXISTS task_attachment_insert",
    f"""CREATE TRIGGER IF NOT EXISTS task_attachment_insert BEFORE INSERT ON attachments
        WHEN {_INVALID_TASK_PROCESS}
        BEGIN SELECT RAISE(ABORT, 'task lines have exactly one implementer'); END""",
    "DROP TRIGGER IF EXISTS task_attachment_update",
    f"""CREATE TRIGGER IF NOT EXISTS task_attachment_update
        BEFORE UPDATE OF conv_id,id,is_lead,is_successor,adapter,process_traits ON attachments
        WHEN {_INVALID_TASK_PROCESS}
        BEGIN SELECT RAISE(ABORT, 'task attachment identity is server-owned'); END""",
]

MIGRATIONS += [
    """CREATE TABLE IF NOT EXISTS task_integrations(
        task_conv_id TEXT NOT NULL,
        repository TEXT NOT NULL,
        accepted_sha TEXT NOT NULL,
        integrated_sha TEXT NOT NULL,
        suite_conv_id TEXT NOT NULL,
        recorded_at REAL NOT NULL,
        PRIMARY KEY(task_conv_id, repository)
    )""",
]
