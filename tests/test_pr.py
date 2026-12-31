import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from branchweft.action import ActionError, ApiError, GitHub
from branchweft.cli import main
from branchweft.pr import github_token, pr_delta, remote_repository, _fetch_commit, _clean_env
from branchweft.engine import _Git


class PullRequestTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.repo = self.root / "checkout"
        self.remote = self.root / "remote.git"
        self.repo.mkdir()
        self.git(self.remote.parent, "init", "--bare", "-q", str(self.remote))
        self.git(self.repo, "init", "-q", "--initial-branch=main")
        self.git(self.repo, "config", "user.name", "Test")
        self.git(self.repo, "config", "user.email", "test@example.test")
        self.commit("base")
        self.git(self.repo, "checkout", "-qb", "topic")
        for index in range(10):
            (self.repo / f"file{index}.txt").write_text("first version\n")
        self.old = self.commit("reviewed changes")
        self.git(self.repo, "push", "-q", str(self.remote), "HEAD:refs/heads/topic")
        self.git(self.repo, "checkout", "main")
        self.base = self.commit("upstream history changed, not tree")
        self.git(self.repo, "checkout", "topic")
        self.git(self.repo, "rebase", "main")
        for index in (2, 8):
            (self.repo / f"file{index}.txt").write_text("second version\n")
        self.head = self.commit("address review")
        # This force-push is solely to the disposable local bare fixture.
        self.git(self.repo, "push", "-q", "--force-with-lease=refs/heads/topic:" + self.old,
                 str(self.remote), "HEAD:refs/heads/topic")
        self.git(self.repo, "remote", "add", "origin", "git@github.com:example/project.git")
        self.before = self.git(self.repo, "show-ref")
        self.payload = {"head": {"sha": self.head}, "base": {
            "sha": self.base, "repo": {"full_name": "example/project"}}}
        self.reviews = [
            self.review(self.old, "2026-01-02T00:00:00Z"),
            self.review(self.head, "2026-01-05T00:00:00Z", user="other", identifier=2),
            self.review(self.head, "2026-01-06T00:00:00Z", state="PENDING"),
            self.review(self.head, "2026-01-07T00:00:00Z", state="DISMISSED"),
        ]
        self.calls = []

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                              check=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "--allow-empty", "-qm", msg)
        return self.git(self.repo, "rev-parse", "HEAD")

    def review(self, sha, date, user="reviewer", identifier=1, state="COMMENTED"):
        return {"commit_id": sha, "submitted_at": date, "state": state, "id": 1,
                "user": {"id": identifier, "login": user}}

    def request(self, path):
        self.calls.append(path)
        if path == "/user":
            return {"id": 1, "login": "Reviewer"}
        if "/reviews?" in path:
            return self.reviews
        return self.payload

    def run_delta(self, **options):
        api = GitHub("https://api.github.com", "fixture-token")
        def ensure_local(path, sha, repository, token):
            alternate = (path / "objects" / "info" / "alternates").read_bytes()
            self.assertTrue(alternate.endswith(b"\n"))
            self.assertNotIn(b"\r", alternate)
            # Assert the alternate before calling the actual fetch helper.
            # A broken fixture must not attempt a live GitHub request.
            self.assertEqual(_Git(path, 15, env=_clean_env()).resolve(sha), sha)
            _fetch_commit(path, sha, repository, token)
        options.setdefault("ensure_commit", ensure_local)
        with patch.object(api, "request", side_effect=self.request):
            return pr_delta(42, checkout=options.pop("checkout", self.repo),
                            token_factory=lambda: "fixture-token", api_factory=lambda *_: api,
                            **options)

    def test_personal_review_exact_delta_after_local_force_push(self):
        # A matching local object store avoids a network fetch entirely.
        with patch("branchweft.pr.subprocess.run", wraps=subprocess.run) as run:
            report = self.run_delta(with_patch=True)
        self.assertEqual(report["reviewed"]["sha"], self.old)
        self.assertEqual(report["head"]["sha"], self.head)
        self.assertEqual(report["counts"], {"new": 0, "revised": 2, "dropped": 0, "unchanged": 8})
        self.assertEqual({r["path"] for r in report["files"] if r["since_review"]},
                         {"file2.txt", "file8.txt"})
        self.assertEqual(report["pull_request"]["reviewer"], "Reviewer")
        self.assertEqual(report["repo"], "example/project#42")
        self.assertIn("not an ancestor", " ".join(report["warnings"]))
        self.assertFalse(any("fetch" in c.args[0] for c in run.call_args_list))
        self.assertEqual(self.git(self.repo, "show-ref"), self.before)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")

    def test_word_diff_uses_existing_local_review_objects(self):
        report = self.run_delta(word_diff=True)
        self.assertEqual(report["summary"]["changed"], 2)
        for row in report["files"]:
            if row["since_review"]:
                self.assertEqual(row["patch"]["format"], "word")
                self.assertIn("-first\n+second\n", row["patch"]["text"])
            else:
                self.assertIsNone(row["patch"])
        self.assertEqual(self.git(self.repo, "show-ref"), self.before)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        stream = io.StringIO()
        with patch("branchweft.cli.pr_delta", return_value=report) as delta, contextlib.redirect_stdout(stream):
            self.assertEqual(main(["pr", "42", "--repo", "example/project", "--word-diff", "--json"]), 0)
        delta.assert_called_once_with(42, repository="example/project", timeout=15.0,
                                      with_patch=False, word_diff=True)

    def test_explicit_repository_outside_checkout_fetches_exact_commits(self):
        fetched = []
        def ensure(path, sha, repository, token):
            self.assertEqual((repository, token), ("example/project", "fixture-token"))
            fetched.append(sha)
            # Simulate an exact GitHub fetch from the disposable fixture.
            self.git(path, "fetch", "--no-write-fetch-head", str(self.remote), sha)
        report = self.run_delta(repository="example/project", checkout=self.root,
                                ensure_commit=ensure)
        self.assertEqual(fetched, [self.old, self.head, self.base])
        self.assertEqual(report["summary"]["changed"], 2)
        self.assertEqual(self.git(self.repo, "show-ref"), self.before)

    def test_latest_review_paginates_and_requires_authors_identity(self):
        self.reviews = [self.review(self.head, "2026-01-01T00:00:00Z", "reviewer", 8)] * 100
        real_request = self.request
        def request(path):
            if path.endswith("page=2"):
                self.calls.append(path)
                return [self.review(self.old, "2026-01-02T00:00:00Z")]
            return real_request(path)
        with patch.object(self, "request", side_effect=request):
            report = self.run_delta()
        self.assertEqual(report["reviewed"]["sha"], self.old)
        self.assertIn("/repos/example/project/pulls/42/reviews?per_page=100&page=2", self.calls)

    def test_no_personal_review_does_not_use_someone_elses_checkpoint(self):
        self.reviews = [self.review(self.head, "2026-01-01T00:00:00Z", "other", 2)]
        with self.assertRaisesRegex(ActionError, "No submitted"):
            self.run_delta()

    def test_no_review_api_permission_is_not_zero_delta(self):
        original = self.request
        def denied(path):
            if "/reviews?" in path:
                raise ApiError(403)
            return original(path)
        with patch.object(self, "request", side_effect=denied):
            with self.assertRaisesRegex(ActionError, "HTTP 403"):
                self.run_delta()

    def test_missing_review_commit_is_an_error(self):
        self.reviews = [self.review("f" * 40, "2026-01-02T00:00:00Z")]
        def ensure(path, sha, *_):
            raise ActionError("Commit unavailable.")
        with self.assertRaisesRegex(ActionError, "Commit unavailable"):
            self.run_delta(ensure_commit=ensure)

    def test_moved_head_during_comparison_fails(self):
        original = self.request
        seen = 0
        def moves(path):
            nonlocal seen
            if path.endswith("/pulls/42"):
                seen += 1
                if seen > 1:
                    return {"head": {"sha": self.old}, "base": self.payload["base"]}
            return original(path)
        with patch.object(self, "request", side_effect=moves):
            with self.assertRaisesRegex(ActionError, "changed during comparison"):
                self.run_delta()

    def test_unsupported_repo_and_bad_sha(self):
        with self.assertRaisesRegex(ActionError, "owner/name"):
            self.run_delta(repository="https://github.com/example/project")
        self.payload["head"]["sha"] = "HEAD"
        with self.assertRaisesRegex(ActionError, "full Git commit SHA"):
            self.run_delta()

    def test_cli_json_html_and_error(self):
        report = self.run_delta()
        target = self.root / "review.html"
        stream = io.StringIO()
        with patch("branchweft.cli.pr_delta", return_value=report) as delta, contextlib.redirect_stdout(stream):
            self.assertEqual(main(["pr", "42", "--repo", "example/project", "--json", "--html", str(target)]), 0)
        self.assertEqual(json.loads(stream.getvalue())["reviewed"]["sha"], self.old)
        self.assertTrue(target.is_file())
        delta.assert_called_once_with(42, repository="example/project", timeout=15.0, with_patch=False, word_diff=False)
        err = io.StringIO()
        with patch("branchweft.cli.pr_delta", side_effect=ActionError("no review")), contextlib.redirect_stderr(err):
            self.assertEqual(main(["pr", "42", "--no-html"]), 2)
        self.assertIn("no review", err.getvalue())


