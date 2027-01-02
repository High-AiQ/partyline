"""No environment given to code a process controls carries a server-only secret."""

import ast
import asyncio
import contextlib
import subprocess
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from partyline import adapter_update, line_gates, line_worktree, review_install_sandbox
from partyline.adapters.briefing import child_env
from partyline.adapters.bundled.opencode import seen, v2
from partyline.db import Db
from partyline.secret_env import available_secret_envs, resolve_server_secret, scrub_server_secrets

SECRET = "PARTYLINE_SECRET_BROKER"
ENV = {SECRET: "hunter2", "PROVIDER_API_KEY": "kept", "PATH": "/usr/bin:/bin"}


def done(stdout=""):
    return subprocess.CompletedProcess(["tool"], 0, stdout, "")


class SecretEnvTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict("os.environ", ENV, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_scrubbed(self, env):
        self.assertIsNotNone(env, "the child would inherit the whole server environment")
        self.assertNotIn(SECRET, env)
        self.assertEqual(env["PROVIDER_API_KEY"], "kept")

    def test_scrub_drops_only_the_prefix_and_leaves_its_input_alone(self):
        source = dict(ENV, PARTYLINE_HOST="localhost")
        self.assertEqual(scrub_server_secrets(source),
                         {"PROVIDER_API_KEY": "kept", "PATH": ENV["PATH"], "PARTYLINE_HOST": "localhost"})
        self.assertIn(SECRET, source)

    def test_resolve_reads_prefixed_names_only_and_never_repeats_what_was_typed(self):
        self.assertEqual(resolve_server_secret(SECRET), "hunter2")
        self.assertIsNone(resolve_server_secret("PARTYLINE_SECRET_UNSET"))
        self.assertIsNone(resolve_server_secret(None))
        self.assertIsNone(resolve_server_secret(""))
        with self.assertRaises(HTTPException) as caught:
            resolve_server_secret("PROVIDER_API_KEY")
        self.assertEqual(caught.exception.status_code, 422)
        self.assertNotIn("PROVIDER_API_KEY", caught.exception.detail)
        self.assertEqual(available_secret_envs(), [SECRET])

    def test_an_attached_process_does_not_inherit_it(self):
        import os
        self.assert_scrubbed(child_env(os.environ, {"id": "a", "conv_id": "line", "name": "worker"}))

    def test_opencode_path_diagnostics_do_not_inherit_it(self):
        adapter = SimpleNamespace(att={"command": None, "cwd": "/tmp"}, spawn_env=lambda: {"EXTRA": "1"})
        with patch.object(v2.subprocess, "run", return_value=done("/tmp/store.db\n")) as run:
            v2.PartylineAdapter._resolve_path(adapter, "db")
            self.assert_scrubbed(run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["env"]["EXTRA"], "1")
            seen.store_path({"cwd": "/tmp"})
            self.assert_scrubbed(run.call_args.kwargs["env"])

    def test_an_adapter_update_does_not_inherit_it(self):
        with patch.object(adapter_update.subprocess, "run", return_value=done()) as run:
            adapter_update.default_runner(["tool", "update"])
        self.assert_scrubbed(run.call_args.kwargs["env"])

    def test_a_review_setup_command_cannot_print_it(self):
        import os
        command = ["/bin/sh", "-c", "echo secret=$PARTYLINE_SECRET_BROKER key=$PROVIDER_API_KEY"]
        result = review_install_sandbox.run_installer(command, cwd="/", env=dict(os.environ), timeout=30)
        self.assertEqual(result.stdout.strip(), "secret= key=kept")

    def test_a_line_gate_cannot_print_it(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db = Db(f"{directory.name}/test.db")
        self.addCleanup(db.close)
        fence = Mock(command_argv=lambda att, argv: argv, FenceUnavailable=RuntimeError)
        fence.features.enabled.return_value = True
        fence.backend_available.return_value = (True, "")
        scratch = {"path": directory.name, "sha": "abc"}
        with contextlib.ExitStack() as stack:
            for name, value in (("fence", fence), ("create_scratch_worktree", Mock(return_value=scratch)),
                                ("_gate_attachment", Mock(return_value={})), ("remove_scratch_path", Mock()),
                                ("scope_argv", lambda argv, hard: argv)):
                stack.enter_context(patch.object(line_gates, name, value))
            results = asyncio.run(line_gates.run_line_gates(
                SimpleNamespace(db=db), "line", "abc",
                {"commands": ["echo secret=$PARTYLINE_SECRET_BROKER key=$PROVIDER_API_KEY"],
                 "timeout_s": 30}))
        self.assertEqual(results[0]["tail"], "secret= key=kept")

    def test_a_checkout_hook_cannot_read_it(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        git = partial(line_worktree._git, cwd=directory.name)
        git("init", "-q", "-b", "main")
        git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
        hook = root / ".git/hooks/post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\necho "secret=$PARTYLINE_SECRET_BROKER" > "{root}/seen"\n')
        hook.chmod(0o755)
        self.assertEqual(git("checkout", "-q", "-b", "other").returncode, 0)
        self.assertEqual((root / "seen").read_text().strip(), "secret=")

    def test_every_git_call_of_the_server_names_its_environment(self):
        package = Path(line_worktree.__file__).parent
        bare = []
        for path in package.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.List)
                        and node.args[0].elts and isinstance(node.args[0].elts[0], ast.Constant)
                        and node.args[0].elts[0].value == "git"
                        and getattr(node.func, "attr", "") in ("run", "Popen", "check_output")
                        and not any(keyword.arg == "env" for keyword in node.keywords)):
                    bare.append(f"{path.relative_to(package)}:{node.lineno}")
        # task_gates is a command a developer runs; the server never does.
        self.assertEqual([item for item in bare if not item.startswith("task_gates.py")], [])


if __name__ == "__main__":
    unittest.main()
