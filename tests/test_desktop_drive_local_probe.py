"""Unit tests for shared-port model-identity probing and LocalRealtimeSupervisor switching."""

import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from partyline.desktop_drive_local_probe import models_url, served_model_matches
from partyline.desktop_drive_local_realtime import LocalRealtimeSupervisor
from partyline.desktop_drive_realtime_stt import RealtimeSTTError
from partyline.desktop_drive_settings import LOCAL_PLANNER_VLM_8B_MODEL
from tests.test_desktop_drive_realtime_stt import _free_port

TEST_ALT_VLM_MODEL = "openai-compatible:Qwen/Qwen3-VL-4B-Instruct"

FAKE_SERVER_SRC = """
import asyncio
import json, os, signal, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
model = sys.argv[1]
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": [{"id": model}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(SystemExit(0)))
HTTPServer((os.environ["HOST"], int(os.environ["PORT"])), H).serve_forever()
"""


def _start_models_server(test, model_ids: list[str] | None, *, status: int = 200,
                         path: str | None = None) -> str:
    body = (json.dumps({"data": [{"id": mid} for mid in model_ids]}).encode()
            if model_ids is not None else b"not-json")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            code = status if (path is None or self.path == path) else 404
            payload = body if code == status else b"not-found"
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(server.server_close)
    test.addCleanup(thread.join, 1.0)
    test.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}"


