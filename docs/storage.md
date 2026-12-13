# Storage

Settings → **Storage** shows what Partyline keeps on disk and clears what it can recreate.
People only: processes get 403 on all storage routes. Sizes are measured when the section opens or
is refreshed, in a thread, under a 10 s budget; a category that ran out of time shows `≈`
(`approximate: true`). Automatic cleanup runs once in the background after startup and on lifecycle events; there is no timer.

| Category | Clearable when |
| --- | --- |
| CLI session homes (`~/.partyline/sessions/{codex,pi}/<id>`) | the attachment is not running, not in the saved restart plan, and has no session to resume (or its line is archived). Resumable, inactive homes keep their sessions but shed `cache/` automatically |
| Temporary files (`/var/tmp/partyline/<instance>/<id>`) | the attachment is not starting/running and not in the restart plan |
| Review checkouts (`<repo>/.review/*`) | no `in_review` task uses it, no running process works in it, no retired line preserved it. Removed with `git worktree remove --force` and `prune` |
| Scratch worktrees (`<repo>/.scratch/*`) | HEAD is merged into the repo's main branch, `git status` is clean, and no running process works inside |
| Media, database | never; shown only |

`GET /api/storage` lists categories; `POST /api/storage/<key>/clear` re-checks every candidate
at that moment (the listing is not trusted), returns `{removed, freed_bytes, skipped}` with a
reason per kept path, and posts one system notice on the root line naming the person.
The UI asks for confirmation, listing the count, size and first paths, before it calls clear.

## Automatic cleanup and Clean up now

Cleanup is on by default. Attachment stops clear recreatable Codex/pi `cache/`
directories and detached connection/MCP configuration files. Unresumable or
archived session homes are removed entirely using the same eligibility rules as
category Clear. Starting/running attachments and every attachment in the saved
restart plan keep their files, including caches and worktrees.

Retirement, purge, and startup housekeeping revisit retired worktrees and orphans
under `.partyline-worktrees`, including registered checkouts and unregistered
folders without a line row. Dirty or unmerged Git changes are saved first in the real repository's
`refs/partyline/discarded/storage-<id>/` refs: `snapshot` contains working files,
`index` the staged state, and `head`, `branch`, and `mirror` preserve available
commit tips. For example, `git show <snapshot-ref>:path/to/file` reads a recovered
file; create a branch at the snapshot ref to restore the checkout. Unregistered
plain folders get a snapshot tree containing their files. Ignored recreatable
files in registered worktrees follow the existing retirement rules and are not
backed up. Conflicts, unsupported files, failed snapshots, or changed evidence
retain the directory with a reason.

Nested linked worktrees are recovered in their surviving owning repositories and
removed through the existing registered-worktree removal path. Independent nested
clones are kept: their unique commits may exist nowhere else. A failure logs and
continues with other candidates. Walks, Git commands, and removal run in threads;
every candidate is rechecked immediately before deletion. Size walks and recovery snapshots run outside the shared runtime ownership lock.
Only each candidate's final recheck and removal take that lock, so other processes
can receive messages and start while the sweep prepares the next candidate.
Startup and manual full sweeps share one active slot. A duplicate manual request
receives HTTP 409 with `storage cleanup is already running`. Startup holds the slot
through its auxiliary review and scratch sweep. Attachment and line cleanup can run
alongside a full sweep. Per-candidate ownership checks protect concurrent removal.
Retirement and archive events clean only their own lines; startup housekeeping
runs in the background so serving requests and reattachment can begin immediately.
A resume claims its starting state before publishing connection files and staging
its initial delivery. Clean, merged checkouts need no additional recovery refs.

Fence mirrors are keyed by **line ID** (`sessions/fence/<line>/git-<repository hash>`).
For purged lines and orphans, cleanup inspects all loose and packed refs and anchors
any unpublished tips in recovery refs in the real owning repository before
removing the mirror. Missing owners or failed recovery retain it with a reason.
A ref whose commit exists in neither the repository nor the mirror's own `objects/` (its commit was
collected) is a dangling pointer: it is skipped, not retried forever. Each mirror records its
repository's `.git` path in `.partyline-owner` (never copied from the repository, never read through a
link, trusted only when it hashes to the folder name), and owner discovery also scans a few levels
(depth 3, skipping `node_modules`, `.partyline-worktrees`, `.review`, `.scratch`) below known folders for
nested repositories, so purged or nested repositories stay findable while they exist on disk.
When the repository is truly gone the mirror is kept ("owning repository is unavailable") until a person
chooses **Remove N unavailable mirrors** (`POST /api/storage/cleanup` with
`{"remove_unavailable_mirrors": true}`). That removes only mirrors with no private `objects/` or
`lfs/objects/` files, and still skips any line that is live, open or restart-planned.
A mirror is kept while its line is unarchived. Archiving or retiring a line reclaims its mirror
(after the worktree step, anchoring first) once none of its attachments is live or restart-planned;
an archived line restored while its mirror is being preserved keeps it; a worktree still on disk loses nothing, because every mirror tip is anchored in a recovery ref.
Older folders keyed by **attachment ID** are dead once that attachment is neither live nor
planned, whatever its line does. Retained open-line mirrors are judged from database rows alone,
with no Git subprocess each.
Before a mirror is deleted, any private `lfs/objects` it holds (from before Git LFS storage was
shared) is copied into the repository's `.git/lfs/objects`: only blobs missing there, never
following links, checksum-verified, and after a free-space check. An existing entry only counts as a duplicate
when it is a regular unlinked file whose digest matches; a corrupt file, directory, link or linked parent
retains the mirror.

