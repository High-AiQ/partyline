"""Regression tests for bounding startup and resume argv sizes below Linux MAX_ARG_STRLEN."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from tests.adapter_event_clock import install as event_clock

from partyline import process_memory
from partyline.adapters.argv_budget import MAX_ARGV_ELEMENT_BYTES, utf8_len
from partyline.adapters.bundled.antigravity import adapter as antigravity_module
from partyline.adapters.bundled.antigravity.adapter import PartylineAdapter as AntigravityAdapter
from partyline.adapters.bundled.claude.adapter import PartylineAdapter as ClaudeAdapter
from partyline.adapters.bundled.codex.adapter import PartylineAdapter as CodexAdapter
from partyline.attachment_resume import resume_adapter
from partyline.db import Db
from partyline.global_prose_delivery import push_global_prose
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
    return scoped


class CodexAndAntigravityArgvBudgetTest(unittest.IsolatedAsyncioTestCase):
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

    def _make_codex(self, *, tmp_dir: str | None = None, att_id: str | None = "codex-1") -> CodexAdapter:
        att = {
            "command": ["codex"],
            "cli_session": "session-1",
            "name": "terra",
            "cwd": self.tmp.name,
            "resume": True,
            "adapter_metadata": {"capabilities": {"transcript": True}},
        }
        if att_id is not None:
            att["id"] = att_id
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

    async def test_codex_oversized_ascii_and_multibyte_resume_spill_and_settle_receipt(self):
        cases = (
            ("ascii-150k", "A" * 150_000),
            # 40,000 4-byte UTF-8 chars: under 64K chars, but 160,000 UTF-8 bytes (> MAX_ARG_STRLEN).
            ("utf8-160k", "\U0001f680" * 40_000),
        )
        for label, payload in cases:
            with self.subTest(case=label):
                att_tmp = os.path.join(self.tmp.name, f"codex-{label}")
                os.makedirs(att_tmp, mode=0o700, exist_ok=True)
                adapter = self._make_codex(tmp_dir=att_tmp)
                messages = [{"id": 11, "sender": "greg", "body": f"@terra {payload}"}]
                self.assertGreater(utf8_len(messages[0]["body"]), LINUX_MAX_ARG_STRLEN)

                self.assertTrue(adapter.stage_startup_delivery(messages))
                cmd = adapter.build_command()
                _assert_bounded_scoped_argv(self, cmd)

                prompt_file = Path(adapter._startup_prompt_file)
                self.assertTrue(prompt_file.is_file())
                self.assertEqual(prompt_file.parent, Path(att_tmp))
                self.assertEqual(stat.S_IMODE(prompt_file.stat().st_mode), 0o600)
                contents = prompt_file.read_text(encoding="utf-8")
                self.assertIn(payload, contents)
                self.assertIn(adapter._claim_token, contents)

                argv_prompt = cmd[-1]
                self.assertIn(str(prompt_file), argv_prompt)
                self.assertIn(adapter._claim_token, argv_prompt)

                # Feed the compact prompt back through Codex's rollout tail:
                # both claim proof and startup delivery receipt settle cleanly.
                adapter.alive = lambda: True
                adapter._fresh = lambda _ts: True
                adapter._find_rollout = lambda: "rollout.jsonl"
                record = {
                    "type": "event_msg",
                    "timestamp": "2026-08-05T00:00:00Z",
                    "payload": {"type": "user_message", "message": argv_prompt},
                }

                async def tail(_path, handle, a=adapter, p=argv_prompt, r=record):
                    a.observe_claim(p)
                    await handle(r)

                adapter._tail_jsonl = tail
                with (
                    patch("partyline.adapters.bundled.codex.adapter.asyncio.sleep", AsyncMock()),
                    patch("builtins.open", side_effect=OSError),
                ):
                    await adapter._run()

                self.assertTrue(adapter._claim_proven)
                self.assertTrue(await asyncio.wait_for(adapter.wait_startup_delivery_received(), 1))
                adapter.abort_startup_prompt()
                self.assertFalse(prompt_file.exists())

    def test_codex_falls_back_to_unstaged_and_resets_one_shot_riders_when_tmpdir_unavailable(self):
        fired = 0
        pending = True

        def rider() -> str:
            nonlocal fired, pending
            if pending:
                pending = False
                fired += 1
                return "ONE-SHOT-CONNECTION-HINT"
            return ""

        def reset() -> None:
            nonlocal pending
            pending = True

        rider.reset_one_shot = reset  # type: ignore[attr-defined]
        adapter = self._make_codex(tmp_dir=None, att_id="codex-no-tmp")
        adapter.att["digest_rider"] = rider
        messages = [{"id": 12, "sender": "greg", "body": "@terra " + ("B" * 150_000)}]

        with patch("partyline.adapters.argv_budget.ensure_tmp_dir", side_effect=OSError("no tmp")):
            self.assertFalse(adapter.stage_startup_delivery(messages))

        self.assertEqual(fired, 1)
        self.assertEqual(getattr(adapter, "_startup_prompt", ""), "")
        cmd = adapter.build_command()
        self.assertEqual(cmd, ["codex", "resume", "session-1"])
        _assert_bounded_scoped_argv(self, cmd)
        # Fallback PTY delivery still gets the one-shot rider intact.
        fallback_digest = adapter.format_digest(messages)
        self.assertIn("ONE-SHOT-CONNECTION-HINT", fallback_digest)
        self.assertEqual(fired, 2)

    async def test_antigravity_oversized_ascii_and_multibyte_resume_spill_and_settle_receipt(self):
        cases = (
            ("ascii-150k", "C" * 150_000),
            ("utf8-160k", "\u4e2d" * 50_000),  # 50,000 3-byte chars = 150,000 UTF-8 bytes
        )
        for label, payload in cases:
            with self.subTest(case=label):
                att_tmp = os.path.join(self.tmp.name, f"agy-{label}")
                os.makedirs(att_tmp, mode=0o700, exist_ok=True)
                adapter = self._make_antigravity(resume=True, cli_session=CONV_ID, tmp_dir=att_tmp)
                messages = [{"id": 21, "sender": "greg", "body": f"@sol {payload}"}]
                self.assertGreater(utf8_len(messages[0]["body"]), LINUX_MAX_ARG_STRLEN)

                self.assertTrue(adapter.stage_startup_delivery(messages))
                cmd = adapter.build_command()
                _assert_bounded_scoped_argv(self, cmd)

                self.assertIn("--prompt-interactive", cmd)
                argv_prompt = cmd[cmd.index("--prompt-interactive") + 1]
                prompt_file = Path(adapter._startup_prompt_file)
                self.assertTrue(prompt_file.is_file())
                self.assertIn(str(prompt_file), argv_prompt)
                self.assertIn(adapter._claim_token, argv_prompt)
                self.assertIn(payload, prompt_file.read_text(encoding="utf-8"))

                # Transcript USER_INPUT record with the compact prompt settles the receipt.
                content = f"<USER_REQUEST>\n{argv_prompt}\n</USER_REQUEST>"
                adapter.observe_claim(content)
                await adapter._settle_user_input_record(
                    {"created_at": "2026-08-21T23:57:14Z", "truncated_fields": []},
                    content,
                )
                self.assertTrue(adapter._claim_proven)
                self.assertTrue(await asyncio.wait_for(adapter.wait_startup_delivery_received(), 1))
                adapter.abort_startup_prompt()
                self.assertFalse(prompt_file.exists())

    def test_antigravity_fresh_oversized_briefing_spills_or_truncates_safely(self):
        att_tmp = os.path.join(self.tmp.name, "agy-fresh")
        os.makedirs(att_tmp, mode=0o700, exist_ok=True)
        huge_prose = "\U0001f680" * 40_000  # 160,000 UTF-8 bytes
        adapter = self._make_antigravity(
            resume=False, cli_session=None, tmp_dir=att_tmp,
            extra={"global_prose": huge_prose, "conv_name": "Line"},
        )
        cmd = adapter.build_command()
        _assert_bounded_scoped_argv(self, cmd)
        argv_prompt = cmd[cmd.index("--prompt-interactive") + 1]
        briefing_file = Path(adapter._briefing_prompt_file)
        self.assertTrue(briefing_file.is_file())
        self.assertIn(str(briefing_file), argv_prompt)
        self.assertIn(adapter._claim_token, argv_prompt)
        self.assertIn(huge_prose, briefing_file.read_text(encoding="utf-8"))

        # Even if temp-dir creation fails, fallback truncation keeps UTF-8 valid and preserves claim.
        fallback = self._make_antigravity(
            resume=False, cli_session=None, tmp_dir=None,
            extra={"global_prose": huge_prose, "conv_name": "Line"},
        )
        with patch("partyline.adapters.argv_budget.ensure_tmp_dir", side_effect=OSError("ro")):
            fallback_cmd = fallback.build_command()
        _assert_bounded_scoped_argv(self, fallback_cmd)
        fallback_prompt = fallback_cmd[fallback_cmd.index("--prompt-interactive") + 1]
        self.assertIn(fallback._claim_token, fallback_prompt)

    def test_claude_fresh_oversized_system_prompt_is_bounded(self):
        att_tmp = os.path.join(self.tmp.name, "claude-fresh")
        os.makedirs(att_tmp, mode=0o700, exist_ok=True)
        huge_prose = "G" * 150_000
        for existing_cmd in (["claude"], ["claude", "--append-system-prompt", "operator rule"]):
            with self.subTest(cmd=existing_cmd):
                adapter = ClaudeAdapter.__new__(ClaudeAdapter)
                adapter.att = {
                    "command": list(existing_cmd),
                    "id": "claude-1",
                    "name": "claude",
                    "conv_name": "Line",
                    "cwd": self.tmp.name,
                    "conv_id": "conv-1",
                    "tmp_dir": att_tmp,
                    "global_prose": huge_prose,
                    "adapter_metadata": {"capabilities": {"transcript": True}},
                }
                adapter.resume = False
                event_clock(adapter)

                cmd = adapter.build_command()
                _assert_bounded_scoped_argv(self, cmd)
                system_prompt = cmd[cmd.index("--append-system-prompt") + 1]
                prompt_file = Path(adapter._briefing_prompt_file)
                self.assertTrue(prompt_file.is_file())
                self.assertIn(str(prompt_file), system_prompt)
                full_text = prompt_file.read_text(encoding="utf-8")
                self.assertIn(huge_prose, full_text)
                if len(existing_cmd) > 1:
                    self.assertIn("operator rule", full_text)

    def test_direct_oversized_startup_prompt_is_bounded_by_build_command(self):
        att_tmp = os.path.join(self.tmp.name, "direct-codex")
        os.makedirs(att_tmp, mode=0o700, exist_ok=True)
        adapter = self._make_codex(tmp_dir=att_tmp)
        adapter._startup_prompt = "D" * 150_000

        cmd = adapter.build_command()
        _assert_bounded_scoped_argv(self, cmd)
        prompt_file = Path(adapter._startup_prompt_file)
        self.assertTrue(prompt_file.is_file())
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "D" * 150_000)
        self.assertEqual(cmd[-1], adapter._startup_prompt)
        self.assertTrue(adapter.startup_prompt_matches(cmd[-1]))

    async def test_codex_thread_history_settles_spilled_resume_prompt_and_claim(self):
        import contextlib
        import json
        import sqlite3
        from partyline.adapters.bundled.codex.thread_history import STORE_NAME, tail_thread_history

        att_tmp = os.path.join(self.tmp.name, "codex-th-tmp")
        codex_home = os.path.join(self.tmp.name, "codex-th-home")
        os.makedirs(att_tmp, mode=0o700, exist_ok=True)
        os.makedirs(codex_home, mode=0o700, exist_ok=True)

        adapter = self._make_codex(tmp_dir=att_tmp)
        adapter.spawned_at = 1_700_000_000.0
        payload = "\U0001f680" * 40_000  # 160,000 UTF-8 bytes
        self.assertTrue(adapter.stage_startup_delivery([{"id": 31, "sender": "greg", "body": payload}]))
        cmd = adapter.build_command()
        _assert_bounded_scoped_argv(self, cmd)
        argv_prompt = cmd[-1]

        db_path = Path(codex_home) / STORE_NAME
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                "CREATE TABLE thread_items "
                "(item_id TEXT, thread_id TEXT, item_type TEXT, created_at_ms INTEGER, item_json TEXT)"
            )
            conn.execute(
                "CREATE TABLE thread_turns "
                "(turn_id TEXT, thread_id TEXT, status TEXT, started_at INTEGER)"
            )
            item_json = json.dumps({"content": [{"type": "text", "text": argv_prompt}]})
            conn.execute(
                "INSERT INTO thread_items VALUES (?, ?, ?, ?, ?)",
                ("item-1", "session-1", "userMessage", int(adapter.spawned_at * 1000), item_json),
            )
            conn.commit()

        alive_calls = 0

        def alive():
            nonlocal alive_calls
            alive_calls += 1
            return alive_calls <= 1

        adapter.alive = alive
        self.assertTrue(await tail_thread_history(adapter, codex_home, "session-1", timeout=1.0))
        self.assertTrue(adapter._claim_proven)
        self.assertTrue(await asyncio.wait_for(adapter.wait_startup_delivery_received(), 1))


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

    async def test_revalidate_at_launch_bounds_argv_when_global_prose_grows_past_128k(self):
        self.db.set_setting("global_prose", "Small initial guidance.")
        human = self.db.add_message("line", "greg", "human", "@luna keep working")

        prep_entered = threading.Event()
        prep_release = threading.Event()
        spawned_argvs: list[list[str]] = []
        receipt = asyncio.Event()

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

            adapter._remember_log_mark = paused_log_mark
            adapter._drain = AsyncMock()
            adapter._watch_exit = AsyncMock()
            adapter._run = AsyncMock()
            adapter.wait_startup_delivery_received = receipt.wait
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

        self.assertEqual(len(spawned_argvs), 1)
        scoped = spawned_argvs[0]
        self.assertEqual(scoped[0], "/usr/bin/systemd-run")
        for index, arg in enumerate(scoped):
            self.assertLessEqual(utf8_len(arg), MAX_ARGV_ELEMENT_BYTES, f"argv[{index}] oversized")

        self.assertTrue(resumed.startup_delivery_staged)
        self.assertIn("--prompt-interactive", scoped)
        argv_prompt = scoped[scoped.index("--prompt-interactive") + 1]
        prompt_file = Path(resumed.adapter._startup_prompt_file)
        self.assertTrue(prompt_file.is_file())
        self.assertIn(str(prompt_file), argv_prompt)
        spilled = prompt_file.read_text(encoding="utf-8")
        self.assertIn(human["body"], spilled)
        self.assertIn(huge_prose, spilled)
        self.assertIn(resumed.adapter.att["agent_command"], spilled)
        self.assertNotIn("Small initial guidance.", spilled)

        resumed.adapter.deliver = AsyncMock(return_value=None)
        receipt.set()
        await asyncio.wait_for(drain(), 1)
        self.assertGreaterEqual(self.db.get_attachment("one")["last_seen"], human["id"])
        resumed.adapter.abort_startup_prompt()
        self.assertFalse(prompt_file.exists())
        for bg in resumed.adapter._tasks:
            bg.cancel()

    async def test_revalidate_at_launch_cleans_spilled_file_when_huge_prose_is_cleared(self):
        huge_prose = "X" * 150_000
        self.db.set_setting("global_prose", huge_prose)
        human = self.db.add_message("line", "greg", "human", "@luna ship it")

        prep_entered = threading.Event()
        prep_release = threading.Event()
        spawned_argvs: list[list[str]] = []
        first_spilled_file: list[Path] = []
        receipt = asyncio.Event()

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
                first_spilled_file.append(Path(adapter._startup_prompt_file))
                prep_entered.set()
                prep_release.wait(timeout=2)
                adapter._log_mark = (0, 0)

            adapter._remember_log_mark = paused_log_mark
            adapter._drain = AsyncMock()
            adapter._watch_exit = AsyncMock()
            adapter._run = AsyncMock()
            adapter.wait_startup_delivery_received = receipt.wait
            return adapter

        async def resume(ident, pending):
            return await resume_adapter(ident, pending, **self._resume_arguments(make))

        real_popen = subprocess.Popen

        def fake_popen(argv, **kwargs):
            if argv and argv[0] == "git":
                return real_popen(argv, **kwargs)
            spawned_argvs.append(list(argv))
            return FakeProc()

        with (
            patch("partyline.fence.features.enabled", return_value=False),
            patch("partyline.process_exit.new_scope", return_value=None),
            patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch("partyline.adapters.base.subprocess.Popen", side_effect=fake_popen),
        ):
            task = asyncio.create_task(resume_with_backlog(self.runtime, "one", resume))
            await asyncio.to_thread(prep_entered.wait, 2)
            self.assertTrue(first_spilled_file[0].is_file())
            prev = self.db.get_setting("global_prose")
            upd = self.db.set_setting("global_prose", None)
            await push_global_prose(self.runtime, prev, upd)
            prep_release.set()
            resumed = await asyncio.wait_for(task, 2)

        if resumed.adapter.master is not None:
            os.close(resumed.adapter.master)
            resumed.adapter.master = None

        self.assertFalse(first_spilled_file[0].exists())
        self.assertIsNone(getattr(resumed.adapter, "_startup_prompt_file", None))
        scoped = spawned_argvs[0]
        argv_prompt = scoped[scoped.index("--prompt-interactive") + 1]
        self.assertIn(human["body"], argv_prompt)
        self.assertNotIn(huge_prose, argv_prompt)

        resumed.adapter.deliver = AsyncMock(return_value=None)
        receipt.set()
        await asyncio.wait_for(drain(), 1)
        for bg in resumed.adapter._tasks:
            bg.cancel()

    async def test_revalidate_at_launch_falls_back_to_pty_continuation_when_spill_fails(self):
        self.db.set_setting("global_prose", "Small initial guidance.")
        human = self.db.add_message("line", "greg", "human", "@luna carry on")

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

        huge_prose = "Z" * 150_000
        with (
            patch("partyline.fence.features.enabled", return_value=False),
            patch("partyline.process_exit.new_scope", return_value=None),
            patch.object(process_memory.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch("partyline.adapters.base.subprocess.Popen", side_effect=fake_popen),
            patch("partyline.adapters.argv_budget._write_prompt_file", side_effect=OSError("disk full")),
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
        self.assertNotIn("--prompt-interactive", scoped)
        for index, arg in enumerate(scoped):
            self.assertLessEqual(utf8_len(arg), MAX_ARGV_ELEMENT_BYTES, f"argv[{index}] oversized")

        ready_gate.set()
        await asyncio.wait_for(drain(), 1)
        self.assertGreaterEqual(len(delivered), 1)
        first_messages, first_digest = delivered[0]
        self.assertEqual([m["id"] for m in first_messages], [human["id"]])
        self.assertIn(human["body"], first_digest)
        self.assertIn(huge_prose, first_digest)
        self.assertIn(resumed.adapter.att["agent_command"], first_digest)
        self.assertGreaterEqual(self.db.get_attachment("one")["last_seen"], human["id"])
        for bg in resumed.adapter._tasks:
            bg.cancel()
