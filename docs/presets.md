# Attach presets

Open **Manage** next to the preset picker to see the active file path and
refresh the list. Partyline stores presets beside the database. For example,
`~/.room.db` uses `~/.room.presets.toml`. For a database
without the `.db` suffix it appends `.presets.toml`. Set
`PARTYLINE_PRESETS_FILE` before starting the server to choose another path.

On startup, if this file is missing, Partyline copies the old SQLite presets
into it once. The original table stays in place for rollback. Rows with invalid
names, titles or limits remain in SQLite and the server logs their IDs. Any
existing file, including an empty one, takes precedence.

To clear the list permanently, keep the file with just `version = 1`. If the
file disappears while Partyline is running, preparing a process fence restores
the last valid file from memory. If it is missing at startup, Partyline can
bring back old rows from SQLite.

```toml
version = 1

[presets.builder]
title = "Builder"
name = "builder"
adapter = "opencode"
command = "" # use the adapter default
reads_images = false
can_manage = false
implements = true
emitter = false
max_instances = 0
auto_compact_tokens = 0
# max_compactions = 0
```

The table key is the stable ID. Keep it when renaming a preset. The IDs
`status`, `export` and `import` are reserved. Omit `max_compactions` to inherit
the server setting or set it to zero to disable rotation. An emitter must
have all three other traits off.

Partyline checks for edits on each read. If a file has a typo, the running
server keeps the last valid list in memory and pauses writes. Fix the reported
error and choose **Reload**. After a restart with an invalid file, the list is
empty until the file is repaired.

**Export** downloads `partyline-presets.toml`. **Copy TOML** puts the same
selection on the clipboard. Both use the current search results, or all presets
when the search is empty. Check commands and comments for secrets before sharing.

To import, choose a TOML file or paste its contents. **Merge** adds new IDs,
updates matching IDs and keeps the rest. **Replace all** also removes missing
IDs. Choose **Preview**, review the changed fields and removals, then choose
**Apply import**. Only import commands you trust.
