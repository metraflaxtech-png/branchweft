import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from branchweft.action import ActionError
from branchweft.cli import main
from branchweft.mr import _api_request, mr_delta


class MergeRequestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "checkout"
        self.repo.mkdir()
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        self.base = self.commit("base")
        self.git("checkout", "-qb", "topic")
        for i in range(10):
            (self.repo / f"file{i}.txt").write_text("first version\n")
        self.reviewed = self.commit("reviewed")
        self.git("checkout", "main")
        self.start = self.commit("new target commit")
        self.git("checkout", "topic")
        self.git("rebase", "main")
        for i in (2, 8):
            (self.repo / f"file{i}.txt").write_text("revised\n")
        self.head = self.commit("revised")
        self.project = "group/subgroup/project"
        self.payload = {"iid": 42, "web_url": f"https://gitlab.com/{self.project}/-/merge_requests/42",
                        "sha": self.head, "diff_refs": {"base_sha": self.base,
                         "head_sha": self.head, "start_sha": self.start}}
        self.calls = []

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def request(self, endpoint, cwd, timeout):
        self.calls.append((endpoint, cwd, timeout))
        return copy.deepcopy(self.payload)

    def delta(self, **options):
        options.setdefault("request", self.request)
        options.setdefault("project", self.project)
        options.setdefault("reviewed", self.reviewed)
        options.setdefault("checkout", self.repo)
        return mr_delta(42, **options)

    def test_exact_rebased_checkpoint_and_dirty_checkout_preserved(self):
        (self.repo / "file0.txt").write_text("unstaged\n")
        (self.repo / "staged.txt").write_text("staged\n")
        self.git("add", "staged.txt")
        (self.repo / "untracked.txt").write_text("untracked\n")
        before_status = self.git("status", "--porcelain")
        before_index = (self.repo / ".git" / "index").read_bytes()
        before_refs = self.git("show-ref")

        report = self.delta(with_patch=True)
        self.assertEqual(report["reviewed"]["sha"], self.reviewed)
        self.assertEqual(report["head"]["sha"], self.head)
        self.assertEqual(report["base"]["sha"], self.base)
        self.assertEqual(report["counts"], {"new": 0, "revised": 2, "dropped": 0, "unchanged": 8})
        self.assertEqual({r["path"] for r in report["files"] if r["since_review"]},
                         {"file2.txt", "file8.txt"})
        self.assertEqual(report["merge_request"]["checkpoint_source"], "explicit")
        self.assertEqual(report["repo"], self.project + "!42")
        self.assertEqual([call[0] for call in self.calls],
                         ["projects/group%2Fsubgroup%2Fproject/merge_requests/42"] * 2)
        self.assertNotEqual(Path(self.calls[0][1]), self.repo)
        self.assertFalse(Path(self.calls[0][1]).exists())
        self.assertEqual(self.git("status", "--porcelain"), before_status)
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), before_index)
        self.assertEqual(self.git("show-ref"), before_refs)
        self.assertEqual((self.repo / "file0.txt").read_text(), "unstaged\n")
        self.assertEqual((self.repo / "untracked.txt").read_text(), "untracked\n")

    def test_explicit_missing_checkpoint_does_not_fetch_or_guess(self):
        with self.assertRaisesRegex(ActionError, "unavailable locally"):
            self.delta(reviewed="f" * 40)
        self.assertEqual(len(self.calls), 1)

    def test_invalid_project_and_review_ref_are_rejected_before_request(self):
        for project in ("https://gitlab.com/group/project", "group/../project",
                        "group%2Fproject", "group/project?x=y", "other@group/project"):
            with self.subTest(project=project), self.assertRaisesRegex(ActionError, "project path"):
                self.delta(project=project)
        with self.assertRaisesRegex(ActionError, "full 40-character"):
            self.delta(reviewed="HEAD")
        for timeout in (0, 31, float("nan"), float("inf")):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(ActionError, "Timeout must"):
                self.delta(timeout=timeout)
        self.assertEqual(self.calls, [])

    def test_inconsistent_or_missing_refs_are_not_assumed(self):
        self.payload["sha"] = self.reviewed
        with self.assertRaisesRegex(ActionError, "not ready"):
            self.delta()
        self.payload["diff_refs"] = {}
        with self.assertRaisesRegex(ActionError, "incomplete"):
            self.delta()

    def test_unexpected_host_project_or_iid_rejected(self):
        for url in ("https://gitlab.example.com/group/subgroup/project/-/merge_requests/42",
                    "https://gitlab.com/other/project/-/merge_requests/42"):
            self.payload["web_url"] = url
            with self.assertRaisesRegex(ActionError, "different merge request"):
                self.delta()
        self.payload["web_url"] = f"https://gitlab.com/{self.project}/-/merge_requests/42"
        self.payload["iid"] = 43
        with self.assertRaisesRegex(ActionError, "different merge request"):
            self.delta()

    def test_metadata_changes_during_comparison_rejected(self):
        for field in ("base_sha", "head_sha", "start_sha"):
            with self.subTest(field=field):
                self.calls.clear()

                def moved(*args):
                    result = self.request(*args)
                    if len(self.calls) == 2:
                        result["diff_refs"][field] = self.reviewed
                        if field == "head_sha":
                            result["sha"] = self.reviewed
                    return result
                with self.assertRaisesRegex(ActionError, "changed during comparison"):
                    self.delta(request=moved)

    def test_conflicting_preview_modes_do_not_request_metadata(self):
        with self.assertRaisesRegex(ActionError, "Choose either unified or word diff previews"):
            self.delta(with_patch=True, word_diff=True)
        self.assertEqual(self.calls, [])

    def test_word_preview_in_merge_request(self):
        report = self.delta(word_diff=True)
        previews = [row["patch"] for row in report["files"] if row["since_review"]]
        self.assertTrue(report["includes_patches"])
        self.assertEqual(len(previews), 2)
        self.assertTrue(all(p["format"] == "word" for p in previews))
        with patch("branchweft.cli.mr_delta", return_value=report) as delta, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["mr", "42", "--project", self.project, "--reviewed", self.reviewed,
                                   "--repo", str(self.repo), "--word-diff", "--json"]), 0)
        delta.assert_called_once_with(42, project=self.project, reviewed=self.reviewed,
                                     checkout=str(self.repo), timeout=15.0, with_patch=False, word_diff=True)

    def test_cli_json_html_and_explicit_checkpoint_required(self):
        report = self.delta()
        target = self.root / "review.html"
        stream = io.StringIO()
        with patch("branchweft.cli.mr_delta", return_value=report) as delta, contextlib.redirect_stdout(stream):
            self.assertEqual(main(["mr", "42", "--project", self.project, "--reviewed", self.reviewed,
                                   "--repo", str(self.repo), "--json", "--html", str(target)]), 0)
        self.assertEqual(json.loads(stream.getvalue())["merge_request"]["checkpoint_source"], "explicit")
        self.assertTrue(target.is_file())
        delta.assert_called_once_with(42, project=self.project, reviewed=self.reviewed,
                                     checkout=str(self.repo), timeout=15.0, with_patch=False, word_diff=False)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["mr", "42", "--project", self.project])
        self.assertEqual(error.exception.code, 2)


