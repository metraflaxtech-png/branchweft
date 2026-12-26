import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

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

    def test_summary_escapes_terminal_controls(self):
        data = fixture()
        data["files"][0]["path"] = "first\x1b[31m\nsecond"
        out = summary(data, color=False, limit=1)
        self.assertIn(r"first\x1b[31m\nsecond", out)
        self.assertNotIn("\x1b", out)

    def test_bad_timeout_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main(["--timeout", "nan"])
        self.assertEqual(exc.exception.code, 2)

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
                    with self.assertRaises(OSError):
                        write_report(out, [fixture()], force)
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
                    with self.assertRaises(OSError):
                        write_report(out, [fixture()], force)
                    self.assertTrue(out.is_symlink())
                    self.assertFalse((Path(temp) / "missing.html").exists())
