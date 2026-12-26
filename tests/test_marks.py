import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from branchweft.cli import main
from branchweft.engine import BranchweftError, _Git


@unittest.skipUnless(shutil.which("git"), "requires Git")
class MarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Local Test")
        self.git("config", "user.email", "local@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")
        self.base = self.commit("base.txt", "base\n")

    def git(self, *args, repo=None):
        return subprocess.run(["git", "-C", str(repo or self.repo), *args],
                              check=True, capture_output=True).stdout.decode().strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8", newline="\n")
        self.git("add", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def mark(self, *args, repo=None):
        return self.cli("mark", "--repo", str(repo or self.repo), *args)

    def compare(self, *args, repo=None):
        return self.cli(str(repo or self.repo), "--since-mark", "--json", *args)

    def mark_file(self, repo=None):
        repo = repo or self.repo
        return repo / self.git("rev-parse", "--git-path", "branchweft-marks.json", repo=repo)

    def test_save_and_overwrite_default_mark_without_dirt(self):
        head = self.commit("next.txt", "changed\n")
        self.assertEqual(self.mark()[0], 0)
        path = self.mark_file()
        self.assertEqual(json.loads(path.read_text()), {"branch:refs/heads/main": head})
        self.assertEqual(self.mark("HEAD~1")[0], 0)
        self.assertEqual(json.loads(path.read_text()), {"branch:refs/heads/main": self.base})
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("for-each-ref", "--format=%(objectname)", "refs/worktree/branchweft-marks"), self.base)

    def test_review_delta_uses_mark_without_advancing_it(self):
        self.assertEqual(self.mark()[0], 0)
        head = self.commit("next.txt", "changed\n")
        code, out, err = self.compare("--base", self.base, "--with-patch")
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertEqual(report["kind"], "review_delta")
        self.assertEqual(report["reviewed"]["sha"], self.base)
        self.assertEqual(report["head"]["sha"], head)
        self.assertEqual(report["counts"]["new"], 1)
        self.assertTrue(report["includes_patches"])
        self.assertEqual(json.loads(self.mark_file().read_text()), {"branch:refs/heads/main": self.base})
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_missing_mark_is_clear_and_does_not_write(self):
        code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("No review mark saved", err)
        self.assertIn("branchweft mark", err)
        self.assertFalse(self.mark_file().exists())

    def test_rebase_and_gc_keep_checkpoint(self):
        self.git("switch", "-qc", "feature")
        reviewed = self.commit("feature.txt", "reviewed\n")
        self.assertEqual(self.mark()[0], 0)
        self.git("switch", "-q", "main")
        self.commit("upstream.txt", "upstream\n")
        self.git("switch", "-q", "feature")
        self.git("rebase", "main")
        self.assertNotEqual(self.git("rev-parse", "HEAD"), reviewed)
        self.commit("feature.txt", "updated\n")
        self.git("reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
        self.git("gc", "--prune=now")
        code, out, err = self.compare("--base", self.base)
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertEqual(report["reviewed"]["sha"], reviewed)
        self.assertEqual(report["counts"]["revised"], 1)
        self.assertEqual(report["counts"]["new"], 1)
        self.assertTrue(any("not an ancestor" in w for w in report["warnings"]))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_named_keys_and_branch_defaults_are_distinct(self):
        self.assertEqual(self.mark("--key", "main")[0], 0)
        self.commit("next.txt", "next\n")
        self.assertEqual(self.mark()[0], 0)
        self.git("switch", "--detach", "-q")
        self.assertIn("Detached HEAD", self.mark()[2])
        code, out, _ = self.compare("--key", "main")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["reviewed"]["sha"], self.base)

    def test_worktree_isolation_even_for_identical_named_keys(self):
        other = self.root / "other worktree"
        head = self.commit("next.txt", "next\n")
        self.git("worktree", "add", "-b", "other", str(other))
        self.assertEqual(self.mark(self.base, "--key", "shared-label")[0], 0)
        self.assertEqual(self.compare("--key", "shared-label", repo=other)[0], 2)
        self.assertEqual(self.mark("--key", "shared-label", repo=other)[0], 0)
        self.assertNotEqual(self.mark_file().resolve(), self.mark_file(other).resolve())
        self.assertEqual(json.loads(self.compare("--key", "shared-label")[1])["reviewed"]["sha"], self.base)
        self.assertEqual(json.loads(self.compare("--key", "shared-label", repo=other)[1])["reviewed"]["sha"], head)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("status", "--porcelain", repo=other), "")

    def test_default_marks_follow_current_branch(self):
        self.assertEqual(self.mark()[0], 0)
        self.git("switch", "-qc", "second")
        self.assertEqual(self.compare()[0], 2)
        head = self.commit("new.txt", "new\n")
        self.assertEqual(self.mark()[0], 0)
        self.git("switch", "-q", "main")
        self.assertEqual(json.loads(self.compare()[1])["reviewed"]["sha"], self.base)
        self.git("switch", "-q", "second")
        self.assertEqual(json.loads(self.compare()[1])["reviewed"]["sha"], head)

    def test_invalid_ref_and_corrupt_file_do_not_overwrite(self):
        self.assertEqual(self.mark()[0], 0)
        p = self.mark_file()
        saved = p.read_bytes()
        self.assertEqual(self.mark("no-such-revision")[0], 2)
        self.assertEqual(p.read_bytes(), saved)
        p.write_bytes(b"not json")
        self.assertEqual(self.mark()[0], 2)
        self.assertEqual(p.read_bytes(), b"not json")
        self.assertEqual(self.compare()[0], 2)

    def test_locked_marks_are_not_overwritten(self):
        lock = self.mark_file().with_name("branchweft-marks.json.lock")
        lock.write_text("another writer", encoding="utf-8")
        self.assertIn("locked by another writer", self.mark()[2])
        self.assertEqual(lock.read_text(), "another writer")
        self.assertFalse(self.mark_file().exists())

    def test_full_mark_file_preserves_existing_checkpoint(self):
        self.assertEqual(self.mark()[0], 0)
        path = self.mark_file()
        saved = path.read_bytes()
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/worktree/branchweft-marks")
        with patch("branchweft.marks._MAX_MARK_BYTES", len(saved)):
            code, _, err = self.mark("--key", "new")
            self.assertEqual(code, 2)
            self.assertIn("Local mark file is full", err)
            self.assertEqual(path.read_bytes(), saved)
            self.assertEqual(self.compare()[0], 0)
            self.assertFalse(path.with_name(path.name + ".lock").exists())
            self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/worktree/branchweft-marks"), refs)


    def test_failed_ref_update_preserves_existing_marks(self):
        self.assertEqual(self.mark()[0], 0)
        path = self.mark_file()
        saved = path.read_bytes()
        refs = self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/worktree/branchweft-marks")
        head = self.commit("next.txt", "next\n")
        real_run = _Git.run
        def failing_run(git, *args, **kwargs):
            if args and args[0] == "update-ref":
                raise BranchweftError("simulated ref update failure")
            return real_run(git, *args, **kwargs)
        with patch.object(_Git, "run", failing_run):
            code, _, err = self.mark("--key", "new")
        self.assertEqual(code, 2)
        self.assertIn("simulated ref update failure", err)
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/worktree/branchweft-marks"), refs)
        self.assertFalse(path.with_name(path.name + ".lock").exists())
        self.assertEqual(self.mark("--key", "new")[0], 0)
        self.assertEqual(json.loads(self.compare("--key", "new")[1])["reviewed"]["sha"], head)
