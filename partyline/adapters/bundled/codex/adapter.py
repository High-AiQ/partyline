"""Private Codex adapter; tails matching rollout JSONL events.
Each attachment runs Codex with a ``CODEX_HOME`` of its own under
``~/.partyline/sessions/codex/<attachment-id>``, seeded with the user's
auth and a private copy of config: the CLI creates every other file it needs there (verified
against codex-cli 0.156), and its rollouts land in a directory no other
attachment writes. A resume links the prior activation's rollout into the
same home so ``codex resume <id>`` resolves it there.
Isolation is the fence; the claim token is the proof. The briefing and
every wake carry ``[partyline-claim: <attachment>/<nonce>]``, and a
rollout is adopted only once it records that token — the paste only this
pty receives — so even a shared sessions directory cannot pair two
same-directory attachments by scan order (the 2026-09-22 write-fence
incident), and the shared tail refuses any file carrying another
attachment's marker.
A resumed turn is not a new rollout (verified against codex-cli 0.156):
``codex resume`` appends the turn in place and projects it into
``thread_history_1.sqlite`` under ``CODEX_HOME``. Resume therefore relays
from that paginated store first (``thread_history.py``), the same way the
opencode adapter tails its session db, and falls back to the rollout tail
only when the store never appears.
"""
import asyncio
import glob
import json
import os
from partyline.adapters.events import watch_files

from partyline.adapters.argv_budget import bounded_startup_prompt, stage_resume_prompt, wait_ready_or_event
from partyline.adapters.base import Adapter as BaseAdapter
from partyline.adapters.session_seed import seed, seed_private_file
from partyline.adapters.bundled.codex.resume_usage import tail_history_with_usage
from partyline.adapters.bundled.codex.thread_history import user_text as _item_text
from partyline.adapters.turn_usage import TurnUsage
from partyline.turn_usage_parse import CodexTurns
from partyline.adapters.compaction import is_compaction_record
from partyline.adapters.receipts import BEGAN, ENDED, receipt
from partyline.mcp_attach import codex_overrides

HOME_ROOT = os.path.expanduser("~/.partyline/sessions/codex")
SHARED_HOME = os.path.expanduser("~/.codex")
# Read-mostly entries shared from the user's own codex home. Everything
# else — sessions, history, the sqlite state — is created per attachment,
# so concurrent CLIs never write one file or share one wal.
SHARED = ("auth.json", "config.toml", "plugins", "skills")


