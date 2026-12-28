"""Tests for privacy-safe Desktop Drive diagnostic logging and is_for_me prompt."""

import asyncio
import contextlib, io, json, logging, os, socket, struct, sys, tempfile, unittest  # noqa: E401
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
import websockets

from partyline.bind import uvicorn_config
from partyline.desktop_drive_decisions import IS_FOR_ME_QUESTION, evaluate_addressed, evaluate_step
from partyline.desktop_drive_local_realtime import LocalRealtimeSupervisor
from partyline.desktop_drive_log import (
    elapsed_ms, error_meta, log_decision, log_gate, log_realtime, log_stt, session_tag, text_stats)
from partyline.desktop_drive_protocol import decode_binary
from partyline.desktop_drive_realtime_stt import RealtimeSTTError, RealtimeTranscriptionStream
from partyline.desktop_drive_settings import LOCAL_NEMOTRON_MODEL, DriveSettings
from partyline.desktop_drive_tools import ToolCall, decode_plan_item
from tests.test_desktop_drive_engine import EngineTestCase, packet


def _tone(samples: int = 320, amp: int = 6000) -> bytes:
    return struct.pack(f"<{samples}h", *((amp if i % 2 == 0 else -amp) for i in range(samples)))


async def _noop(*_args):
    return None


class BindWhitelistAndToolsTests(unittest.TestCase):
    def setUp(self):
        self.loggers = [
            logging.getLogger(f"partyline.{n}") for n in ("desktop_drive_log", "desktop_drive_loop")]
        for lg in self.loggers:
            st = (lg.level, lg.propagate, list(lg.handlers))
            self.addCleanup(lambda lg=lg, st=st: (setattr(lg, "level", st[0]),
                            setattr(lg, "propagate", st[1]), setattr(lg, "handlers", st[2])))

    def test_uvicorn_config_whitelist_and_tool_name_privacy(self):
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr):
                cfg = uvicorn_config(object(), "127.0.0.1", 8642, {})
                for name in ("desktop_drive_log", "desktop_drive_loop"):
                    self.assertEqual(cfg.log_config["loggers"][f"partyline.{name}"]["level"], "INFO")
                log_stt(event="connect", provider="openai", model="gpt-4o-transcribe")
                loop_lg = logging.getLogger("partyline.desktop_drive_loop")
                loop_lg.info("desktop drive turn=%d tools=%s actions=%d", 0, ["click"], 1)
                for tool_name in ("PRIVATE_TOOL_MARKER", "click"):
                    with self.assertRaises(ValueError):
                        decode_plan_item("tool", ToolCall(name=tool_name, args={}), 100, 100, None,
                                         used_tools=True, has_output=False, plain_lines=[], logger=loop_lg)
                logging.getLogger("partyline.unlisted_module").info("should not appear")
        finally:
            uvicorn.Config(object())
        out = stderr.getvalue()
        for tok in ("desktop_drive_stt event=connect", "desktop drive turn=0",
                    "desktop drive invalid tool call name=<unknown>",
                    "desktop drive invalid tool call name=click"):
            self.assertIn(tok, out)
        self.assertFalse("PRIVATE_TOOL_MARKER" in out or "should not appear" in out)