class RemoteAndAuthTests(unittest.TestCase):
    def test_github_remote_forms_and_lookalikes(self):
        for url in ("https://github.com/example/project.git", "git@github.com:example/project.git",
                    "ssh://git@github.com/example/project.git", "https://github.com/example/project"):
            self.assertEqual(remote_repository(url), "example/project")
        for url in ("https://github.com.example.com/example/project", "https://other@github.com/example/project",
                    "https://github.com/example/project?key=value", "file:///example/project.git",
                    "git@github.com:example/../project", "https://github.com/example/.."):
            self.assertIsNone(remote_repository(url))

    def test_auth_from_environment_or_gh(self):
        with patch.dict(os.environ, {"GH_TOKEN": "env-token", "GITHUB_TOKEN": "fallback"}, clear=True):
            self.assertEqual(github_token(), "env-token")
        with patch.dict(os.environ, {}, clear=True), patch("branchweft.pr.shutil.which", return_value="gh"), \
                patch("branchweft.pr.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "gh-token\n", "")) as run:
            self.assertEqual(github_token(), "gh-token")
            self.assertEqual(run.call_args.args[0], ["gh", "auth", "token", "--hostname", "github.com"])
        with patch.dict(os.environ, {}, clear=True), patch("branchweft.pr.shutil.which", return_value=None):
            with self.assertRaisesRegex(ActionError, "gh auth login"):
                github_token()


if __name__ == "__main__":
    unittest.main()