class PartylineAdapter(TurnUsage, BaseAdapter):
    kind = "codex"
    turn_parser = CodexTurns
    jsonl_paste_receipts = True

    def codex_home(self) -> str:
        home = os.path.join(HOME_ROOT, self.att["id"])
        os.makedirs(os.path.join(home, "sessions"), exist_ok=True)
        for name in SHARED:
            seed_entry = seed_private_file if name == "config.toml" else seed
            seed_entry(os.path.join(SHARED_HOME, name), os.path.join(home, name))
        if prior := self.att.get("cli_session"):
            self._link_prior_session(home, prior)
        return home

    def _link_prior_session(self, home: str, prior: str) -> None:
        """Make the recorded session resolvable inside this home.

        Sessions recorded before per-attachment homes still live in the
        shared tree; a symlink lets ``codex resume <id>`` find them while
        every new write stays inside this home.
        """
        shared_sessions = os.path.join(SHARED_HOME, "sessions")
        pattern = os.path.join(shared_sessions, "**", f"rollout-*{prior}.jsonl")
        for source in glob.glob(pattern, recursive=True):
            target = os.path.join(home, "sessions",
                                  os.path.relpath(source, shared_sessions))
            if os.path.lexists(target):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            seed(source, target)

    def spawn_env(self) -> dict[str, str]:
        return {"CODEX_HOME": getattr(self, "_home", "") or self.codex_home()}

    def mcp_argv(self, cmd: list[str]) -> list[str]:
        home = getattr(self, "_home", "")
        if not home and self.att.get("id"):
            home = self.codex_home()
        config = os.path.join(home, "config.toml") if home else None
        overrides = codex_overrides(cmd, self.att, config)
        if cmd[1:2] == ["resume"]:
            # Codex 0.163 accepts resume-specific -c flags after the session id;
            # root-level -c flags before `resume` are ignored by that path.
            return [*cmd[:3], *overrides, *cmd[3:]]
        return [cmd[0], *overrides, *cmd[1:]]

    async def start(self):
        self._home = self.codex_home()
        await super().start()

    def build_command(self) -> list[str]:
        cmd = list(self.att["command"]) or ["codex"]
        if self.resume:
            cmd = [cmd[0], "resume", self.att["cli_session"], *cmd[1:]]
            if prompt := bounded_startup_prompt(self):
                cmd.append(prompt)
        cmd = self.mcp_argv(cmd)
        if limit := int(self.att.get("auto_compact_tokens") or 0):
            index = 3 if cmd[1:2] == ["resume"] else 1
            cmd[index:index] = ["-c", f"model_auto_compact_token_limit={limit}"]
        return cmd

    def stage_startup_delivery(self, messages: list[dict]) -> bool:
        """Stage a small continuation on Codex's resume command; defer oversized ones."""
        return stage_resume_prompt(self, messages) if self.resume and messages else False

    def _find_rollout(self) -> str | None:
        """The rollout that records this activation's claim token.

        The home already keeps neighbours out; the token is the proof that
        what we adopted is this pty's session even if isolation ever fails
        — a rollout is only claimed once it has ingested a paste that only
        this activation makes, so two attachments can never pair wrong by
        scan order, and a rollout carrying another attachment's marker is
        skipped rather than adopted. A resume may additionally match by
        recorded lineage, which is exact content: the fork names the
        session it resumed.
        """
        home = getattr(self, "_home", "") or self.codex_home()
        pattern = os.path.join(home, "sessions", "**", "rollout-*.jsonl")
        candidates = []
        for path in glob.glob(pattern, recursive=True):
            # A resumed activation's linked prior session predates this
            # spawn; its lineage match below is exact, so the mtime bound
            # applies only to fresh attachments, where it bounds the scan.
            try:
                recent = self.resume or os.path.getmtime(path) >= self.spawned_at - 2
            except OSError:
                continue
            if recent:
                candidates.append(path)
        for path in sorted(candidates, key=os.path.getmtime, reverse=True):
            if self.foreign_claim(path):
                continue  # another attachment's pty wrote this one
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    meta = json.loads(fh.readline())
            except (OSError, json.JSONDecodeError):
                continue
            payload = meta.get("payload") or {}
            if meta.get("type") != "session_meta":
                continue
            if "subagent" in json.dumps(payload.get("source") or {}):
                continue
            if self.resume:
                # A resume forks a fresh rollout off the old session, so the
                # recorded id identifies it exactly — no directory guessing.
                prior = self.att.get("cli_session")
                if prior not in (payload.get("forked_from_id"),
                                 payload.get("session_id"), payload.get("id")):
                    if not self.recorded_claim(path):
                        continue
            elif payload.get("cwd") != self.att["cwd"]:
                continue
            elif not self.recorded_claim(path):
                continue
            self._rollout = path
            self.narrow_watch(path)  # a long-lived home has a rollout per activation
            return path
        return None

    async def wait_continuation_ready(self) -> bool:
        """Unblock deferred resume delivery once Codex's TUI boots or claims a rollout."""
        if not self.resume:
            return await self.wait_ready()
        booted = self.__dict__.setdefault("_resume_tui_booted", asyncio.Event())
        return await wait_ready_or_event(self, booted)

    @watch_files(lambda self: [
        os.path.join(getattr(self, "_home", "") or HOME_ROOT + "/" + self.att.get("id", ""),
                     "sessions", "*", "*", "*", "rollout-*.jsonl"),
        os.path.join(getattr(self, "_home", "") or HOME_ROOT + "/" + self.att.get("id", ""),
                     "thread_history_1.sqlite")])
    async def _run(self):
        await asyncio.sleep(6.0)
        if not self.alive():
            return
        if self.resume and not getattr(self, "_startup_prompt", ""):
            self.__dict__.setdefault("_resume_tui_booted", asyncio.Event()).set()

        # Prefer thread history on resume; rollouts remain the fallback.
        if self.resume and (thread_id := self.att.get("cli_session")):
            home = getattr(self, "_home", "") or (
                self.codex_home() if self.att.get("id") else ""
            )
            if home and await tail_history_with_usage(self, home, thread_id):
                return

        # No cross-adapter lock: the claim token means no two adapters can
        # ever match the same rollout, and serializing discovery only ever
        # gagged later attachments behind one CLI stuck on a trust screen.
        started = self.event_time()
        waited, warned = 0.0, False
        if not self.resume:
            await self.send_keys(self.briefing())

        while True:  # the 90s mark warns once; the search lasts as long as the CLI lives
            path = self._find_rollout()
            if path or not self.alive():
                break
            await self.wait_for_change(None if self.resume or warned else max(0, 90.0 - waited))
            waited = self.event_time() - started
            if not self.resume and not warned and waited >= 90.0:
                warned = True
                await self.post(
                    "system", "system",
                    f"{self.att['name']}: no rollout file after 90s — still watching, but "
                    f"nothing it says can reach the line until one appears. The CLI is "
                    f"probably on a login/trust/update screen; run it manually once in "
                    f"{self.att['cwd']}, then re-attach.",
                )
        if not path:
            return
        if warned:
            await self.post("system", "system", f"{self.att['name']}: rollout found after "
                            f"{int(self.event_time() - started)}s — the line is reachable again.")
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                cli_session = (json.loads(fh.readline()).get("payload") or {}).get("id")
            if cli_session and self.on_cli_session:
                self.on_cli_session(cli_session)
        except (OSError, json.JSONDecodeError):
            pass

        async def handle(obj):
            await self.note_turn_usage(obj)
            if is_compaction_record("codex", obj):
                # The rollout records no trigger; codex compactions are the
                # context-limit kind, so they count as auto. The freshness
                # gate is the dedup: a resumed rollout's backlog of old
                # compacted records never re-counts.
                if self._fresh(obj.get("timestamp")) and (
                        noted := self.att.get("on_compaction")):
                    await noted("auto")
                return
            if not self._fresh(obj.get("timestamp")):
                return
            payload = obj.get("payload") or {}
            if obj.get("type") == "response_item":
                kind = payload.get("type")
                note = self.att.get("on_activity")
                if note and kind in ("function_call", "custom_tool_call", "reasoning"):
                    await note("thinking" if kind == "reasoning" else payload.get("name", ""))
                return
            if obj.get("type") != "event_msg":
                return
            # The rollout records the harness's own turn boundaries; presence
            # needs them to clear the working badge, and the freshness filter
            # above keeps a resume's backlog from replaying old ones.
            if payload.get("type") == "task_started":
                # A new task while one is open means the old one was aborted:
                # the rollout writes no terminator for it, so the superseding
                # start is its only deterministic end.
                if getattr(self, "_task_open", False):
                    await receipt(self.att, ENDED)
                self._task_open = True
                await receipt(self.att, BEGAN)
                return
            if payload.get("type") == "task_complete":
                self._task_open = False
                await receipt(self.att, ENDED)
                return
            user_text = agent_text = None
            if payload.get("type") == "user_message":
                user_text = payload.get("message") or ""
            elif payload.get("type") == "agent_message":
                agent_text = payload.get("message") or ""
            elif payload.get("type") == "item_completed":
                # Newer Codex builds stopped writing user_message/agent_message
                # events; speech now arrives only as completed items. Both
                # vocabularies stay readable because the CLI on the other side
                # of the pty is whatever version happens to be installed.
                # Commentary-phase items post too: they are how Codex speaks
                # before and during work — acknowledgments, progress notes —
                # and the briefing promises that everything an agent writes
                # reaches the line. Filtering them made an agent's deliberate
                # "starting on it" updates vanish while it believed it had
                # posted them.
                item = payload.get("item") or {}
                if item.get("type") == "UserMessage":
                    user_text = _item_text(item)
                elif item.get("type") == "AgentMessage":
                    agent_text = _item_text(item)
            if user_text is not None and self.startup_prompt_matches(user_text):
                self.mark_startup_delivery_received()
            if agent_text and agent_text.strip():
                await self.post(self.att["name"], "agent", agent_text)

        await self._tail_jsonl(path, handle)