class GlabReadTests(unittest.TestCase):
    def fake_process(self, payload, status=0):
        process = Mock()
        process.stdout = io.BytesIO(payload)
        process.wait.return_value = status
        process.poll.return_value = status
        return process

    def request(self, process):
        with patch("branchweft.mr.shutil.which", return_value="glab"), \
                patch("branchweft.mr.subprocess.Popen", return_value=process) as launch:
            return _api_request("projects/group%2Fproject/merge_requests/1", ".", 1), launch

    def test_only_explicit_get_and_bounded_response(self):
        process = self.fake_process(b"{}")
        with patch.object(process.stdout, "read", wraps=process.stdout.read) as read, \
                patch("branchweft.mr.MAX_RESPONSE", 4):
            result, launch = self.request(process)
        self.assertEqual(result, {})
        read.assert_called_once_with(5)
        self.assertEqual(launch.call_args.args[0],
                         ["glab", "api", "--hostname", "gitlab.com", "--method", "GET",
                          "projects/group%2Fproject/merge_requests/1"])
        self.assertEqual(launch.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_size_limit_json_and_cli_error(self):
        with patch("branchweft.mr.MAX_RESPONSE", 4):
            self.assertEqual(self.request(self.fake_process(b"{}  "))[0], {})
            with self.assertRaisesRegex(ActionError, "size limit"):
                self.request(self.fake_process(b"{}   "))
            with self.assertRaisesRegex(ActionError, "invalid JSON"):
                self.request(self.fake_process(b"bad"))
            with self.assertRaisesRegex(ActionError, "could not read"):
                self.request(self.fake_process(b"", status=1))

    def test_missing_glab_and_timeout(self):
        with patch("branchweft.mr.shutil.which", return_value=None):
            with self.assertRaisesRegex(ActionError, "Install glab"):
                _api_request("unused", ".", 1)
        process = self.fake_process(b"{}")
        process.wait.side_effect = [subprocess.TimeoutExpired("glab", 1), 0]
        process.poll.return_value = None
        with self.assertRaisesRegex(ActionError, "timed out"):
            self.request(process)
        process.kill.assert_called_once()


if __name__ == "__main__":
    unittest.main()
