import contextlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import DEFAULT, patch

from branchweft.cli import main, render_report, summary, write_report


def fixture():
    return {
        "schema": 1,
        "repo": "demo",
        "base": {"sha": "aa", "label": "base"},
        "head": {"sha": "bb", "label": "head"},
        "commits": [{"sha": "bb", "subject": "a </script> & <b> subject", "files": ["notes.txt"]}],
        "files": [{
            "path": "notes.txt", "old_path": None, "status": "history-only",
            "added": 0, "deleted": 0, "touches": 1, "commits": ["bb"], "net": False,
        }],
        "summary": {"net_files": 0, "touched_files": 1, "history_only": 1, "commits": 1, "added": 0, "deleted": 0},
        "warnings": [],
    }


class CLITests(unittest.TestCase):
    def test_report_does_not_parse_git_text_as_markup(self):
        report = fixture()
        rendered = render_report([report])
        self.assertNotIn("a </script> & <b> subject", rendered)
        self.assertIn(r"\u003c/script\u003e \u0026 \u003cb\u003e", rendered)
        self.assertNotIn("<!--BRANCHWEFT_DATA-->", rendered)

    def test_commit_filter_is_cleared_with_escape_only_from_the_timeline(self):
        rendered = render_report([fixture()])
        self.assertIn("function clearCommit()", rendered)
        self.assertIn("get('clear-commit').addEventListener('click', clearCommit)", rendered)
        self.assertIn("for (const id of ['track','clear-commit'])", rendered)
        self.assertIn("event.key !== 'Escape'", rendered)
        self.assertNotIn("document.addEventListener('keydown'", rendered)

    def test_existing_file_requires_force_but_reports_can_refresh(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "report.html"
            out.write_text("unrelated", encoding="utf-8")
            with self.assertRaises(OSError):
                write_report(out, [fixture()])
            self.assertEqual(out.read_text(encoding="utf-8"), "unrelated")
            write_report(out, [fixture()], force=True)
            write_report(out, [fixture()])

    def test_no_html_prints_summary(self):
        captured = io.StringIO()
        with patch("branchweft.cli.analyze", return_value=fixture()) as scan, contextlib.redirect_stdout(captured):
            self.assertEqual(main(["project", "--no-html", "--base", "one", "--head", "two"]), 0)
        self.assertIn("1 history-only", captured.getvalue())
        scan.assert_called_once_with("project", base="one", head="two", max_commits=120, timeout=4.0)

    def test_preflight_rejects_an_explicit_head_before_scanning(self):
        with patch("branchweft.cli.preflight", return_value={}) as scan, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--preflight", "--json"]), 0)
            scan.assert_called_once()
            for head in ("HEAD", "other"):
                with self.subTest(head=head), contextlib.redirect_stderr(io.StringIO()):
                    scan.reset_mock()
                    with self.assertRaises(SystemExit) as error:
                        main(["--preflight", "--json", "--head", head])
                    self.assertEqual(error.exception.code, 2)
                    scan.assert_not_called()

    def test_history_and_review_head(self):
        for mode, engine in [([], "analyze"), (["--reviewed", "base"], "review_delta")]:
            for options, expected in [([], "HEAD"), (["--head", "topic"], "topic")]:
                with (
                    self.subTest(mode=mode, options=options),
                    patch("branchweft.cli." + engine, return_value={}) as scan,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(main([*mode, *options, "--json"]), 0)
                    self.assertEqual(scan.call_args.kwargs["head"], expected)

    def test_summary_color_modes(self):
        cases = [
            ("auto", True, {"TERM": "xterm"}, True),
            ("auto", False, {"TERM": "xterm"}, False),
            ("auto", True, {"NO_COLOR": ""}, False),
            ("auto", True, {"TERM": "dumb"}, False),
            ("always", False, {"TERM": "dumb", "NO_COLOR": ""}, True),
        ]
        for mode, tty, env, colored in cases:
            with self.subTest(mode=mode, tty=tty, env=env):
                captured = io.StringIO()
                with (
                    patch("branchweft.cli.analyze", return_value=fixture()),
                    patch("branchweft.cli.os.environ", env),
                    patch.object(captured, "isatty", return_value=tty),
                    contextlib.redirect_stdout(captured),
                ):
                    self.assertEqual(main(["--no-html", "--color", mode]), 0)
                self.assertIn("notes.txt", captured.getvalue())
                self.assertEqual("\x1b[" in captured.getvalue(), colored)

    def test_legacy_stdout_keeps_readable_summary(self):
        data = fixture()
        data["files"][0]["path"] = "雪.txt"
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        with patch("branchweft.cli.analyze", return_value=data), contextlib.redirect_stdout(stream):
            self.assertEqual(main(["--no-html"]), 0)
        stream.flush()
        output = raw.getvalue().decode("cp1252")
        self.assertIn("base -> head", output)
        self.assertIn(r"\u96ea.txt", output)

    def test_json_ignores_terminal_row_limit_and_forced_color(self):
        captured = io.StringIO()
        with patch("branchweft.cli.analyze", return_value=fixture()), contextlib.redirect_stdout(captured):
            self.assertEqual(main(["--json", "--top", "0", "--color", "always"]), 0)
        output = captured.getvalue()
        self.assertNotIn("\x1b", output)
        self.assertEqual(json.loads(output), fixture())

    def test_json_stdout_stays_machine_readable_with_html(self):
        captured = io.StringIO()
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "output.html"
            with patch("branchweft.cli.analyze", return_value=fixture()), contextlib.redirect_stdout(captured):
                self.assertEqual(main(["--json", "--html", str(out)]), 0)
            self.assertTrue(out.is_file())
        self.assertEqual(json.loads(captured.getvalue()), fixture())

    def test_json_stdout_stays_machine_readable_when_browser_fails(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "output.html"
            with (
                patch("branchweft.cli.analyze", return_value=fixture()),
                patch("branchweft.cli.webbrowser.open", return_value=False) as browser_open,
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                self.assertEqual(main(["--json", "--open", "--html", str(out)]), 0)
            browser_open.assert_called_once_with(out.resolve().as_uri())
            self.assertTrue(out.is_file())
        self.assertEqual(json.loads(stdout.getvalue()), fixture())
        self.assertIn("could not launch a browser", stderr.getvalue())

    def test_html_filenames_by_report_mode(self):
        preflight_report = {
            "schema_version": 1,
            "kind": "preflight",
            "repo": ".",
            "branch": "main",
            "ahead_note": None,
            "counts": {"untracked": 0, "unstaged": 0, "staged": 0, "ahead": 0},
            "overlap": 0,
            "files": [],
            "warnings": [],
        }
        review_report = {
            "schema_version": 1,
            "kind": "review_delta",
            "repo": ".",
            "reviewed": {"label": "HEAD~1", "sha": "a" * 40},
            "head": {"label": "HEAD", "sha": "b" * 40},
            "summary": {"changed": 0, "added": 0, "deleted": 0},
            "base": None,
            "files": [],
            "warnings": [],
        }
        modes = (
            ([], "analyze", fixture(), "branchweft.html"),
            (["--preflight"], "preflight", preflight_report, "branchweft-preflight.html"),
            (["--reviewed", "HEAD~1"], "review_delta", review_report, "branchweft-review.html"),
        )
        previous_dir = Path.cwd()
        for mode_args, backend_name, report, default_filename in modes:
            policies = (
                ([], default_filename),
                (["--html", "custom.html"], "custom.html"),
                (["--json"], None),
            )
            for output_args, filename in policies:
                with self.subTest(mode=backend_name, output=output_args):
                    with tempfile.TemporaryDirectory() as directory:
                        try:
                            os.chdir(directory)
                            stdout = io.StringIO()
                            with (
                                patch(f"{main.__module__}.{backend_name}", return_value=report) as backend,
                                patch("branchweft.cli.webbrowser.open") as browser,
                                contextlib.redirect_stdout(stdout),
                            ):
                                exit_code = main([*mode_args, *output_args])
                            self.assertEqual(exit_code, 0)
                            backend.assert_called_once()
                            browser.assert_not_called()
                            expected = {filename} if filename is not None else set()
                            self.assertEqual({path.name for path in Path.cwd().iterdir()}, expected)
                            if filename is None:
                                self.assertEqual(json.loads(stdout.getvalue()), report)
                        finally:
                            os.chdir(previous_dir)

    def test_summary_escapes_terminal_controls(self):
        data = fixture()
        data["files"][0]["path"] = "first\x1b[31m\nsecond"
        out = summary(data, color=False, limit=1)
        self.assertIn(r"first\x1b[31m\nsecond", out)
        self.assertNotIn("\x1b", out)

    def test_report_and_mark_pass_through_valid_timeouts(self):
        for value in ("0.2", "1.25", "29.75", "30"):
            with (
                self.subTest(value=value),
                patch("branchweft.cli.analyze", return_value=fixture()) as scan,
                patch("branchweft.cli.save_mark", return_value=("main", "abc")) as mark,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main(["--no-html", "--timeout", value]), 0)
                self.assertEqual(main(["mark", "--timeout", value]), 0)
                scan.assert_called_once_with(".", base=None, head="HEAD", max_commits=120, timeout=float(value))
                mark.assert_called_once_with(".", ref="HEAD", key=None, timeout=float(value))

    def test_bad_timeout_is_usage_error(self):
        for mode in (["--no-html"], ["mark"]):
            for value in ("0.199", "30.001", "oops", "nan", "inf", "-inf"):
                with (
                    self.subTest(mode=mode, value=value),
                    patch.multiple(
                        "branchweft.cli", analyze=DEFAULT, preflight=DEFAULT, review_delta=DEFAULT,
                        load_mark=DEFAULT, save_mark=DEFAULT, list_marks=DEFAULT,
                    ) as operations,
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    with self.assertRaises(SystemExit) as exc:
                        main([*mode, f"--timeout={value}"])
                    self.assertEqual(exc.exception.code, 2)
                    for operation in operations.values():
                        operation.assert_not_called()

    def test_demo_matches_the_report_template(self):
        demo = (Path(__file__).resolve().parents[1] / "docs" / "index.html").read_text(
            encoding="utf-8"
        )
        match = re.search(
            r'<script type="application/json" id="branchweft-data">(.*?)</script>', demo, re.S
        )
        self.assertIsNotNone(match)
        reports = json.loads(match.group(1))["reports"]
        self.assertEqual(len(reports), 3)
        from scripts.build_demo import add_demo_navigation

        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "index.html"
            target.write_text(render_report(reports), encoding="utf-8")
            add_demo_navigation(target)
            rendered = target.read_text(encoding="utf-8")
            add_demo_navigation(target)
            self.assertEqual(target.read_text(encoding="utf-8"), rendered)
        self.assertEqual(rendered.replace("\r\n", "\n"), demo.replace("\r\n", "\n"))


    def test_html_missing_parent_explains_and_creates_nothing(self):
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "reports" / "nested" / "report.html"
            with (
                patch("branchweft.cli.analyze", return_value=fixture()),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(stderr),
            ):
                self.assertEqual(main(["--html", str(out)]), 2)
            self.assertFalse((Path(temp) / "reports").exists())
            self.assertIn("parent directory does not exist", stderr.getvalue())
            self.assertIn(str(out), stderr.getvalue())

    def test_write_report_refuses_symlinked_output(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "target.html"
            target.write_text("original", encoding="utf-8")
            out = Path(temp) / "output.html"
            try:
                out.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            for force in (False, True):
                with self.subTest(force=force):
                    with self.assertRaisesRegex(OSError, "refusing to replace a symlink"):
                        write_report(out, [fixture()], force=force)
                    self.assertEqual(target.read_text(encoding="utf-8"), "original")
                    self.assertTrue(out.is_symlink())

    def test_write_report_refuses_dangling_symlinked_output(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "output.html"
            try:
                out.symlink_to(Path(temp) / "missing.html")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            for force in (False, True):
                with self.subTest(force=force):
                    with self.assertRaisesRegex(OSError, "refusing to replace a symlink"):
                        write_report(out, [fixture()], force=force)
                    self.assertTrue(out.is_symlink())
                    self.assertFalse((Path(temp) / "missing.html").exists())

    def test_repo_named_argument_matches_positional(self):
        captured = io.StringIO()
        with patch("branchweft.cli.analyze", return_value=fixture()) as scan, contextlib.redirect_stdout(captured):
            self.assertEqual(main(["--repo", "project", "--no-html"]), 0)
        scan.assert_called_once_with("project", base=None, head="HEAD", max_commits=120, timeout=4.0)

    def test_repo_positional_and_named_conflict(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                main(["project", "--repo", "", "--no-html"])
        self.assertEqual(caught.exception.code, 2)

    def test_repo_named_and_positional_real_checkout_parity(self):
        from subprocess import run
        with tempfile.TemporaryDirectory(prefix="branchweft repo ") as d:
            repo = Path(d)
            def git(*args):
                return run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q", "-b", "main")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            git("commit", "--allow-empty", "-qm", "base")
            base = git("rev-parse", "HEAD")
            (repo / "new.txt").write_text("new")
            git("add", ".")
            git("commit", "-qm", "next")
            for mode in ([], ["--preflight"], ["--reviewed", base]):
                reports = []
                for prefix in ([str(repo)], ["--repo", str(repo)]):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(main([*prefix, *mode, "--json"]), 0)
                    reports.append(json.loads(out.getvalue()))
                self.assertEqual(*reports)

    def test_summary_shows_omitted_paths(self):
        report = fixture()
        report["files"] = [{"path": f"f{i}.txt", "touches": 1, "net": True, "added": 1, "deleted": 0, "status": "modified"} for i in range(3)]
        self.assertIn("... 2 more paths omitted by --top", summary(report, color=False, limit=1))
        self.assertIn("... 1 more path omitted by --top", summary(report, color=False, limit=2))
        self.assertNotIn("omitted", summary(report, color=False, limit=3))
        report["warnings"] = ["fixture warning"]
        zero = summary(report, color=False, limit=0)
        self.assertNotIn("omitted", zero)
        self.assertNotIn("f0.txt", zero)
        self.assertIn("Note: fixture warning", zero)

    def test_snapshot_modes_reject_explicit_max_commits(self):
        for argv in (["--reviewed", "abc"], ["--preflight"], ["--since-mark"]):
            for value in ("120", "121"):
                with (
                    self.subTest(argv=argv, value=value),
                    patch("branchweft.cli.analyze") as history,
                    patch("branchweft.cli.preflight") as preflight,
                    patch("branchweft.cli.review_delta") as review,
                    patch("branchweft.cli.load_mark") as mark,
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    with self.assertRaises(SystemExit) as raised:
                        main([*argv, "--max-commits", value])
                    self.assertEqual(raised.exception.code, 2)
                    self.assertIn("history", err.getvalue())
                    for engine in (history, preflight, review, mark):
                        engine.assert_not_called()
        with patch("branchweft.cli.analyze", return_value=fixture()) as scan, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--no-html", "--max-commits", "121"]), 0)
        scan.assert_called_once_with(".", base=None, head="HEAD", max_commits=121, timeout=4.0)

    def test_write_report_replace_failure_keeps_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.html"
            write_report(target, [fixture()])
            existing = target.read_bytes()
            before = set(Path(tmp).iterdir())
            with patch("branchweft.cli.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    write_report(target, [fixture()])
            self.assertEqual(target.read_bytes(), existing)
            self.assertEqual(set(Path(tmp).iterdir()), before)
            absent = Path(tmp) / "absent.html"
            with patch("branchweft.cli.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    write_report(absent, [fixture()])
            self.assertFalse(absent.exists())
            self.assertEqual(set(Path(tmp).iterdir()), before)
            write_report(target, [fixture()])
            self.assertEqual(target.read_bytes(), existing)
            write_report(absent, [fixture()])
            self.assertEqual(absent.read_bytes(), existing)
