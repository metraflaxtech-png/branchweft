"""End-to-end core tests using isolated local repositories."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from branchweft.engine import AnalysisError, analyze


@unittest.skipUnless(shutil.which("git"), "requires Git")
class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Local Test")
        self.git("config", "user.email", "local@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True).stdout.decode().strip()

    def write(self, name, data):
        path = self.repo / name
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8", newline="\n")

    def commit(self, subject):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def test_unborn_and_bad_ref(self):
        result = analyze(self.repo)
        self.assertEqual(result["files"], [])
        self.assertIn("no commits", result["warnings"][0])
        with self.assertRaisesRegex(AnalysisError, "head revision"):
            analyze(self.repo, head="--help")
        with self.assertRaisesRegex(AnalysisError, "window"):
            analyze(self.repo, max_commits=0)

    def test_dirty_files_excluded_and_root_counted(self):
        self.write("tracked", "one\n")
        root = self.commit("root")
        self.write("tracked", "dirty\n")
        self.git("add", "tracked")
        self.write("untracked", "not in HEAD\n")
        result = analyze(self.repo)
        self.assertEqual(result["base"]["label"], "empty tree")
        self.assertEqual(result["files"][0]["commits"], [root])
        self.assertEqual([row["path"] for row in result["files"]], ["tracked"])
        self.assertEqual(result["summary"]["added"], 1)

    def test_history_only_and_truncation(self):
        base = self.commit("base")
        self.write("temporary", "scratch\n")
        self.write("permanent", "kept\n")
        first = self.commit("first")
        (self.repo / "temporary").unlink()
        second = self.commit("second")
        result = analyze(self.repo, base=base)
        by_path = {row["path"]: row for row in result["files"]}
        self.assertEqual(by_path["temporary"]["status"], "history-only")
        self.assertEqual(by_path["temporary"]["commits"], [first, second])
        self.assertEqual([event["sha"] for event in result["commits"]], [first, second])
        truncated = analyze(self.repo, base=base, max_commits=1)
        self.assertEqual(truncated["summary"]["history_only"], 0)
        self.assertEqual(truncated["summary"]["net_files"], 1)
        self.assertIn("incomplete", truncated["warnings"][0])

    def test_binary_counts_are_distinct_from_zero_text_changes(self):
        base = self.commit("base")
        self.write("blob.bin", b"\x00\x01\x02")
        self.write("empty.txt", "")
        self.commit("add binary and empty text files")

        result = analyze(self.repo, base=base)
        counts = {row["path"]: (row["net"], row["added"], row["deleted"])
                  for row in result["files"]}
        self.assertEqual(counts["blob.bin"], (True, None, None))
        self.assertEqual(counts["empty.txt"], (True, 0, 0))

    def test_rename_attributes_simple_source_history(self):
        self.write("old name", "head\n" + "common\n" * 24)
        base = self.commit("base")
        self.write("old name", "changed\n" + "common\n" * 24)
        first = self.commit("edit source")
        self.git("mv", "old name", "new name")
        second = self.commit("move")
        result = analyze(self.repo, base=base)
        self.assertEqual(len(result["files"]), 1)
        row = result["files"][0]
        self.assertEqual((row["status"], row["old_path"], row["path"]), ("renamed", "old name", "new name"))
        self.assertEqual(row["commits"], [first, second])
        self.assertEqual(result["commits"][0]["files"], ["new name"])
        self.assertEqual((row["added"], row["deleted"]), (1, 1))

    def test_rename_source_reuse_does_not_claim_lineage(self):
        self.write("old", "content\n" * 25)
        base = self.commit("base")
        self.git("mv", "old", "new")
        self.commit("move")
        self.write("old", "unrelated\n")
        self.commit("recreate name")
        (self.repo / "old").unlink()
        self.commit("remove unrelated file")
        result = analyze(self.repo, base=base)
        self.assertEqual(result["summary"]["history_only"], 0)
        self.assertEqual(result["files"][0]["touches"], 1)
        self.assertTrue(any("ambiguous" in note for note in result["warnings"]))

    @unittest.skipIf(os.name == "nt", "newlines in filenames are unsupported")
    def test_net_numstat_and_history_preserve_unusual_paths(self):
        base = self.commit("base")
        paths = ["tab\there", "newline\n雪", "c" * 40, "-n", ":"]
        for path in paths:
            self.write(path, "ok\n")
        self.write("binary", b"\x00\x01\x02")
        self.commit("test subject")
        result = analyze(self.repo, base=base)
        rows = {row["path"]: row for row in result["files"]}
        self.assertEqual(set(paths + ["binary"]), set(rows))
        self.assertEqual(rows["binary"]["added"], None)
        self.assertEqual(rows["newline\n雪"]["added"], 1)
        self.assertEqual(result["commits"][0]["subject"], "test subject")
        self.assertEqual(set(result["commits"][0]["files"]), set(rows))
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_bare_repository_matches_working_repository(self):
        self.write("tracked", "one\n")
        base = self.commit("base")
        self.git("checkout", "-q", "-b", "topic")
        self.write("tracked", "one\ntwo\n")
        self.write("new", "added\n")
        head = self.commit("update two paths")

        working = analyze(self.repo, base="main", head="topic")
        with tempfile.TemporaryDirectory() as dest:
            self.git("clone", "-q", "--bare", ".", dest)
            bare = analyze(dest, base="main", head="topic")

        self.assertEqual(bare["base"]["sha"], base)
        self.assertEqual(bare["head"]["sha"], head)
        self.assertEqual(working["summary"]["net_files"], 2)
        self.assertEqual(bare["summary"], working["summary"])
        self.assertEqual([row["sha"] for row in working["commits"]], [head])
        self.assertEqual(bare["commits"], working["commits"])

    def test_first_parent_merge_event(self):
        base = self.commit("base")
        self.git("checkout", "-q", "-b", "side")
        self.write("from-side", "merge payload\n")
        side = self.commit("side")
        self.git("checkout", "-q", "main")
        self.write("main-file", "main work\n")
        main = self.commit("main work")
        self.git("merge", "-q", "--no-ff", "side", "-m", "merge")
        merge = self.git("rev-parse", "HEAD")
        result = analyze(self.repo, base=base)
        self.assertEqual([row["sha"] for row in result["commits"]], [main, merge])
        self.assertNotIn(side, [row["sha"] for row in result["commits"]])
        self.assertEqual(result["commits"][-1]["files"], ["from-side"])

    def test_default_branch_merge_base_excludes_main_only_changes(self):
        fork = self.commit("base")
        self.git("checkout", "-q", "-b", "feature")
        self.write("ours", "branch change\n")
        self.commit("branch work")
        self.git("checkout", "-q", "main")
        self.write("theirs", "main change\n")
        self.commit("main work")
        self.git("checkout", "-q", "feature")
        for result in [analyze(self.repo), analyze(self.repo, base="main")]:
            self.assertEqual(result["base"]["sha"], fork)
            self.assertEqual([row["path"] for row in result["files"]], ["ours"])

    def test_explicit_refs_with_unrelated_histories_compare_trees_only(self):
        self.write("base-only", "old contents\n")
        base = self.commit("first root")
        self.git("switch", "--orphan", "unrelated")
        self.write("temporary", "only in the second root\n")
        self.commit("second root")
        (self.repo / "temporary").unlink()
        self.write("head-only", "new contents\n")
        head = self.commit("replace temporary file")

        result = analyze(self.repo, base=base, head=head)

        self.assertEqual({row["path"]: row["status"] for row in result["files"]},
                         {"base-only": "deleted", "head-only": "added"})
        self.assertTrue(any("no merge base" in note.lower() for note in result["warnings"]))
        self.assertEqual(result["commits"], [])
        self.assertEqual(result["summary"]["history_only"], 0)

    def test_detached_head_defaults_to_main_merge_base(self):
        self.write("shared", "original\n")
        fork = self.commit("base")
        self.git("checkout", "-q", "-b", "topic")
        self.write("ours", "first topic change\n")
        first = self.commit("first topic commit")
        self.write("ours", "second topic change\n")
        tip = self.commit("second topic commit")
        self.git("checkout", "-q", "main")
        self.write("theirs", "main change\n")
        main = self.commit("main work")
        self.git("checkout", "-q", "--detach", tip)

        result = analyze(self.repo)

        self.assertEqual(result["base"]["sha"], fork)
        self.assertEqual(result["head"]["sha"], tip)
        self.assertEqual([row["path"] for row in result["files"]], ["ours"])
        self.assertEqual([row["sha"] for row in result["commits"]], [first, tip])
        self.assertEqual(self.git("rev-parse", "HEAD"), tip)
        self.assertEqual(self.git("rev-parse", "main"), main)
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "HEAD")

    def test_shallow_boundary_is_not_an_added_event(self):
        self.write("old", "existing\n")
        self.commit("old")
        self.write("new", "new\n")
        self.commit("new")
        dest = self.repo / "clone"
        self.git("clone", "-q", "--depth=1", self.repo.as_uri(), str(dest))
        result = analyze(dest)
        self.assertEqual(result["summary"]["net_files"], 0)
        self.assertEqual(result["commits"], [])
        self.assertTrue(any("shallow" in note for note in result["warnings"]))

    def test_timeout_and_invalid_repository(self):
        self.commit("base")
        with self.assertRaisesRegex(AnalysisError, "timed out"):
            analyze(self.repo, timeout=1e-9)
        with self.assertRaisesRegex(AnalysisError, "No Git repository"):
            analyze(self.repo / "absent")


    def test_sha256_repository_history_and_explicit_compare(self):
        with tempfile.TemporaryDirectory() as dest:
            repo = Path(dest)
            probe = subprocess.run(
                ["git", "-C", str(repo), "init", "-q", "--initial-branch=main", "--object-format=sha256"],
                capture_output=True,
            )
            if probe.returncode != 0:
                self.skipTest("Git does not support --object-format=sha256")

            def g(*args):
                return subprocess.run(
                    ["git", "-C", str(repo), *args], check=True, capture_output=True
                ).stdout.decode().strip()

            g("config", "user.name", "Local Test")
            g("config", "user.email", "local@example.test")
            g("config", "commit.gpgsign", "false")
            g("config", "core.autocrlf", "false")

            (repo / "tracked.txt").write_text("one\n", encoding="utf-8", newline="\n")
            g("add", "-A")
            g("commit", "-q", "-m", "root")
            root = g("rev-parse", "HEAD")

            (repo / "tracked.txt").write_text("one\ntwo\n", encoding="utf-8", newline="\n")
            g("add", "-A")
            g("commit", "-q", "-m", "update")
            head = g("rev-parse", "HEAD")

            self.assertEqual(len(root), 64)
            self.assertEqual(len(head), 64)

            root_history = analyze(repo)
            self.assertEqual(root_history["base"]["label"], "empty tree")
            self.assertEqual(root_history["head"]["sha"], head)
            self.assertEqual([row["sha"] for row in root_history["commits"]], [root, head])
            self.assertEqual(root_history["summary"]["net_files"], 1)
            row = root_history["files"][0]
            self.assertEqual((row["path"], row["added"], row["deleted"]), ("tracked.txt", 2, 0))

            explicit = analyze(repo, base=root, head=head)
            self.assertEqual(explicit["base"]["sha"], root)
            self.assertEqual(explicit["head"]["sha"], head)
            self.assertEqual([row["sha"] for row in explicit["commits"]], [head])
            row = explicit["files"][0]
            self.assertEqual((row["path"], row["added"], row["deleted"]), ("tracked.txt", 1, 0))

    def test_explicit_scan_ignores_other_checkout_git_environment(self):
        self.write("shared", "base\n")
        self.commit("base")
        self.git("checkout", "-qb", "topic")
        self.write("alpha", "repo a\n")
        self.commit("alpha")
        expected = analyze(self.repo)
        other_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(other_tmp.cleanup)
        other = Path(other_tmp.name)
        def git_other(*args):
            return subprocess.run(["git", "-C", str(other), *args], check=True, capture_output=True)
        git_other("init", "-q", "-b", "main")
        git_other("config", "user.name", "Test")
        git_other("config", "user.email", "test@example.invalid")
        (other / "beta").write_text("repo b\n")
        git_other("add", "-A")
        git_other("commit", "-qm", "beta")
        index_a = (self.repo / ".git" / "index").read_bytes()
        index_b = (other / ".git" / "index").read_bytes()
        worktree_a = (self.repo / "alpha").read_bytes()
        worktree_b = (other / "beta").read_bytes()
        hostile = {
            "GIT_DIR": str(other / ".git"),
            "GIT_WORK_TREE": str(other),
            "GIT_INDEX_FILE": str(other / ".git" / "index"),
        }
        with patch.dict(os.environ, hostile):
            result = analyze(self.repo)
        self.assertEqual(result, expected)
        self.assertEqual([row["path"] for row in result["files"]], ["alpha"])
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), index_a)
        self.assertEqual((other / ".git" / "index").read_bytes(), index_b)
        self.assertEqual((self.repo / "alpha").read_bytes(), worktree_a)
        self.assertEqual((other / "beta").read_bytes(), worktree_b)


if __name__ == "__main__":
    unittest.main()