**Deleting a line is permanent. The delete dialog calls
`DELETE /api/conversations/{id}/erase` (`?include_children=true` for the whole subtree, deepest
first; person-only, machine credentials get 403): it stops the line's processes, then removes its
messages, reactions and pins, uploads, reports, notes, task records, write grants, bridges, line temp
folders, review and scratch worktrees, its managed worktree and its branch. Before confirming, the
dialog reads the retirement preview and lists any line with uncommitted files or commits not merged
into its parent or default branch; the one confirm button says it cannot be undone. Retiring a child
through a captain still archives it with recovery refs, and the archive section's purge buttons still
erase lines that are already archived. A purge answers once the line's own work is done: the shared
sweeps (the legacy temp walk, telemetry expiry) are requested once per batch and run in the
background, and any purge step slower than 500 ms is logged as
`purge step <name> took N ms line=<id>`. A delete, and a purge of an archived line, anchors nothing: no new
`refs/partyline/discarded/storage-*` ref is made for the line's worktree or fence mirror, any
`refs/partyline/discarded/*/<line id>/*` ref that retirement made for it is deleted, and so are its
`line/*`, `host-line/*` and `mirror-line/*` branches. Git objects may linger until Git's own collection;
Partyline does not run `gc`. A branch another checkout or line still uses is never deleted, and the task anchor
`refs/partyline/tasks/<slug>` and preserved-worktree refs go with the line. Child lines, live or
archived, are erased only with `include_children`, and the preview (`include_archived=true`) shows the
same set, archived children included. A whole selection is checked
for known blockers (a saved restart plan, children outside it) before the first line changes, and a
review or scratch checkout git will not release, or a git refusal, stops the delete with 409 and keeps
the line's rows so it can be retried. A review or scratch checkout is released before any upload is
removed, and every ref the delete will remove (recovery refs, preserved-worktree refs, task anchors, branches) is
checked for a Git lock, read-only, for the whole selection before the first line changes, so a refused
delete loses nothing. Only the branch itself goes after the checkout; if Git
refuses that, the answer says the checkout is already gone and a retry finishes the delete. Uploads,
reports, temp folders and rows go as one step under one lock, so a forwarded upload is never handed
to a line another erase is removing; messages of a line being deleted (live erase or archive purge, single or all) cannot be forwarded (each purge counts its lines, so overlapping purges of one line keep it marked until the last ends), and
messages added since the scan are read again just before its uploads go. An upload that a message on a line
that still exists links (a forwarded message; a line skipped or refused in the same batch counts) moves, every variant and its ownership, into that line's media folder (staged first, so an interrupted hand-over keeps the old paths valid); one
scan of the messages after the oldest upload, in chunks and off the event loop, finds them for the
whole selection. Recovery refs that cleanup makes now carry the owning line id
(`refs/partyline/discarded/storage-<id>/<line id>/...`), and the saved `worktree-snapshots` whose
manifest names the line (not merely its reusable checkout path) go with it; copies made before that carried no owner and stay. Captain retirement keeps its recovery refs, as
described above.

**Clean up now** invokes the same cleanup in one click (`POST /api/storage/cleanup`),
returns `{removed, freed_bytes, skipped}`, and shows bytes freed plus every kept
path, size and reason, grouped by reason with a count, total size and a bounded preview
(20 paths, then "Show more") so thousands of kept items stay fast. `GET /api/storage/details` lists kept worktrees/orphans and
open lines with no live process and no messages for more than 14 days, including
worktree sizes. It also returns `cleanup_status` with the current or last full sweep.
While a sweep runs, `storage_cleanup_status` events update Settings with the phase,
processed count and reclaimed bytes. **Clean up now** and **Remove anyway** are disabled
until the sweep finishes, then Settings refreshes the inventory and storage totals.
Cleanup flags idle lines for review. A purge with attachments in the saved restart plan
is refused until the plan is cleared, so its ownership records continue protecting
their files. Category Clear remains available separately with its confirmation dialog.

## The database file

The server opens its SQLite database in write-ahead mode with `synchronous=NORMAL`
(`partyline/db_wal.py`). A commit appends to `<db>-wal` and does not sync; a worker thread
checkpoints the log into the main file after every few hundred writes. That leaves one sync on
the event loop per completed checkpoint (SQLite syncs the log's header when the log restarts)
instead of two or three per commit. A process crash loses nothing. A power loss leaves the database consistent but can
drop the last few commits. `<db>-wal` and `<db>-shm` belong to the database: copy all three while
the server runs. An orderly stop folds the log into the main file, which is then complete alone. The mode is recorded in the file, so an older build
opens it unchanged.