class SafeFormattingAndPromptTests(unittest.TestCase):
    def test_safe_helpers_and_is_for_me_prompt(self):
        self.assertEqual((session_tag("abcdef123456"), session_tag(None)), ("abcdef12", "-"))
        self.assertEqual((text_stats("  open   a new tab  "), text_stats("   ")), ((16, 4), (0, 0)))
        self.assertGreaterEqual(elapsed_ms(0.0), 0)
        req = httpx.Request("POST", "https://example.invalid/v1/decisions?key=SECRET_TOKEN")
        http_exc = httpx.HTTPStatusError(
            "SECRET_TOKEN", request=req, response=httpx.Response(429, request=req, text="PRIVATE"))
        self.assertEqual(error_meta(http_exc), ("HTTPStatusError", 429))
        with self.assertLogs("partyline.desktop_drive_log", level="INFO") as cm:
            log_stt(event="done", provider="openai", model="model\nwith spaces", chars=16, words=4,
                    proactive=True)
            log_gate(event="hands_free", session="1234567890", chars=10, words=2, addressed=False,
                     barge_in=False, awaiting_input=True, ms=42)
            log_decision(event="is_for_me", model="local", addressed=True, conf=0.95, ms=3, fallback=False)
            log_realtime(event="ready", model="m", target="127.0.0.1:8123", ms=120, external=False)
            log_decision(event="is_for_me", model="openai:gpt-5", fallback=True, exc=http_exc)
        joined = "\n".join(cm.output)
        for expected in ("model=model_with_spaces", "proactive=true", "addressed=false",
                         "WARNING:partyline.desktop_drive_log:desktop_drive_decision",
                         "error_type=HTTPStatusError status_code=429"):
            self.assertIn(expected, joined)
        for secret in ("SECRET_TOKEN", "PRIVATE", "open a new tab"):
            self.assertNotIn(secret, joined)
        text = f"{IS_FOR_ME_QUESTION.instructions} {IS_FOR_ME_QUESTION.true_description}".lower()
        for phrase in ("busy", "no, left, shoot, higher, not that, stop", "hello, hey, find doom",
                       "game instructions", "screen question", "wake word", "quoted commands",
                       "unmistakable side talk", "background media"):
            self.assertIn(phrase, text)


class RealtimeSttLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_stt_lifecycle_logs_and_callback_valueerror_reports_recv(self):
        secret = "private spoken passphrase alpha bravo"

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created"}))
            await ws.send(json.dumps({"type": "session.updated", "session": {"turn_detection": {"t": "v"}}}))
            async for raw in ws:
                if json.loads(raw).get("final"):
                    await ws.send(json.dumps({"type": "transcription.done", "text": secret}))
                    await ws.send(json.dumps({"type": "error", "message": "secret server detail"}))
                    return

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                                     realtime_stt_base_url=f"http://127.0.0.1:{port}")
            finals, errors, err_done = [], [], asyncio.Event()

            async def on_err(msg):
                errors.append(msg)
                err_done.set()

            async def on_final(text):
                finals.append(text)

            stream = RealtimeTranscriptionStream(
                settings, on_partial=_noop, on_final=on_final, on_error=on_err)
            with self.assertLogs("partyline.desktop_drive_log", level="INFO") as cm:
                await stream.start()
                await stream.send_audio(_tone(), 16000, 1, final=True)
                await asyncio.wait_for(err_done.wait(), timeout=2)
            await stream.close()
        out = "\n".join(cm.output)
        self.assertEqual((finals, len(errors)), ([secret], 1))
        for tok in ("event=connect provider=openai-compatible", "event=session_updated", "server_eot=true",
                    "event=commit", "dead_air=false", f"chars={len(secret)} words=5 proactive=false",
                    "WARNING:partyline.desktop_drive_log:desktop_drive_stt event=fail"):
            self.assertIn(tok, out)
        self.assertFalse(secret in out or "secret server detail" in out)

    async def test_openai_session_updated_and_callback_valueerror(self):
        async def handler(ws):
            await ws.send(json.dumps({"type": "session.updated", "turn_detection": {"type": "semantic_vad"}}))
            await ws.send("not-json")
            await ws.send(json.dumps({"type": "transcription.done", "text": "hello"}))
            await ws.wait_closed()

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            err_done = asyncio.Event()

            async def bad_final(_text):
                raise ValueError("callback exploded with secret")

            async def on_err(_msg):
                err_done.set()

            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
                stream = RealtimeTranscriptionStream(
                    DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe"),
                    openai_url=f"ws://127.0.0.1:{port}",
                    on_partial=_noop, on_final=bad_final, on_error=on_err)
                with self.assertLogs("partyline.desktop_drive_log", level="INFO") as cm:
                    await stream.start()
                    await asyncio.wait_for(err_done.wait(), timeout=2)
                await stream.close()
        out = "\n".join(cm.output)
        for tok in ("desktop_drive_stt event=session_updated provider=openai", "server_eot=true",
                    "event=fail provider=openai", "reason=recv error_type=ValueError"):
            self.assertIn(tok, out)
        self.assertFalse(stream._server_turn_detection)
        self.assertNotIn("callback exploded", out)

    async def test_stt_connect_failure_logs_warning(self):
        stream = RealtimeTranscriptionStream(
            DriveSettings(realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                          realtime_stt_base_url="http://127.0.0.1:8123"),
            on_partial=_noop, on_final=_noop)
        with patch("partyline.desktop_drive_realtime_stt.websockets.connect",
                   side_effect=OSError("refused secret_host")), \
                self.assertLogs("partyline.desktop_drive_log", level="WARNING") as cm, \
                self.assertRaises(RealtimeSTTError):
            await stream.start()
        fail_out = "\n".join(cm.output)
        self.assertTrue("event=fail" in fail_out and "reason=connect" in fail_out
                        and "secret_host" not in fail_out)


