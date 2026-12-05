"""Root disposal is explicit, preview-bound, recoverable and failure-safe."""

import json
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from partyline import auth_store
from partyline.retirement_evidence import unpack
from partyline.retirement_git import inspect_git
from tests import test_retirement as base

_git = base._git


class ForcedRetirementTest(unittest.TestCase):
    setUp = base.RetirementTest.setUp
    child = base.RetirementTest.child
    dirty = base.RetirementTest.dirty
    unmerged = base.RetirementTest.unmerged
    retire = base.RetirementTest.retire

    def preview(self, child, headers=None, recursive=False):
        return self.client.get(
            f"/api/conversations/{child['id']}/retirement-preview",
            params={"include_children": str(recursive).lower()}, headers=headers or self.captain)

    def force(self, child, headers=None, **flags):
        response = self.preview(child, headers, flags.get("include_children", False))
        self.assertEqual(response.status_code, 200, response.text)
        return self.retire(child["id"], headers=headers, force_discard=True,
                           preview_token=response.json()["preview_token"], **flags)

    def test_snapshot_restores_tracked_untracked_and_superseded_history(self):
        child = self.child()
        self.dirty(child["cwd"], "tracked")
        _git("add", "tracked", cwd=child["cwd"])
        _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "superseded",
             cwd=child["cwd"])
        tip = _git("rev-parse", "HEAD", cwd=child["cwd"]).stdout.strip()
        self.dirty(child["cwd"], "new")
        with open(os.path.join(child["cwd"], "tracked"), "w") as stream:
            stream.write("updated")
        response = self.force(child)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(os.path.exists(child["cwd"]))
        refs = response.json()["recovery_refs"][child["id"]]
        self.assertEqual(next(v for k, v in refs.items() if k.endswith("/branch")), tip)
        snapshot = next(v for k, v in refs.items() if k.endswith("/snapshot"))
        # Retirement is machine bookkeeping: its recovery refs stay in the repository.
        kept = _git("for-each-ref", "--format=%(refname)", "refs/partyline/discarded",
                    cwd=self.repo).stdout.split()
        self.assertEqual(set(kept), set(refs))
        self.assertEqual(_git("show", f"{snapshot}:tracked", cwd=self.repo).stdout, "updated")
        self.assertEqual(_git("show", f"{snapshot}:new", cwd=self.repo).stdout, "wip")
        branches = _git("branch", "--list", f"line/{child['name']}", cwd=self.repo).stdout
        self.assertFalse(branches.strip())
        audit = self.db._exec("SELECT * FROM retirement_audit").fetchone()
        self.assertEqual(audit["decision"], "completed")
        self.assertEqual(json.loads(audit["principal"])["attachment_id"], "root-lead")
        self.assertTrue(audit["evidence"].startswith("zlib:"))  # megabytes on a real line
        self.assertIn("tracked", json.dumps(unpack(audit["evidence"])))
        self.assertIn(tip, audit["recovery"])

    def test_explicit_flag_and_token_required(self):
        child = self.child()
        self.unmerged(child["cwd"])
        self.assertEqual(self.retire(child["id"]).status_code, 409)
        response = self.retire(child["id"], force_discard=True)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(os.path.isdir(child["cwd"]))

    def test_unchanged_previews_intentionally_reuse_the_same_token(self):
        child = self.child()
        first = self.preview(child).json()
        second = self.preview(child).json()
        self.assertEqual(first["preview_token"], second["preview_token"])
        self.assertEqual(first["lines"], second["lines"])

    def test_same_path_new_bytes_make_preview_stale(self):
        child = self.child()
        self.dirty(child["cwd"])
        token = self.preview(child).json()["preview_token"]
        with open(os.path.join(child["cwd"], "scratch.txt"), "w") as stream:
            stream.write("new")
        response = self.retire(child["id"], force_discard=True, preview_token=token)
        self.assertEqual(response.status_code, 409)
        self.assertIn("stale", response.text)
        self.assertTrue(os.path.isdir(child["cwd"]))

    def test_token_is_bound_to_principal(self):
        child = self.child()
        token = self.preview(child).json()["preview_token"]
        response = self.retire(child["id"], headers=self.human, force_discard=True, preview_token=token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.force(child, headers=self.human).status_code, 200)

    def test_non_root_captain_has_no_override(self):
        child = self.child()
        grand = self.child("grand", child["id"])
        self.db.add_attachment("mid-captain", child["id"], "mid", "fake", ["fake"], child["cwd"])
        self.db._exec("UPDATE attachments SET is_lead=1,status='running' WHERE id='mid-captain'")
        headers = {"Authorization": "Bearer " + auth_store.ensure_api_token(self.db, "mid-captain")}
        preview = self.preview(grand, headers)
        self.assertEqual(preview.status_code, 200)
        self.assertFalse(preview.json()["force_allowed"])
        self.assertEqual(self.force(grand, headers=headers).status_code, 403)

    def test_self_and_cross_tree_are_denied(self):
        self.db.create_conversation("outside", "Outside", captain_mode="orchestrator")
        for target in ("root", "outside"):
            self.assertEqual(self.retire(target, force_discard=True).status_code, 403)
            self.assertEqual(self.preview({"id": target}).status_code, 403)

    def test_worker_cannot_preview_or_force(self):
        child = self.child()
        self.db._exec("UPDATE attachments SET is_lead=0 WHERE id='root-lead'")
        self.assertEqual(self.preview(child).status_code, 403)
        self.assertEqual(self.retire(child["id"], force_discard=True).status_code, 403)

    def test_goal_and_recursion_require_explicit_flags(self):
        child = self.child()
        self.child("grand", child["id"])
        self.assertEqual(self.force(child).status_code, 409)
        self.db._exec("UPDATE conversations SET goal='save' WHERE id=?", (child["id"],))
        self.assertEqual(self.force(child, include_children=True).status_code, 409)
        self.assertEqual(self.db.get_conversation(child["id"])["goal"], "save")
        self.assertEqual(self.force(child, include_children=True, clear_goal=True).status_code, 200)

    def test_recursive_retirement_recovers_shared_repository_once(self):
        child = self.child()
        self.child("grand", child["id"])
        from partyline.worktree_recovery import registrations as real_registrations

        registrations = []

        def count_registrations(root):
            registrations.append(root)
            return real_registrations(root)

        with patch("partyline.worktree_recovery.registrations",
                   side_effect=count_registrations):
            response = self.force(child, include_children=True)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(registrations, [self.repo])

    def test_snapshot_failure_leaves_whole_tree_intact(self):
        child = self.child()
        grand = self.child("grand", child["id"])
        with patch("partyline.retirement_force.snapshot", side_effect=HTTPException(409, "snapshot failed")):
            response = self.force(child, include_children=True)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["archived_ids"], [])
        self.assertIn(f"line {grand['id']} during recovery-ref capture", response.json()["detail"])
        for line in (child, grand):
            self.assertTrue(os.path.isdir(line["cwd"]))
            self.assertFalse(self.db.get_conversation(line["id"])["archived_at"])
        self.assertEqual(self.db._exec("SELECT decision FROM retirement_audit").fetchone()[0], "failed")

    def test_recursive_cleanup_stops_on_first_failure(self):
        child = self.child()
        grand = self.child("grand", child["id"])
        with patch("partyline.retirement_force._remove", side_effect=HTTPException(409, "remove failed")):
            response = self.force(child, include_children=True)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["pending_ids"], [grand["id"], child["id"]])
        self.assertTrue(os.path.isdir(child["cwd"]))
        self.assertTrue(os.path.isdir(grand["cwd"]))

    def test_archive_failure_names_step_without_leaking_arbitrary_exception_text(self):
        child = self.child()
        with patch("partyline.retirement_force.archive_line",
                   side_effect=RuntimeError("token=must-not-leak")):
            response = self.force(child)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn(f"line {child['id']} during archive: RuntimeError", response.json()["detail"])
        self.assertNotIn("must-not-leak", response.text)

    def test_ignored_files_are_listed_but_not_snapshotted(self):
        child = self.child()
        with open(os.path.join(child["cwd"], ".gitignore"), "w") as stream:
            stream.write("ignored\n")
        self.dirty(child["cwd"], "ignored")
        evidence = self.preview(child).json()["lines"][0]["git"]
        self.assertEqual(evidence["ignored"]["paths"], ["ignored"])
        response = self.force(child)
        self.assertEqual(response.status_code, 200, response.text)
        refs = response.json()["recovery_refs"][child["id"]]
        snapshot = next(v for k, v in refs.items() if k.endswith("/snapshot"))
        paths = _git("ls-tree", "--name-only", snapshot, cwd=self.repo).stdout
        self.assertNotIn("ignored", paths)
        evidence = unpack(self.db._exec("SELECT evidence FROM retirement_audit").fetchone()[0])
        self.assertIn("ignored", evidence["plan"]["lines"][0]["git"]["ignored"])

    def test_preview_limits_files_and_bytes(self):
        child = self.child()
        self.dirty(child["cwd"])
        for limit in ("MAX_FILES", "MAX_BYTES"):
            with patch(f"partyline.retirement_git.{limit}", 0):
                response = self.preview(child)
            self.assertEqual(response.status_code, 409)
            self.assertIn("limit", response.text)
        self.assertTrue(os.path.isdir(child["cwd"]))

    def test_git_unknown_refuses_instead_of_treating_as_clean(self):
        import errno

        child = self.child()
        with patch("partyline.retirement_git._git",
                   side_effect=OSError(errno.EROFS, "Read-only file system")):
            response = self.preview(child)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("cannot inspect retirement Git state", response.json()["detail"])
        self.assertIn("Read-only file system", response.json()["detail"])

    def test_retirement_audit_is_readable_in_scope(self):
        child = self.child()
        self.assertEqual(self.force(child).status_code, 200)
        response = self.client.get(f"/api/conversations/{child['id']}/retirement-audit", headers=self.captain)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["decision"], "completed")
        self.assertEqual(response.json()[0]["evidence"]["plan"]["target"], child["id"])

    def test_rows_written_before_compression_are_packed_once_and_read_back_whole(self):
        from partyline import retirement_evidence

        old = {"force_discard": True, "plan": {"target": "gone", "lines": [
            {"git": {"ignored": [f"node_modules/pkg-{index}/index.js" for index in range(2000)]}}]}}
        for ident in ("old-1", "old-2"):
            self.db._exec("INSERT INTO retirement_audit VALUES(?,?,?,?,?,?,?,?)", (
                ident, "{}", "gone", "completed", json.dumps(old), "{}", None, 1.0))
        raw = len(json.dumps(old))
        with self.assertLogs("partyline.retirement_evidence", "WARNING"):
            self.assertEqual(retirement_evidence.pack_stored(self.db), 2)
        stored = [row[0] for row in self.db._exec("SELECT evidence FROM retirement_audit").fetchall()]
        self.assertTrue(all(len(text) < raw / 5 for text in stored))
        self.assertEqual([unpack(text) for text in stored], [old, old])
        self.assertEqual(unpack(json.dumps(old)), old)  # a row not yet packed reads the same
        with self.assertNoLogs("partyline.retirement_evidence", "WARNING"):
            self.assertEqual(retirement_evidence.pack_stored(self.db), 0)  # nothing left to do

    def test_packing_hands_the_freed_pages_back_when_they_are_worth_a_rewrite(self):
        from partyline import retirement_evidence

        filler = json.dumps({"plan": {"files": ["x" * 200 + str(index) for index in range(3000)]}})
        self.db._exec("INSERT INTO retirement_audit VALUES(?,?,?,?,?,?,?,?)", (
            "big", "{}", "gone", "completed", filler, "{}", None, 1.0))
        before = os.path.getsize(self.db.path) + os.path.getsize(self.db.path + "-wal")
        with patch.object(retirement_evidence, "VACUUM_FREE_BYTES", 4096), \
                self.assertLogs("partyline.retirement_evidence", "WARNING"):
            retirement_evidence.pack_stored(self.db)
        self.assertEqual(self.db._exec("PRAGMA freelist_count").fetchone()[0], 0)
        self.db._exec("PRAGMA wal_checkpoint(TRUNCATE)")
        self.assertLess(os.path.getsize(self.db.path), before)
        self.assertEqual(unpack(self.db._exec(
            "SELECT evidence FROM retirement_audit WHERE id='big'").fetchone()[0]), json.loads(filler))

    def test_root_authority_is_rechecked_after_preview(self):
        child = self.child()
        token = self.preview(child).json()["preview_token"]
        self.db.create_conversation("new-root", "New root", captain_mode="orchestrator")
        self.db._exec("UPDATE conversations SET parent_id='new-root' WHERE id='root'")
        response = self.retire(child["id"], force_discard=True, preview_token=token)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(os.path.isdir(child["cwd"]))

    def test_sibling_is_denied_to_non_root_captain(self):
        child = self.child()
        sibling = self.child("sibling")
        self.db.add_attachment("mid", child["id"], "mid", "fake", ["fake"], child["cwd"])
        self.db._exec("UPDATE attachments SET is_lead=1,status='running' WHERE id='mid'")
        headers = {"Authorization": "Bearer " + auth_store.ensure_api_token(self.db, "mid")}
        self.assertEqual(self.retire(sibling["id"], headers=headers, force_discard=True).status_code, 403)

    def test_subtree_change_invalidates_token(self):
        child = self.child()
        token = self.preview(child, recursive=True).json()["preview_token"]
        grand = self.child("grand", child["id"])
        response = self.retire(child["id"], force_discard=True, include_children=True, preview_token=token)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(os.path.isdir(grand["cwd"]))

    def test_recursive_order_and_late_failure_preserve_parent(self):
        from partyline.retirement_force import _remove

        child = self.child()
        grand = self.child("grand", child["id"])
        calls = []

        def remove(state):
            calls.append(state["cwd"])
            if state["cwd"] == child["cwd"]:
                raise HTTPException(409, "parent failed")
            return _remove(state)

        with patch("partyline.retirement_force._remove", side_effect=remove):
            response = self.force(child, include_children=True)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(calls, [grand["cwd"], child["cwd"]])
        self.assertEqual(response.json()["archived_ids"], [grand["id"]])
        self.assertFalse(os.path.exists(grand["cwd"]))
        self.assertTrue(os.path.isdir(child["cwd"]))

    def test_snapshot_time_changes_are_refused_before_cleanup(self):
        from partyline.retirement_force import snapshot

        child = self.child()

        def changed(state, audit_id):
            refs = snapshot(state, audit_id)
            self.dirty(child["cwd"])
            return refs

        with patch("partyline.retirement_force.snapshot", side_effect=changed):
            response = self.force(child)
        self.assertEqual(response.status_code, 409)
        self.assertIn("changed during snapshot", response.text)
        self.assertTrue(os.path.isdir(child["cwd"]))

    def test_ignored_and_path_lists_are_bounded(self):
        child = self.child()
        for i in range(4):
            self.dirty(child["cwd"], f"file{i}")
        with patch("partyline.retirement_preview.DISPLAY", 2):
            state = self.preview(child).json()["lines"][0]["git"]["untracked"]
        self.assertEqual(state["count"], 4)
        self.assertTrue(state["truncated"])
        self.assertEqual(len(state["paths"]), 2)

    def test_large_files_use_metadata_and_symlinks_use_link_text(self):
        from partyline.retirement_git import file_evidence

        child = self.child()
        self.dirty(child["cwd"])
        os.symlink("scratch.txt", os.path.join(child["cwd"], "link"))
        with patch("partyline.retirement_git.HASH_BYTES", 1):
            rows, size = file_evidence(child["cwd"], ["scratch.txt", "link", "deleted"])
        self.assertEqual(rows[0], ["deleted", "deleted"])
        self.assertEqual(rows[1][-1], "scratch.txt")
        self.assertEqual(len(rows[2]), 6)
        self.assertGreater(size, 0)

    def test_dirty_auxiliary_assets_survive_retirement_and_sweep(self):
        from partyline.review_worktrees import sweep_review_worktrees
        from partyline.scratch_worktrees import sweep_scratch_worktrees

        child = self.child()
        sha = _git("rev-parse", "HEAD", cwd=self.repo).stdout.strip()
        paths = []
        for folder, table in ((".review", "review_worktrees"), (".scratch", "scratch_worktrees")):
            path = os.path.join(self.repo, folder, sha)
            _git("worktree", "add", "--detach", path, sha, cwd=self.repo)
            self.db._exec(f"INSERT INTO {table}(path,conv_id,sha,created_at) VALUES(?,?,?,0)",
                          (path, child["id"], sha))
            self.dirty(path)
            paths.append(path)
        response = self.force(child)
        self.assertEqual(response.status_code, 200, response.text)
        sweep_review_worktrees(self.db, self.repo)
        sweep_scratch_worktrees(self.db, self.repo)
        for path in paths:
            self.assertTrue(os.path.isfile(os.path.join(path, "scratch.txt")))

    def test_live_process_needs_flag_and_unconfirmed_stop_preserves_worktree(self):
        child = self.child()
        self.db.add_attachment("worker", child["id"], "worker", "fake", ["fake"], child["cwd"], "owner")
        self.db.set_attachment_status("worker", "running", "owner")
        self.assertEqual(self.force(child).status_code, 409)
        with patch("partyline.line_process_routes.DETACH_CONFIRM_TIMEOUT", 0):
            response = self.force(child, stop_processes=True)
        self.assertEqual(response.status_code, 409)
        self.assertIn("unconfirmed", response.text)
        self.assertTrue(os.path.isdir(child["cwd"]))
        self.assertFalse(self.db.get_conversation(child["id"])["archived_at"])

    def test_root_can_explicitly_stop_mid_turn_process(self):
        child = self.child()
        self.db.add_attachment("worker", child["id"], "worker", "fake", ["fake"], child["cwd"], "owner")
        self.db.set_attachment_status("worker", "running", "owner")

        class Adapter:
            att = {"runtime_owner": "owner"}

            async def stop(adapter_self):
                self.db.set_attachment_status("worker", "detached", "owner")

        self.runtime.live["worker"] = Adapter()
        self.runtime.presence = type("Presence", (), {"is_working": lambda _self, _id: True})()
        response = self.force(child, stop_processes=True)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("worker", response.json()["stopped"])

    def test_changes_during_stop_keep_goal_and_files(self):
        child = self.child()
        self.db._exec("UPDATE conversations SET goal='save' WHERE id=?", (child["id"],))
        self.db.add_attachment("worker", child["id"], "worker", "fake", ["fake"], child["cwd"], "owner")
        self.db.set_attachment_status("worker", "running", "owner")

        class Adapter:
            att = {"runtime_owner": "owner"}

            async def stop(adapter_self):
                self.dirty(child["cwd"])
                self.db.set_attachment_status("worker", "detached", "owner")

        self.runtime.live["worker"] = Adapter()
        response = self.force(child, stop_processes=True, clear_goal=True)
        self.assertEqual(response.status_code, 409)
        self.assertIn("changed after process stop", response.text)
        self.assertEqual(self.db.get_conversation(child["id"])["goal"], "save")
        self.assertTrue(os.path.isfile(os.path.join(child["cwd"], "scratch.txt")))

    def test_snapshot_failure_from_git_does_not_touch_real_index(self):
        import subprocess
        from partyline.retirement_git import snapshot

        child = self.child()
        self.dirty(child["cwd"])
        _git("add", "scratch.txt", cwd=child["cwd"])
        before = _git("ls-files", "--stage", cwd=child["cwd"]).stdout
        state = inspect_git(self.db, child)
        stderr = "fatal: https://user:password@example.test/repo token=secret"
        with patch("partyline.retirement_git.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 1, "", stderr)):
            with self.assertRaises(HTTPException) as caught:
                snapshot(state, "failed")
        self.assertIn("snapshot failed", caught.exception.detail)
        self.assertIn("https://[redacted]@example.test/repo", caught.exception.detail)
        self.assertNotIn("password", caught.exception.detail)
        self.assertNotIn("secret", caught.exception.detail)
        self.assertEqual(_git("ls-files", "--stage", cwd=child["cwd"]).stdout, before)

    def test_mirror_only_tip_is_reported_and_preserved(self):
        child = self.child()
        self.unmerged(child["cwd"])
        mirror = _git("rev-parse", "HEAD", cwd=child["cwd"]).stdout.strip()
        _git("reset", "--hard", "HEAD~", cwd=child["cwd"])
        with patch("partyline.retirement_git.mirror_branch_ref", return_value=mirror):
            response = self.preview(child)
            self.assertEqual(response.json()["lines"][0]["git"]["mirror_tip"], mirror)
            response = self.force(child)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(any(k.endswith("/mirror") and v == mirror
                            for k, v in response.json()["recovery_refs"][child["id"]].items()))

    def test_snapshot_is_unchanged_when_index_differs_from_working_files(self):
        child = self.child()
        self.dirty(child["cwd"])
        _git("add", "scratch.txt", cwd=child["cwd"])
        with open(os.path.join(child["cwd"], "scratch.txt"), "w") as stream:
            stream.write("latest")
        from partyline.retirement_git import snapshot

        before = _git("ls-files", "--stage", cwd=child["cwd"]).stdout
        refs = snapshot(inspect_git(self.db, child), "private-index-test")
        self.assertEqual(_git("ls-files", "--stage", cwd=child["cwd"]).stdout, before)
        sha = next(v for k, v in refs.items() if k.endswith("/snapshot"))
        self.assertEqual(_git("show", f"{sha}:scratch.txt", cwd=self.repo).stdout, "latest")
