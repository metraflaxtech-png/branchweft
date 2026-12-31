import contextlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from branchweft.cli import main, render_report
from branchweft.engine import AnalysisError
from branchweft.review import PATCH_LIMIT, review_delta


@unittest.skipUnless(shutil.which("git"), "requires Git")
class ReviewTests(unittest.TestCase):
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
                              capture_output=True).stdout.strip().decode()

    def write(self, path, content):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8", newline="\n")

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def test_groups_exclude_dirty_worktree_and_count_exact_diff(self):
        for path in ["new", "revised", "dropped", "unchanged"]:
            self.write(path, "base\n")
        base = self.commit("base")
        for path in ["revised", "dropped", "unchanged"]:
            self.write(path, "reviewed\n")
        reviewed = self.commit("review round")
        self.write("new", "new\n")
        self.write("revised", "final\n")
        self.write("dropped", "base\n")
        head = self.commit("second round")
        self.write("unchanged", "dirty\n")
        self.git("add", "unchanged")
        self.write("untracked", "untracked\n")
        status = self.git("status", "--porcelain")
        r = review_delta(self.repo, reviewed=reviewed, head=head, base=base)
        self.assertEqual(r["counts"], dict.fromkeys(("new", "revised", "dropped", "unchanged"), 1))
        self.assertEqual(r["summary"], {"changed": 3, "previous_paths": 3, "current_paths": 3,
                                         "added": 3, "deleted": 3})
        rows = {row["path"]: row for row in r["files"]}
        self.assertIsNone(rows["dropped"]["current"])
        self.assertIsNone(rows["unchanged"]["since_review"])
        self.assertIsNone(rows["new"]["previous"])
        self.assertTrue(all(row["patch"] is None for row in r["files"]))
        self.assertEqual(self.git("status", "--porcelain"), status)
        self.assertEqual(r["base"]["sha"], base)
        self.assertEqual(r["reviewed"]["sha"], reviewed)

    def test_exact_divergent_review_snapshot_is_not_replaced_with_merge_base(self):
        self.write("same", "baseline\n")
        base = self.commit("base")
        self.git("checkout", "-qb", "old-review")
        self.write("old-only", "old\n")
        self.write("same", "reviewed\n")
        reviewed = self.commit("old round")
        self.git("checkout", "-qb", "new-round", base)
        self.write("same", "reviewed\n")
        self.write("new-only", "new\n")
        head = self.commit("rewritten round")
        r = review_delta(self.repo, reviewed=reviewed, head=head, base=base)
        self.assertEqual(r["counts"], {"new": 1, "revised": 0, "dropped": 1, "unchanged": 1})
        self.assertEqual(r["summary"]["changed"], 2)
        self.assertTrue(any("not an ancestor" in w for w in r["warnings"]))
        no_base = review_delta(self.repo, reviewed=reviewed, head=head)
        self.assertEqual(no_base["counts"], {"changed": 2})
        self.assertEqual({row["path"] for row in no_base["files"]}, {"old-only", "new-only"})

    def test_rewritten_commits_with_identical_trees_report_no_changes(self):
        base = self.commit("base")
        self.write("same.txt", "identical\n")
        reviewed = self.commit("reviewed commit")
        self.git("checkout", "-qb", "rewritten", base)
        self.write("same.txt", "identical\n")
        head = self.commit("rewritten commit")
        self.assertNotEqual(reviewed, head)
        self.assertEqual(self.git("rev-parse", f"{reviewed}^{{tree}}"),
                         self.git("rev-parse", f"{head}^{{tree}}"))
        r = review_delta(self.repo, reviewed=reviewed, head=head, base=base, with_patch=True)
        self.assertEqual(r["summary"]["changed"], 0)
        self.assertEqual(r["counts"], {"new": 0, "revised": 0, "dropped": 0, "unchanged": 1})
        self.assertEqual(len(r["files"]), 1)
        self.assertEqual(r["files"][0]["path"], "same.txt")
        self.assertEqual(r["files"][0]["group"], "unchanged")
        self.assertIsNone(r["files"][0]["patch"])
        no_base = review_delta(self.repo, reviewed=reviewed, head=head)
        self.assertEqual(no_base["summary"]["changed"], 0)
        self.assertEqual(no_base["counts"], {"changed": 0})
        self.assertEqual(no_base["files"], [])

    def test_rename_split_and_binary_and_patch_pairing(self):
        self.write("first", "same\n")
        self.write("bin", b"\x00abc")
        base = self.commit("review")
        self.git("mv", "first", "second")
        self.write("bin", b"\x00xyz")
        self.write("empty", "")
        self.write("text", "diff --git fake\n<script></script> & text\n")
        self.commit("update")
        r = review_delta(self.repo, reviewed=base, with_patch=True)
        rows = {row["path"]: row for row in r["files"]}
        self.assertEqual(set(rows), {"first", "second", "bin", "empty", "text"})
        self.assertEqual(rows["first"]["since_review"]["status"], "deleted")
        self.assertEqual(rows["second"]["since_review"]["status"], "added")
        self.assertIsNone(rows["bin"]["since_review"]["added"])
        self.assertIn("Binary files", rows["bin"]["patch"]["text"])
        self.assertIn("+diff --git fake", rows["text"]["patch"]["text"])
        self.assertIn("diff --git a/empty b/empty", rows["empty"]["patch"]["text"])
        html = render_report([r])
        self.assertNotIn("<script></script> & text", html)
        self.assertIn(r"\u003cscript\u003e\u003c/script\u003e \u0026 text", html)

    @unittest.skipIf(os.name == "nt", "control characters in names unsupported")
    def test_weird_paths_remain_distinct_with_patches(self):
        start = self.commit("start")
        paths = ["tabs\there", "snow\n雪", "--flag", ":thing", "space name"]
        for i, path in enumerate(paths):
            self.write(path, f"marker-{i}\n")
        self.commit("paths")
        rows = {r["path"]: r for r in review_delta(self.repo, reviewed=start, with_patch=True)["files"]}
        for i, path in enumerate(paths):
            self.assertIn(f"+marker-{i}", rows[path]["patch"]["text"])

    def test_type_change_pairs_both_patches_without_shifting_neighbors(self):
        # Record the symlink in the Git index, even on systems without symlink privileges.
        for name in ("a", "mode", "z"):
            self.write(name, f"original-{name}\n")
        self.git("add", "-A")
        self.git("update-index", "--chmod=+x", "mode")
        self.git("commit", "-qm", "executable")
        for name in ("a", "z"):
            self.write(name, f"revised-{name}\n")
        self.git("add", "a", "z")
        self.write("mode", "target-path")
        target = self.git("hash-object", "-w", "mode")
        self.git("update-index", "--cacheinfo", f"120000,{target},mode")
        self.git("commit", "-qm", "symlink")

        for old, new, source, dest in (("HEAD~1", "HEAD", "100755", "120000"),
                                       ("HEAD", "HEAD~1", "120000", "100755")):
            plain = review_delta(self.repo, reviewed=old, head=new)
            for option in ("with_patch", "word_diff"):
                with self.subTest(source=source, option=option):
                    report = review_delta(self.repo, reviewed=old, head=new, **{option: True})
                    self.assertEqual(report["summary"], plain["summary"])
                    rows = {row["path"]: row for row in report["files"]}
                    self.assertEqual(set(rows), {"a", "mode", "z"})
                    self.assertEqual(rows["mode"]["since_review"]["status"], "type-changed")
                    text = rows["mode"]["patch"]["text"]
                    self.assertEqual(text.count("diff --git "), 2)
                    self.assertIn("deleted file mode " + source, text)
                    self.assertIn("new file mode " + dest, text)
                    self.assertIn("original-mode", text)
                    self.assertIn("target-path", text)
                    for name in ("a", "z"):
                        other = rows[name]["patch"]["text"]
                        self.assertIn(f"revised-{name}", other)
                        self.assertNotIn("target-path", other)
                        self.assertNotIn(f"revised-{name}", text)

    def test_type_change_requires_matching_blocks_and_shares_preview_budget(self):
        from unittest import mock
        from branchweft import review

        raw = b":100755 120000 fadeabcd deadbeef T\0mode\0\0"
        header = b"diff --git a/mode b/mode\n"
        deleted = header + b"deleted file mode 100755\n"
        added = header + b"new file mode 120000\n"
        git = mock.Mock()
        for word in (False, True):
            for malformed in (raw + deleted, raw + added + deleted, raw + deleted + added + added,
                              raw + deleted + added.replace(b"mode b/mode", b"z b/z"),
                              raw + deleted.replace(b"100755", b"100644") + added,
                              raw + deleted + added.replace(b"120000", b"100755"),
                              raw.replace(b" T", b" M") + deleted + added):
                git.run.return_value = malformed
                with self.subTest(word=word, data=malformed), self.assertRaisesRegex(AnalysisError, "paired safely"):
                    review._patches(git, "a", "b", word_diff=word)
            git.run.return_value = raw + deleted + added
            for per_file, total in ((80, 200), (200, 80)):
                with mock.patch.object(review, "PATCH_LIMIT", per_file), \
                        mock.patch.object(review, "TOTAL_PATCH_LIMIT", total):
                    patches, clipped = review._patches(git, "a", "b", word_diff=word)
                self.assertTrue(clipped)
                self.assertTrue(patches[b"mode"]["truncated"])
                self.assertEqual(patches[b"mode"]["text"].encode(), (deleted + added)[:80])

    def test_word_diff_is_opt_in_and_keeps_line_evidence(self):
        self.write("text", "hello old world\nspaces x\n")
        self.write("bin", b"\x00old")
        self.write("space.txt", "abc\n")
        base = self.commit("base")
        self.write("text", "hello new world\nspaces    x\n")
        self.write("bin", b"\x00new")
        self.write("space.txt", " abc\n")
        self.write("markup", "</script><script>alert(1)</script>\n")
        self.commit("change")
        self.write("text", "dirty-worktree-not-in-snapshot\n")
        self.write("untracked", "untracked-not-in-snapshot\n")
        plain = review_delta(self.repo, reviewed=base)
        line = review_delta(self.repo, reviewed=base, with_patch=True)
        word = review_delta(self.repo, reviewed=base, word_diff=True)
        self.assertEqual(word["summary"], line["summary"])
        self.assertEqual(word["counts"], line["counts"])
        self.assertTrue(word["includes_patches"])
        self.assertTrue(all(row["patch"] is None for row in plain["files"]))
        self.assertTrue(all("format" not in row["patch"] for row in line["files"]))
        rows = {r["path"]: r["patch"] for r in word["files"]}
        self.assertNotIn("untracked", rows)
        self.assertNotIn("dirty-worktree-not-in-snapshot", rows["text"]["text"])
        self.assertEqual(rows["text"]["format"], "word")
        self.assertIn("-old\n+new\n", rows["text"]["text"])
        self.assertIn("- \n+    \n", rows["text"]["text"])
        self.assertIn("+ \n abc\n", rows["space.txt"]["text"])
        self.assertIn("Binary files", rows["bin"]["text"])
        html = render_report([word])
        self.assertNotIn("</script><script>alert(1)</script>", html)
        self.assertIn(r"\u003c/script\u003e", html)

    @unittest.skipIf(os.name == "nt", "control characters in names unsupported")
    def test_word_diff_pairs_weird_paths_and_bounds_output(self):
        from unittest import mock
        from branchweft import review

        base = self.commit("base")
        for i, path in enumerate(("tab\there", "snow\n雪", "--flag", ":path")):
            self.write(path, f"marker-{i}\ndiff --git fake header\n" + "more " * 300)
        self.commit("change")
        with mock.patch.object(review, "TOTAL_PATCH_LIMIT", 250):
            limited = review_delta(self.repo, reviewed=base, word_diff=True)
        patches = [row["patch"] for row in limited["files"]]
        self.assertTrue(any(p["truncated"] for p in patches))
        self.assertLessEqual(sum(len(p["text"].encode()) for p in patches), 250)
        whole = review_delta(self.repo, reviewed=base, word_diff=True)
        rows = {r["path"]: r["patch"]["text"] for r in whole["files"]}
        for i, path in enumerate(("tab\there", "snow\n雪", "--flag", ":path")):
            self.assertIn(f"+marker-{i}", rows[path])

    def test_word_diff_replacement_bytes_count_towards_total_budget(self):
        from unittest import mock
        from branchweft import review

        base = self.commit("base")
        for path in ("first", "second"):
            self.write(path, b"\xff" * 100)
        self.commit("change")
        with mock.patch.object(review, "TOTAL_PATCH_LIMIT", 500):
            report = review_delta(self.repo, reviewed=base, word_diff=True)
        patches = [row["patch"] for row in report["files"]]
        self.assertLessEqual(sum(len(p["text"].encode("utf-8")) for p in patches), 500)
        self.assertTrue(any(p["truncated"] for p in patches))

    def test_word_diff_cli_json_and_incompatible_modes(self):
        self.write("text", "old word\n")
        base = self.commit("base")
        self.write("text", "new word\n")
        self.commit("change")
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            self.assertEqual(main([str(self.repo), "--reviewed", base,
                                   "--word-diff", "--json"]), 0)
        self.assertEqual(json.loads(stream.getvalue())["files"][0]["patch"]["format"], "word")
        for args in (["--word-diff"], ["--preflight", "--word-diff"],
                     ["--reviewed", base, "--word-diff", "--with-patch"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main([str(self.repo), *args])

    def test_patch_limit_and_no_change(self):
        base = self.commit("base")
        self.write("big", "hello\n" * 6000)
        head = self.commit("big")
        r = review_delta(self.repo, reviewed=base, with_patch=True)
        self.assertTrue(r["files"][0]["patch"]["truncated"])
        self.assertLessEqual(len(r["files"][0]["patch"]["text"].encode()), PATCH_LIMIT)
        self.assertTrue(any("truncated" in note for note in r["warnings"]))
        empty = review_delta(self.repo, reviewed=head, base=base, with_patch=True)
        self.assertEqual(empty["counts"]["unchanged"], 1)
        self.assertEqual(empty["summary"]["changed"], 0)

    def test_fixed_base_is_not_replaced_and_bare_repo_works(self):
        base = self.commit("base")
        self.write("one", "reviewed\n")
        reviewed = self.commit("review")
        self.write("two", "current\n")
        head = self.commit("current")
        report = review_delta(self.repo, reviewed=reviewed, head=head, base=head)
        self.assertEqual(report["base"]["sha"], head)
        self.assertTrue(any("fixed base" in w for w in report["warnings"]))
        with tempfile.TemporaryDirectory() as dest:
            self.git("clone", "-q", "--bare", ".", dest)
            bare = review_delta(dest, reviewed=reviewed, head=head, base=base)
            direct = review_delta(self.repo, reviewed=reviewed, head=head, base=base)
            self.assertEqual(bare["files"], direct["files"])
            self.assertEqual(bare["summary"], direct["summary"])

    def test_checked_in_demo_matches_template_and_sources(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "docs/review.html").read_text(encoding="utf-8")
        match = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        reports = json.loads(match.group(1))["reports"]
        self.assertEqual([r["repo"] for r in reports], ["Click", "Flask", "Rich"])
        self.assertTrue(all(r["includes_patches"] and r["demo"]["license"] for r in reports))
        self.assertEqual(render_report(reports).replace("\r\n", "\n"), html.replace("\r\n", "\n"))

    def test_missing_refs_and_cli_json_export(self):
        base = self.commit("base")
        with self.assertRaisesRegex(AnalysisError, "reviewed revision"):
            review_delta(self.repo, reviewed="--help")
        with self.assertRaisesRegex(AnalysisError, "base revision"):
            review_delta(self.repo, reviewed=base, base="does-not-exist")
        self.write("x", "new\n")
        self.commit("change")
        out = self.repo / "report.html"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(main([str(self.repo), "--reviewed", base, "--json", "--html", str(out)]), 0)
        self.assertEqual(json.loads(stdout.getvalue())["kind"], "review_delta")
        self.assertIn("Review only what changed.", out.read_text(encoding="utf-8"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main([str(self.repo), "--with-patch"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main([str(self.repo), "--reviewed", base, "--preflight"])


    def test_combined_patch_budget_truncates_later_file(self):
        from unittest import mock

        from branchweft import review

        self.commit("base")
        self.write("first.txt", "a\n" * 3000)
        self.write("second.txt", "b\n" * 3000)
        self.commit("large")
        with mock.patch.object(review, "TOTAL_PATCH_LIMIT", 10_000):
            report = review_delta(self.repo, reviewed="HEAD~1", with_patch=True)
        patches = {row["path"]: row["patch"] for row in report["files"]}
        self.assertFalse(patches["first.txt"]["truncated"])
        self.assertTrue(patches["second.txt"]["truncated"])
        kept = sum(len(patch["text"].encode()) for patch in patches.values())
        self.assertLessEqual(kept, 10_000)
        self.assertTrue(any("truncated" in warning for warning in report["warnings"]))

    def test_terminal_top_reports_omitted_paths_and_distinguishes_row_cap(self):
        from unittest import mock

        from branchweft import review

        base = self.commit("base")
        for name in ("a.py", "b.py", "c.py", "d.py"):
            self.write(name, f"{name}\n")
        self.commit("four files")

        def run_cli(*extra):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main([str(self.repo), "--reviewed", base, "--no-html", "--color", "never", *extra])
            self.assertEqual(code, 0)
            return stdout.getvalue()

        # --top 2 on 4 paths: shows 2 paths and states 2 more omitted by --top.
        limited = run_cli("--top", "2")
        self.assertIn("  a.py  [Changed since review]", limited)
        self.assertIn("  b.py  [Changed since review]", limited)
        self.assertNotIn("  c.py  [Changed since review]", limited)
        self.assertIn("... 2 more paths omitted by --top", limited)
        self.assertNotIn("Note: Showing", limited)

        # Singular phrasing when exactly 1 path is omitted.
        one_omitted = run_cli("--top", "3")
        self.assertIn("... 1 more path omitted by --top", one_omitted)

        # --top 0 prints only the summary without rows or an omitted-count line.
        summary_only = run_cli("--top", "0")
        self.assertEqual(len(summary_only.strip().splitlines()), 3)
        self.assertNotIn("[Changed since review]", summary_only)
        self.assertNotIn("omitted by --top", summary_only)

        # Large limit displaying all rows adds no omitted-count line.
        full = run_cli("--top", "10")
        for name in ("a.py", "b.py", "c.py", "d.py"):
            self.assertIn(f"  {name}  [Changed since review]", full)
        self.assertNotIn("omitted by --top", full)

        # When engine ROW_LIMIT also caps the report, both notices remain distinct.
        with mock.patch.object(review, "ROW_LIMIT", 3):
            capped = run_cli("--top", "2")
        self.assertIn("... 1 more path omitted by --top", capped)
        self.assertIn("Note: Showing 3 of 4 paths. Totals cover all compared paths.", capped)

    def test_row_cap_keeps_totals_complete(self):
        from unittest import mock

        from branchweft import review

        for name in ("revised1", "revised2", "dropped", "same1", "same2"):
            self.write(name, "base\n")
        base = self.commit("base")
        for name in ("revised1", "revised2", "dropped", "same1", "same2"):
            self.write(name, "reviewed\n")
        reviewed = self.commit("reviewed")
        self.write("revised1", "final\n")
        self.write("revised2", "final\n")
        self.write("dropped", "base\n")
        self.write("new", "new\n")
        head = self.commit("current")
        with mock.patch.object(review, "ROW_LIMIT", 2):
            report = review_delta(self.repo, reviewed=reviewed, head=head, base=base)
        self.assertEqual(len(report["files"]), 2)
        self.assertTrue(all(row["group"] != "unchanged" for row in report["files"]))
        self.assertEqual(report["counts"], {"revised": 2, "new": 1, "dropped": 1, "unchanged": 2})
        self.assertEqual(report["summary"]["changed"], 4)
        self.assertEqual(report["summary"]["current_paths"], 5)
        self.assertEqual(report["summary"]["previous_paths"], 5)
        self.assertEqual(report["summary"]["added"], 4)
        self.assertEqual(report["summary"]["deleted"], 3)
        self.assertTrue(any("Showing 2 of 6 paths" in w for w in report["warnings"]))


if __name__ == "__main__":
    unittest.main()
