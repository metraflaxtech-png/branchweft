import io
import json
import re
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import unittest

from branchweft.cli import main, render_report
from branchweft.engine import AnalysisError
from branchweft.preflight import _status, preflight, terminal


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=check,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def put(self, path, content):
        (self.repo / path).write_text(content, encoding="utf-8")

    def baseline(self):
        self.put("readme.md", "before\n")
        self.put("remove.txt", "old\n")
        self.put(".gitignore", "*.ignored\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def test_staged_again_and_recreated_path(self):
        self.baseline()
        self.put("readme.md", "staged\n")
        self.git("add", "readme.md")
        self.put("readme.md", "further work\n")
        self.git("rm", "-q", "remove.txt")
        self.put("remove.txt", "new untracked file\n")
        self.put("x.ignored", "not reported")
        before = (self.repo / ".git/index").read_bytes()
        r = preflight(self.repo)
        self.assertEqual((self.repo / ".git/index").read_bytes(), before)
        self.assertEqual(r["counts"], dict(staged=2, unstaged=1, untracked=1, ahead=0))
        self.assertEqual(r["overlap"], 1)
        self.assertIsNotNone(r["ahead_note"])
        rows = {f["path"]: f["lanes"] for f in r["files"]}
        self.assertEqual(rows, {"readme.md": {"staged": "modified", "unstaged": "modified"},
                                "remove.txt": {"staged": "deleted", "untracked": "not in index"}})
        html = render_report([r])
        self.assertNotIn("further work", html)
        self.assertIn("The deletion is staged for the next commit, and the replacement file in the working copy is not staged.", html)

    def test_linked_worktree_lanes_stay_in_linked_checkout(self):
        self.baseline()
        linked = self.repo.parent / (self.repo.name + "-linked")
        self.addCleanup(lambda: self.git("worktree", "remove", "--force", str(linked),
                                         check=False))
        self.git("worktree", "add", "-q", "-b", "feature", str(linked))
        (linked / "readme.md").write_text("staged\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(linked), "add", "readme.md"], check=True)
        (linked / "readme.md").write_text("further work\n", encoding="utf-8")
        git_dir = subprocess.run(
            ["git", "-C", str(linked), "rev-parse", "--git-dir"], check=True,
            stdout=subprocess.PIPE, text=True).stdout.strip()
        linked_index = Path(git_dir)
        if not linked_index.is_absolute():
            linked_index = (linked / linked_index).resolve()
        linked_index = linked_index / "index"
        primary_index = self.repo / ".git/index"
        before = (primary_index.read_bytes(), linked_index.read_bytes())
        report = preflight(linked)
        self.assertEqual((primary_index.read_bytes(), linked_index.read_bytes()), before)
        self.assertEqual(report["branch"], "feature")
        self.assertEqual(report["counts"],
                         dict(staged=1, unstaged=1, untracked=0, ahead=0))
        self.assertEqual(report["overlap"], 1)
        self.assertEqual(report["files"],
                         [{"path": "readme.md",
                           "lanes": {"staged": "modified", "unstaged": "modified"}}])
        primary = preflight(self.repo)
        self.assertEqual(primary["branch"], "main")
        self.assertEqual(primary["counts"],
                         dict(staged=0, unstaged=0, untracked=0, ahead=0))
        self.assertEqual(primary["files"], [])

    def test_unborn_and_detached(self):
        self.put("unborn.txt", "new\n")
        self.git("add", ".")
        self.assertEqual(preflight(self.repo)["counts"]["staged"], 1)
        self.git("commit", "-qm", "first")
        self.git("checkout", "-q", "--detach")
        r = preflight(self.repo)
        self.assertEqual(r["branch"], "(detached)")
        self.assertIsNotNone(r["ahead_note"])

    def test_local_upstream_and_divergence(self):
        self.baseline()
        base = self.git("rev-parse", "HEAD").stdout.decode().strip()
        self.git("checkout", "-qb", "feature")
        self.git("branch", "--set-upstream-to=main")
        self.put("ahead.txt", "feature\n")
        self.git("add", ".")
        self.git("commit", "-qm", "feature")
        self.git("checkout", "-q", "main")
        self.put("main.txt", "main\n")
        self.git("add", ".")
        self.git("commit", "-qm", "main")
        self.git("checkout", "-q", "feature")
        self.assertEqual(self.git("merge-base", "main", "feature").stdout.decode().strip(), base)
        r = preflight(self.repo)
        self.assertIsNone(r["ahead_note"])
        self.assertEqual(r["files"], [{"path": "ahead.txt", "lanes": {"ahead": "added"}}])
        self.assertTrue(any("diverged" in w for w in r["warnings"]))

    def test_incomplete_upstream_history_keeps_local_lanes_visible(self):
        self.baseline()
        self.git("checkout", "-q", "--orphan", "unrelated")
        self.git("rm", "-rfq", ".")
        self.put("local.txt", "base\n")
        self.git("add", "local.txt")
        self.git("commit", "-qm", "unrelated root")
        self.git("branch", "--set-upstream-to=main")
        self.put("staged.txt", "staged\n")
        self.git("add", "staged.txt")
        self.put("local.txt", "unstaged\n")
        report = preflight(self.repo)
        self.assertEqual(report["upstream"], "main")
        self.assertIn("shared base", report["ahead_note"])
        self.assertEqual(report["counts"], dict(staged=1, unstaged=1, untracked=0, ahead=0))
        rows = {f["path"]: f["lanes"] for f in report["files"]}
        self.assertEqual(rows, {
            "local.txt": {"unstaged": "modified"},
            "staged.txt": {"staged": "added"},
        })

    def test_unmerged_does_not_count_as_staged(self):
        self.baseline()
        self.git("checkout", "-qb", "feature")
        self.put("readme.md", "feature\n")
        self.git("commit", "-qam", "feature")
        self.git("checkout", "-q", "main")
        self.put("readme.md", "main\n")
        self.git("commit", "-qam", "main")
        self.assertNotEqual(self.git("merge", "feature", check=False).returncode, 0)
        report = preflight(self.repo)
        self.assertEqual(report["conflicts"], 1)
        self.assertEqual(report["counts"]["staged"], 0)
        self.assertEqual(report["files"][0]["lanes"], {"unstaged": "unmerged"})

    def test_typed_z_path_and_markup_are_data(self):
        name = b"folder/line\nbreak </script>.txt"
        rows, _ = _status(b"2 RM N... 100644 100644 100644 a b R100 " + name + b"\0original\0")
        r = {"kind": "preflight", "files": list(rows.values())}
        self.assertEqual(r["files"][0]["old_path"], "original")
        self.assertIn("line\nbreak", r["files"][0]["path"])
        self.assertIn(r"\u003c/script\u003e", render_report([r]))
        with self.assertRaises(AnalysisError):
            _status(b"? incomplete")

    def test_cli_json_does_not_write(self):
        self.baseline()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main([str(self.repo), "--preflight", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["kind"], "preflight")
        self.assertFalse((self.repo / "branchweft-preflight.html").exists())
        html = self.repo / "report.html"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.repo), "--preflight", "--html", str(html)]), 0)
        self.assertIn("Know what you’re committing.", html.read_text(encoding="utf-8"))

    def test_row_cap_keeps_lane_counts_complete(self):
        from unittest import mock

        from branchweft import preflight as preflight_module

        for name in ("staged.txt", "both.txt", "unstaged.txt"):
            self.put(name, "base\n")
        self.baseline()
        self.put("staged.txt", "staged\n")
        self.put("both.txt", "staged\n")
        self.git("add", "staged.txt", "both.txt")
        self.put("both.txt", "edited again\n")
        self.put("unstaged.txt", "unstaged\n")
        self.put("untracked1.txt", "new\n")
        self.put("untracked2.txt", "new\n")
        with mock.patch.object(preflight_module, "ROW_LIMIT", 2):
            report = preflight(self.repo)
        self.assertEqual(len(report["files"]), 2)
        self.assertEqual(report["files"][0]["path"], "both.txt")
        self.assertEqual(
            set(report["files"][0]["lanes"]), {"staged", "unstaged"}
        )
        self.assertEqual(
            report["counts"],
            dict(staged=2, unstaged=2, untracked=2, ahead=0),
        )
        self.assertEqual(report["overlap"], 1)
        self.assertEqual(report["conflicts"], 0)
        self.assertTrue(
            any("Showing 2 of 5 paths" in w for w in report["warnings"])
        )
        text = terminal(report, color=False, limit=1, plain=str)
        self.assertIn("1 more path omitted", text)
        self.assertIn("Showing 2 of 5 paths", text)

    def test_terminal_reports_only_rows_hidden_by_a_positive_top_limit(self):
        for name in ("a.txt", "b.txt", "c.txt"):
            self.put(name, "new\n")
        report = preflight(self.repo)
        for limit, shown, notice in (
            (0, 0, None),
            (1, 1, "2 more paths omitted"),
            (2, 2, "1 more path omitted"),
            (3, 3, None),
            (5, 3, None),
        ):
            with self.subTest(limit=limit):
                text = terminal(report, color=False, limit=limit, plain=str)
                self.assertIn("3 untracked", text)
                self.assertEqual(text.count("[untracked]"), shown)
                if notice:
                    self.assertIn(notice, text)
                else:
                    self.assertNotIn("omitted", text)


    def test_terminal_shows_conflict_count_with_top_zero(self):
        self.put("one.md", "base\n")
        self.put("two.md", "base\n")
        self.baseline()
        self.git("checkout", "-qb", "feature")
        self.put("one.md", "feature\n")
        self.put("two.md", "feature\n")
        self.git("commit", "-qam", "feature")
        self.git("checkout", "-q", "main")
        self.put("one.md", "main\n")
        self.put("two.md", "main\n")
        self.git("commit", "-qam", "main")
        self.assertNotEqual(self.git("merge", "feature", check=False).returncode, 0)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main([str(self.repo), "--preflight", "--top", "0"]), 0)
        self.assertIn("2 conflicted path(s)", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main([str(self.repo), "--preflight"]), 0)
        self.assertIn("unmerged", out.getvalue())

    def test_clean_filter_is_never_executed(self):
        import shlex
        import sys

        if sys.platform == "win32":
            self.skipTest("shell-specific clean filter fixture")
        self.put("tracked.txt", "base\n")
        self.put(".gitattributes", "tracked.txt filter=scratch\n")
        self.baseline()
        marker = self.repo / "clean-filter-ran"
        self.put("tracked.txt", "staged\n")
        self.git("add", "tracked.txt")
        self.put("tracked.txt", "edited again\n")
        self.git("config", "filter.scratch.clean", f"touch {shlex.quote(str(marker))}; cat")
        before = (self.repo / ".git/index").read_bytes()
        worktree = (self.repo / "tracked.txt").read_bytes()
        report = preflight(self.repo)
        self.assertEqual((self.repo / ".git/index").read_bytes(), before)
        self.assertEqual((self.repo / "tracked.txt").read_bytes(), worktree)
        self.assertFalse(marker.exists())
        self.assertEqual(next(f["lanes"] for f in report["files"] if f["path"] == "tracked.txt"), {"staged": "modified", "unstaged": "modified"})
        self.assertTrue(
            any("External Git filters were disabled." in w for w in report["warnings"])
        )

    def test_template_has_clear_filters_control(self):
        html = render_report([preflight(self.repo)])
        demo = (Path(__file__).resolve().parents[1] / "docs" / "preflight.html").read_text(encoding="utf-8")
        for rendered in (html, demo):
            self.assertIn('id="clear-filters" type="button" disabled', rendered)
            self.assertIn("Clear filters", rendered)
            self.assertIn("disabled=filter==='all'&&!$('search').value", rendered)
            self.assertIn("onclick=e=>{$('search').value='';setFilter('all');if(e.detail===0)$('search').focus()}", rendered)


class PreflightDemoTests(unittest.TestCase):
    def test_checked_in_demo_matches_template(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "docs" / "preflight.html").read_text(encoding="utf-8")
        match = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        reports = json.loads(match.group(1))["reports"]
        self.assertEqual([r["repo"] for r in reports], ["Flask", "Click", "Rich"])
        self.assertTrue(all(r["kind"] == "preflight" for r in reports))
        self.assertEqual(render_report(reports).replace("\r\n", "\n"), without_page_monitoring(html).replace("\r\n", "\n"))


def without_page_monitoring(html):
    """Drop the hosted demo's error reporting additions before comparing with the report template."""
    html = html.replace("script-src 'unsafe-inline' 'self';", "script-src 'unsafe-inline';", 1)
    html = html.replace("connect-src https://o4512694046031872.ingest.us.sentry.io; ", "", 1)
    return re.sub(r'<script src="\./monitoring\.js" data-release="[^"]*"></script>\n', "", html, count=1)