class GateDecisionAndSupervisorLoggingTests(EngineTestCase):
    async def test_audio_bridge_logs_stream_hands_free_and_exceptions(self):
        secret = "scroll down right now secret_token_xyz"

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created"}))
            async for raw in ws:
                if json.loads(raw).get("final"):
                    await ws.send(json.dumps({"type": "transcription.done", "text": secret}))

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            self.hub.runtime.db.get_setting.return_value = DriveSettings(
                decision_model="local", realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}").model_dump_json()
            await self.session.start()
            self.session.task = asyncio.create_task(asyncio.Event().wait())
            submitted = asyncio.Event()

            async def fake_pause():
                self.session.task.cancel()

            async def fake_submit(**_kw):
                submitted.set()

            with patch.object(self.session, "pause", fake_pause), \
                    patch.object(self.session, "submit_hud", fake_submit), \
                    patch("partyline.desktop_drive_audio_stream.evaluate_addressed", return_value=True), \
                    self.assertLogs("partyline.desktop_drive_log", level="INFO") as cm:
                meta, data = decode_binary(packet(2, _tone(), session_id=self.session.id,
                                                  sample_rate=16000, channels=1, format="pcm16",
                                                  final=True, stream=True))
                await self.session.audio_chunk(meta, data)
                await asyncio.wait_for(submitted.wait(), timeout=2)
                await self.session.audio_stream.wait_hands_free()
                await self.session.audio_stream.close()
            self.session.task = None
        out = "\n".join(cm.output)
        for tok in ("event=stream_start", "event=on_final", "event=hands_free",
                    "addressed=true barge_in=true"):
            self.assertIn(tok, out)
        self.assertNotIn(secret, out)
        with patch("partyline.desktop_drive_audio_stream.evaluate_addressed",
                   side_effect=RuntimeError("boom secret_api_key_999")), \
                self.assertLogs("partyline.desktop_drive_log", level="WARNING") as err_cm:
            self.session.audio_stream._enqueue_hands_free(text="open tab")
            await self.session.audio_stream.wait_hands_free()
        err_out = "\n".join(err_cm.output)
        self.assertIn("WARNING:partyline.desktop_drive_log:desktop_drive_gate event=hands_free_error",
                      err_out)
        self.assertTrue("error_type=RuntimeError" in err_out and "secret_api_key_999" not in err_out)

    async def test_evaluate_addressed_and_step_logging(self):
        settings = DriveSettings(decision_model="openai:gpt-6-luna")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret-key"}):
            ok_json = {"answers": {"is_for_me": {"value": True, "confidence": 0.91}}}
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=ok_json))
            ) as client:
                with self.assertLogs("partyline.desktop_drive_log", level="INFO") as cm:
                    self.assertTrue(await evaluate_addressed(
                        client, settings, transcript="open a new tab", instruction_context=[],
                        awaiting_input=False, jpeg=b"jpeg"))
            out = "\n".join(cm.output)
            self.assertIn("desktop_drive_decision event=is_for_me model=openai:gpt-6-luna "
                          "addressed=true conf=0.91", out)
            self.assertFalse("open a new tab" in out or "sk-secret-key" in out)
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda _r: httpx.Response(503, text="secret backend failure"))) as client:
                with self.assertLogs("partyline.desktop_drive_log", level="WARNING") as cm:
                    self.assertTrue(await evaluate_addressed(
                        client, settings, transcript="scroll down", instruction_context=[],
                        awaiting_input=False, jpeg=b"jpeg"))
                    verdict = await evaluate_step(client, settings, instruction="click save", actions=[],
                                                  remaining=[], jpeg=b"jpeg", include_replan=True)
            self.assertFalse(verdict.step_done)
            err_out = "\n".join(cm.output)
            for tok in ("fallback=true error_type=DecisionError status_code=503",
                        "event=step model=openai:gpt-6-luna step_done=false replan=false"):
                self.assertIn(tok, err_out)
            for secret in ("scroll down", "click save", "secret backend failure"):
                self.assertNotIn(secret, err_out)

    async def test_local_realtime_logs_spawn_ready_and_errors(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_server.py"
            script.write_text(
                "import os, socket, threading\ns = socket.socket()\n"
                "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                "s.bind((os.environ['HOST'], int(os.environ['PORT'])))\ns.listen(5)\n"
                "threading.Event().wait(5)\n", encoding="utf-8")
            env_map = json.dumps({LOCAL_NEMOTRON_MODEL: [sys.executable, str(script)]})
            sup = LocalRealtimeSupervisor(idle_stop_s=0.1, startup_timeout_s=3.0, stop_grace_s=0.5)
            with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": env_map}), \
                    self.assertLogs("partyline.desktop_drive_log", level="INFO") as cm:
                lease = await sup.acquire(LOCAL_NEMOTRON_MODEL, f"http://127.0.0.1:{port}")
                sup2 = LocalRealtimeSupervisor()
                lease2 = await sup2.acquire(LOCAL_NEMOTRON_MODEL, f"http://127.0.0.1:{port}")
                await sup2.release(lease2)
                await sup.release(lease)
                await sup.close()
            for tok in ("event=spawn", "event=ready", "external=false", "external=true"):
                self.assertIn(tok, "\n".join(cm.output))
            with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": json.dumps(
                    {LOCAL_NEMOTRON_MODEL: ["/nonexistent/launcher/bin"]})}), \
                    self.assertLogs("partyline.desktop_drive_log", level="WARNING") as err_cm, \
                    self.assertRaises(RealtimeSTTError):
                await sup.acquire(LOCAL_NEMOTRON_MODEL, f"http://127.0.0.1:{port}")
            self.assertIn("desktop_drive_realtime event=error", "\n".join(err_cm.output))
            await sup.close()

    async def test_loop_logs_allowlisted_problem_categories_and_terminal_summary(self):
        from partyline.desktop_drive_subgoal import StepProblem, SubGoal, problem_code
        from partyline.desktop_drive_uia import resolve_uia

        self.assertEqual(problem_code(None), None)
        self.assertEqual(problem_code("Refused in a read-only sub-goal: type could change state."), "refused")
        self.assertEqual(problem_code(StepProblem("secret", code="truncated")), "truncated")
        self.assertEqual(problem_code("other"), "error")

        self.session.device["capabilities"] = ["drive_uia"]
        socket_obj = self.session.device["socket"]
        send = socket_obj.send_json

        async def send_json(message):
            await send(message)
            if message["type"] == "drive_uia_request":
                resolve_uia(self.session, {
                    "req_id": message["req_id"], "ok": True, "window": {"title": "App"},
                    "elements": [{"role": "Button", "name": "Save", "cx": 10, "cy": 10}]})

        socket_obj.send_json = send_json
        turns = iter([
            [ToolCall("click_element", {"name": "truncated_SECRET_LABEL"})],
            [ToolCall("done", {"text": "SECRET_DONE"})],
        ])

        async def plan(*_args, **_kw):
            for item in next(turns):
                yield item

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                self.assertLogs("partyline.desktop_drive_loop", level="INFO") as cm:
            result = await self.session.run(text="check", goal=SubGoal(controls=True, skip_step_eval=True))
        self.assertTrue(result.ok)
        joined = "\n".join(cm.output)
        self.assertIn("desktop drive turn=0 tools=['click_element'] actions=0 problem=no_match", joined)
        self.assertIn("desktop drive turn=1 tools=['done'] actions=0", joined)
        self.assertIn("desktop drive finished status=done turns=2 actions=0", joined)
        self.assertNotIn("SECRET_LABEL", joined)
        self.assertNotIn("truncated", joined)
        self.assertNotIn("SECRET_DONE", joined)

        # Negative helper ACK logs problem=error on the turn line.
        self.ack = False

        async def click_plan(*_args, **_kw):
            yield ToolCall("click", {"x": 5, "y": 5})

        with patch("partyline.desktop_drive_loop.stream_plan", click_plan), \
                self.assertLogs("partyline.desktop_drive_loop", level="INFO") as ack_cm:
            ack_res = await self.session.run(text="press the target button")
        self.assertEqual((ack_res.ok, ack_res.status), (False, "error"))
        ack_out = "\n".join(ack_cm.output)
        self.assertIn("desktop drive turn=0 tools=['click'] actions=0 problem=error", ack_out)
        self.assertIn("desktop drive finished status=error turns=1 actions=0", ack_out)

    async def test_loop_logs_privacy_safe_transport_and_unexpected_errors(self):
        @contextlib.asynccontextmanager
        async def no_lease(*_args, **_kw):
            yield

        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai-compatible:local",
            "planner_base_url": "https://secret.example.test/v1",
            "decision_model": "local",
        })
        with patch("partyline.desktop_drive_loop.supervisor_lease", no_lease):
            for exc in (
                httpx.ConnectError("SECRET_HOST_URL connection refused"),
                httpx.RemoteProtocolError("SECRET_PROTOCOL_DETAIL"),
            ):
                with self.subTest(exc=type(exc).__name__):
                    async def fail_transport(*_args, exc=exc, **_kw):
                        raise exc
                        yield  # pragma: no cover

                    with patch("partyline.desktop_drive_loop.stream_plan", fail_transport), \
                            self.assertLogs("partyline.desktop_drive_loop", level="WARNING") as cm:
                        res = await self.session.run(text="check")
                    self.assertEqual((res.ok, res.status), (False, "error"))
                    self.assertEqual(
                        res.summary,
                        f"Planner openai-compatible connection failed ({type(exc).__name__}).",
                    )
                    out = "\n".join(cm.output)
                    self.assertIn(f"desktop drive error type={type(exc).__name__} reason=transport", out)
                    self.assertNotIn("SECRET_", out)

            async def fail_unexpected(*_args, **_kw):
                raise RuntimeError("SECRET_RUNTIME_TEXT")
                yield  # pragma: no cover

            with patch("partyline.desktop_drive_loop.stream_plan", fail_unexpected), \
                    self.assertLogs("partyline.desktop_drive_loop", level="WARNING") as cm:
                res = await self.session.run(text="check")
            self.assertEqual((res.ok, res.status), (False, "error"))
            self.assertEqual(
                res.summary,
                "Could not complete the directive. Check the screen and planner settings.",
            )
            out = "\n".join(cm.output)
            self.assertIn("desktop drive error type=RuntimeError reason=unexpected", out)
            self.assertNotIn("SECRET_RUNTIME_TEXT", out)

            from partyline.desktop_drive_problems import PlannerStreamError

            async def fail_stream(*_args, **_kw):
                raise PlannerStreamError("SECRET_MODEL_PAYLOAD", reason="bad_sse_json")
                yield  # pragma: no cover

            with patch("partyline.desktop_drive_loop.stream_plan", fail_stream), \
                    self.assertLogs("partyline.desktop_drive_loop", level="WARNING") as cm:
                res = await self.session.run(text="check")
            self.assertEqual((res.ok, res.status), (False, "error"))
            out = "\n".join(cm.output)
            self.assertIn("desktop drive error type=PlannerStreamError reason=bad_sse_json", out)
            self.assertNotIn("SECRET_MODEL_PAYLOAD", out)

if __name__ == "__main__":  # pragma: no cover
    unittest.main()