class SharedPortIdentityTests(unittest.IsolatedAsyncioTestCase):
    def test_models_url_and_matching(self):
        self.assertEqual(models_url("http://127.0.0.1:8125"), "http://127.0.0.1:8125/v1/models")
        self.assertEqual(models_url("http://127.0.0.1:8125/v1"), "http://127.0.0.1:8125/v1/models")
        self.assertEqual(models_url("http://127.0.0.1:8125/v1/chat/completions"),
                         "http://127.0.0.1:8125/v1/models")
        self.assertEqual(models_url("http://127.0.0.1:8125/api/v1/chat/completions"),
                         "http://127.0.0.1:8125/api/v1/models")
        self.assertEqual(models_url("http://127.0.0.1:8125/api"), "http://127.0.0.1:8125/api/models")
        self.assertEqual(models_url("http://127.0.0.1:8125/api/chat/completions"),
                         "http://127.0.0.1:8125/api/models")
        self.assertEqual(models_url("http://127.0.0.1:8125/custom"), "http://127.0.0.1:8125/custom/models")
        self.assertEqual(models_url("ws://127.0.0.1:8124"), "http://127.0.0.1:8124/v1/models")
        self.assertTrue(served_model_matches(TEST_ALT_VLM_MODEL, ("Qwen/Qwen3-VL-4B-Instruct",)))
        self.assertFalse(served_model_matches(LOCAL_PLANNER_VLM_8B_MODEL, ("Qwen/Qwen3-VL-4B-Instruct",)))
        self.assertTrue(served_model_matches("openai-compatible:local", ("other/model",)))
        self.assertIsNone(served_model_matches(LOCAL_PLANNER_VLM_8B_MODEL, None))

    async def test_refresh_and_acquire_reject_wrong_model_on_shared_port(self):
        url = _start_models_server(self, ["Qwen/Qwen3-VL-4B-Instruct"])
        sup = LocalRealtimeSupervisor(idle_stop_s=0.1, startup_timeout_s=2.0)
        try:
            states = await sup.refresh_states({
                TEST_ALT_VLM_MODEL: url, LOCAL_PLANNER_VLM_8B_MODEL: url,
            })
            self.assertEqual(states[TEST_ALT_VLM_MODEL]["state"], "loaded")
            self.assertEqual(states[LOCAL_PLANNER_VLM_8B_MODEL]["state"], "not_loaded")
            with self.assertRaises(RealtimeSTTError):
                await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
            self.assertEqual(sup.state_for(LOCAL_PLANNER_VLM_8B_MODEL)["state"], "not_loaded")
            lease = await sup.acquire(TEST_ALT_VLM_MODEL, url)
            self.assertEqual(lease, TEST_ALT_VLM_MODEL)
            await sup.release(lease)
        finally:
            await sup.close()

    async def test_acquire_switches_idle_managed_model_and_blocks_active_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_models.py"
            script.write_text(FAKE_SERVER_SRC)
            url = f"http://127.0.0.1:{_free_port()}"
            launchers = json.dumps({
                TEST_ALT_VLM_MODEL: [sys.executable, str(script), "Qwen/Qwen3-VL-4B-Instruct"],
                LOCAL_PLANNER_VLM_8B_MODEL: [sys.executable, str(script), "Qwen/Qwen3-VL-8B-Instruct-FP8"],
            })
            sup = LocalRealtimeSupervisor(idle_stop_s=10.0, startup_timeout_s=5.0, stop_grace_s=1.0)
            try:
                with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": launchers}, clear=True):
                    lease_4b = await sup.acquire(TEST_ALT_VLM_MODEL, url)
                    self.assertEqual(lease_4b, TEST_ALT_VLM_MODEL)
                    with self.assertRaises(RealtimeSTTError):
                        await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
                    await sup.release(lease_4b)
                    lease_8b = await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
                    self.assertEqual(lease_8b, LOCAL_PLANNER_VLM_8B_MODEL)
                    self.assertEqual(sup.state_for(TEST_ALT_VLM_MODEL)["state"], "not_loaded")
                    self.assertEqual(sup.state_for(LOCAL_PLANNER_VLM_8B_MODEL)["state"], "loaded")
                    await sup.release(lease_8b)
            finally:
                await sup.close()

    async def test_spawned_launcher_reporting_wrong_model_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "wrong_model.py"
            script.write_text(FAKE_SERVER_SRC)
            url = f"http://127.0.0.1:{_free_port()}"
            launchers = json.dumps({
                LOCAL_PLANNER_VLM_8B_MODEL: [sys.executable, str(script), "Qwen/Qwen3-VL-4B-Instruct"],
            })
            sup = LocalRealtimeSupervisor(idle_stop_s=10.0, startup_timeout_s=5.0, stop_grace_s=1.0)
            try:
                await sup.refresh_states({TEST_ALT_VLM_MODEL: url, LOCAL_PLANNER_VLM_8B_MODEL: url})
                with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": launchers}, clear=True):
                    with self.assertRaises(RealtimeSTTError):
                        await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
                self.assertEqual(sup.state_for(LOCAL_PLANNER_VLM_8B_MODEL)["state"], "error")
            finally:
                await sup.close()

    async def test_shared_preset_rejects_unverified_models_endpoint(self):
        url = _start_models_server(self, None, status=404)
        sup = LocalRealtimeSupervisor(idle_stop_s=0.1, startup_timeout_s=2.0)
        try:
            states = await sup.refresh_states({
                TEST_ALT_VLM_MODEL: url, LOCAL_PLANNER_VLM_8B_MODEL: url,
            })
            self.assertEqual(states[TEST_ALT_VLM_MODEL]["state"], "not_loaded")
            self.assertEqual(states[LOCAL_PLANNER_VLM_8B_MODEL]["state"], "not_loaded")
            with self.assertRaises(RealtimeSTTError):
                await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
        finally:
            await sup.close()

    async def test_switch_mid_unload_and_cancel_during_eviction(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_models.py"
            script.write_text(FAKE_SERVER_SRC)
            url = f"http://127.0.0.1:{_free_port()}"
            launchers = json.dumps({
                TEST_ALT_VLM_MODEL: [sys.executable, str(script), "Qwen/Qwen3-VL-4B-Instruct"],
                LOCAL_PLANNER_VLM_8B_MODEL: [sys.executable, str(script), "Qwen/Qwen3-VL-8B-Instruct-FP8"],
            })
            entered_stop, allow_stop = asyncio.Event(), asyncio.Event()
            orig_term = LocalRealtimeSupervisor._terminate_proc

            async def gated_term(self_sup, proc):
                entered_stop.set()
                await allow_stop.wait()
                await orig_term(self_sup, proc)

            sup = LocalRealtimeSupervisor(idle_stop_s=0.05, startup_timeout_s=5.0, stop_grace_s=1.0)
            try:
                with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": launchers}, clear=True), \
                        patch.object(LocalRealtimeSupervisor, "_terminate_proc", gated_term):
                    # 1. Switch arriving mid-idle-unload waits for alt stop instead of reporting conflict.
                    lease_4b = await sup.acquire(TEST_ALT_VLM_MODEL, url)
                    await sup.release(lease_4b)
                    await asyncio.wait_for(entered_stop.wait(), 2.0)
                    switch_task = asyncio.create_task(sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url))
                    await asyncio.sleep(0.03)
                    allow_stop.set()
                    lease_8b = await asyncio.wait_for(switch_task, 5.0)
                    self.assertEqual(lease_8b, LOCAL_PLANNER_VLM_8B_MODEL)
                    # 2. Cancelling acquire(alt) mid-eviction of idle 8B keeps 8B's proc/stop_task tracked.
                    entered_stop.clear()
                    allow_stop.clear()
                    await sup.release(lease_8b)
                    sup._entries[LOCAL_PLANNER_VLM_8B_MODEL].idle_timer.cancel()
                    evict_caller = asyncio.create_task(sup.acquire(TEST_ALT_VLM_MODEL, url))
                    await asyncio.wait_for(entered_stop.wait(), 2.0)
                    entry_8b = sup._entries[LOCAL_PLANNER_VLM_8B_MODEL]
                    self.assertIsNotNone(entry_8b.proc)
                    self.assertIsNotNone(entry_8b.stop_task)
                    evict_caller.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await evict_caller
                    self.assertIsNotNone(entry_8b.proc)
                    self.assertFalse(entry_8b.stop_task.done())
                    allow_stop.set()
                    await asyncio.wait_for(entry_8b.stop_task, 3.0)
                    self.assertIsNone(entry_8b.proc)
                    self.assertEqual(entry_8b.state, "not_loaded")
            finally:
                allow_stop.set()
                await sup.close()

    async def test_api_root_models_and_compatible_reuse_or_missing_launcher(self):
        api_url = _start_models_server(self, ["Qwen/Qwen3-VL-8B-Instruct-FP8"], path="/api/models") + "/api"
        sup = LocalRealtimeSupervisor(idle_stop_s=10.0, startup_timeout_s=5.0, stop_grace_s=1.0)
        try:
            states = await sup.refresh_states({
                TEST_ALT_VLM_MODEL: api_url, LOCAL_PLANNER_VLM_8B_MODEL: api_url,
            })
            self.assertEqual(states[TEST_ALT_VLM_MODEL]["state"], "not_loaded")
            self.assertEqual(states[LOCAL_PLANNER_VLM_8B_MODEL]["state"], "loaded")
            lease = await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, api_url)
            self.assertEqual(lease, LOCAL_PLANNER_VLM_8B_MODEL)
            await sup.release(lease)
        finally:
            await sup.close()

        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_models.py"
            script.write_text(FAKE_SERVER_SRC)
            url = f"http://127.0.0.1:{_free_port()}"
            only_alt = json.dumps({
                TEST_ALT_VLM_MODEL: [sys.executable, str(script), "Qwen/Qwen3-VL-4B-Instruct"],
            })
            sup = LocalRealtimeSupervisor(idle_stop_s=10.0, startup_timeout_s=5.0, stop_grace_s=1.0)
            try:
                with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": only_alt}, clear=True):
                    lease_4b = await sup.acquire(TEST_ALT_VLM_MODEL, url)
                    pid_4b = sup._entries[TEST_ALT_VLM_MODEL].proc.pid
                    await sup.release(lease_4b)
                    # Generic local preset reuses the idle compatible listener without evicting it.
                    local_lease = await sup.acquire("openai-compatible:local", url)
                    self.assertEqual(local_lease, TEST_ALT_VLM_MODEL)
                    self.assertEqual(sup._entries[TEST_ALT_VLM_MODEL].proc.pid, pid_4b)
                    await sup.release(local_lease)
                    # Incompatible 8B without a launcher refuses cleanly and keeps alt running.
                with patch("partyline.desktop_drive_local_realtime.resolve_launcher", return_value=None):
                    with self.assertRaises(RealtimeSTTError):
                        await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
                self.assertEqual(sup._entries[TEST_ALT_VLM_MODEL].proc.pid, pid_4b)
                self.assertEqual(sup.state_for(TEST_ALT_VLM_MODEL)["state"], "loaded")
            finally:
                await sup.close()

    async def test_released_external_entry_does_not_force_models_probe_for_unshared_replacement(self):
        url = _start_models_server(self, None, status=404)
        sup = LocalRealtimeSupervisor(idle_stop_s=0.1, startup_timeout_s=2.0)
        try:
            first_states = await sup.refresh_states({TEST_ALT_VLM_MODEL: url})
            self.assertEqual(first_states[TEST_ALT_VLM_MODEL]["state"], "loaded")
            first_lease = await sup.acquire(TEST_ALT_VLM_MODEL, url)
            self.assertEqual(first_lease, TEST_ALT_VLM_MODEL)
            await sup.release(first_lease)

            next_states = await sup.refresh_states({LOCAL_PLANNER_VLM_8B_MODEL: url})
            self.assertEqual(next_states[LOCAL_PLANNER_VLM_8B_MODEL]["state"], "loaded")
            next_lease = await sup.acquire(LOCAL_PLANNER_VLM_8B_MODEL, url)
            self.assertEqual(next_lease, LOCAL_PLANNER_VLM_8B_MODEL)
            await sup.release(next_lease)
        finally:
            await sup.close()
