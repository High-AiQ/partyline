"""Regression tests for argv size bounds, payload-verified receipts, and lazy-rollout delivery."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from tests.adapter_event_clock import install as event_clock

from partyline import fence, process_memory
from partyline.adapter_capabilities import transcript_claimed
from partyline.adapters.argv_budget import (
    ArgvTooLargeError,
    MAX_ARGV_ELEMENT_BYTES,
    MAX_ARGV_TOTAL_BYTES,
    argv_total_bytes,
    utf8_len,
)
from partyline.adapters.base import Adapter as BaseAdapter
from partyline.adapters.delivery_proof import codex_composer_ready, codex_interrupted_banner
from partyline.adapters.bundled.antigravity import adapter as antigravity_module
from partyline.adapters.bundled.antigravity.adapter import PartylineAdapter as AntigravityAdapter
from partyline.adapters.bundled.claude.adapter import PartylineAdapter as ClaudeAdapter
from partyline.adapters.bundled.codex.adapter import PartylineAdapter as CodexAdapter
from partyline.adapters.bundled.muse.adapter import PartylineAdapter as MuseAdapter
from partyline.adapters.bundled.opencode.v2 import PartylineAdapter as OpenCodeV2Adapter
from partyline.attachment_resume import resume_adapter
from partyline.continuation_delivery import track_continuation
from partyline.db import Db
from partyline.global_prose_delivery import push_global_prose
from partyline.global_prose_resume import finish_resume_launch, stage_resume_delivery
from partyline.presence import Presence
from partyline.resume_continuation import drain, resume_with_backlog
from partyline.runtime import ChatRuntime

LINUX_MAX_ARG_STRLEN = 131_072
CONV_ID = "f4de7395-4edd-4412-abcf-693c3e1ac837"


def _assert_bounded_scoped_argv(test: unittest.TestCase, cmd: list[str]) -> list[str]:
    with patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"):
        scoped = process_memory.scope_argv(cmd, "4G", platform="linux")
    for index, arg in enumerate(scoped):
        size = utf8_len(arg)
        test.assertLessEqual(
            size,
            MAX_ARGV_ELEMENT_BYTES,
            f"argv[{index}] is {size} UTF-8 bytes (limit {MAX_ARGV_ELEMENT_BYTES})",
        )
        test.assertLess(size, LINUX_MAX_ARG_STRLEN)
    test.assertLessEqual(argv_total_bytes(scoped), MAX_ARGV_TOTAL_BYTES)
    return scoped


class ResumeArgvBudgetAndReceiptsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log_root = os.path.join(self.tmp.name, "logs")
        self.brain_root = Path(self.tmp.name) / "brain"
        self.old_roots = (antigravity_module.LOG_ROOT, antigravity_module.BRAIN_ROOT)
        antigravity_module.LOG_ROOT = self.log_root
        antigravity_module.BRAIN_ROOT = self.brain_root
        self.addCleanup(self._restore_roots)

    def _restore_roots(self):
        antigravity_module.LOG_ROOT, antigravity_module.BRAIN_ROOT = self.old_roots

    def _make_codex(self, *, tmp_dir: str | None = None, att_id: str = "codex-1") -> CodexAdapter:
        att = {
            "id": att_id,
            "command": ["codex"],
            "cli_session": "session-1",
            "name": "terra",
            "cwd": self.tmp.name,
            "resume": True,
            "adapter_metadata": {"capabilities": {"transcript": True}},
        }
        if tmp_dir is not None:
            att["tmp_dir"] = tmp_dir
        return event_clock(CodexAdapter(att, AsyncMock(), AsyncMock()))

    def _make_antigravity(
        self, *, resume: bool = True, cli_session: str | None = CONV_ID, tmp_dir: str | None = None,
        extra: dict | None = None,
    ) -> AntigravityAdapter:
        att = {
            "id": "agy-1",
            "name": "sol",
            "cwd": self.tmp.name,
            "command": ["agy"],
            "resume": resume,
            "adapter_metadata": {"command": ["agy"], "capabilities": {"transcript": True}},
        }
        if cli_session is not None:
            att["cli_session"] = cli_session
        if tmp_dir is not None:
            att["tmp_dir"] = tmp_dir
        if extra:
            att.update(extra)
        return event_clock(AntigravityAdapter(att, AsyncMock(), AsyncMock()))

    def test_codex_and_antigravity_defer_oversized_ascii_and_multibyte_resume_backlogs(self):
        cases = (
            ("ascii-150k", "A" * 150_000),
            # 40,000 4-byte UTF-8 chars: under 64K chars, but 160,000 UTF-8 bytes (> MAX_ARG_STRLEN).
            ("utf8-160k", "\U0001f680" * 40_000),
        )
        for kind in ("codex", "antigravity"):
            for label, payload in cases:
                with self.subTest(kind=kind, case=label):
                    fired = 0
                    pending = True

                    def rider():
                        nonlocal fired, pending
                        if pending:
                            pending = False
                            fired += 1
                            return "ONE-SHOT-RESUME-RIDER"
                        return ""

                    def reset():
                        nonlocal pending
                        pending = True

                    rider.reset_one_shot = reset  # type: ignore[attr-defined]
                    adapter = (
                        self._make_codex(tmp_dir=self.tmp.name)
                        if kind == "codex"
                        else self._make_antigravity(resume=True, cli_session=CONV_ID, tmp_dir=self.tmp.name)
                    )
                    adapter.att["digest_rider"] = rider
                    messages = [{"id": 11, "sender": "greg", "body": f"@{adapter.att['name']} {payload}"}]
                    self.assertGreater(utf8_len(messages[0]["body"]), LINUX_MAX_ARG_STRLEN)

                    # Never stages a pointer-only prompt that could credit without payload evidence.
                    self.assertFalse(adapter.stage_startup_delivery(messages))
                    self.assertEqual(getattr(adapter, "_startup_prompt", ""), "")
                    self.assertTrue(adapter._silent_until_wake)
                    self.assertEqual(fired, 1)

                    cmd = adapter.build_command()
                    _assert_bounded_scoped_argv(self, cmd)
                    if kind == "antigravity":
                        self.assertNotIn("--prompt-interactive", cmd)
                    else:
                        self.assertEqual(cmd, ["codex", "resume", "session-1"])

                    # One-shot riders were restored for deferred PTY delivery.
                    deferred_digest = adapter.format_digest(messages)
                    self.assertIn("ONE-SHOT-RESUME-RIDER", deferred_digest)
                    self.assertIn(payload, deferred_digest)
                    self.assertEqual(fired, 2)

    def test_direct_oversized_startup_prompt_is_cleared_by_build_command(self):
        adapter = self._make_codex(tmp_dir=self.tmp.name)
        adapter._startup_prompt = "D" * 150_000

        cmd = adapter.build_command()
        self.assertEqual(cmd, ["codex", "resume", "session-1"])
        self.assertEqual(adapter._startup_prompt, "")
        _assert_bounded_scoped_argv(self, cmd)

    async def test_codex_deferred_delivery_without_preexisting_rollout_creates_rollout_and_credits(self):
        """Deferred continuation must not deadlock when Codex creates its rollout lazily on first input."""
        db = Db(f"{self.tmp.name}/partyline.db")
        self.addCleanup(db.close)
        runtime = ChatRuntime(db)
        db.create_conversation("line", "Line")
        db.add_attachment("codex-lazy", "line", "terra", "codex", ["codex"], self.tmp.name, "owner-1")
        db.set_cli_session("codex-lazy", "session-lazy", "owner-1")
        db.set_attachment_status("codex-lazy", "running", "owner-1")
        payload = "\U0001f680" * 40_000  # 160,000 UTF-8 bytes
        msg = db.add_message("line", "greg", "human", f"@terra {payload}")

        codex_home = Path(self.tmp.name) / "codex-lazy-home"
        sessions_dir = codex_home / "sessions" / "2026" / "12" / "21"
        sessions_dir.mkdir(parents=True)

        att = {
            "id": "codex-lazy",
            "conv_id": "line",
            "name": "terra",
            "cwd": self.tmp.name,
            "command": ["codex"],
            "cli_session": "session-lazy",
            "resume": True,
            "runtime_owner": "owner-1",
            "adapter_metadata": {"capabilities": {"transcript": True}},
            "confirm_delivery_ids": lambda ids: runtime.confirm_delivery_ids("codex-lazy", ids, "owner-1"),
        }
        adapter = event_clock(CodexAdapter(att, AsyncMock(), AsyncMock()))
        adapter._home = str(codex_home)
        adapter.spawned_at = 1_700_000_000.0
        alive = True
        adapter.alive = lambda: alive
        runtime.live["codex-lazy"] = adapter
        runtime._record_unproved(db.get_attachment("codex-lazy"), adapter, [msg])

        self.assertFalse(adapter.stage_startup_delivery([msg]))
        _assert_bounded_scoped_argv(self, adapter.build_command())
        self.assertFalse(transcript_claimed(adapter))

        pasted_texts: list[str] = []
        raw_writes: list[bytes] = []
        rollout_path = sessions_dir / "rollout-2026-12-21-session-lazy.jsonl"
        banner_active = False
        screen = ""

        async def simulate_pty_write(data: bytes):
            nonlocal banner_active, screen
            raw_writes.append(data)
            # Simulate real Codex TUI (docs/lessons.md): interrupted banner eats bare CR
            # to dismiss itself, and drops pastes if anyone writes before it clears.
            if banner_active and data == b"\r":
                banner_active = False
                screen = (
                    "The build was interrupted yesterday, so I retried it and tests pass.\n"
                    "› \n"
                    "  gpt-5.4 · 95% left · ? for shortcuts"
                )
                adapter.changed()

        async def simulate_codex_lazy_rollout(text: str):
            self.assertFalse(banner_active, "must dismiss interrupted banner before pasting")
            pasted_texts.append(text)
            # Credit must NOT have happened merely because we wrote to the PTY.
            self.assertEqual(db.get_attachment("codex-lazy")["last_seen"], 0)
            self.assertFalse(transcript_claimed(adapter))
            meta = {
                "type": "session_meta",
                "payload": {"id": "session-lazy", "cwd": self.tmp.name, "source": {}},
            }
            user_event = {
                "type": "event_msg",
                "timestamp": "2026-12-21T01:00:00Z",
                "payload": {"type": "user_message", "message": text},
            }
            rollout_path.write_text(json.dumps(meta) + "\n" + json.dumps(user_event) + "\n", encoding="utf-8")
            adapter.changed()

        adapter._write_all = simulate_pty_write
        adapter.send_keys = simulate_codex_lazy_rollout
        adapter._fresh = lambda _ts: True
        adapter.screen_text = lambda: screen

        with (
            patch("partyline.adapters.bundled.codex.adapter.asyncio.sleep", AsyncMock()),
            patch(
                "partyline.adapters.bundled.codex.adapter.tail_history_with_usage",
                AsyncMock(return_value=False),
            ),
        ):
            run_task = asyncio.create_task(adapter._run())
            delivery = track_continuation(runtime, adapter, "codex-lazy", [msg], timeout=5.0)
            try:
                # 1. Delayed boot (blank screen): paste must be held even after _run()'s sleep.
                for _ in range(5):
                    await asyncio.sleep(0)
                self.assertEqual(pasted_texts, [])
                self.assertEqual(raw_writes, [])

                # 2. Partial redraw showing ONLY the banner (before composer/footer or a menu
                # finishes drawing) must NOT queue a bare CR yet.
                banner_active = True
                screen = "■ Conversation interrupted — press Enter to continue"
                adapter.changed()
                for _ in range(5):
                    await asyncio.sleep(0)
                self.assertEqual(raw_writes, [])
                self.assertEqual(pasted_texts, [])

                # 3. Full interrupted-banner TUI frame (composer + status footer) finishes drawing:
                # adapter recovers automatically with a single bare CR, then pastes the backlog.
                screen = (
                    "■ Conversation interrupted — press Enter to continue\n"
                    "› \n"
                    "  gpt-5.4 · 95% left · ? for shortcuts"
                )
                adapter.changed()
                self.assertTrue(await asyncio.wait_for(delivery, 5.0))
                self.assertEqual(raw_writes, [b"\r"])
                self.assertEqual(len(pasted_texts), 1)
                self.assertIn(payload, pasted_texts[0])
                self.assertIn(adapter._claim_token, pasted_texts[0])
                self.assertTrue(adapter._claim_proven)
                self.assertTrue(transcript_claimed(adapter))
                self.assertEqual(db.get_attachment("codex-lazy")["last_seen"], msg["id"])
            finally:
                alive = False
                adapter.changed()
                await asyncio.wait_for(run_task, 2.0)

    async def test_codex_blocked_composer_never_pastes_if_process_exits(self):
        db = Db(f"{self.tmp.name}/partyline-blocked.db")
        self.addCleanup(db.close)
        runtime = ChatRuntime(db)
        db.create_conversation("line", "Line")
        db.add_attachment("codex-blk", "line", "terra", "codex", ["codex"], self.tmp.name, "owner-1")
        db.set_cli_session("codex-blk", "session-blk", "owner-1")
        db.set_attachment_status("codex-blk", "running", "owner-1")
        msg = db.add_message("line", "greg", "human", "@terra " + ("F" * 150_000))

        att = {
            "id": "codex-blk", "conv_id": "line", "name": "terra", "cwd": self.tmp.name,
            "command": ["codex"], "cli_session": "session-blk", "resume": True,
            "runtime_owner": "owner-1",
            "adapter_metadata": {"capabilities": {"transcript": True}},
        }
        adapter = event_clock(CodexAdapter(att, AsyncMock(), AsyncMock()))
        alive = True
        adapter.alive = lambda: alive
        adapter._write_all = AsyncMock()
        adapter.send_keys = AsyncMock()
        adapter.screen_text = lambda: "Do you trust this directory?\n> 1. Yes\n  2. No"
        self.assertFalse(codex_composer_ready(adapter.screen_text()))
        # Selection menus with `>` or numbered/yes-no `›` options are never the composer widget.
        for non_composer in (
            "> 1. Yes, allow\n  2. No, exit",
            "Choose an action:\n> Continue\n  Cancel",
            "Approve?\n› 1. Allow once\n  2. Deny",
            "Proceed?\n› Yes, allow\n  No, exit",
            "• Working (3s · esc to interrupt)\n› ",
            "› \n  Press Enter to confirm · Esc to cancel",
        ):
            self.assertFalse(codex_composer_ready(non_composer), non_composer)
        # Ordinary reply prose mentioning "interrupted" above the real `›` composer is ready.
        self.assertTrue(codex_composer_ready(
            "The build was interrupted yesterday, I fixed it.\n› \n  gpt-5.4 · 92% left"
        ))

        # Redraw sequence: banner-only first (before foreground menu draws), then the menu.
        # Neither frame may receive Enter!
        banner_only = "■ Conversation interrupted"
        banner_with_menu = (
            "■ Conversation interrupted\n"
            "Choose an action:\n"
            "> 1. Approve\n"
            "  2. Deny"
        )
        self.assertFalse(codex_interrupted_banner(banner_only))
        self.assertFalse(codex_interrupted_banner(banner_with_menu))
        self.assertFalse(codex_composer_ready(banner_with_menu))
        screen = banner_only
        adapter.screen_text = lambda: screen

        delivery = track_continuation(runtime, adapter, "codex-blk", [msg], timeout=5.0)
        for _ in range(5):
            await asyncio.sleep(0)
        adapter.send_keys.assert_not_awaited()
        adapter._write_all.assert_not_awaited()

        screen = banner_with_menu
        adapter.changed()
        for _ in range(5):
            await asyncio.sleep(0)
        adapter.send_keys.assert_not_awaited()
        adapter._write_all.assert_not_awaited()

        alive = False
        adapter.changed()
        self.assertFalse(await asyncio.wait_for(delivery, 2.0))
        adapter.send_keys.assert_not_awaited()
        adapter._write_all.assert_not_awaited()
        self.assertEqual(db.get_attachment("codex-blk")["last_seen"], 0)

    async def test_codex_exit_before_rollout_never_credits_deferred_paste(self):
        """If Codex exits after the PTY write before recording the payload, last_seen stays uncredited."""
        db = Db(f"{self.tmp.name}/partyline-exit.db")
        self.addCleanup(db.close)
        runtime = ChatRuntime(db)
        db.create_conversation("line", "Line")
        db.add_attachment("codex-die", "line", "terra", "codex", ["codex"], self.tmp.name, "owner-1")
        db.set_cli_session("codex-die", "session-die", "owner-1")
        db.set_attachment_status("codex-die", "running", "owner-1")
        msg = db.add_message("line", "greg", "human", "@terra " + ("E" * 150_000))

        att = {
            "id": "codex-die",
            "conv_id": "line",
            "name": "terra",
            "cwd": self.tmp.name,
            "command": ["codex"],
            "cli_session": "session-die",
            "resume": True,
            "runtime_owner": "owner-1",
            "adapter_metadata": {"capabilities": {"transcript": True}},
            "confirm_delivery_ids": lambda ids: runtime.confirm_delivery_ids("codex-die", ids, "owner-1"),
        }
        adapter = event_clock(CodexAdapter(att, AsyncMock(), AsyncMock()))
        alive = True
        adapter.alive = lambda: alive
        adapter.screen_text = lambda: "OpenAI Codex\n› "
        runtime.live["codex-die"] = adapter
        runtime._record_unproved(db.get_attachment("codex-die"), adapter, [msg])

        async def paste_then_crash(_text: str):
            nonlocal alive
            alive = False
            adapter.abort_startup_prompt()
            adapter._mark_not_ready()

        adapter.send_keys = paste_then_crash

        delivery = track_continuation(runtime, adapter, "codex-die", [msg], timeout=5.0)
        with self.assertRaises(RuntimeError):
            await asyncio.wait_for(delivery, 2.0)
        self.assertEqual(db.get_attachment("codex-die")["last_seen"], 0)

    async def test_antigravity_deferred_oversized_resume_credits_only_on_transcript_payload(self):
        db = Db(f"{self.tmp.name}/agy.db")
        self.addCleanup(db.close)
        runtime = ChatRuntime(db)
        db.create_conversation("line", "Line")
        db.add_attachment("agy-1", "line", "sol", "antigravity", ["agy"], self.tmp.name, "owner-1")
        db.set_cli_session("agy-1", CONV_ID, "owner-1")
        db.set_attachment_status("agy-1", "running", "owner-1")
        # Include a literal `<truncated 1 bytes>` near the front of the unread message to prove
        # the matcher uses the vendor's actual rightmost truncation boundary, not user prose.
        payload = "fix <truncated 1 bytes> parser " + ("\u4e2d" * 50_000)  # >150,000 UTF-8 bytes
        msg = db.add_message("line", "greg", "human", f"@sol {payload}")
        posted: list[tuple[str, str, str]] = []

        async def record_post(sender: str, sender_type: str, body: str):
            posted.append((sender, sender_type, body))

        adapter = event_clock(AntigravityAdapter({
            "id": "agy-1",
            "name": "sol",
            "cwd": self.tmp.name,
            "command": ["agy"],
            "resume": True,
            "cli_session": CONV_ID,
            "tmp_dir": self.tmp.name,
            "conv_id": "line",
            "runtime_owner": "owner-1",
            "adapter_metadata": {"command": ["agy"], "capabilities": {"transcript": True}},
            "confirm_delivery_ids": lambda ids: runtime.confirm_delivery_ids("agy-1", ids, "owner-1"),
        }, record_post, AsyncMock()))
        adapter.alive = lambda: True
        runtime.live["agy-1"] = adapter
        runtime._record_unproved(db.get_attachment("agy-1"), adapter, [msg])

        self.assertFalse(adapter.stage_startup_delivery([msg]))
        _assert_bounded_scoped_argv(self, adapter.build_command())

        pasted: list[str] = []

        async def capture_paste(text: str):
            pasted.append(text)
            self.assertEqual(db.get_attachment("agy-1")["last_seen"], 0)

        adapter.send_keys = capture_paste
        adapter.mark_ready()
        delivery = track_continuation(runtime, adapter, "agy-1", [msg], timeout=5.0)
        while not pasted:
            await asyncio.sleep(0)
        self.assertEqual(db.get_attachment("agy-1")["last_seen"], 0)
        # Claim token sits at the head of the paste so 4 KB truncation cannot strip it.
        self.assertIn(adapter._claim_token, pasted[0][:256])
        marker = adapter._jsonl_receipts[0]["marker"]

        # Marker-only, incomplete untruncated, too-short truncated, ~4 KB truncated, and
        # 145 KB (5 KB short) truncated records must NOT credit OR remove the outstanding wake.
        head = pasted[0][:1000]
        full_omitted = utf8_len(pasted[0]) - utf8_len(head)
        short_omitted = full_omitted - 5_000
        bad_records = (
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": marker},
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": pasted[0][:300]},
            {
                "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "truncated_fields": ["content"],
                "content": f"<USER_REQUEST>\n{pasted[0][:200]}\n<truncated 149800 bytes>\n</USER_REQUEST>",
            },
            {
                "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "truncated_fields": ["content"],
                "content": f"<USER_REQUEST>\n{head}\n<truncated 3000 bytes>\n</USER_REQUEST>",
            },
            {
                "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "truncated_fields": ["content"],
                "content": f"<USER_REQUEST>\n{head}\n<truncated {short_omitted} bytes>\n</USER_REQUEST>",
            },
        )
        # First check the 145 KB (5 KB short) record while the wake is still on attempt 1:
        # BOTH credit and WakeSettlement must reject it, keeping the wake retryable!
        short_record = bad_records[-1]
        self.assertEqual(len(adapter._outstanding), 1)
        await adapter._observe_jsonl_paste(short_record)
        self.assertEqual(db.get_attachment("agy-1")["last_seen"], 0)
        self.assertFalse(adapter._evidences(
            short_record["content"], adapter._outstanding[0].paste, truncated=True,
        ))
        self.assertEqual(len(adapter._outstanding), 1)

        for bad in bad_records[:-1]:
            await adapter._observe_jsonl_paste(bad)
            self.assertEqual(db.get_attachment("agy-1")["last_seen"], 0)

        # Real declared-truncated USER_INPUT (~4 KB head, accurate omitted byte count) proves
        # BOTH claim and receipt even with literal `<truncated 1 bytes>` in the head prose.
        record = {
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "created_at": "2026-12-21T01:00:00Z",
            "truncated_fields": ["content"],
            "content": f"<USER_REQUEST>\n{head}\n<truncated {full_omitted} bytes>\n</USER_REQUEST>",
        }
        line = json.dumps(record) + "\n"
        if adapter._claim_in_line(line):
            adapter._mark_claim_proven()
        await adapter._observe_jsonl_paste(record)
        await adapter._settle_user_input_record(record, record["content"])
        self.assertTrue(adapter._claim_proven)
        self.assertTrue(await asyncio.wait_for(delivery, 2.0))
        self.assertEqual(db.get_attachment("agy-1")["last_seen"], msg["id"])
        # Because the activation claim survived truncation, agent speech is relayed, not suppressed.
        await adapter.post("sol", "agent", "processed full backlog")
        agent_posts = [entry for entry in posted if entry[1] == "agent"]
        self.assertEqual(agent_posts, [("sol", "agent", "processed full backlog")])


class FreshBriefingAndAggregateFenceBoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_fresh_briefings_are_bounded_for_antigravity_claude_muse_and_opencode_v2(self):
        huge_prose = "\U0001f680" * 40_000  # 160,000 UTF-8 bytes

        # Antigravity fresh start (spill + no-tmpdir truncation fallback).
        agy_tmp = os.path.join(self.tmp.name, "agy-fresh")
        os.makedirs(agy_tmp, mode=0o700)
        agy = event_clock(AntigravityAdapter({
            "id": "agy-fresh", "name": "sol", "cwd": self.tmp.name, "command": ["agy"],
            "conv_name": "Line", "tmp_dir": agy_tmp, "global_prose": huge_prose,
            "adapter_metadata": {"command": ["agy"], "capabilities": {"transcript": True}},
        }, AsyncMock(), AsyncMock()))
        agy_cmd = agy.build_command()
        _assert_bounded_scoped_argv(self, agy_cmd)
        agy_prompt = agy_cmd[agy_cmd.index("--prompt-interactive") + 1]
        agy_file = Path(agy._briefing_prompt_file)
        self.assertEqual(stat.S_IMODE(agy_file.stat().st_mode), 0o600)
        self.assertIn(str(agy_file), agy_prompt)
        self.assertIn(agy._claim_token, agy_prompt)
        self.assertIn(huge_prose, agy_file.read_text(encoding="utf-8"))
        agy.abort_startup_prompt()
        self.assertFalse(agy_file.exists())

        agy_fallback = event_clock(AntigravityAdapter({
            "id": "agy-fb", "name": "sol", "cwd": self.tmp.name, "command": ["agy"],
            "conv_name": "Line", "global_prose": huge_prose,
            "adapter_metadata": {"command": ["agy"], "capabilities": {"transcript": True}},
        }, AsyncMock(), AsyncMock()))
        with patch("partyline.adapters.argv_budget.ensure_tmp_dir", side_effect=OSError("ro")):
            fb_cmd = agy_fallback.build_command()
        _assert_bounded_scoped_argv(self, fb_cmd)
        self.assertIn(agy_fallback._claim_token, fb_cmd[fb_cmd.index("--prompt-interactive") + 1])

        # Claude fresh start (both fresh and merged --append-system-prompt).
        claude_tmp = os.path.join(self.tmp.name, "claude-fresh")
        os.makedirs(claude_tmp, mode=0o700)
        for existing_cmd in (["claude"], ["claude", "--append-system-prompt", "operator rule"]):
            claude = ClaudeAdapter.__new__(ClaudeAdapter)
            claude.att = {
                "command": list(existing_cmd), "id": "claude-1", "name": "claude",
                "conv_name": "Line", "cwd": self.tmp.name, "conv_id": "conv-1",
                "tmp_dir": claude_tmp, "global_prose": huge_prose,
                "adapter_metadata": {"capabilities": {"transcript": True}},
            }
            claude.resume = False
            event_clock(claude)
            cmd = claude.build_command()
            _assert_bounded_scoped_argv(self, cmd)
            prompt_file = Path(claude._briefing_prompt_file)
            full_text = prompt_file.read_text(encoding="utf-8")
            self.assertIn(huge_prose, full_text)
            if len(existing_cmd) > 1:
                self.assertIn("operator rule", full_text)

        # Muse fresh start: bounded argv AND _matches_fresh_session matches bounded briefing.
        muse_tmp = os.path.join(self.tmp.name, "muse-fresh")
        os.makedirs(muse_tmp, mode=0o700)
        muse = event_clock(MuseAdapter({
            "id": "muse-1", "name": "muse", "cwd": self.tmp.name, "command": ["muse", "--yolo"],
            "conv_name": "Line", "tmp_dir": muse_tmp, "global_prose": huge_prose,
            "adapter_metadata": {"capabilities": {"transcript": True}},
        }, AsyncMock(), AsyncMock()))
        muse_cmd = muse.build_command()
        _assert_bounded_scoped_argv(self, muse_cmd)
        muse_log = Path(self.tmp.name) / "muse-session.jsonl"
        muse_meta = {
            "payload_type": "runtime.session.metadata",
            "payload": {"record": {"workspace_root": self.tmp.name}},
        }
        muse_intake = {
            "payload_type": "runtime.command_intake.received",
            "payload": {"record": {"command": {"kind": "turn_submit", "prompt": muse_cmd[-1]}}},
        }
        muse_log.write_text(json.dumps(muse_meta) + "\n" + json.dumps(muse_intake) + "\n", encoding="utf-8")
        self.assertTrue(muse._matches_fresh_session(muse_log))
        self.assertIn(huge_prose, Path(muse._briefing_prompt_file).read_text(encoding="utf-8"))

        # OpenCode v2 fresh start: bounded --prompt carrying activation claim token.
        oc_tmp = os.path.join(self.tmp.name, "oc-fresh")
        os.makedirs(oc_tmp, mode=0o700)
        oc = event_clock(OpenCodeV2Adapter({
            "id": "oc-1", "name": "oc", "cwd": self.tmp.name, "command": ["opencode2"],
            "conv_name": "Line", "tmp_dir": oc_tmp, "global_prose": huge_prose,
            "adapter_metadata": {"capabilities": {"transcript": True}},
        }, AsyncMock(), AsyncMock()))
        oc_cmd = oc.build_command()
        _assert_bounded_scoped_argv(self, oc_cmd)
        oc_prompt = oc_cmd[oc_cmd.index("--prompt") + 1]
        self.assertIn(oc._claim_token, oc_prompt)
        self.assertIn(huge_prose, Path(oc._briefing_prompt_file).read_text(encoding="utf-8"))

    def test_saved_argv_and_aggregate_overflow_are_rejected_by_bwrap_and_scope_argv(self):
        att = {
            "cwd": self.tmp.name, "conv_id": "conv-1", "adapter_metadata": {},
            "protected_roots": [], "db_paths": [], "write_grants": [],
        }
        oversized_elem = ["codex", "--flag", "X" * (MAX_ARGV_ELEMENT_BYTES + 1)]
        aggregate_overflow = ["codex", *(["Y" * 40_000] * 4)]  # 4 * 40 KB = 160 KB > 128 KB aggregate

        for bad_cmd in (oversized_elem, aggregate_overflow):
            with self.subTest(count=len(bad_cmd)):
                with self.assertRaises(ArgvTooLargeError):
                    fence._bwrap_argv(att, bad_cmd)
                with patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"):
                    with self.assertRaises(ArgvTooLargeError):
                        process_memory.scope_argv(bad_cmd, "4G", platform="linux")
                with self.assertRaises(ArgvTooLargeError):
                    process_memory.scope_argv(bad_cmd, "4G", platform="darwin")

    def test_launch_argv_demotes_staged_prompt_when_bind_mounts_push_aggregate_over_budget(self):
        att = {
            "id": "codex-agg",
            "conv_id": "line",
            "name": "terra",
            "cwd": self.tmp.name,
            "command": ["codex"],
            "cli_session": "session-agg",
            "resume": True,
            "adapter_metadata": {"capabilities": {"transcript": True}},
            "protected_roots": [],
            "db_paths": [],
            "write_grants": [],
        }
        adapter = event_clock(CodexAdapter(att, AsyncMock(), AsyncMock()))
        # 55 KiB inline prompt fits per-element (<= 64 KiB), but fails aggregate with large binds.
        msg = {"id": 1, "sender": "greg", "body": "@terra " + ("M" * 55_000)}
        self.assertTrue(adapter.stage_startup_delivery([msg]))

        demoted = []
        adapter._on_startup_prompt_demoted = lambda: demoted.append(True)
        fake_binds = ["--ro-bind", "/" + ("p" * 40_000), "/" + ("p" * 40_000)]

        with (
            patch("partyline.fence.features.enabled", return_value=True),
            patch("partyline.fence.backend", return_value="bubblewrap"),
            patch("partyline.fence.backend_available", return_value=(True, "")),
            patch(
                "partyline.fence._build_bwrap_argv",
                side_effect=lambda _a, cmd: ["/usr/bin/bwrap", *fake_binds, "--", *cmd],
            ),
        ):
            argv = fence.launch_argv(adapter)

        self.assertEqual(demoted, [True])
        self.assertEqual(adapter._startup_prompt, "")
        self.assertEqual(argv[-3:], ["codex", "resume", "session-agg"])
        _assert_bounded_scoped_argv(self, argv)

    def test_launch_argv_demotes_staged_prompt_when_envp_pushes_combined_execve_over_budget(self):
        att = {
            "id": "codex-env-agg", "conv_id": "line", "name": "terra", "cwd": self.tmp.name,
            "command": ["codex"], "cli_session": "session-env", "resume": True,
            "adapter_metadata": {"capabilities": {"transcript": True}},
        }
        adapter = event_clock(CodexAdapter(att, AsyncMock(), AsyncMock()))
        self.assertTrue(adapter.stage_startup_delivery(
            [{"id": 1, "sender": "greg", "body": "@terra " + ("M" * 55_000)}]
        ))
        demoted = []
        adapter._on_startup_prompt_demoted = lambda: demoted.append(True)
        # 4 x 40 KiB env entries = 160 KiB: each entry <= 64 KiB, but +55 KiB argv exceeds 192 KiB.
        large_env = {f"VAR_{i}": "V" * 40_000 for i in range(4)}

        with patch("partyline.fence.features.enabled", return_value=False):
            argv = fence.launch_argv(adapter, env=large_env)

        self.assertEqual(demoted, [True])
        self.assertEqual(adapter._startup_prompt, "")
        self.assertEqual(argv, ["codex", "resume", "session-env"])
        process_memory.validate_spawn(argv, large_env)


class SpawnEnvValidationTest(unittest.IsolatedAsyncioTestCase):
    async def test_base_start_rejects_oversized_envp_before_popen(self):
        class EnvAdapter(BaseAdapter):
            def __init__(self, extra_env):
                super().__init__(
                    {"id": "env-1", "name": "env", "cwd": "/tmp", "command": ["echo", "ok"]},
                    AsyncMock(), AsyncMock(),
                )
                self._extra_env = extra_env

            def spawn_env(self):
                return dict(self._extra_env)

        # Single env entry > 64 KiB (e.g. >128 KiB would E2BIG in execve).
        secret = "TOPSECRET" + ("S" * 140_000)
        single = EnvAdapter({"HUGE_SECRET_VAR": secret})
        with (
            patch("partyline.fence.features.enabled", return_value=False),
            patch("partyline.process_exit.new_scope", return_value=None),
            patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch("partyline.adapters.base.subprocess.Popen") as popen,
        ):
            with self.assertRaises(ArgvTooLargeError) as caught:
                await single.start()
        popen.assert_not_called()
        self.assertIn("HUGE_SECRET_VAR", str(caught.exception))
        self.assertNotIn("TOPSECRET", str(caught.exception))

        # Combined inherited + adapter envp > 192 KiB.
        combined = EnvAdapter({f"BIG_{i}": "B" * 50_000 for i in range(5)})
        with (
            patch.dict(os.environ, {"PATH": "/usr/bin"}, clear=True),
            patch("partyline.fence.features.enabled", return_value=False),
            patch("partyline.process_exit.new_scope", return_value=None),
            patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch("partyline.adapters.base.subprocess.Popen") as popen,
        ):
            with self.assertRaises(ArgvTooLargeError):
                await combined.start()
        popen.assert_not_called()

        # PATH that fits before docker_shim_env.prepare() but exceeds 64 KiB after shim prepend.
        borderline_path = "/a" * ((MAX_ARGV_ELEMENT_BYTES - len("PATH=") - 10) // 2)
        mutated = EnvAdapter({"PATH": borderline_path})
        with (
            patch.dict(os.environ, {"PATH": "/usr/bin"}, clear=True),
            patch("partyline.fence.features.enabled", return_value=False),
            patch("partyline.process_exit.new_scope", return_value=None),
            patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch("partyline.adapters.base.subprocess.Popen") as popen,
        ):
            with self.assertRaises(ArgvTooLargeError) as caught:
                await mutated.start()
        popen.assert_not_called()
        self.assertIn("'PATH'", str(caught.exception))

    def test_effective_execve_total_limit_handles_missing_rlimit_stack(self):
        import sys
        import types
        from partyline.argv_limits import MAX_EXECVE_TOTAL_BYTES, effective_execve_total_limit

        minimal_resource = types.SimpleNamespace(RLIMIT_AS=6, RLIM_INFINITY=-1)
        with patch.dict(sys.modules, {"resource": minimal_resource}):
            self.assertEqual(effective_execve_total_limit(), MAX_EXECVE_TOTAL_BYTES)

        tight_resource = types.SimpleNamespace(
            RLIMIT_STACK=3,
            RLIM_INFINITY=-1,
            getrlimit=lambda _which: (512 * 1024, 512 * 1024),
        )
        with patch.dict(sys.modules, {"resource": tight_resource}):
            self.assertEqual(effective_execve_total_limit(), 128 * 1024 - 8 * 1024)

        no_inf_resource = types.SimpleNamespace(
            RLIMIT_STACK=3,
            getrlimit=lambda _which: (-1, -1),
        )
        with patch.dict(sys.modules, {"resource": no_inf_resource}):
            self.assertEqual(effective_execve_total_limit(), MAX_EXECVE_TOTAL_BYTES)


class GlobalProseResumeRevalidationArgvTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/partyline.db")
        self.runtime = ChatRuntime(self.db)
        self.presence = Presence(self.runtime)
        self.db.create_conversation("line", "Line")
        self.db.add_attachment(
            "one", "line", "luna", "antigravity", ["agy"], self.directory.name, "old-owner"
        )
        self.db.set_cli_session("one", CONV_ID, "old-owner")
        self.db.set_attachment_status("one", "exited", "old-owner")
        self.log_root = os.path.join(self.directory.name, "logs")
        self.old_log_root = antigravity_module.LOG_ROOT
        antigravity_module.LOG_ROOT = self.log_root

    async def asyncTearDown(self):
        antigravity_module.LOG_ROOT = self.old_log_root
        self.db.close()
        self.directory.cleanup()

    def _resume_arguments(self, make_adapter):
        return {
            "runtime": self.runtime,
            "adapter_metadata": {"antigravity": {"capabilities": {"resume": True, "transcript": True}}},
            "make_adapter": make_adapter,
            "presence": self.presence,
            "hook_url": lambda ident, owner: f"http://127.0.0.1:8642/api/hooks/{ident}/{owner}",
        }

    async def test_revalidate_at_launch_demotes_to_deferred_pty_when_global_prose_grows_past_128k(self):
        self.db.set_setting("global_prose", "Small initial guidance.")
        human = self.db.add_message("line", "greg", "human", "@luna keep working")

        prep_entered = threading.Event()
        prep_release = threading.Event()
        spawned_argvs: list[list[str]] = []
        delivered: list[tuple[list[dict], str]] = []
        ready_gate = asyncio.Event()

        class FakeProc:
            pid = 99999

            def poll(self):
                return None

        def make(_kind, att, post, _on_status, on_cli_session=None):
            status_cb = self.runtime.status_callback(
                att["id"], att["conv_id"], att["runtime_owner"]
            )
            adapter = AntigravityAdapter(att, post, status_cb, on_cli_session)

            def paused_log_mark():
                prep_entered.set()
                prep_release.wait(timeout=2)
                adapter._log_mark = (0, 0)

            async def wait_ready():
                await ready_gate.wait()
                return True

            async def fake_deliver(messages):
                digest = adapter.format_digest(messages)
                delivered.append((list(messages), digest))
                return None

            adapter._remember_log_mark = paused_log_mark
            adapter._drain = AsyncMock()
            adapter._watch_exit = AsyncMock()
            adapter._run = AsyncMock()
            adapter.wait_ready = wait_ready
            adapter.deliver = fake_deliver
            return adapter

        async def resume(ident, pending):
            return await resume_adapter(ident, pending, **self._resume_arguments(make))

        real_popen = subprocess.Popen

        def fake_popen(argv, **kwargs):
            if argv and argv[0] == "git":
                return real_popen(argv, **kwargs)
            spawned_argvs.append(list(argv))
            return FakeProc()

        huge_prose = "\U0001f680" * 40_000  # 160,000 UTF-8 bytes
        with (
            patch("partyline.fence.features.enabled", return_value=False),
            patch("partyline.process_exit.new_scope", return_value=None),
            patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch("partyline.adapters.base.subprocess.Popen", side_effect=fake_popen),
        ):
            task = asyncio.create_task(resume_with_backlog(self.runtime, "one", resume))
            await asyncio.to_thread(prep_entered.wait, 2)
            prev = self.db.get_setting("global_prose")
            upd = self.db.set_setting("global_prose", huge_prose)
            await push_global_prose(self.runtime, prev, upd)
            prep_release.set()
            resumed = await asyncio.wait_for(task, 2)

        if resumed.adapter.master is not None:
            os.close(resumed.adapter.master)
            resumed.adapter.master = None

        self.assertFalse(resumed.startup_delivery_staged)
        scoped = spawned_argvs[0]
        self.assertEqual(scoped[0], "/usr/bin/systemd-run")
        self.assertNotIn("--prompt-interactive", scoped)
        for index, arg in enumerate(scoped):
            self.assertLessEqual(utf8_len(arg), MAX_ARGV_ELEMENT_BYTES, f"argv[{index}] oversized")
        self.assertLessEqual(argv_total_bytes(scoped), MAX_ARGV_TOTAL_BYTES)

        # Uncredited until deferred PTY continuation delivers the real payload.
        self.assertEqual(self.db.get_attachment("one")["last_seen"], 0)
        ready_gate.set()
        await asyncio.wait_for(drain(), 1)
        self.assertGreaterEqual(len(delivered), 1)
        first_messages, first_digest = delivered[0]
        self.assertEqual([m["id"] for m in first_messages], [human["id"]])
        self.assertIn(human["body"], first_digest)
        self.assertIn(huge_prose, first_digest)
        self.assertIn(resumed.adapter.att["agent_command"], first_digest)
        self.assertNotIn("Small initial guidance.", first_digest)
        self.assertGreaterEqual(self.db.get_attachment("one")["last_seen"], human["id"])
        for bg in resumed.adapter._tasks:
            bg.cancel()

    async def test_stage_resume_delivery_records_demotion_callback_for_aggregate_overflow(self):
        human = self.db.add_message("line", "greg", "human", "@luna work")
        att = dict(self.db.get_attachment("one"))
        att["runtime_owner"] = "owner-demo"
        att["cwd"] = self.directory.name
        adapter = event_clock(AntigravityAdapter(att, AsyncMock(), AsyncMock()))
        adapter.resume = True

        _msgs, staged, state = await stage_resume_delivery(self.runtime, att, adapter, [human])
        self.assertTrue(staged)
        adapter._on_startup_prompt_demoted()
        _final_msgs, final_staged = finish_resume_launch(adapter, state)
        self.assertFalse(final_staged)
        self.assertIsNone(adapter._on_startup_prompt_demoted)
