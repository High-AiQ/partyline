"""Adapter for Google's Antigravity CLI (`agy`).
Each attachment pins `--log-file` and reads `Created`/`Resuming conversation <uuid>`
from its own log to locate `~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl`.
Fresh starts pass the briefing via `--prompt-interactive`; resumes pass `--conversation`.
DONE `PLANNER_RESPONSE` records carry chat speech; `USER_INPUT` begins turns and
tool-free `PLANNER_RESPONSE` ends them once background tasks settle.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

from partyline.adapters.events import watch_files

from partyline.adapters import Adapter
from partyline.adapters.argv_budget import bound_argv_prompt, bounded_startup_prompt, stage_resume_prompt
from partyline.adapters.bundled.antigravity import errors as provider_errors
from partyline.adapters.bundled.antigravity import interrupt as interrupts
from partyline.adapters.compaction import is_compaction_record
from partyline.adapters.turn_usage import TurnUsage
from partyline.interrupts import InterruptStatus
from partyline.turn_usage_parse import AntigravityTurns
from partyline.adapters.bundled.antigravity.conversation_log import conversation_from_log, log_mark
from partyline.adapters.bundled.antigravity.wakes import Wake, WakeSettlement
from partyline.adapters.receipts import BEGAN, ENDED, receipt

LOG_ROOT = os.path.expanduser("~/.partyline/sessions/antigravity")
BRAIN_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "brain"
TASK_STARTED = re.compile(r"background task with task id:\s*(\S+)", re.IGNORECASE)
TASK_SETTLED = re.compile(
    r'Task id "([^"]+)" (?:finished|was canceled)', re.IGNORECASE
)
# How much of a digest's tail must be visible to prove it sits in the
# composer: a long paste scrolls, so only its end stays on the 40-line screen.
ECHO_PROBE = 40
# Flow control between writing a paste and its Enter, not a judgment: when
# the composer's echo never comes, the Enter goes anyway, as it always has.
PASTE_PACE = 5.0


class PartylineAdapter(TurnUsage, WakeSettlement, Adapter):
    kind = "antigravity"
    turn_parser = AntigravityTurns
    jsonl_paste_receipts = True
    jsonl_paste_require_payload = True

    MAX_NOTICES = 2

    async def interrupt(self) -> InterruptStatus:
        """Stop the running turn with Esc, confirmed from the transcript."""
        return await interrupts.interrupt(self)

    def __init__(self, att, post, on_status, on_cli_session=None):
        super().__init__(att, post, on_status, on_cli_session)
        self._outstanding: list[Wake] = []
        self._notices = 0
        self._turn_open = False
        self._background_tasks: set[str] = set()
        self._settle_task: asyncio.Task | None = None
        self._settle_queued = False
        self._output_event = asyncio.Event()
        self.interrupt_confirmed = asyncio.Event()
        self.interrupt_since: float | None = None
        self.interrupt_records_used: set[str] = set()
        self.provider_failed = False
        self._seen_provider_errors: set[str] = set()
        self.last_transcript_progress = time.monotonic()
        self._log_mark = None
        self._paste_lock = asyncio.Lock()

    async def start(self):
        os.makedirs(LOG_ROOT, exist_ok=True)
        await asyncio.to_thread(self._remember_log_mark)
        await super().start()

    def _remember_log_mark(self) -> None:
        if self._log_mark is None:
            self._log_mark = log_mark(Path(self.log_path()))

    async def on_output(self, data: bytes):
        self._output_event.set()

    def _composer_shows(self, text: str) -> bool:
        """The CLI's redraw proves the paste sits in the composer."""
        probe = "".join(text.split())[-ECHO_PROBE:]
        return bool(probe) and probe in "".join(self.screen_text().split())

    def _paste_echoed(self, text: str, chips_before: int) -> bool:
        """Short pastes echo verbatim; long or multiline pastes collapse into a chip."""
        if self._composer_shows(text):
            return True
        return (len(text) > 200 or "\n" in text) and (
            self.screen_text().count("[Pasted text #") > chips_before
        )

    async def send_keys(self, text: str):
        async with self._paste_lock:
            chips = self.screen_text().count("[Pasted text #")
            await self._write_all(b"\x1b[200~" + text.encode() + b"\x1b[201~")
            deadline = time.time() + PASTE_PACE
            while self.alive() and not self._paste_echoed(text, chips):
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                self._output_event.clear()
                try:
                    await asyncio.wait_for(self._output_event.wait(), remaining)
                except TimeoutError:
                    break
            await self._write_all(b"\r")

    async def deliver(self, messages: list[dict]):
        if self._ready_result is not True:
            return False
        if (self.master is not None or getattr(self, '_windows', None)) and any(
            self._composer_shows(wake.paste) for wake in self._outstanding
        ):
            async with self._paste_lock:
                await self._write_all(b"\r")
        digest = await asyncio.to_thread(self.format_digest, messages)
        marker = self._pending_paste_marker = self._new_paste_marker()
        return await self._deliver_with_wake_receipt(messages, digest, marker)

    def _schedule_settle(self) -> None:
        """One settlement runs at a time; an end landing during a pass queues
        exactly one more pass, so every turn end gets its own court date."""
        if self._settle_task is not None and not self._settle_task.done():
            self._settle_queued = True
            return
        self._settle_task = asyncio.create_task(self._run_settlements())

    async def _run_settlements(self) -> None:
        while True:
            await self._settle_turn_end()
            if not self._settle_queued:
                return
            self._settle_queued = False

    async def _tail_log(self):
        """Follow the pinned `--log-file`, judging wakes by its submissions."""
        while not os.path.exists(self.log_path()) and self.alive():
            await self.wait_for_change()
        try:
            file = await asyncio.to_thread(open, self.log_path(), encoding="utf-8", errors="replace")
        except OSError:
            return
        with file:
            await asyncio.to_thread(file.seek, 0, os.SEEK_END)  # only fresh lines may judge a wake
            while self.alive():
                line = await asyncio.to_thread(file.readline)
                if not line:
                    await self.wait_for_change()
                    continue
                await self._note_log_line(line)

    def log_path(self) -> str:
        """One log file per attachment — the conversation id cannot be ambiguous."""
        return os.path.join(LOG_ROOT, self.att["id"] + ".log")

    def build_command(self) -> list[str]:
        cmd = list(self.att["command"]) or ["agy"]
        if "--log-file" not in cmd:
            cmd += ["--log-file", self.log_path()]
        if (cwd := self.att.get("cwd")) and not any(
            arg == "--settings" or arg.startswith("--settings=") for arg in cmd
        ):
            paths = list(dict.fromkeys((str(cwd), os.path.realpath(str(cwd)))))
            cmd += ["--settings", json.dumps({"trustedWorkspaces": paths})]
        if self.resume and self.att.get("cli_session"):
            if "--conversation" not in cmd:
                cmd += ["--conversation", str(self.att["cli_session"])]
                if prompt := bounded_startup_prompt(self):
                    cmd += ["--prompt-interactive", prompt]
        elif not any(
            arg in ("--prompt-interactive", "-i") or arg.startswith("--prompt-interactive=")
            for arg in cmd
        ):
            self._silent_until_wake = False
            cmd += ["--prompt-interactive", bound_argv_prompt(
                self, self.briefing(), prefix="startup-briefing", label="joining briefing")]
        return cmd

    def stage_startup_delivery(self, messages: list[dict]) -> bool:
        """Stage a continuation on the interactive resume command."""
        if not self.resume or not self.att.get("cli_session") or not messages:
            return False
        return stage_resume_prompt(self, messages)

    def _conversation_from_log(self, after: int = 0) -> str | None:
        return conversation_from_log(Path(self.log_path()), after=after, mark=self._log_mark)

    @watch_files(lambda self: [self.log_path(),
        BRAIN_ROOT / "*" / ".system_generated" / "logs" / "transcript.jsonl"])
    async def _run(self):
        os.makedirs(LOG_ROOT, exist_ok=True)
        await asyncio.to_thread(self._remember_log_mark)
        if not self.alive():
            return

        conversation = ""
        started = self.event_time()
        waited = 0.0
        while not conversation and self.alive():
            conversation = await asyncio.to_thread(self._conversation_from_log) or ""
            if conversation:
                break
            await self.wait_for_change(max(0, 45.0 - waited))
            waited = self.event_time() - started
            if waited >= 45.0:
                self._mark_not_ready()
                await self.post(
                    "system", "system",
                    f"{self.att['name']}: no Created or Resuming conversation line in this "
                    f"activation's log after 45s, so nothing will relay. Usually a first-run "
                    f"or trust prompt: run `agy` once in {self.att['cwd']}, then re-attach.",
                )
                return
        if not conversation or not self.alive():
            return
        if self.on_cli_session:
            self.on_cli_session(conversation)

        transcript = BRAIN_ROOT / conversation / ".system_generated" / "logs" / "transcript.jsonl"
        while not transcript.exists() and self.alive():
            await self.wait_for_change()
        if not self.alive():
            return

        seen: set[str] = set()

        async def handle(record):
            self.last_transcript_progress = time.monotonic()
            await self.note_turn_usage(record)
            if not self._fresh(record.get("created_at")):
                return
            # step_index alone repeats across chunks; created_at pins the write.
            key = interrupts.record_key(record)
            if key in seen:
                return
            seen.add(key)
            if is_compaction_record("antigravity", record):
                # The tail can prove a claim later in the file before replaying its history.
                created = interrupts.record_time(record.get("created_at"))
                if not self.resume and created is not None and created < self.spawned_at:
                    return
                if noted := self.att.get("on_compaction"):
                    await noted("auto")
                return
            content = record.get("content") or ""
            source, record_type, status = record.get("source"), record.get("type"), record.get("status")
            text = content if isinstance(content, str) else ""
            if source == "MODEL" and record_type == "GENERIC" and status == "RUNNING" and text:
                if started := TASK_STARTED.search(text):
                    self._background_tasks.add(started.group(1))
            elif interrupts.is_interrupt_record(record, self.interrupt_since, self.interrupt_records_used):
                self.interrupt_records_used.add(key)
                self.interrupt_confirmed.set()
            elif cause := provider_errors.provider_error(record):
                if await provider_errors.handle_provider_error(self, cause):
                    await receipt(self.att, ENDED)
            elif source == "SYSTEM" and record_type == "SYSTEM_MESSAGE" and text:
                if settled := TASK_SETTLED.search(text):
                    self._background_tasks.discard(settled.group(1))
            elif source == "USER_EXPLICIT" and record_type == "USER_INPUT":
                await self._settle_user_input_record(record, content)
                self._background_tasks.clear()
                self._turn_open = True
                await receipt(self.att, BEGAN)
            elif source == "MODEL" and record_type == "PLANNER_RESPONSE":
                if status in ("ERROR", "CANCELLED", "ABORTED", "FAILED"):
                    self._background_tasks.clear()
                    self._turn_open = False
                    self._schedule_settle()
                    await receipt(self.att, ENDED)
                elif status == "DONE":
                    calls = record.get("tool_calls") or []
                    self.provider_failed = False
                    if isinstance(content, str) and content.strip():
                        await self.post(self.att["name"], "agent", content)
                    note = self.att.get("on_activity")
                    if calls and note:
                        call = calls[-1]
                        await note(call.get("name", "") if isinstance(call, dict) else "")
                    if not record.get("tool_calls") and not self._background_tasks:
                        self._turn_open = False
                        self._schedule_settle()
                        await receipt(self.att, ENDED)

        log_tail = asyncio.create_task(self._tail_log())
        try:
            await self._tail_jsonl(str(transcript), handle)
        finally:
            log_tail.cancel()
