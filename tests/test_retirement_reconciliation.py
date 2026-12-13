"""Normal retirement and forced previews agree on private commits and suite picks."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from partyline import git_fence
from partyline.retirement_git import inspect_git
from partyline.storage_git import state as storage_state
from partyline.worktree_lifecycle import _in_history, archive_worktree_if_safe, worktree_state
from tests.test_retirement_safety import SafetyFixture, _git


def git(cwd, *args):
    return _git(*args, cwd=cwd).stdout.strip()


def commit(cwd, name):
    Path(cwd, name).write_text(name + "\n")
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)
    return git(cwd, "rev-parse", "HEAD")


class RetirementReconciliationTest(SafetyFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        fence = patch.object(git_fence, "FENCE_ROOT", str(Path(self.directory.name, "fence")))
        fence.start()
        self.addCleanup(fence.stop)
        self.line = self.child()
        self.ident = self.line["id"]
        self.cwd = self.line["cwd"]
        self.branch = git(self.cwd, "branch", "--show-current")
        self.base = git(self.cwd, "rev-parse", "HEAD")

    def workspace(self, owner, path):
        self.db._exec("INSERT INTO task_workspaces VALUES(?,?,?,?,?)",
                      (self.ident, str(owner), str(path), self.branch, git(path, "rev-parse", "HEAD")))

    def mirror(self, path):
        base = git(path, "rev-parse", "HEAD")
        accepted = commit(path, "accepted")
        # Leave the real index and files at the private tip while host HEAD lags.
        ref = f"refs/heads/{self.branch}"
        git(path, "update-ref", ref, base, accepted)
        common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        store = git_fence._mirror_dir(common, self.ident)
        git_fence._write_mirror_text(store, ref, accepted + "\n")
        self.assertTrue(git(path, "status", "--porcelain"))
        return accepted

    def blocked(self, code):
        response = self.retire(self.ident)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual([b["code"] for b in response.json()["blockers"]], [code])
        self.assertTrue(os.path.isdir(self.cwd))

    def retires(self):
        self.assertEqual(worktree_state(self.db, self.line),
                         {"clean": True, "merged": True, "nested": []})
        response = self.retire(self.ident)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["worktree_removed"], response.text)
        self.assertIsNone(response.json()["worktree_snapshot"])
        self.assertFalse(git(self.repo, "for-each-ref", "refs/partyline/discarded"))
        self.assertFalse(os.path.exists(self.cwd))

    def test_fast_forward_with_stale_host_and_real_edits(self):
        accepted = self.mirror(self.cwd)
        git(self.repo, "cherry-pick", "--ff", accepted)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), accepted)
        state = self.preview(self.line).json()["lines"][0]["git"]
        self.assertEqual((state["head"], state["mirror_tip"]), (self.base, accepted))
        self.assertEqual(state["tracked"]["count"], 0)
        self.assertEqual(state["unmerged_commits"], [])
        file = Path(self.cwd, "accepted")
        file.write_text("working edit")
        self.blocked("uncommitted_changes")
        self.assertEqual(inspect_git(self.db, self.line)["tracked"], ["accepted"])
        git(self.cwd, "add", "accepted")
        file.write_text("accepted\n")  # only the index differs
        self.blocked("uncommitted_changes")
        self.assertEqual(inspect_git(self.db, self.line)["tracked"], ["accepted"])
        git(self.cwd, "add", "accepted")
        scratch = Path(self.cwd, "scratch")
        scratch.write_text("untracked")
        self.blocked("uncommitted_changes")
        self.assertEqual(inspect_git(self.db, self.line)["untracked"], ["scratch"])
        scratch.unlink()
        self.retires()

    def test_mirror_only_head_retires_without_either_kind_of_snapshot(self):
        accepted = self.mirror(self.cwd)
        git(self.repo, "cherry-pick", "--ff", accepted)
        git(self.repo, "update-ref", "-d", f"refs/heads/{self.branch}")
        with patch("partyline.worktree_storage.SNAPSHOT_CAP", 1):
            self.retires()

    def test_real_mirror_edits_use_the_private_commit_for_recovery(self):
        accepted = self.mirror(self.cwd)
        git(self.repo, "cherry-pick", "--ff", accepted)
        self.assertFalse(storage_state(self.repo, self.cwd, self.ident)["files"])
        path = Path(self.cwd, "accepted")
        path.write_text("staged")
        git(self.cwd, "add", "accepted")
        path.write_text("accepted\n")
        self.assertTrue(storage_state(self.repo, self.cwd, self.ident)["files"])
        response = self.retire(self.ident, headers=self.human)
        self.assertEqual(response.status_code, 200, response.text)
        saved = Path(response.json()["worktree_snapshot"])
        self.assertEqual(json.loads((saved / "manifest.json").read_text())["head"], accepted)
        self.assertIn("-accepted", (saved / "index.patch").read_text())
        self.assertIn("+staged", (saved / "index.patch").read_text())

    def switched(self, *, host_branch):
        git(self.cwd, "commit", "--allow-empty", "-qm", "private change")
        private = git(self.cwd, "rev-parse", "HEAD")
        git(self.cwd, "update-ref", f"refs/heads/{self.branch}", self.base)
        ref = "refs/heads/integration/other"
        if host_branch:
            git(self.repo, "update-ref", ref, self.base)
        git(self.cwd, "symbolic-ref", "HEAD", ref)
        store = git_fence._mirror_dir(str(Path(self.repo, ".git")), self.ident)
        git_fence._write_mirror_text(store, ref, private + "\n")
        self.assertTrue(worktree_state(self.db, self.line)["clean"])
        self.blocked("unmerged_commits")
        response = self.retire(self.ident, discard=True)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("unmerged_commits", response.text)

    def test_switched_line_with_stale_host_still_checks_the_checked_out_mirror(self):
        self.switched(host_branch=True)

    def test_undelivered_suite_branch_with_no_host_tip_blocks_discard(self):
        self.workspace(self.repo, self.cwd)
        self.switched(host_branch=False)

    def test_unresolved_symbolic_head_cannot_use_registered_branch_as_proof(self):
        self.workspace(self.repo, self.cwd)
        git(self.cwd, "symbolic-ref", "HEAD", "refs/heads/unknown")
        self.blocked("unmerged_commits")

    def test_private_tip_picked_with_only_a_new_committer_date(self):
        self.workspace(self.repo, self.cwd)
        with patch.dict(os.environ, GIT_COMMITTER_DATE="2001-01-01T00:00:00Z"):
            accepted = self.mirror(self.cwd)
        with patch.dict(os.environ, GIT_COMMITTER_DATE="2001-01-02T00:00:00Z"):
            git(self.repo, "cherry-pick", accepted)
        self.assertNotEqual(git(self.repo, "rev-parse", "HEAD"), accepted)
        state = inspect_git(self.db, self.line)
        self.assertEqual(state["unmerged_commits"], [])
        self.assertEqual(state["tracked"], [])
        self.retires()

    def test_non_commit_mirror_is_unsafe(self):
        tree = git(self.cwd, "rev-parse", "HEAD^{tree}")
        common = git(self.cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        store = git_fence._mirror_dir(common, self.ident)
        git_fence._write_mirror_text(store, f"refs/heads/{self.branch}", tree + "\n")
        state = worktree_state(self.db, self.line)
        self.assertFalse(state["clean"])
        self.assertFalse(state["merged"])
        self.assertEqual(self.preview(self.line).status_code, 409)

    def nested_workspace(self):
        self.workspace(self.repo, self.cwd)
        owner = Path(self.directory.name, "other")
        owner.mkdir()
        git(owner, "init", "-q", "-b", "main")
        git(owner, "commit", "--allow-empty", "-qm", "initial")
        nested = Path(self.cwd, "other")
        git(owner, "worktree", "add", "-qb", self.branch, str(nested))
        with open(Path(self.repo, ".git", "info", "exclude"), "a") as stream:
            stream.write("\nother/\n")
        self.workspace(owner, nested)
        return owner, nested

    def test_mirror_only_nested_branch_removed_before_automatic_cleanup(self):
        owner, nested = self.nested_workspace()
        accepted = self.mirror(nested)
        git(owner, "cherry-pick", "--ff", accepted)
        git(owner, "update-ref", "-d", f"refs/heads/{self.branch}")
        self.assertEqual(archive_worktree_if_safe(self.db, self.ident), (True, None))
        self.assertFalse(nested.exists())
        self.assertEqual(git(owner, "rev-parse", "main"), accepted)

    def test_registered_root_and_nested_workspaces_each_use_their_own_mirror(self):
        owner, nested = self.nested_workspace()
        for repo, path in ((self.repo, self.cwd), (owner, nested)):
            git(repo, "cherry-pick", "--ff", self.mirror(path))
        Path(nested, "accepted").write_text("unfinished")
        self.assertFalse(worktree_state(self.db, self.line)["clean"])
        Path(nested, "accepted").write_text("accepted\n")
        self.retires()

    def pick(self, mapped):
        if mapped:
            self.workspace(self.repo, self.cwd)
        first = commit(self.cwd, "first")
        accepted = commit(self.cwd, "second")
        commit(self.repo, "independent")
        git(self.repo, "cherry-pick", first, accepted)
        integrated = git(self.repo, "rev-parse", "HEAD")
        self.assertNotEqual(integrated, accepted)
        if mapped:
            self.db._exec("INSERT INTO task_integrations VALUES(?,?,?,?,?,?)",
                          (self.ident, self.repo, accepted, integrated, "suite", 1))
        self.assertEqual(inspect_git(self.db, self.line)["unmerged_commits"], [])
        self.assertTrue(worktree_state(self.db, self.line)["merged"])

    def test_all_patches_present_without_delivery_record(self):
        self.pick(False)
        self.retires()

    def test_all_patches_present_with_delivery_record(self):
        self.pick(True)
        self.retires()

    def test_extra_commit_refuses_even_if_delivery_claims_it_was_integrated(self):
        self.pick(True)
        extra = commit(self.cwd, "extra")
        self.blocked("unmerged_commits")
        self.db._exec("UPDATE task_integrations SET accepted_sha=?", (extra,))
        self.blocked("unmerged_commits")
        self.assertIn(extra + " extra", inspect_git(self.db, self.line)["unmerged_commits"])

    def test_cherry_skips_merge_commits_with_unique_resolutions(self):
        self.pick(False)
        git(self.cwd, "merge", "--no-commit", "--no-ff", "main")
        extra = commit(self.cwd, "resolution")
        self.assertNotIn(extra, git(self.cwd, "cherry", "main", "HEAD"))
        self.blocked("unmerged_commits")


class HistoryTest(unittest.TestCase):
    def test_ancestry_success_and_error_both_skip_cherry(self):
        for code, expected in ((0, True), (1, False)):
            with self.subTest(code=code), patch("partyline.worktree_lifecycle._git") as run:
                run.return_value = subprocess.CompletedProcess([], code, "")
                self.assertEqual(_in_history(".", "HEAD", ["main"], reconcile=True), expected)
                run.assert_called_once()

    def test_cherry_failure_partial_result_and_unmatched_commits_cannot_prove_a_merge(self):
        for code, output in ((1, "- a\n- b"), (0, ""), (0, "- a"), (0, "+ a\n- b")):
            with self.subTest(output=output), patch("partyline.worktree_lifecycle._git") as run:
                run.side_effect = [subprocess.CompletedProcess([], 0, "a\nb\n"),
                                   subprocess.CompletedProcess([], code, output)]
                self.assertFalse(_in_history(".", "HEAD", ["main"], reconcile=True))
