"""Git LFS object storage is shared across fenced worktrees as one writable mount."""

import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from partyline import fence, git_fence, git_fence_lfs, git_fence_root
from tests.test_fence import (BWRAP_SKIP_REASON, FakeAdapter, _att, _git, _identity,
                              _isolate_home, _worktree_fixture)

LFS = shutil.which("git-lfs")
ATTRIBUTES = "*.bin filter=lfs diff=lfs merge=lfs -text\n"


def _real_directory(path):
    return os.path.isdir(path) and not os.path.islink(path)


class LfsBindTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fix = _worktree_fixture(self.directory.name)
        self.wt = self.fix["line_wt"]
        self.common = git_fence.common_gitdir(git_fence._worktree_gitdir(self.wt))
        self.root = os.path.join(self.directory.name, "fence-root")
        patcher = patch.object(git_fence, "FENCE_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def binds(self):
        return git_fence.git_binds(self.wt, "conv-lfs")

    def lfs_entries(self):
        return [bind for bind in self.binds() if bind[1] == os.path.join(self.common, "lfs")]

    def test_plain_repository_gets_no_lfs_bind_and_no_directory(self):
        self.assertEqual(self.lfs_entries(), [])
        self.assertFalse(os.path.lexists(os.path.join(self.common, "lfs")))

    def test_attributes_mark_lfs_and_create_the_host_and_mirror_directories(self):
        with open(os.path.join(self.wt, ".gitattributes"), "w") as file:
            file.write(ATTRIBUTES)
        real = os.path.join(self.common, "lfs")
        self.assertEqual(self.lfs_entries(), [(real, real, False)])
        self.assertTrue(_real_directory(real))
        mirror = git_fence._mirror_dir(self.common, "conv-lfs")
        self.assertTrue(_real_directory(os.path.join(mirror, "lfs")))

    def test_only_real_declarations_mark_lfs(self):
        attributes = os.path.join(self.wt, ".gitattributes")
        config = os.path.join(self.common, "config")
        with open(config, "a") as file:
            file.write('# [filter "lfs"] is only a comment\n[filter "lfs-alternative"]\n\tclean = cat\n')
        for text in ("# *.bin filter=lfs diff=lfs\n", "*.bin filter=lfs-alternative\n",
                     "*.bin myfilter=lfs\n", "filter=lfs\n"):
            with open(attributes, "w") as file:
                file.write(text)
            self.assertEqual(self.lfs_entries(), [], text)
        self.assertFalse(os.path.lexists(os.path.join(self.common, "lfs")))
        with open(attributes, "w") as file:
            file.write("*.bin diff=lfs filter=lfs -text\n")
        self.assertEqual(len(self.lfs_entries()), 1)

    def test_repository_config_marks_lfs(self):
        with open(os.path.join(self.common, "config"), "a") as file:
            file.write('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n')
        self.assertEqual(len(self.lfs_entries()), 1)

    def test_existing_store_is_one_mount_over_the_mirror_and_exposes_nothing_else(self):
        os.makedirs(os.path.join(self.common, "lfs", "objects"))
        os.makedirs(os.path.join(self.common, "lfs", "tmp"))
        binds = self.binds()
        order = [dst for _src, dst, _ro in binds]
        lfs = os.path.join(self.common, "lfs")
        # One mount keeps tmp/ and objects/ on one filesystem for git-lfs's rename().
        self.assertEqual([dst for dst in order if dst.startswith(lfs)], [lfs])
        self.assertLess(order.index(self.common), order.index(lfs))
        for name in ("config", "hooks", "worktrees"):
            self.assertIn((os.path.join(self.common, name),) * 2 + (True,), binds)
        for _src, dst, _ro in binds:
            self.assertFalse(dst.startswith(lfs + os.sep), dst)

    def private_blob(self, data):
        mirror = git_fence._mirror_dir(self.common, "conv-lfs")
        oid = hashlib.sha256(data).hexdigest()
        path = os.path.join(mirror, "lfs", "objects", oid[:2], oid[2:4], oid)
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as file:
            file.write(data)
        return path, os.path.join(self.common, "lfs", "objects", oid[:2], oid[2:4], oid)

    def test_pre_share_private_objects_reach_the_real_store_before_the_overlay(self):
        with open(os.path.join(self.wt, ".gitattributes"), "w") as file:
            file.write(ATTRIBUTES)
        private, real = self.private_blob(b"unpushed before the upgrade")
        self.assertEqual(len(self.lfs_entries()), 1)
        with open(real, "rb") as file:
            self.assertEqual(file.read(), b"unpushed before the upgrade")
        self.assertTrue(os.path.exists(private))  # an older process may still use it; cleanup frees it

    def test_unchanged_private_store_is_not_checksummed_again(self):
        from partyline import storage_lfs_rescue
        with open(os.path.join(self.wt, ".gitattributes"), "w") as file:
            file.write(ATTRIBUTES)
        self.private_blob(b"checked once")
        self.assertEqual(len(self.lfs_entries()), 1)
        with patch.object(storage_lfs_rescue, "_digest", side_effect=AssertionError("rehashed")):
            self.assertEqual(len(self.lfs_entries()), 1)

    def test_unmergeable_private_store_stays_private_and_intact(self):
        with open(os.path.join(self.wt, ".gitattributes"), "w") as file:
            file.write(ATTRIBUTES)
        private, real = self.private_blob(b"conflicting")
        os.makedirs(os.path.dirname(real))
        with open(real, "wb") as file:
            file.write(b"damaged copy")
        self.assertEqual(self.lfs_entries(), [])
        self.assertTrue(os.path.exists(private))
        with open(real, "rb") as file:
            self.assertEqual(file.read(), b"damaged copy")

    def test_review_checkout_adopts_private_objects_first(self):
        from partyline import review_worktrees
        private, real = self.private_blob(b"visible to review")
        review_worktrees._adopt_private_lfs(self.fix["repo"], "conv-lfs")
        self.assertTrue(os.path.isfile(real))
        self.assertTrue(os.path.exists(private))

    def test_symbolic_store_is_never_followed(self):
        target = os.path.join(self.directory.name, "elsewhere")
        os.makedirs(target)
        os.symlink(target, os.path.join(self.common, "lfs"))
        self.assertEqual(self.lfs_entries(), [])
        self.assertTrue(os.path.islink(os.path.join(self.common, "lfs")))
        self.assertEqual(os.listdir(target), [])

    def test_planted_mirror_mountpoint_link_is_replaced_with_a_directory(self):
        os.makedirs(os.path.join(self.common, "lfs"))
        mirror = git_fence._mirror_dir(self.common, "conv-lfs")
        target = os.path.join(self.directory.name, "victim")
        os.makedirs(target)
        os.makedirs(mirror)
        os.symlink(target, os.path.join(mirror, "lfs"))
        self.assertEqual(len(self.lfs_entries()), 1)
        self.assertTrue(_real_directory(os.path.join(mirror, "lfs")))
        self.assertEqual(os.listdir(target), [])

    def test_root_overlay_never_copies_an_lfs_entry(self):
        self.assertIn("lfs", git_fence_root._EXCLUDES)
        with open(os.path.join(self.common, "lfs-note"), "w") as file:
            file.write("kept\n")
        mirror = os.path.join(self.directory.name, "overlay")
        git_fence_root.refresh(self.common, mirror)
        self.assertFalse(os.path.exists(os.path.join(mirror, "lfs")))

    def test_darwin_names_the_store_only_when_it_is_a_real_directory(self):
        real = os.path.join(self.common, "lfs")
        self.assertNotIn(real, git_fence.darwin_write_paths(self.wt))
        os.makedirs(real)
        self.assertIn(real, git_fence.darwin_write_paths(self.wt))
        shutil.rmtree(real)
        os.symlink(self.directory.name, real)
        self.assertEqual(git_fence_lfs.darwin_lfs_paths(self.common), [])


@unittest.skipUnless(BWRAP_SKIP_REASON is None, BWRAP_SKIP_REASON or "")
@unittest.skipUnless(LFS, "git-lfs is not installed")
class LfsFenceIntegrationTest(unittest.TestCase):
    """Real git-lfs in a real bubblewrap fence: no EXDEV, no private copy."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        _isolate_home(self, os.path.join(self.directory.name, "home"))
        self.fix = _worktree_fixture(self.directory.name)
        repo = self.fix["repo"]
        _git("lfs", "install", "--local", "--skip-repo", cwd=repo)
        self.write(repo, ".gitattributes", ATTRIBUTES)
        self.write(repo, "existing.bin", b"existing payload\n" * 64)
        _git("add", ".", cwd=repo)
        _identity("commit", "-qm", "lfs", cwd=repo)
        _git("worktree", "remove", "--force", self.fix["line_wt"], cwd=repo)
        _git("branch", "-D", "line/demo", cwd=repo)
        _git("worktree", "add", "-q", "-b", "line/demo", self.fix["line_wt"], cwd=repo)
        self.wt = self.fix["line_wt"]
        self.common = git_fence.common_gitdir(git_fence._worktree_gitdir(self.wt))
        self.root = os.path.join(self.directory.name, "fence-root")
        patcher = patch.object(git_fence, "FENCE_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(_git, "worktree", "prune", cwd=repo)
        self.att = _att(self.wt, conv_id="conv-lfs")
        self.att["protected_roots"] = [repo]

    @staticmethod
    def write(folder, name, data):
        with open(os.path.join(folder, name), "wb" if isinstance(data, bytes) else "w") as file:
            file.write(data)

    def run_fenced(self, *args):
        argv = fence.launch_argv(FakeAdapter(self.att, list(args)))
        return subprocess.run(argv, capture_output=True, text=True, cwd=self.wt)

    def fenced_git(self, *args):
        result = self.run_fenced("git", "-C", self.wt, "-c", "user.email=f@example.com",
                                 "-c", "user.name=fence", *args)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def object_path(self, root, data):
        oid = hashlib.sha256(data).hexdigest()
        return os.path.join(root, "lfs", "objects", oid[:2], oid[2:4], oid)

    def test_unpushed_objects_are_shared_and_smudge_everywhere(self):
        payload = b"unpushed payload\n" * 256
        self.write(self.wt, "new.bin", payload)
        self.fenced_git("add", "new.bin")
        self.fenced_git("commit", "-qm", "add lfs object")
        # The line's branch advances inside the fence only, so the SHA must be read there.
        sha = self.fenced_git("rev-parse", "HEAD").stdout.strip()
        # The commit's blob is a pointer, and the object landed in the real store.
        self.assertTrue(os.path.isfile(self.object_path(self.common, payload)))
        mirror = git_fence._mirror_dir(self.common, "conv-lfs")
        private = os.path.join(mirror, "lfs", "objects")
        self.assertFalse(any(files for _base, _dirs, files in os.walk(private)))
        # A fenced smudge of an existing and a new unpushed object works.
        os.unlink(os.path.join(self.wt, "existing.bin"))
        os.unlink(os.path.join(self.wt, "new.bin"))
        self.fenced_git("checkout", "--", "existing.bin", "new.bin")
        with open(os.path.join(self.wt, "new.bin"), "rb") as file:
            self.assertEqual(file.read(), payload)
        # A review worktree made outside the fence reads the same store.
        review = os.path.join(self.fix["repo"], ".review", sha)
        _git("worktree", "add", "-q", "--detach", review, sha, cwd=self.fix["repo"])
        self.addCleanup(_git, "worktree", "prune", cwd=self.fix["repo"])
        for name, expected in (("new.bin", payload), ("existing.bin", b"existing payload\n" * 64)):
            with open(os.path.join(review, name), "rb") as file:
                self.assertEqual(file.read(), expected)
        self.assertEqual(os.listdir(os.path.join(self.common, "lfs", "tmp")) if os.path.isdir(
            os.path.join(self.common, "lfs", "tmp")) else [], [])


@unittest.skipUnless(LFS, "git-lfs is not installed")
class LfsReviewCheckoutTest(unittest.TestCase):
    """A review checkout made outside the fence smudges a blob only the legacy mirror holds."""

    def setUp(self):
        from partyline.db import Db
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        _isolate_home(self, os.path.join(self.directory.name, "home"))
        self.root = os.path.join(self.directory.name, "project")
        os.makedirs(self.root)
        _git("init", "-q", "-b", "main", cwd=self.root)
        _git("lfs", "install", "--local", "--skip-repo", cwd=self.root)
        self.payload = b"legacy only payload\n" * 32
        with open(os.path.join(self.root, ".gitattributes"), "w") as file:
            file.write(ATTRIBUTES)
        with open(os.path.join(self.root, "legacy.bin"), "wb") as file:
            file.write(self.payload)
        _git("add", ".", cwd=self.root)
        _identity("commit", "-qm", "lfs", cwd=self.root)
        self.sha = _git("rev-parse", "HEAD", cwd=self.root).stdout.strip()
        patcher = patch.object(git_fence, "FENCE_ROOT", os.path.join(self.directory.name, "fence"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = Db(os.path.join(self.directory.name, "test.db"))
        self.addCleanup(self.db.close)
        self.db.create_conversation("conv", "Conv")
        # Make the object exist only in the pre-share private mirror store.
        oid = hashlib.sha256(self.payload).hexdigest()
        real = os.path.join(self.root, ".git", "lfs", "objects", oid[:2], oid[2:4], oid)
        mirror = git_fence._mirror_dir(os.path.join(self.root, ".git"), "conv")
        private = os.path.join(mirror, "lfs", "objects", oid[:2], oid[2:4])
        os.makedirs(private)
        shutil.move(real, os.path.join(private, oid))
        self.real = real
        os.unlink(os.path.join(self.root, "legacy.bin"))

    def test_task_review_checkout_adopts_before_it_smudges(self):
        from partyline import task_review_checkout
        checkout = task_review_checkout._move(self.db, "conv", self.root, self.sha)
        with open(os.path.join(checkout["path"], "legacy.bin"), "rb") as file:
            self.assertEqual(file.read(), self.payload)
        self.assertTrue(os.path.isfile(self.real))

    def test_conflicting_shared_object_refuses_the_checkout(self):
        from partyline import task_review_checkout
        from partyline.review_scope import ReviewError
        oid = hashlib.sha256(self.payload).hexdigest()
        os.makedirs(os.path.dirname(self.real), exist_ok=True)
        with open(self.real, "wb") as file:
            file.write(b"x" * len(self.payload))  # same size, wrong bytes
        with self.assertRaises(ReviewError) as caught:
            task_review_checkout._move(self.db, "conv", self.root, self.sha)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertFalse(os.path.exists(task_review_checkout.task_review_path(self.root, "conv")))
        self.assertIn(oid[:2], self.real)

    def test_planning_a_write_set_keeps_private_objects_in_place(self):
        worktree = os.path.join(self.directory.name, "line-wt")
        _git("-c", "filter.lfs.process=", "-c", "filter.lfs.smudge=cat", "-c",
             "filter.lfs.required=false", "worktree", "add", "-q", "-b", "line/x", worktree,
             cwd=self.root)
        att = _att(worktree, conv_id="conv")
        fence.write_set(att, create=False)
        mirror = git_fence._mirror_dir(os.path.join(self.root, ".git"), "conv")
        oid = hashlib.sha256(self.payload).hexdigest()
        self.assertTrue(os.path.isfile(os.path.join(
            mirror, "lfs", "objects", oid[:2], oid[2:4], oid)))
        self.assertTrue(os.path.isfile(self.real))
